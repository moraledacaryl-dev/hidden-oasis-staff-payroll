"""Synthetic Operations snapshots must report complete aggregate totals."""
import json
import sqlite3
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from core.integration_operations import build_operations_snapshot_payload
from core.operations_v2_adapter import canonical_operations_payload


class OperationsSnapshotTotalsTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            CREATE TABLE employees(id INTEGER PRIMARY KEY, employee_code TEXT,
                full_name TEXT, status TEXT, department TEXT, position TEXT, start_date TEXT);
            CREATE TABLE time_logs(id INTEGER PRIMARY KEY, employee_id INTEGER,
                work_date TEXT, is_absent INTEGER, attendance_status TEXT, ot_status TEXT,
                detected_ot_hours REAL, actual_in TEXT, actual_out TEXT);
            CREATE TABLE leave_types(id INTEGER PRIMARY KEY);
            CREATE TABLE leave_requests(id INTEGER PRIMARY KEY, employee_id INTEGER,
                leave_type_id INTEGER, status TEXT);
            CREATE TABLE cash_advances(id INTEGER PRIMARY KEY, employee_id INTEGER,
                request_date TEXT, amount REAL, status TEXT, release_method TEXT);
            CREATE TABLE payroll_runs(id INTEGER PRIMARY KEY, period_start TEXT,
                period_end TEXT, run_label TEXT, status TEXT, payout_date TEXT,
                validation_summary TEXT);
            CREATE TABLE memos(id INTEGER PRIMARY KEY, subject TEXT, memo_type TEXT,
                status TEXT, memo_date TEXT, employee_id INTEGER, created_at TEXT);
        """)
        self.conn.executemany("INSERT INTO employees VALUES(?,?,'Private Fixture','Active','Kitchen','Cook','2026-01-01')",
                              [(i, f"SYN-{i}") for i in range(1, 106)])

    def payload(self):
        event = build_operations_snapshot_payload(self.conn)
        wire = canonical_operations_payload(event["event_type"], event)
        self.assertNotIn("Private Fixture", json.dumps(wire))
        self.assertNotIn("Sensitive subject", json.dumps(wire))
        return event, wire["payload"]["counts"]

    def test_all_queues_over_preview_caps_are_counted(self):
        self.conn.executemany("INSERT INTO cash_advances VALUES(?,1,'2026-08-20',12345.67,'Approved','Cash')",
                              [(i,) for i in range(1, 62)])
        self.conn.executemany("INSERT INTO payroll_runs VALUES(?,'2026-08-16','2026-08-31','Private Fixture','Draft',NULL,?)",
                              [(i, "warning" if i <= 25 else "OK") for i in range(1, 29)])
        self.conn.executemany("INSERT INTO memos VALUES(?,'Sensitive subject','General','Pending','2026-08-20',1,'2026-08-20')",
                              [(i,) for i in range(1, 58)])
        self.conn.execute("INSERT INTO cash_advances VALUES(100,1,'2026-08-20',999,'Cancelled','Cash')")
        self.conn.execute("INSERT INTO payroll_runs VALUES(100,'2026-08-16','2026-08-31','Paid','Paid',NULL,'warning')")
        self.conn.execute("INSERT INTO memos VALUES(100,'Sensitive subject','General','Closed','2026-08-20',1,'2026-08-20')")
        self.conn.execute("PRAGMA query_only=ON")
        event, counts = self.payload()
        self.assertEqual(counts["cash_advance_pending"], 61)
        self.assertEqual(counts["payroll_ready_for_owner_review"], 28)
        self.assertEqual(counts["payroll_qa_warnings"], 25)
        self.assertEqual(counts["annual_reviews_due"], 105)
        self.assertEqual(counts["memo_acknowledgments_pending"], 57)
        self.assertNotIn("12345.67", json.dumps(event))

    def test_manila_day_and_actual_attendance_only(self):
        # At 17:00 UTC, Manila has already begun the following day.
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                instant = datetime(2030, 8, 20, 17, 0, tzinfo=timezone.utc)
                return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)
        self.conn.executemany(
            "INSERT INTO time_logs(employee_id,work_date,is_absent,attendance_status,ot_status,actual_in,actual_out) VALUES(?,?,?,?, 'None',?,?)", [
                (1, "2030-08-21", 0, "Approved", "07:00", None),
                (1, "2030-08-21", 0, "Approved", "11:00", "12:00"),
                (2, "2030-08-21", 0, "Approved", None, "07:00"),
                (3, "2030-08-21", 0, "Needs Review", None, None),
                (4, "2030-08-21", 0, "Rejected", "09:00", "17:00"),
                (5, "2030-08-21", 1, "Approved", "08:00", "09:00"),
                (6, "2030-08-20", 0, "Approved", "08:00", "17:00"),
            ])
        with patch("core.integration_operations.datetime", Frozen, create=True), patch(
            "core.integration_operations.now_iso", return_value="2030-08-20 17:00:00"
        ):
            event, counts = self.payload()
        self.assertEqual(event["source_record_id"], "2030-08-21")
        self.assertEqual(event["external_id"], "ops-snapshot:2030-08-21")
        self.assertEqual(counts["staff_on_duty_today"], 2)
