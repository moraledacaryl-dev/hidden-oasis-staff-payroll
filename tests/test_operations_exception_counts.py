import json
import unittest

from core.db import get_conn, init_db
from core.integration_operations import build_operations_snapshot_payload
from core.operations_v2_adapter import canonical_operations_payload


def fixture(size):
    conn = get_conn(":memory:")
    init_db(conn)
    employee = conn.execute("""
        INSERT INTO employees(employee_code, full_name, created_at, updated_at)
        VALUES('FIXTURE-ONLY','Private Fixture','2030-01-01','2030-01-01')
    """).lastrowid
    leave_type = conn.execute("SELECT id FROM leave_types ORDER BY id LIMIT 1").fetchone()[0]
    for i in range(size):
        day = f"2030-{1 + i // 28:02}-{1 + i % 28:02}"
        conn.execute("""
            INSERT INTO time_logs(employee_id, work_date, attendance_status, ot_status,
                                  detected_ot_hours, created_at, updated_at)
            VALUES(?,?,?,?,1,?,?)
        """, (employee, day, "Disputed" if i % 2 else "Approved",
              "Pending" if i % 2 else "Review", day, day))
        conn.execute("""
            INSERT INTO leave_requests(employee_id, leave_type_id, start_date, end_date, days, status, created_at)
            VALUES(?,?,?,?,1,?,?)
        """, (employee, leave_type, day, day, "Review" if i % 2 else "Pending", day))
    conn.commit()
    return conn


class ExceptionCountTests(unittest.TestCase):
    def test_exact_totals_without_employee_detail(self):
        for size in (0, 50, 51, 73):
            with self.subTest(size=size):
                conn = fixture(size)
                self.addCleanup(conn.close)
                conn.execute("PRAGMA query_only=ON")
                event = build_operations_snapshot_payload(conn)
                wire = canonical_operations_payload(event["event_type"], event)
                body = wire["payload"]
                self.assertEqual(body, build_operations_snapshot_payload(conn)["payload"])
                self.assertNotIn("Private Fixture", json.dumps(wire))
                self.assertNotIn("FIXTURE-ONLY", json.dumps(wire))
                self.assertNotIn("cards", body)
                for key in ("attendance_exceptions", "ot_pending", "leave_pending"):
                    self.assertEqual(body["counts"][key], size, key)

    def test_filters_and_overlapping_reasons(self):
        conn = fixture(5)
        self.addCleanup(conn.close)
        conn.execute("UPDATE leave_requests SET status='Approved' WHERE id IN (1,2)")
        conn.execute("UPDATE leave_requests SET status='Rejected' WHERE id=3")
        conn.execute("UPDATE time_logs SET attendance_status='Approved',ot_status='Approved' WHERE id=1")
        conn.execute("UPDATE time_logs SET attendance_status='Rejected',ot_status='None' WHERE id=2")
        conn.execute("UPDATE time_logs SET detected_ot_hours=0 WHERE id=3")
        conn.execute("UPDATE time_logs SET attendance_status='Needs Manager',ot_status='None' WHERE id=4")
        # One log qualifies on both grounds, but counts once in attendance.
        conn.execute("UPDATE time_logs SET attendance_status='Needs Review' WHERE id=5")
        counts = build_operations_snapshot_payload(conn)["payload"]["counts"]
        self.assertEqual((counts["attendance_exceptions"], counts["ot_pending"], counts["leave_pending"]),
                         (3, 1, 2))

    def test_leave_queue_does_not_depend_on_time_logs(self):
        conn = fixture(51)
        self.addCleanup(conn.close)
        conn.execute("DELETE FROM time_logs")
        counts = build_operations_snapshot_payload(conn)["payload"]["counts"]
        self.assertEqual((counts["attendance_exceptions"], counts["ot_pending"], counts["leave_pending"]),
                         (0, 0, 51))
