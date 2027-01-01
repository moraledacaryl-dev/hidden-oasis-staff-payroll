import os
import secrets
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.employees import router
from api.security import sign_payload
from core.db import get_conn, init_db


class BaselineTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = folder.name + "/fixture.sqlite"
        self.key = secrets.token_hex(32)
        env = patch.dict(os.environ, STAFF_PAYROLL_DB_PATH=path, STAFF_PAYROLL_API_KEY=self.key,
                         STAFF_PAYROLL_SESSION_SECRET=secrets.token_hex(32), STAFF_BASELINE_PREFLIGHT="1")
        env.start()
        self.addCleanup(env.stop)
        self.db = get_conn(path)
        self.addCleanup(self.db.close)
        init_db(self.db)
        self.db.execute("DELETE FROM employees")
        self.db.execute("DELETE FROM app_users")
        for i, role in enumerate(("Owner", "Payroll", "Admin"), 1):
            self.db.execute("""INSERT INTO app_users(id,display_name,role,mfa_enabled,created_at)
                             VALUES(?,?,?,1,'2030-01-01')""", (i, role, role))
        self.db.execute("""INSERT INTO employees(id,employee_code,full_name,department,position,employment_type,
                         status,created_at,updated_at) VALUES(21,'FIX-21','Fixture 21','Kitchen','Cook',
                         'Regular','Active','2030-01-01','2030-01-01')""")
        self.db.commit()
        app = FastAPI()
        app.include_router(router)
        self.client = TestClient(app)

    def send(self, uid=1, **updates):
        token = sign_payload(dict(sub=uid, sv=1, exp=int(time.time()) + 60))
        return self.client.post("/api/v1/staff/employee-baseline/preflight",
                                json=dict({"source_staff_id": 21, "receipt_id": 1, "reference_id": 1}, **updates),
                                headers={"Authorization": "Bearer " + token, "X-API-Key": self.key})

    def test_direct_owner_only(self):
        self.assertEqual(self.send(2).status_code, 403)
        self.assertEqual(self.send(3).status_code, 403)
        with patch.dict(os.environ, STAFF_BASELINE_PREFLIGHT="0"):
            self.assertEqual(self.send().status_code, 404)

    def test_snapshot_only(self):
        first = self.send()
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.headers["cache-control"], "no-store")
        self.assertEqual(first.json()["digest"], "2155d762383f368371023bac63eb8dbe7b204a2a7c11581fae63fc969adf4244")
        self.assertEqual(first.json(), self.send().json())
        self.assertNotIn("Fixture", first.text)
        self.assertNotEqual(first.json()["digest"], self.send(reference_id=2).json()["digest"])
        self.db.execute("UPDATE employees SET status='Resigned' WHERE id=21")
        self.db.commit()
        second = self.send().json()
        self.assertEqual(second["source_revision"], first.json()["source_revision"] + 1)
        self.assertFalse(second["active"])
        self.assertNotEqual(first.json()["digest"], second["digest"])

    def test_no_seed_or_queue(self):
        self.db.execute("DELETE FROM employee_sync_revisions")
        self.db.commit()
        self.assertEqual(self.send().status_code, 409)
        for table in ("employee_sync_revisions", "integration_outbox"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.db.execute("UPDATE employees SET status='Unknown'")
        self.db.commit()
        self.assertEqual(self.send().status_code, 409)
