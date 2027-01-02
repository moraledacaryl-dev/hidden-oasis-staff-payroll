"""Cross-check the review API and Staff's outbound projections on one fictional run."""
import sqlite3
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import payroll_review
from api.payroll_adjustments import ensure_schema
from core.db import init_db, now_iso
from core.integration_accounting import build_payroll_run_payload
from core.integration_operations import build_payroll_ready_payload
from core.integration_outbox import canonical_accounting_payload
from core.quality import build_payroll_preflight_checks, summarize_checks
from tests.test_multi_cash_advance_payroll import _seed_advance, _seed_employee, _seed_run


class PayrollReviewSenderTests(unittest.TestCase):
    def setUp(self):
        self.uri = f"file:{uuid4().hex}?mode=memory&cache=shared"
        self.conn = self.connect()
        self.addCleanup(self.conn.close)
        init_db(self.conn)
        ensure_schema(self.conn)
        self.employee = _seed_employee(self.conn)
        self.run_id = _seed_run(self.conn, self.employee, deduction=125.25)
        leave_type = self.conn.execute("INSERT INTO leave_types(name) VALUES ('Synthetic')")
        self.conn.execute(
            """INSERT INTO leave_requests(employee_id,leave_type_id,start_date,end_date,days,created_at)
               VALUES (?,?,'2026-08-21','2026-08-21',1,?)""",
            (self.employee, leave_type.lastrowid, now_iso()),
        )

    def connect(self, path=None):
        # The HTTP handler opens and closes its own connection in a worker thread.
        conn = sqlite3.connect(self.uri, uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def test_operations_summary_tracks_cutoff_review_decisions(self):
        self.conn.execute(
            """INSERT INTO time_logs(employee_id,work_date,actual_in,actual_out,ot_status,
                                     detected_ot_hours,created_at,updated_at)
               VALUES (?,'2026-08-20','08:00','19:00','Pending',2,?,?)""",
            (self.employee, now_iso(), now_iso()),
        )

        def check_summary():
            checks = build_payroll_preflight_checks(self.conn, "2026-08-16", "2026-08-31")
            event = build_payroll_ready_payload(self.conn, self.run_id)
            self.assertEqual(event["event_type"], "payroll.ready_for_owner_review")
            payload = event["payload"]
            self.assertEqual(payload["receiver_app"], "operations-command-center")
            self.assertEqual(set(payload), {"receiver_app", "run", "qa", "receiver_instruction"})
            self.assertEqual(payload["qa"], summarize_checks(checks))
            return {check["category"] for check in checks}, payload["qa"]

        categories = {"Attendance", "Overtime", "Leaves"}
        pending, before = check_summary()
        self.assertTrue(categories <= pending)
        self.conn.execute(
            "UPDATE time_logs SET attendance_status='Approved',ot_status='Approved',approved_ot_hours=2"
        )
        self.conn.execute("UPDATE leave_requests SET status='Approved'")
        reviewed, after = check_summary()
        self.assertTrue(categories.isdisjoint(reviewed))
        self.assertNotEqual(before, after)

    def test_review_matches_accounting_without_posting_repayment(self):
        _seed_advance(
            self.conn, self.employee, advance_date="2026-08-10",
            amount=300, deduction_per_payroll=125.25,
        )
        self.conn.execute("UPDATE leave_requests SET status='Approved'")
        self.conn.execute(
            """UPDATE payroll_items SET regular_pay=700,approved_ot_hours=2,
               ot_pay=100,paid_leave_days=1,paid_leave_pay=200"""
        )
        self.conn.execute("UPDATE payroll_runs SET status='Approved'")
        self.conn.commit()

        app = FastAPI()
        app.include_router(payroll_review.router)
        with patch.object(payroll_review, "get_conn", self.connect), patch.object(
            payroll_review, "must_be_payroll_user", return_value={"role": "Owner"}
        ), TestClient(app) as client:
            response = client.get(f"/api/v1/payroll/runs/{self.run_id}/review")
        self.assertEqual(response.status_code, 200, response.text)
        review = response.json()
        self.assertEqual(review["mode"], "review_only_not_released")
        item, = review["items"]
        self.assertIn("Synthetic", " ".join(item["leave_summary"]))
        self.assertEqual(item["approved_ot_hours"], 2)
        audit = review["cash_advance_audit"]
        self.assertEqual(audit["issue_count"], 0)
        self.assertEqual(audit["expected_total"], 125.25)
        self.assertEqual(audit["applied_total"], 125.25)
        self.assertEqual(audit["rows"][0]["balance_after_run"], 174.75)

        event = build_payroll_run_payload(self.conn, self.run_id)
        self.assertEqual(event["event_type"], "payroll.run.approved")
        self.assertEqual(event["payload"]["run"]["id"], self.run_id)
        expected = {
            "ot_pay": 100, "paid_leave_pay": 200, "gross_pay": 1000,
            "cash_advance_deduction": 125.25, "net_pay": 874.75,
        }
        for field, amount in expected.items():
            with self.subTest(field=field):
                self.assertEqual(item[field], amount)
                self.assertEqual(event["payload"]["totals"][field], amount)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM cash_advance_repayments").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT remaining_balance FROM cash_advances").fetchone()[0], 300)

    def test_zero_net_payroll_source_epoch_stays_nonfinancial_at_receiver_boundary(self):
        self.conn.execute(
            """UPDATE payroll_items SET gross_pay=1000,regular_pay=1000,
               cash_advance_deduction=1000,total_deductions=1000,net_pay=0
               WHERE payroll_run_id=?""", (self.run_id,)
        )
        for status, expected_event in (("Approved", "payroll.run.approved"), ("Paid", "payroll.run.paid")):
            with self.subTest(status=status):
                self.conn.execute("UPDATE payroll_runs SET status=? WHERE id=?", (status, self.run_id))
                event = build_payroll_run_payload(self.conn, self.run_id)
                self.assertEqual(event["event_type"], expected_event)
                self.assertEqual(event["payload"]["totals"]["gross_pay"], 1000)
                self.assertEqual(event["payload"]["totals"]["net_pay"], 0)
                adapted = canonical_accounting_payload(expected_event, event)
                self.assertEqual(adapted["financial_effect"], "reference_only")
                self.assertEqual(adapted["amount"], 0)
                self.assertEqual(adapted["source_entity_id"], str(self.run_id))
                self.assertEqual(adapted["proposed_links"]["target_id"], str(self.run_id))
                self.assertEqual(adapted["proposed_links"]["reported_net_pay"], 0)
                self.assertEqual(adapted["idempotency_key"], f"{event['external_source']}:{event['external_id']}:1")
