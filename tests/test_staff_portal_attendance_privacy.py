from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from api import server, staff_published_portal, staff_self_service, my_payroll
from api.cash_advance_service import ensure_schema as ensure_cash_schema
from api.hr_records import ensure_schema as ensure_hr_schema
from api.schedule_publication import ensure_schema as ensure_publication_schema
from core.db import get_conn, init_db, now_iso


class StaffPortalAttendancePrivacyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "privacy.sqlite"
        with get_conn(self.path) as conn:
            init_db(conn)
            ensure_hr_schema(conn)
            ensure_cash_schema(conn)
            ensure_publication_schema(conn)
            staff_self_service.ensure_schema(conn)
            stamp = now_iso()
            self.employees = []
            self.users = []
            for code, name in (("PRV-1", "A particularly long employee name for privacy review"), ("PRV-2", "Other staff")):
                employee = int(conn.execute(
                    """INSERT INTO employees(employee_code,full_name,department,position,status,created_at,updated_at)
                       VALUES(?,?,'Reception','Receptionist','Active',?,?)""",
                    (code, name, stamp, stamp),
                ).lastrowid)
                self.employees.append(employee)
                self.users.append(int(conn.execute(
                    """INSERT INTO app_users(display_name,role,active,employee_id,session_version,created_at)
                       VALUES(?,'Staff',1,?,1,?)""", (name, employee, stamp),
                ).lastrowid))
            for i, employee in enumerate(self.employees):
                shift = int(conn.execute(
                    """INSERT INTO scheduled_shifts(employee_id,shift_date,start_time,end_time,position,department,status,created_at,updated_at)
                       VALUES(?,'2026-07-06','08:00','17:00','Receptionist','Reception','Confirmed',?,?)""",
                    (employee, stamp, stamp),
                ).lastrowid)
                conn.execute(
                    """INSERT INTO schedule_publication_shifts(week_start,source_shift_id,employee_id,shift_date,start_time,end_time,position,department,status)
                       VALUES('2026-07-06',?,?,'2026-07-06','08:00','17:00','Receptionist','Reception','Confirmed')""",
                    (shift, employee),
                )
                conn.execute(
                    """INSERT INTO time_logs(employee_id,work_date,actual_in,actual_out,source,verification_type,
                         attendance_status,approved_ot_hours,ot_status,notes,created_at,updated_at)
                       VALUES(?,'2026-07-06','07:53','19:47','biometric','Manual','Approved',2,'Approved',?,?,?)""",
                    (employee, f"PRIVATE_ASSUMED_END_{i}", stamp, stamp),
                )
            conn.execute(
                "INSERT INTO schedule_publications(week_start,status,published_by,published_at) VALUES('2026-07-06','Published','Manager',?)",
                (stamp,),
            )
            for state, label in (("Approved", "Final example"), ("Draft", "Unapproved example")):
                run = int(conn.execute(
                    """INSERT INTO payroll_runs(period_start,period_end,payout_date,run_label,status,created_at)
                       VALUES('2026-07-01','2026-07-15','2026-07-16',?,?,?)""",
                    (label, state, stamp),
                ).lastrowid)
                for j, employee in enumerate(self.employees):
                    conn.execute(
                        """INSERT INTO payroll_items(payroll_run_id,employee_id,regular_hours,approved_ot_hours,gross_pay,total_deductions,net_pay,created_at)
                           VALUES(?,?,?,?,?,1000,?,?)""",
                        (run, employee, 80+j, 2+j, 123456.78+j, 122456.78+j, stamp),
                    )
            conn.commit()

    def test_staff_portal_preserves_published_schedule_but_never_punches_or_private_notes(self):
        before = self.path.read_bytes()
        with patch.dict(os.environ, {"STAFF_PAYROLL_ENV": "test", "STAFF_PAYROLL_API_KEY": ""}), \
             patch.object(staff_published_portal, "DB_PATH", self.path), \
             patch.object(staff_self_service, "DB_PATH", self.path):
            response = staff_published_portal.published_self_service(
                user={"id": self.users[0], "role_key": "staff", "session_version": 1, "employee_id": self.employees[1]}, x_api_key=None,
            )
        self.assertEqual(response["employee"]["id"], self.employees[0])
        self.assertEqual(len(response["schedule"]), 1)
        self.assertEqual((response["schedule"][0]["start_time"], response["schedule"][0]["end_time"]), ("08:00","17:00"))
        self.assertEqual(response["attendance"], [])
        encoded = json.dumps(response)
        for forbidden in ("actual_in", "actual_out", "PRIVATE_ASSUMED_END_", "07:53", "19:47"):
            self.assertNotIn(forbidden, encoded)
        self.assertIn("leave_balances", response)
        self.assertIn("requests", response)
        self.assertIn("cash_advances", response)
        self.assertIn("hr_records", response)
        self.assertEqual(self.path.read_bytes(), before)

    def test_approved_hours_and_amounts_are_still_visible_on_own_payslip_not_draft(self):
        with patch.dict(os.environ, {"STAFF_PAYROLL_ENV": "test", "STAFF_PAYROLL_API_KEY": ""}), \
             patch.object(my_payroll, "DB_PATH", self.path):
            response = my_payroll.my_payroll(user={"id": self.users[0], "role_key": "staff", "session_version": 1}, x_api_key=None)
        self.assertEqual(len(response["items"]), 1)
        item = response["items"][0]
        self.assertEqual(item["status"], "Approved")
        self.assertEqual(item["employee_id"], self.employees[0])
        self.assertEqual(item["regular_hours"], 80)
        self.assertEqual(item["approved_ot_hours"], 2)
        self.assertEqual(item["net_pay"], 122456.78)

    def test_staff_portal_rejects_other_roles_and_raw_log_route_rejects_staff(self):
        with patch.dict(os.environ, {"STAFF_PAYROLL_API_KEY": ""}):
            with self.assertRaises(HTTPException) as denied:
                staff_published_portal.published_self_service(user={"id": self.users[0], "role_key": "supervisor"}, x_api_key=None)
        self.assertEqual(denied.exception.status_code, 403)
        route = next(r for r in server.app.routes if getattr(r, "path", "") == "/api/v1/time-logs")
        guard = next(d.call for d in route.dependant.dependencies if getattr(d.call, "__name__", "") == "_require_role")
        with self.assertRaises(HTTPException) as denied:
            guard({"id": self.users[0], "role_key":"staff"})
        self.assertEqual(denied.exception.status_code, 403)
        for role in ("owner", "payroll", "supervisor"):
            self.assertEqual(guard({"role_key":role})["role_key"], role)

    def test_frontend_does_not_model_or_display_raw_punches(self):
        src = Path("apps/web/components/StaffSelfServicePanel.tsx").read_text()
        for field in ("actual_in", "actual_out", "attendance_status", "absence_type", "data.attendance"):
            self.assertNotIn(field, src)
        self.assertIn("View my payslips", src)


if __name__ == "__main__":
    unittest.main()
