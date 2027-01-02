"""Payroll review leave labels must describe actual source requests, not inferred paid days."""
import sqlite3
import unittest

from api.payroll_review import _leave_summaries


class PayrollLeaveSummaryEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            CREATE TABLE leave_types(id INTEGER PRIMARY KEY, name TEXT);
            INSERT INTO leave_types VALUES(1,'SIL');
            CREATE TABLE leave_requests(id INTEGER PRIMARY KEY, employee_id INTEGER,
                leave_type_id INTEGER, start_date TEXT, end_date TEXT, days REAL, status TEXT);
        """)

    def request(self, start, end, days, status, employee=7):
        self.conn.execute("""INSERT INTO leave_requests(employee_id,leave_type_id,start_date,end_date,days,status)
                           VALUES(?,1,?,?,?,?)""", (employee, start, end, days, status))

    def summaries(self):
        self.conn.execute("PRAGMA query_only=ON")
        return _leave_summaries(self.conn, 7, "2026-08-16", "2026-08-31")

    def test_adjacent_fractional_approved_pending_requests_are_not_merged(self):
        self.request("2026-08-20", "2026-08-20", 0.5, "Approved")
        self.request("2026-08-21", "2026-08-21", 0.25, "Pending")
        self.request("2026-08-22", "2026-08-22", 1, "Rejected")
        self.request("2026-08-20", "2026-08-20", 1, "Approved", employee=8)
        result = self.summaries()
        self.assertEqual(result, [
            "SIL: Aug 20, 2026 (0.5 days) · Approved",
            "SIL: Aug 21, 2026 (0.25 days) · Pending",
        ])

    def test_cutoff_overlap_displays_only_in_cutoff_dates_and_total_source_quantity(self):
        self.request("2026-08-14", "2026-08-17", 2.5, "Approved")
        self.assertEqual(self.summaries(), [
            "SIL: Aug 16, 2026–Aug 17, 2026 (2.5 days reported across full request) · Approved",
        ])

    def test_missing_quantity_and_status_are_not_inferred_as_paid(self):
        self.request("2026-08-20", "2026-08-21", None, None)
        self.assertEqual(self.summaries(), [
            "SIL: Aug 20, 2026–Aug 21, 2026 (request quantity unavailable) · Status unavailable",
        ])


if __name__ == "__main__":
    unittest.main()
