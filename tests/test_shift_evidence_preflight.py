"""Synthetic shift completeness must agree with the Operations payroll card."""
import sqlite3
import unittest

from core.integration_operations import build_payroll_ready_payload
from core.quality import build_payroll_preflight_checks, summarize_checks


class ShiftEvidencePreflightTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            CREATE TABLE employees(id INTEGER PRIMARY KEY, status TEXT,
                employee_code TEXT, full_name TEXT, department TEXT, position TEXT,
                employment_type TEXT, hourly_rate REAL, benefits_philhealth INTEGER,
                benefits_pagibig INTEGER, declared_monthly_base REAL);
            INSERT INTO employees VALUES
                (1,'Active','SYN','Synthetic One','Kitchen','Cook','Regular',100,0,0,0),
                (2,'Active','SYN2','Synthetic Two','Kitchen','Cook','Regular',100,0,0,0);
            CREATE TABLE scheduled_shifts(id INTEGER PRIMARY KEY, employee_id INTEGER,
                shift_date TEXT, start_time TEXT, end_time TEXT, break_minutes INTEGER,
                department TEXT, notes TEXT);
            INSERT INTO scheduled_shifts VALUES
                (11,1,'2026-08-20','06:00','10:00',0,'Kitchen',''),
                (12,1,'2026-08-20','16:00','20:00',0,'Kitchen','');
            CREATE TABLE time_logs(id INTEGER PRIMARY KEY, employee_id INTEGER,
                work_date TEXT, scheduled_shift_id INTEGER, attendance_status TEXT,
                ot_status TEXT, actual_in TEXT, actual_out TEXT, is_absent INTEGER,
                approved_ot_hours REAL, detected_ot_hours REAL, absence_type TEXT, notes TEXT);
            CREATE TABLE leave_requests(id INTEGER PRIMARY KEY, employee_id INTEGER,
                start_date TEXT, end_date TEXT, status TEXT);
            CREATE TABLE cash_advances(id INTEGER PRIMARY KEY, outstanding_balance REAL, status TEXT);
            CREATE TABLE payroll_runs(id INTEGER PRIMARY KEY, period_start TEXT,
                period_end TEXT, status TEXT, run_label TEXT, payout_date TEXT, validation_summary TEXT);
            INSERT INTO payroll_runs VALUES (1,'2026-08-16','2026-08-31','Draft','Synthetic',NULL,NULL);
            CREATE TABLE sss_contribution_table(msc REAL, active INTEGER);
            INSERT INTO sss_contribution_table VALUES (35000,1);
        """)

    def log(self, shift_id, employee_id=1, work_date="2026-08-20", status="Approved"):
        self.conn.execute(
            """INSERT INTO time_logs(employee_id,work_date,scheduled_shift_id,attendance_status,
                ot_status,actual_in,actual_out,is_absent,approved_ot_hours,detected_ot_hours)
                VALUES(?,?,?,?, 'None','06:00','10:00',0,0,0)""",
            (employee_id, work_date, shift_id, status),
        )

    def missing(self):
        checks = build_payroll_preflight_checks(self.conn, "2026-08-16", "2026-08-31")
        # The receiver card uses the very same preflight, not a separate
        # invented count or a payroll calculation.
        event = build_payroll_ready_payload(self.conn, 1)
        self.assertEqual(event["payload"]["run"]["id"], 1)
        self.assertEqual(event["payload"]["qa"], summarize_checks(checks))
        evidence = [c for c in checks if c["category"] == "Attendance"
                    and "no approved leave" in c["issue"]]
        if evidence:
            self.assertIn("Scheduled workdays", evidence[0]["issue"])
        return evidence[0]["count"] if evidence else 0

    def test_one_linked_shift_does_not_cover_its_sibling(self):
        self.log(11)
        self.assertEqual(self.missing(), 1)
        self.log(12)
        self.assertEqual(self.missing(), 0)

    def test_unlinked_log_cannot_cover_two_shifts_but_can_cover_one(self):
        self.log(None)
        self.assertEqual(self.missing(), 2)
        self.conn.execute("DELETE FROM scheduled_shifts WHERE id=12")
        self.assertEqual(self.missing(), 0)

    def test_wrong_employee_date_and_rejected_link_do_not_establish_coverage(self):
        self.log(11)
        self.log(12, employee_id=2)
        self.log(12, work_date="2026-08-21")
        self.log(12, status="Rejected")
        self.assertEqual(self.missing(), 1)
        self.log(12)
        self.assertEqual(self.missing(), 0)

    def test_legacy_schema_without_shift_link_is_fail_closed_for_split_days(self):
        self.log(None)
        self.conn.execute("ALTER TABLE time_logs DROP COLUMN scheduled_shift_id")
        self.assertEqual(self.missing(), 2)
        self.conn.execute("DELETE FROM scheduled_shifts WHERE id=12")
        self.assertEqual(self.missing(), 0)

    def test_single_shift_with_wrong_link_stays_missing(self):
        self.conn.execute("DELETE FROM scheduled_shifts WHERE id=12")
        self.log(99)
        self.assertEqual(self.missing(), 1)

    def test_approved_leave_covers_the_day_but_pending_does_not(self):
        self.conn.execute("INSERT INTO leave_requests VALUES (1,1,'2026-08-20','2026-08-20','Pending')")
        self.assertEqual(self.missing(), 2)
        self.conn.execute("UPDATE leave_requests SET status='Approved'")
        self.assertEqual(self.missing(), 0)


if __name__ == "__main__":
    unittest.main()
