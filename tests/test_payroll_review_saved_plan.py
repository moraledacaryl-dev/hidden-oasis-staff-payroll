from __future__ import annotations

import unittest

from api.cash_advance_service import ensure_schema as ensure_cash_schema
from api.payroll_adjustments import ensure_schema as ensure_adjustment_schema
from api.payroll_advance_allocations import encode_allocations
from api.payroll_review import _cash_advance_run_check
from core.db import get_conn, init_db, now_iso
from tests.test_multi_cash_advance_payroll import _seed_advance, _seed_employee, _seed_run


class SavedAdvanceReviewTests(unittest.TestCase):
    def setUp(self):
        self.conn = get_conn(":memory:")
        init_db(self.conn)
        ensure_cash_schema(self.conn)
        ensure_adjustment_schema(self.conn)
        self.employee = _seed_employee(self.conn)
        self.run = _seed_run(self.conn, self.employee, deduction=150)
        self.first = _seed_advance(
            self.conn, self.employee, advance_date="2026-08-01",
            amount=300, deduction_per_payroll=50,
        )
        self.second = _seed_advance(
            self.conn, self.employee, advance_date="2026-08-10",
            amount=500, deduction_per_payroll=50,
        )

    def tearDown(self):
        self.conn.close()

    def save_plan(self, allocations=None, *, raw=None, deduction=150):
        self.conn.execute(
            "UPDATE payroll_items SET cash_advance_deduction=? WHERE payroll_run_id=?",
            (deduction, self.run),
        )
        item = self.conn.execute(
            "SELECT id FROM payroll_items WHERE payroll_run_id=?", (self.run,),
        ).fetchone()[0]
        raw = raw if raw is not None else encode_allocations([
            {"cash_advance_id": advance_id, "amount": amount}
            for advance_id, amount in (allocations or [])
        ])
        self.conn.execute(
            """INSERT INTO payroll_item_adjustments
               (payroll_run_id,payroll_item_id,employee_id,cash_advance_id,
                cash_advance_amount,cash_advance_allocation_mode,
                cash_advance_allocations_json,version,created_at,updated_at)
               VALUES(?,?,?,NULL,?,'manual',?,1,?,?)""",
            (self.run, item, self.employee, deduction, raw, now_iso(), now_iso()),
        )

    def audit(self):
        self.conn.commit()
        before = self.conn.total_changes
        self.conn.execute("PRAGMA query_only=ON")
        try:
            result = _cash_advance_run_check(self.conn, self.run, "2026-08-16", "2026-08-31")
        finally:
            self.conn.execute("PRAGMA query_only=OFF")
        self.assertEqual(self.conn.total_changes, before)
        return result

    def assert_plan(self, result, expected):
        allocations = {row["cash_advance_id"]: row["applied"]
                       for row in result["rows"] if row["applied"] > 0}
        self.assertEqual(allocations, expected)
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["expected_total"], sum(expected.values()))
        self.assertEqual(result["applied_total"], sum(expected.values()))

    def assert_held(self, result):
        self.assertEqual("Needs Review", result["status"])
        self.assertEqual(0, result["applied_total"])
        self.assertTrue(any(row["status"] == "UNALLOCATED" and row["reason"]
                            for row in result["rows"]))

    def test_saved_manual_selection_does_not_move_to_older_advance(self):
        self.save_plan([(self.second, 150)])
        result = self.audit()
        self.assert_plan(result, {self.second: 150})
        first = next(row for row in result["rows"] if row["cash_advance_id"] == self.first)
        self.assertEqual(first["status"], "NOT SELECTED")
        self.assertEqual(first["balance_after_run"], 300)

    def test_saved_manual_multiple_and_automatic_fifo(self):
        self.save_plan([(self.first, 20), (self.second, 130)])
        self.assert_plan(self.audit(), {self.first: 20, self.second: 130})
        self.conn.execute("DELETE FROM payroll_item_adjustments WHERE payroll_run_id=?", (self.run,))
        self.conn.execute("UPDATE payroll_items SET cash_advance_deduction=350 WHERE payroll_run_id=?", (self.run,))
        self.assert_plan(self.audit(), {self.first: 300, self.second: 50})

    def test_corrupt_plan_is_not_silently_fifo(self):
        self.save_plan(raw="{invalid")
        self.assert_held(self.audit())

    def test_total_mismatch_is_not_partially_allocated(self):
        self.save_plan([(self.second, 100)])
        result = self.audit()
        self.assert_held(result)
        self.assertEqual(result["expected_total"], 150)

    def test_duplicate_target_invalidates_entire_plan(self):
        self.save_plan([(self.second, 50), (self.second, 100)])
        self.assert_held(self.audit())

    def test_ineligible_target_invalidates_entire_plan(self):
        self.save_plan([(self.first, 50), (self.second, 100)])
        self.conn.execute("UPDATE cash_advances SET released_at='2026-09-02' WHERE id=?", (self.second,))
        self.assert_held(self.audit())

    def test_issued_after_cutoff_on_payday_is_eligible(self):
        self.conn.execute("UPDATE cash_advances SET advance_date='2026-09-01' WHERE id=?", (self.second,))
        self.save_plan([(self.second, 150)])
        self.assert_plan(self.audit(), {self.second: 150})

    def test_cross_employee_or_missing_id_is_held(self):
        self.save_plan([(99999, 150)])
        self.assert_held(self.audit())

    def test_over_balance_is_held_even_when_total_matches(self):
        self.save_plan([(self.first, 400)], deduction=400)
        self.assert_held(self.audit())

    def test_paid_repayment_is_authoritative_even_when_saved_plan_corrupt(self):
        self.save_plan(raw="{invalid")
        self.conn.execute("UPDATE payroll_runs SET status='Paid' WHERE id=?", (self.run,))
        self.conn.execute(
            """INSERT INTO cash_advance_repayments
               (cash_advance_id,employee_id,repayment_date,payment_date,amount,
                source,active,payroll_run_id,created_at)
               VALUES(?,?,'2026-09-01','2026-09-01',150,'Payroll',1,?,?)""",
            (self.second, self.employee, self.run, now_iso()),
        )
        self.conn.execute("UPDATE cash_advances SET remaining_balance=350,outstanding_balance=350 WHERE id=?", (self.second,))
        self.assert_plan(self.audit(), {self.second: 150})

    def test_no_eligible_advances_does_not_report_ok(self):
        self.conn.execute("UPDATE cash_advances SET status='Cancelled'")
        self.assert_held(self.audit())


if __name__ == "__main__":
    unittest.main()
