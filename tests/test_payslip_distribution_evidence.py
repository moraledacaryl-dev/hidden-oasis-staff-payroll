"""The distribution action records the first real delivery, not retries or stale versions."""
import sqlite3
import unittest
from uuid import uuid4
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import payslip_distribution as distribution


class PayslipDistributionEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.uri = f"file:{uuid4().hex}?mode=memory&cache=shared"
        self.conn = self.connect()
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            CREATE TABLE payroll_runs(id INTEGER PRIMARY KEY, status TEXT, superseded_by_run_id INTEGER);
            INSERT INTO payroll_runs VALUES(1,'Paid',NULL),(2,'Paid',3),(3,'Approved',NULL),(4,'Draft',NULL);
            CREATE TABLE payroll_items(id INTEGER PRIMARY KEY, payroll_run_id INTEGER, employee_id INTEGER);
            INSERT INTO payroll_items VALUES(11,1,7),(12,2,7),(13,3,7),(14,4,7);
        """)
        distribution.ensure_distribution_schema(self.conn)
        self.app = FastAPI()
        self.app.include_router(distribution.router)

    def connect(self, path=None):
        conn = sqlite3.connect(self.uri, uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    def mark(self, run_id, employee_id=7, actor="First Staff", method="Printed"):
        with patch.object(distribution, "get_conn", self.connect), patch.object(
            distribution, "require_payslip_user", return_value={"display_name": actor, "role_key": "payroll"}
        ), TestClient(self.app) as client:
            return client.post(f"/api/v1/payslips/runs/{run_id}/employees/{employee_id}/distributed",
                               json={"method": method})

    def evidence(self):
        return [dict(row) for row in self.conn.execute(
            "SELECT * FROM payslip_distribution_logs ORDER BY payroll_run_id, employee_id"
        )]

    def test_retry_preserves_first_distribution_identity_method_and_date(self):
        first = self.mark(1)
        self.assertEqual(first.status_code, 200, first.text)
        prior = self.evidence()
        retry = self.mark(1, actor="Second Staff", method="Printed - bulk")
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual(self.evidence(), prior)
        self.assertFalse(first.json()["already_recorded"])
        self.assertTrue(retry.json()["already_recorded"])
        self.assertEqual(prior[0]["distributed_by"], "First Staff")
        self.assertEqual(prior[0]["method"], "Printed")

    def test_superseded_run_cannot_receive_new_distribution(self):
        # Existing historical payroll remains viewable for audit.
        self.assertEqual(distribution.get_visible_run(self.conn, 2)["id"], 2)
        stale = self.mark(2)
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual(self.evidence(), [])
        current = self.mark(3)
        self.assertEqual(current.status_code, 200, current.text)
        self.assertEqual(self.evidence()[0]["payroll_run_id"], 3)

    def test_existing_status_and_item_checks_remain(self):
        self.assertEqual(self.mark(4).status_code, 403)
        self.assertEqual(self.mark(99).status_code, 404)
        self.assertEqual(self.mark(1, employee_id=999).status_code, 404)
        self.assertEqual(self.evidence(), [])


if __name__ == "__main__":
    unittest.main()
