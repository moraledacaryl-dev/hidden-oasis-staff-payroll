"""Recalculation must not erase an unrelated automatic cash advance deduction."""
from types import SimpleNamespace
import unittest
import sqlite3
from unittest.mock import patch

from api.payroll_recalculate import _apply_manual, _adjustments


def computed():
    return SimpleNamespace(full_name="Synthetic Employee", other_earnings=0,
        gross_pay=1000, other_deductions=0, cash_advance_deduction=125.25,
        sss_ee=20, philhealth_ee=10, pagibig_ee=5, tax=0)


class RecalculateCashAdvanceOverrideTests(unittest.TestCase):
    def test_statutory_only_adjustment_preserves_computed_advance(self):
        with sqlite3.connect(":memory:") as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("CREATE TABLE payroll_items(payroll_run_id INTEGER, employee_id INTEGER)")
            conn.execute("INSERT INTO payroll_items VALUES(42,7)")
            with patch("api.payroll_recalculate.catchup_total", return_value=50):
                adjustment = _adjustments(conn, 42)[7]
        self.assertNotIn("cash_advance_amount", adjustment)
        result = _apply_manual(computed(), adjustment)
        self.assertEqual(result.cash_advance_deduction, 125.25)
        self.assertEqual(result.other_deductions, 50)
        self.assertEqual(result.total_deductions, 210.25)
        self.assertEqual(result.net_pay, 789.75)

    def test_explicit_zero_and_positive_override_still_apply(self):
        for amount, expected_net in ((0, 915), (80.75, 834.25)):
            with self.subTest(amount=amount):
                result = _apply_manual(computed(), {"statutory_catchup": 50, "cash_advance_amount": amount})
                self.assertEqual(result.cash_advance_deduction, amount)
                self.assertEqual(result.net_pay, expected_net)

    def test_null_override_preserves_computed_advance(self):
        result = _apply_manual(computed(), {"additional_earning": 10, "cash_advance_amount": None})
        self.assertEqual(result.cash_advance_deduction, 125.25)
        self.assertEqual(result.total_deductions, 160.25)
        self.assertEqual(result.net_pay, 849.75)


if __name__ == "__main__":
    unittest.main()
