from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from api import server, schedules, staff_hours_requests as hours
from api.main import AttendanceDecisionRequest
from api.payroll_revision_service import ensure_workflow_schema
from api.schedules import ensure_schema as ensure_schedule_schema
from core.db import fetchone, get_conn, init_db, now_iso
from core.observability import business_today


class StaffHoursRequestTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"requests.sqlite"
        self.env=patch.dict(os.environ, {
            "STAFF_PAYROLL_ENV":"test","STAFF_PAYROLL_DB_PATH":str(self.path),"STAFF_PAYROLL_API_KEY":"",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.date=date(2025,1,6)
        with get_conn(self.path) as conn:
            init_db(conn)
            ensure_schedule_schema(conn)
            ensure_workflow_schema(conn)
            hours.ensure_schema(conn)
            stamp=now_iso()
            self.employees=[]
            for name,dept in (("Long staff example for overtime and payroll verification","Reception"),("Other staff","Kitchen"),("Manager","Reception")):
                emp=int(conn.execute("""INSERT INTO employees(employee_code,full_name,department,position,status,unpaid_break_minutes,created_at,updated_at)
                     VALUES(?,?,?,'Staff','Active',60,?,?)""",(name[:12],name,dept,stamp,stamp)).lastrowid)
                self.employees.append(emp)
            self.staff,self.other,self.manager_employee=self.employees
            def account(name,role,employee):
                uid=int(conn.execute("""INSERT INTO app_users(display_name,role,active,employee_id,session_version,created_at)
                     VALUES(?,?,1,?,1,?)""",(name,role,employee,stamp)).lastrowid)
                return {"id":uid,"display_name":name,"role_key":{"Staff":"staff","General Manager":"supervisor","Payroll":"payroll","Owner":"owner","department_head":"supervisor"}[role]}
            self.user=account("Staff one","Staff",self.staff)
            self.other_user=account("Staff two","Staff",self.other)
            self.manager=account("General Manager","General Manager",self.manager_employee)
            self.self_manager=account("Self manager","General Manager",self.staff)
            self.dept_other=account("Kitchen department head","department_head",self.other)
            self.payroll=account("Payroll","Payroll",None)
            self.owner=account("Owner","Owner",None)
            self.shift=int(conn.execute("""INSERT INTO scheduled_shifts(employee_id,shift_date,start_time,end_time,position,department,break_minutes,status,created_at,updated_at)
                VALUES(?,'2025-01-06','08:00','17:00','Staff','Reception',60,'Confirmed',?,?)""",(self.staff,stamp,stamp)).lastrowid)
            self.log=int(conn.execute("""INSERT INTO time_logs(employee_id,work_date,actual_in,actual_out,source,scheduled_shift_id,attendance_status,ot_status,notes,created_at,updated_at)
                VALUES(?,'2025-01-06','08:00','19:00','biometric',?,'Needs Review','Pending','PRIVATE_INTERNAL_CORRECTION',?,?)""",(self.staff,self.shift,stamp,stamp)).lastrowid)
            conn.commit()
        self.attendance_route=next(r for r in server.app.routes if getattr(r,"path","")=="/api/v1/attendance/time-logs/{time_log_id}/decision").endpoint

    def request(self,kind="Overtime",work_date=None):
        return hours.submit_request(hours.HoursRequest(work_date=work_date or self.date,kind=kind,requested_minutes=120,reason="Unexpected guest service"),user=self.user)["item"]["id"]

    def decide(self,rid,status="Approved",user=None):
        return hours.decide_request(rid,hours.HoursDecision(decision=status,reason="Reviewed request"),user=user or self.manager)

    def verify(self,rid,total=2,log_id=None,user=None):
        return self.attendance_route(log_id or self.log,AttendanceDecisionRequest(decision="Approved",approved_ot_hours=total,reason="Completed actual work independently checked",hours_request_id=rid),user=user or self.manager)

    def current_log(self):
        with get_conn(self.path) as conn:
            return fetchone(conn,"SELECT * FROM time_logs WHERE id=?",(self.log,))

    def test_permission_not_pay_and_declined_actual_can_still_be_verified_once(self):
        before=self.current_log()
        rid=self.request()
        with self.assertRaises(HTTPException) as duplicate:
            self.request()
        self.assertEqual(duplicate.exception.status_code,409)
        with self.assertRaises(HTTPException):
            self.verify(rid)
        self.assertEqual(self.current_log(),before)
        self.decide(rid,"Declined")
        self.assertEqual(self.current_log(),before)
        verified=self.verify(rid)
        self.assertTrue(verified["ok"])
        self.assertEqual(self.current_log()["approved_ot_hours"],2)
        replay=self.verify(rid)
        self.assertTrue(replay["already_verified"])
        with get_conn(self.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM time_logs").fetchone()[0],1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM attendance_reviews").fetchone()[0],1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM payroll_items").fetchone()[0],0)
        own=hours.own_requests(user=self.user)["items"][0]
        self.assertEqual(own["status"],"Declined")
        self.assertEqual(own["verification_status"],"Verified")
        self.assertEqual(own["verified_ot_hours"],2)
        for secret in ("PRIVATE_INTERNAL_CORRECTION","08:00","19:00","actual_in","time_log_id"):
            self.assertNotIn(secret,json.dumps(own))
        self.assertEqual(hours.own_requests(user=self.other_user)["items"],[])

    def test_one_actual_record_cannot_be_verified_again_through_another_request(self):
        first=self.request()
        self.decide(first)
        self.verify(first)
        second=self.request(kind="Hours correction")
        self.decide(second)
        with self.assertRaises(HTTPException) as duplicate:
            self.verify(second)
        self.assertEqual(duplicate.exception.status_code,409)
        with get_conn(self.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM staff_hours_request_verifications").fetchone()[0],1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM attendance_reviews").fetchone()[0],1)
        items=hours.own_requests(user=self.user)["items"]
        self.assertEqual(sum(item["verified_ot_hours"] or 0 for item in items),2)

    def test_same_employee_and_out_of_scope_supervisor_cannot_review(self):
        rid=self.request()
        for reviewer in (self.self_manager,self.dept_other,self.payroll,self.user):
            with self.assertRaises(HTTPException) as denied:
                self.decide(rid,user=reviewer)
            self.assertEqual(denied.exception.status_code,403)
        self.assertEqual(hours.review_requests(user=self.dept_other)["items"],[])
        report=hours.review_requests(user=self.payroll)["items"][0]
        self.assertFalse(report["may_review"])
        self.assertEqual(report["status"],"Pending")
        with self.assertRaises(HTTPException) as denied:
            hours.withdraw_request(rid,user=self.other_user)
        self.assertEqual(denied.exception.status_code,404)
        hours.withdraw_request(rid,user=self.user)
        self.assertEqual(hours.own_requests(user=self.user)["items"][0]["status"],"Withdrawn")

    def popup(self, user=None, status="Needs Review", approved=0, out="19:00"):
        payload=schedules.DayActualPayload(shift_id=self.shift,employee_id=self.staff,
            shift_date=self.date,actual_in="08:00",actual_out=out,
            attendance_status=status,approved_ot_hours=approved,notes="Synthetic evidence entered")
        with patch.object(schedules,"DB_PATH",self.path), patch.object(schedules,"require_schedule_editor",return_value=user or self.manager):
            return schedules.save_day_actual(payload,authorization=None,x_api_key=None)

    def test_ordinary_actual_popup_without_request_remains_unchanged(self):
        self.popup(status="Approved",approved=1)
        self.assertEqual(self.current_log()["approved_ot_hours"],1)
        self.assertEqual(self.current_log()["attendance_status"],"Approved")

    def test_request_date_popup_cannot_bypass_independent_actual_approval(self):
        rid=self.request()
        self.decide(rid,"Declined")
        before=self.current_log()
        for status, amount in (("Approved",0),("Needs Review",2),("Approved",2)):
            with self.assertRaises(HTTPException) as denied:
                self.popup(status=status,approved=amount)
            self.assertEqual(denied.exception.status_code,409)
        for user in (self.self_manager,self.dept_other):
            with self.assertRaises(HTTPException) as denied:
                self.popup(user=user)
            self.assertEqual(denied.exception.status_code,403)
        self.assertEqual(self.current_log(),before)
        # Legitimate actual evidence is still saved and independent actual
        # verification may approve completed work despite declined permission.
        self.popup(user=self.payroll,out="18:30")
        self.assertEqual(self.current_log()["actual_out"],"18:30")
        with self.assertRaises(HTTPException) as excess:
            self.verify(rid,total=2)
        self.assertEqual(excess.exception.status_code,422)
        self.verify(rid,total=1.5)
        saved=self.current_log()
        with self.assertRaises(HTTPException) as overwrite:
            self.popup(out="17:00")
        self.assertEqual(overwrite.exception.status_code,409)
        self.assertEqual(self.current_log(),saved)
        with get_conn(self.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM time_logs").fetchone()[0],1)

    def test_request_date_popup_respects_cutoff_lock(self):
        rid=self.request()
        self.decide(rid)
        with get_conn(self.path) as conn:
            conn.execute("""INSERT INTO payroll_runs(period_start,period_end,payout_date,run_label,status,created_at)
                VALUES('2025-01-01','2025-01-15','2025-01-16','Paid history','Paid',?)""",(now_iso(),))
        before=self.current_log()
        with self.assertRaises(HTTPException) as denied:
            self.popup(out="18:30")
        self.assertEqual(denied.exception.status_code,409)
        self.assertEqual(self.current_log(),before)

    def test_excess_incomplete_and_overlapping_work_rejected(self):
        rid=self.request()
        self.decide(rid)
        with self.assertRaises(HTTPException) as denied:
            self.verify(rid,total=3)
        self.assertEqual(denied.exception.status_code,422)
        with get_conn(self.path) as conn:
            conn.execute("UPDATE time_logs SET actual_out=NULL WHERE id=?",(self.log,))
        with self.assertRaises(HTTPException):
            self.verify(rid)
        with get_conn(self.path) as conn:
            conn.execute("UPDATE time_logs SET actual_out='19:00' WHERE id=?",(self.log,))
            stamp=now_iso()
            conn.execute("""INSERT INTO time_logs(employee_id,work_date,actual_in,actual_out,source,attendance_status,created_at,updated_at)
                  VALUES(?,'2025-01-06','18:00','20:00','manual','Approved',?,?)""",(self.staff,stamp,stamp))
        with self.assertRaises(HTTPException) as denied:
            self.verify(rid)
        self.assertEqual(denied.exception.status_code,409)
        self.assertEqual(self.current_log()["approved_ot_hours"],0)

    def test_locked_cutoff_accepts_request_but_not_attendance_write(self):
        with get_conn(self.path) as conn:
            conn.execute("""INSERT INTO payroll_runs(period_start,period_end,payout_date,run_label,status,created_at)
                  VALUES('2025-01-01','2025-01-15','2025-01-16','Paid historical','Paid',?)""",(now_iso(),))
        rid=self.request()
        self.decide(rid)
        item=hours.own_requests(user=self.user)["items"][0]
        self.assertTrue(item["cutoff_locked"])
        before=self.current_log()
        with self.assertRaises(HTTPException) as denied:
            self.verify(rid)
        self.assertEqual(denied.exception.status_code,409)
        self.assertEqual(self.current_log(),before)

    def test_future_work_and_stale_verification_are_not_claimed(self):
        rid=self.request()
        self.decide(rid)
        self.verify(rid)
        with get_conn(self.path) as conn:
            conn.execute("UPDATE time_logs SET actual_out='18:45' WHERE id=?",(self.log,))
        own=hours.own_requests(user=self.user)["items"][0]
        self.assertEqual(own["verification_status"],"Needs recheck")
        self.assertIsNone(own["verified_ot_hours"])
        with self.assertRaises(HTTPException):
            self.verify(rid)
        future=business_today()+timedelta(days=2)
        request=self.request(work_date=future)
        self.decide(request)
        with get_conn(self.path) as conn:
            stamp=now_iso()
            log=int(conn.execute("""INSERT INTO time_logs(employee_id,work_date,actual_in,actual_out,source,attendance_status,created_at,updated_at)
                VALUES(?,?,'08:00','19:00','manual','Needs Review',?,?)""",(self.staff,future.isoformat(),stamp,stamp)).lastrowid)
        with self.assertRaises(HTTPException):
            self.verify(request,total=1,log_id=log)


if __name__=="__main__":
    unittest.main()
