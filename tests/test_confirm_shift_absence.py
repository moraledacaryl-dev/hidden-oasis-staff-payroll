from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from api.schedules import ConfirmShiftAbsencePayload, confirm_shift_absence, ensure_schema
from api.schedule_rest_days import ensure_schema as ensure_rest_schema
from core.db import fetchone, get_conn, init_db, now_iso


class ConfirmShiftAbsenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "fictional.sqlite"
        conn = get_conn(self.path)
        try:
            init_db(conn)
            ensure_schema(conn)
            ensure_rest_schema(conn)
            stamp = now_iso()
            self.employee = conn.execute(
                "INSERT INTO employees(employee_code,full_name,status,created_at,updated_at) "
                "VALUES('ABS-TEST','Fictional Employee','Active',?,?)", (stamp, stamp),
            ).lastrowid
            self.shift = conn.execute(
                "INSERT INTO scheduled_shifts(employee_id,shift_date,start_time,end_time,position) "
                "VALUES(?,'2020-07-01','08:00','17:00','Cook')", (self.employee,),
            ).lastrowid
            conn.commit()
        finally:
            conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def payload(self, **overrides):
        return ConfirmShiftAbsencePayload(**({
            "employee_id": self.employee, "shift_id": self.shift,
            "shift_date": date(2020, 7, 1), "expected_actor_id": 77,
            "expected_start_time": "08:00", "expected_end_time": "17:00",
            "expected_actual": None, "reason": "Owner checked original attendance evidence.",
            "evidence_ref": "Fictional logbook p. 8 / biometric report",
            "confirmation": "CONFIRM ABSENCE",
        } | overrides))

    def confirm(self, payload=None, user=None):
        with (
            patch("api.schedules.DB_PATH", self.path),
            patch("api.schedules.require_schedule_editor", return_value=user or {
                "role_key": "owner", "id": 77, "display_name": "Fictional Owner",
            }),
        ):
            return confirm_shift_absence(payload or self.payload(), None, None)

    def mutate(self, sql, params=()):
        conn = get_conn(self.path)
        try:
            conn.execute(sql, params)
            conn.commit()
        finally:
            conn.close()

    def evidence(self):
        conn = get_conn(self.path)
        try:
            return fetchone(conn, "SELECT * FROM time_logs WHERE employee_id=?", (self.employee,))
        finally:
            conn.close()

    def original_punches(self):
        self.mutate(
            """INSERT INTO time_logs(employee_id,work_date,scheduled_shift_id,actual_in,actual_out,
               source,verification_type,is_absent,attendance_status,approved_ot_hours,notes,evidence_ref,
               created_at,updated_at) VALUES(?,'2020-07-01',?,'08:01','14:15','Biometric Import',
               'Biometric',0,'Needs Review',0,'Original log note','Original device reference',?,?)""",
            (self.employee,self.shift,now_iso(),now_iso()),
        )
        row = self.evidence()
        keys = ("id", "updated_at", "actual_in", "actual_out", "attendance_status", "is_absent",
                "absence_type", "approved_ot_hours", "notes", "evidence_ref")
        return {key: row.get(key) for key in keys}

    def assert_rejected(self, payload=None, user=None, status=409):
        with self.assertRaises(HTTPException) as ctx:
            self.confirm(payload, user)
        self.assertEqual(ctx.exception.status_code, status)

    def test_explicit_absence_is_shift_linked_and_audited_without_payroll_write(self):
        result = self.confirm()
        self.assertTrue(result["ok"])
        row = result["actual"]
        self.assertEqual(row["scheduled_shift_id"], self.shift)
        self.assertEqual(row["is_absent"], 1)
        self.assertEqual(row["absence_type"], "Unexcused Absence")
        self.assertEqual(row["attendance_status"], "Approved")
        self.assertIn("user #77", row["reviewed_by"])
        self.assertIsNone(row["actual_in"])
        conn = get_conn(self.path)
        try:
            log = fetchone(conn, "SELECT * FROM schedule_change_logs WHERE entity_id=? AND change_type='confirm_shift_absence'", (row["id"],))
            self.assertEqual(log["reason_category"], "confirmed_absence")
            self.assertIn("Fictional logbook", log["attachment_ref"])
            self.assertEqual(json.loads(log["after_json"])["scheduled_shift_id"], self.shift)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM payroll_runs").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM scheduled_shifts").fetchone()[0], 1)
        finally:
            conn.close()
        self.assert_rejected()  # Replay does not create a second absence.

    def test_existing_punches_require_conflict_acknowledgment_and_remain_in_record(self):
        original = self.original_punches()
        self.assert_rejected(self.payload(expected_actual=original))
        self.assertEqual(self.evidence()["is_absent"], 0)
        result = self.confirm(self.payload(expected_actual=original, acknowledge_punches=True))
        saved = result["actual"]
        self.assertEqual(saved["id"], original["id"])
        self.assertEqual(saved["actual_in"], "08:01")
        self.assertEqual(saved["actual_out"], "14:15")
        self.assertEqual(saved["source"], "Biometric Import")
        self.assertIn("Original log note", saved["notes"])
        self.assertIn("Original device reference", saved["evidence_ref"])
        self.assertEqual(saved["is_absent"], 1)

    def test_approved_overtime_is_held_without_changing_original_approval(self):
        original = self.original_punches()
        self.mutate("UPDATE time_logs SET approved_ot_hours=2 WHERE id=?", (original["id"],))
        original["approved_ot_hours"] = 2
        self.assert_rejected(self.payload(expected_actual=original, acknowledge_punches=True))
        self.assertEqual(self.evidence()["approved_ot_hours"], 2)
        self.assertEqual(self.evidence()["is_absent"], 0)

    def test_changed_record_cannot_be_confirmed_from_old_drawer(self):
        original = self.original_punches()
        self.mutate("UPDATE time_logs SET actual_out='16:58' WHERE id=?", (original["id"],))
        self.assert_rejected(self.payload(expected_actual=original, acknowledge_punches=True))
        self.assertEqual(self.evidence()["actual_out"], "16:58")
        self.assertEqual(self.evidence()["is_absent"], 0)

    def test_shift_actor_and_authority_are_exact(self):
        self.assert_rejected(self.payload(expected_actor_id=76))
        self.assert_rejected(self.payload(expected_end_time="18:00"))
        self.assert_rejected(self.payload(employee_id=self.employee + 1))
        self.assert_rejected(user={"role_key": "payroll", "id": 77}, status=403)
        self.assert_rejected(user={"role_key": "owner", "id": 77, "is_impersonating": True}, status=403)
        self.assert_rejected(user={"role_key": "owner", "id": 77, "employee_id": self.employee}, status=403)
        self.assertIsNone(self.evidence())

    def test_reason_and_evidence_are_required(self):
        self.assert_rejected(self.payload(reason="short"), status=422)
        self.assert_rejected(self.payload(evidence_ref=""), status=422)
        self.assert_rejected(self.payload(confirmation=""), status=422)
        self.assertIsNone(self.evidence())

    def test_split_shift_rest_day_and_leave_are_held(self):
        self.mutate("INSERT INTO scheduled_shifts(employee_id,shift_date,start_time,end_time) VALUES(?,'2020-07-01','18:00','20:00')", (self.employee,))
        self.assert_rejected()
        self.mutate("DELETE FROM scheduled_shifts WHERE id!=?", (self.shift,))
        self.mutate("INSERT INTO schedule_day_markers(employee_id,work_date,marker_type,active,created_at,updated_at) VALUES(?,'2020-07-01','Rest Day',1,?,?)", (self.employee, now_iso(), now_iso()))
        self.assert_rejected()
        self.mutate("UPDATE schedule_day_markers SET active=0")
        conn = get_conn(self.path)
        leave = conn.execute("SELECT id FROM leave_types WHERE name='Service Incentive Leave'").fetchone()[0]
        conn.close()
        self.mutate("INSERT INTO leave_requests(employee_id,leave_type_id,start_date,end_date,days,paid,status,created_at) VALUES(?,?,'2020-07-01','2020-07-01',1,1,'Approved',?)", (self.employee, leave, now_iso()))
        self.assert_rejected()
        self.assertIsNone(self.evidence())

    def test_future_shift_cannot_be_confirmed(self):
        self.mutate("UPDATE scheduled_shifts SET shift_date='2099-07-01' WHERE id=?", (self.shift,))
        self.assert_rejected(self.payload(shift_date=date(2099,7,1)))
        self.assertIsNone(self.evidence())


if __name__ == "__main__":
    unittest.main()
