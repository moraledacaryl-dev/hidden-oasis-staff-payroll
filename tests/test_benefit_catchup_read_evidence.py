"""Benefit catch-up list is an evidence read, not a schema mutation."""
import sqlite3
import unittest
from uuid import uuid4
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import statutory_settlements as settlements


class BenefitCatchupReadEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.uri = f"file:{uuid4().hex}?mode=memory&cache=shared"
        self.conn = sqlite3.connect(self.uri, uri=True)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            CREATE TABLE payroll_runs(id INTEGER PRIMARY KEY,status TEXT,revision_treatment TEXT);
            INSERT INTO payroll_runs VALUES (1,'Draft',NULL),(2,'Paid',NULL),(3,'Draft','adjust_paid');
            CREATE TABLE payroll_items(id INTEGER PRIMARY KEY,payroll_run_id INTEGER,employee_id INTEGER);
            INSERT INTO payroll_items VALUES (1,1,7),(2,2,7),(3,3,7);
        """)
        self.app = FastAPI()
        self.app.include_router(settlements.router)

    def read_connection(self, path=None):
        conn = sqlite3.connect(self.uri, uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        return conn

    def get(self, run=1):
        with patch.object(settlements, "get_conn", self.read_connection), patch.object(
            settlements, "must_be_payroll_user", return_value={"role_key": "owner"}
        ), TestClient(self.app, raise_server_exceptions=False) as client:
            return client.get(f"/api/v1/payroll/runs/{run}/employees/7/benefit-catchups")

    def test_read_only_connection_returns_saved_evidence_and_editability(self):
        self.conn.executescript("""
            CREATE TABLE statutory_employee_settlements(id INTEGER PRIMARY KEY, payroll_run_id INTEGER,
                employee_id INTEGER, collection_method TEXT, program TEXT, contribution_month TEXT,
                amount REAL, note TEXT);
            INSERT INTO statutory_employee_settlements VALUES
                (10,1,7,'payroll_catchup','philhealth','2026-08-01',125.25,'Synthetic'),
                (11,1,8,'payroll_catchup','pagibig','2026-08-01',99,NULL),
                (12,2,7,'payroll_catchup','pagibig','2026-08-01',75,NULL);
        """)
        draft = self.get()
        self.assertEqual(draft.status_code, 200, draft.text)
        self.assertTrue(draft.json()["editable"])
        self.assertEqual(draft.json()["items"][0]["amount"], 125.25)
        self.assertEqual(len(draft.json()["items"]), 1)
        self.assertFalse(self.get(2).json()["editable"])
        self.assertFalse(self.get(3).json()["editable"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM statutory_employee_settlements").fetchone()[0], 3)

    def test_missing_store_returns_unavailable_without_creating_it(self):
        response = self.get()
        self.assertEqual(response.status_code, 503, response.text)
        self.assertIsNone(self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='statutory_employee_settlements'"
        ).fetchone())


if __name__ == "__main__":
    unittest.main()
