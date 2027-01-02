"""Staff sees their own locked/revised payroll history without false current-version claims."""
import sqlite3
import unittest
from uuid import uuid4
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import my_payroll as mine


class MyPayrollVersionEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.uri = f"file:{uuid4().hex}?mode=memory&cache=shared"
        self.conn = self.connect()
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            CREATE TABLE app_users(id INTEGER PRIMARY KEY,active INTEGER,employee_id INTEGER,session_version INTEGER);
            INSERT INTO app_users VALUES(1,1,7,2);
            CREATE TABLE employees(id INTEGER PRIMARY KEY,full_name TEXT,status TEXT,department TEXT);
            INSERT INTO employees VALUES(7,'Synthetic Staff','Active','Kitchen'),(8,'Other Staff','Active','Kitchen');
            CREATE TABLE payroll_runs(id INTEGER PRIMARY KEY,status TEXT,period_start TEXT,period_end TEXT,
                 payout_date TEXT,run_label TEXT,revision_of_run_id INTEGER,revision_treatment TEXT,superseded_by_run_id INTEGER);
            INSERT INTO payroll_runs VALUES
                (1,'Locked','2026-08-01','2026-08-15','2026-08-16','Historical locked',NULL,NULL,NULL),
                (2,'Paid','2026-08-16','2026-08-31','2026-09-01','Original',NULL,NULL,3),
                (3,'Paid','2026-08-16','2026-08-31','2026-09-01','Revision',2,'adjust_paid',NULL),
                (4,'Draft','2026-09-01','2026-09-15','2026-09-16','Draft',NULL,NULL,NULL);
        """)
        columns = ("regular_hours approved_ot_hours night_diff_hours regular_pay ot_pay night_diff_pay "
                   "holiday_pay paid_leave_pay freelance_pay other_earnings gross_pay sss_ee philhealth_ee "
                   "pagibig_ee tax cash_advance_deduction other_deductions total_deductions net_pay").split()
        self.conn.execute("CREATE TABLE payroll_items(id INTEGER PRIMARY KEY,payroll_run_id INTEGER,employee_id INTEGER,"
                          + ",".join(f"{field} REAL DEFAULT 0" for field in columns) + ")")
        self.conn.executemany("INSERT INTO payroll_items(id,payroll_run_id,employee_id,net_pay) VALUES(?,?,?,?)",
                              [(11,1,7,750),(12,2,7,900),(13,3,7,875),(14,4,7,1000),(15,3,8,9999)])
        self.conn.commit()
        self.app = FastAPI()
        self.app.include_router(mine.router)
        self.app.dependency_overrides[mine.current_user_from_token] = lambda: {"id": 1, "session_version": 2}

    def connect(self, path=None):
        conn = sqlite3.connect(self.uri, uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    def get(self):
        with patch.object(mine, "get_conn", self.connect), patch.object(mine, "require_api_key"), TestClient(self.app) as client:
            return client.get("/api/v1/me/payroll")

    def test_locked_and_revision_history_include_original_identity_not_other_employee(self):
        response = self.get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        rows = {row["payroll_run_id"]: row for row in data["items"]}
        self.assertEqual(set(rows), {1,2,3})
        self.assertTrue(data["version_evidence_available"])
        self.assertEqual(rows[1]["status"], "Locked")
        self.assertEqual(rows[2]["superseded_by_run_id"], 3)
        self.assertEqual(rows[3]["revision_of_run_id"], 2)
        self.assertEqual(rows[3]["revision_treatment"], "adjust_paid")
        self.assertEqual(rows[3]["net_pay"], 875)
        self.assertTrue(all(row["employee_id"] == 7 for row in rows.values()))

    def test_legacy_schema_does_not_invent_current_version_evidence(self):
        for field in ("revision_of_run_id", "revision_treatment", "superseded_by_run_id"):
            self.conn.execute(f"ALTER TABLE payroll_runs DROP COLUMN {field}")
        response = self.get()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertFalse(data["version_evidence_available"])
        self.assertEqual({row["payroll_run_id"] for row in data["items"]}, {1,2,3})
        self.assertTrue(all(row["superseded_by_run_id"] is None for row in data["items"]))


if __name__ == "__main__":
    unittest.main()
