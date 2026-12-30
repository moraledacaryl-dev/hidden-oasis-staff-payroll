from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from api import overtime_requests as ot
from api.schedule_publication import ensure_schema as ensure_publication_schema
from core.db import get_conn, init_db, now_iso


class OvertimeRequestIsolationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "fictional.sqlite"
        env = patch.dict(os.environ, {"STAFF_PAYROLL_ENV":"test", "STAFF_PAYROLL_API_KEY":""})
        env.start(); self.addCleanup(env.stop)
        db = patch.object(ot, "DB_PATH", self.path)
        db.start(); self.addCleanup(db.stop)
        with get_conn(self.path) as conn:
            init_db(conn)
            ensure_publication_schema(conn)
            ot.ensure_schema(conn)
            stamp = now_iso()
            self.employees = []
            self.users = []
            self.shifts = []
            for i in range(2):
                emp = conn.execute("INSERT INTO employees(employee_code,full_name,department,position,status,created_at,updated_at) VALUES(?,?,'Kitchen','Cook','Active',?,?)", (f"OTP-{i}",f"Fictional Staff {i}",stamp,stamp)).lastrowid
                uid = conn.execute("INSERT INTO app_users(display_name,role,active,employee_id,session_version,created_at) VALUES(?, 'Staff',1,?,1,?)",(f"Fictional login {i}",emp,stamp)).lastrowid
                shift = conn.execute("INSERT INTO scheduled_shifts(employee_id,shift_date,start_time,end_time,position,department,status,created_at,updated_at) VALUES(?,'2026-07-06','22:00','06:00','Cook','Kitchen','Confirmed',?,?)",(emp,stamp,stamp)).lastrowid
                conn.execute("INSERT INTO schedule_publication_shifts(week_start,source_shift_id,employee_id,shift_date,start_time,end_time,position,department,status) VALUES('2026-07-06',?,?,'2026-07-06','22:00','06:00','Cook','Kitchen','Confirmed')",(shift,emp))
                self.employees.append(emp)
                self.users.append({"id":uid,"role_key":"staff","session_version":1})
                self.shifts.append(shift)
                conn.execute("INSERT INTO time_logs(employee_id,work_date,actual_in,actual_out,source,verification_type,attendance_status,approved_ot_hours,ot_status,notes,created_at,updated_at) VALUES(?,'2026-07-06','21:55','06:15','biometric','Manual','Approved',0,'None','PRIVATE_RAW_PUNCH',?,?)",(emp,stamp,stamp))
            conn.execute("INSERT INTO schedule_publications(week_start,status,published_by,published_at) VALUES('2026-07-06','Published','Fictional owner',?)",(stamp,))
            rid=conn.execute("INSERT INTO app_users(display_name,role,active,session_version,created_at) VALUES('Fictional owner','Owner',1,1,?)",(stamp,)).lastrowid
            self.owner={"id":rid,"role_key":"owner","session_version":1}
            conn.commit()

    def snapshot(self):
        with get_conn(self.path) as conn:
            return {table:[tuple(x) for x in conn.execute(f"SELECT * FROM {table} ORDER BY id")] for table in (
                "time_logs","scheduled_shifts","payroll_runs","payroll_items","cash_advances")}

    def payload(self, shift=None, key="fictional-key-0001", minutes=45):
        return ot.OvertimeRequest(shift_id=shift or self.shifts[0], minutes=minutes, reason="Extra preparation", request_key=key)

    def submit(self):
        return ot.submit_overtime(self.payload(),self.users[0],None)["item"]

    def test_overnight_own_request_replay_review_no_payroll_mutation(self):
        before=self.snapshot()
        item=self.submit()
        self.assertEqual(item["shift_date"],"2026-07-06")
        self.assertEqual(item["status"],"Pending")
        self.assertEqual(item, self.submit())
        self.assertEqual(ot.list_my_overtime(self.users[1],None)["items"],[])
        self.assertNotIn("PRIVATE_RAW_PUNCH",json.dumps(ot.list_my_overtime(self.users[0],None)))
        self.assertEqual(ot.review_queue(self.owner,None)["items"][0]["id"],item["id"])
        decision=ot.OvertimeDecision(decision="Approved",reason="Extra preparation authorized")
        reviewed=ot.decide_overtime(item["id"],decision,self.owner,None)["item"]
        self.assertEqual(reviewed["status"],"Approved")
        self.assertEqual(ot.decide_overtime(item["id"],decision,self.owner,None)["item"],reviewed)
        with get_conn(self.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM overtime_request_audit").fetchone()[0],2)
        self.assertEqual(before,self.snapshot())

    def test_own_shift_required_duplicate_key_and_other_actor_denied(self):
        with self.assertRaises(HTTPException) as denied:
            ot.submit_overtime(self.payload(shift=self.shifts[1]),self.users[0],None)
        self.assertEqual(denied.exception.status_code,404)
        item=self.submit()
        for p in (self.payload(minutes=46),self.payload(key="fictional-key-0002")):
            with self.assertRaises(HTTPException) as duplicate:
                ot.submit_overtime(p,self.users[0],None)
            self.assertEqual(duplicate.exception.status_code,409)
        with self.assertRaises(HTTPException) as denial:
            ot.withdraw_overtime(item["id"],self.users[1],None)
        self.assertEqual(denial.exception.status_code,404)
        with self.assertRaises(HTTPException) as denial:
            ot.review_queue(self.users[0],None)
        self.assertEqual(denial.exception.status_code,403)

    def test_changed_shift_holds_approval_and_withdraw_replay_is_safe(self):
        item=self.submit()
        with get_conn(self.path) as conn:
            conn.execute("UPDATE scheduled_shifts SET end_time='07:00' WHERE id=?",(self.shifts[0],))
            conn.commit()
        with self.assertRaises(HTTPException) as changed:
            ot.decide_overtime(item["id"],ot.OvertimeDecision(decision="Approved",reason="Reviewed shift"),self.owner,None)
        self.assertEqual(changed.exception.status_code,409)
        withdrawn=ot.withdraw_overtime(item["id"],self.users[0],None)["item"]
        self.assertEqual(withdrawn["status"],"Withdrawn")
        self.assertEqual(ot.withdraw_overtime(item["id"],self.users[0],None)["item"],withdrawn)

    def test_impersonated_write_and_stale_session_denied(self):
        with self.assertRaises(HTTPException) as impersonated:
            ot.submit_overtime(self.payload(),{**self.users[0],"is_impersonating":1},None)
        self.assertEqual(impersonated.exception.status_code,403)
        with self.assertRaises(HTTPException) as stale:
            ot.submit_overtime(self.payload(),{**self.users[0],"session_version":0},None)
        self.assertEqual(stale.exception.status_code,401)
        self.assertEqual(ot.list_my_overtime(self.users[0],None)["items"],[])

    def test_reviewer_cannot_approve_own_request_after_role_change(self):
        item=self.submit()
        with get_conn(self.path) as conn:
            conn.execute("UPDATE app_users SET role='General Manager',session_version=2 WHERE id=?",(self.users[0]["id"],))
            conn.commit()
        reviewer={**self.users[0],"role_key":"supervisor","session_version":2}
        queued = ot.review_queue(reviewer, None)["items"][0]
        self.assertFalse(queued["independent_reviewer"])
        self.assertNotIn("submitted_by_user_id", queued)
        self.assertTrue(ot.review_queue(self.owner, None)["items"][0]["independent_reviewer"])
        with self.assertRaises(HTTPException) as own:
            ot.decide_overtime(item["id"],ot.OvertimeDecision(decision="Approved",reason="Own request"),reviewer,None)
        self.assertEqual(own.exception.status_code,403)

    def test_another_login_for_same_employee_is_not_independent(self):
        item = self.submit()
        with get_conn(self.path) as conn:
            conn.execute("UPDATE app_users SET employee_id=? WHERE id=?", (self.employees[0], self.owner["id"]))
            conn.commit()
        self.assertFalse(ot.review_queue(self.owner, None)["items"][0]["independent_reviewer"])
        with self.assertRaises(HTTPException) as own:
            ot.decide_overtime(item["id"], ot.OvertimeDecision(decision="Rejected", reason="Own request"), self.owner, None)
        self.assertEqual(own.exception.status_code, 403)
        current = ot.list_my_overtime(self.users[0], None)["items"][0]
        self.assertEqual(current["status"], "Pending")
        self.assertNotIn("independent_reviewer", current)

    def test_separated_employee_approval_is_held(self):
        item=self.submit()
        with get_conn(self.path) as conn:
            conn.execute("UPDATE employees SET status='Resigned' WHERE id=?",(self.employees[0],))
            conn.commit()
        with self.assertRaises(HTTPException) as separated:
            ot.decide_overtime(item["id"],ot.OvertimeDecision(decision="Approved",reason="Review"),self.owner,None)
        self.assertEqual(separated.exception.status_code,409)
        result=ot.decide_overtime(item["id"],ot.OvertimeDecision(decision="Rejected",reason="Employee separated"),self.owner,None)
        self.assertEqual(result["item"]["status"],"Rejected")


if __name__ == "__main__":
    unittest.main()
