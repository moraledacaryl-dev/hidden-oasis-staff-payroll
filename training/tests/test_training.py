"""Exercise the real app APIs and the training evidence boundary together."""
import json
import os
from pathlib import Path
import tempfile
import unittest


class TrainingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from training.safety import configure
        cls.temp = tempfile.TemporaryDirectory()
        cls.data = Path(cls.temp.name).resolve() / "staff-training"
        configure(cls.data)
        from training.main import create_app
        from fastapi.testclient import TestClient
        cls.client = TestClient(create_app())
        cls.client.__enter__()
        cls.serial = 0

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        cls.temp.cleanup()

    def profile(self, path="owner"):
        type(self).serial += 1
        name = "Learner " + str(self.serial)
        r = self.client.post("/api/v1/training/profile", json={"name": name, "pin": "392841", "path": path, "create": True})
        self.assertEqual(r.status_code, 200, r.text)
        return {"X-Training-Profile": r.json()["profile_token"]}

    def start(self, id, profile=None, restart=False):
        profile = profile or self.profile()
        r = self.client.post("/api/v1/training/start", headers=profile, json={"lesson_id": id, "restart": restart})
        self.assertEqual(r.status_code, 200, r.text)
        e = r.json()
        headers = {**profile, "X-Training-Exercise": e["exercise_id"], "Authorization": "Bearer " + e["access_token"]}
        from training.scenarios import load
        return headers, e, load(e["exercise_id"])["dates"]

    def post(self, headers, route, data=None):
        r = self.client.post("/api/v1/" + route, headers=headers, json=data or {})
        self.assertEqual(r.status_code, 200, route + " " + r.text)
        return r.json()

    def checked(self, h, e, expected=True, **extra):
        result = self.post(h, "training/check", {"exercise_id": e["exercise_id"], **extra})
        self.assertEqual(result["passed"], expected, str(result))
        return result

    def flow(self, rule, h, e, d):
        if rule == "add_person":
            self.post(h, "staff/employees", {"employee_code": "TRN-NEW", "full_name": "Nia Mendoza", "department_name": "Housekeeping", "position": "Room Attendant", "employment_type": "Hourly", "status": "Active", "hourly_rate": 110})
        elif rule == "update_person":
            self.post(h, "staff/employees/1", {"employee_code": "TRN-101", "full_name": "Mara Santos", "department_name": "Front Office", "position": "Front Desk", "employment_type": "Hourly", "status": "Active", "hourly_rate": 130})
        elif rule == "hr_note":
            self.post(h, "hr/records", {"employee_id": 1, "record_type": "Memo", "record_date": d["today"], "subject": "Training handover", "details": "Completed orientation at front desk.", "status": "Issued"})
        elif rule == "schedule_add":
            self.post(h, "schedules/shifts", {"employee_id": 2, "shift_date": d["wed"], "start_time": "09:00", "end_time": "18:00", "break_minutes": 60, "department": "Housekeeping", "position": "Housekeeper"})
        elif rule == "schedule_edit":
            self.post(h, "schedules/day/scheduled", {"shift_id": 1, "employee_id": 1, "shift_date": d["wed"], "start_time": "10:00", "end_time": "19:00", "position": "Receptionist", "department": "Front Office", "break_minutes": 60})
        elif rule == "publish":
            self.post(h, "schedules/week/" + d["week"] + "/publish", {"notes": "Training coverage checked"})
        elif rule == "rest_day":
            self.post(h, "schedules/rest-days", {"employee_id": 2, "work_date": d["sun"], "active": True})
        elif rule == "actual":
            self.post(h, "schedules/day/actual", {"shift_id": 2, "employee_id": 1, "shift_date": d["past_day"], "actual_in": "08:10", "actual_out": "17:00", "approved_ot_hours": 0})
        elif rule == "review_attendance":
            self.post(h, "attendance/time-logs/1/decision", {"decision": "Needs Correction", "reason": "Missing clock-out; confirm with employee", "approved_ot_hours": 0})
        elif rule == "ack":
            self.post(h, "me/schedules/week/" + d["week"] + "/acknowledge")
        elif rule == "shift_request":
            self.post(h, "me/shift-change-requests", {"shift_id": 1, "request_type": "Time adjustment", "requested_date": d["wed"], "requested_start_time": "09:00", "requested_end_time": "18:00", "reason": "Training transport change", "accuracy_confirmed": True})
        elif rule == "leave_request":
            # Leave type IDs are part of seeded production defaults, not assumptions.
            r = self.client.get("/api/v1/me/published-self-service", headers=h)
            self.assertEqual(r.status_code, 200, r.text)
            from core.db import get_conn
            from training.scenarios import exercise_path
            c = get_conn(exercise_path(e["exercise_id"]))
            leave_id = c.execute("SELECT id FROM leave_types WHERE name='Vacation Leave'").fetchone()[0]
            c.close()
            self.post(h, "me/leave-requests", {"leave_type_id": leave_id, "start_date": d["leave_day"], "end_date": d["leave_day"], "reason": "Training family appointment"})
        elif rule == "approve_leave":
            self.post(h, "hr/leave-requests/1/decision", {"status": "Approved", "decision_note": "Training coverage confirmed"})
        elif rule == "cash_request":
            self.post(h, "cash-advances", {"employee_id": 1, "advance_date": d["today"], "amount": 500, "repayment_method": "Payroll deduction", "deduction_per_payroll": 100, "notes": "Training transport advance"})
        elif rule == "cash_release":
            self.post(h, "cash-advances/1/release", {"release_date": d["today"], "release_method": "Bank Transfer", "reference": "TRAIN-CA-001", "confirmed_received": True})
        elif rule == "cash_past_release":
            self.post(h,"cash-advances/1/record-past-release",{"release_date":d["past_day"],"reason":"Training past handover verified","confirmed_received":True})
        elif rule == "draft":
            self.post(h, "payroll/runs/draft", {"period_start": d["pay_start"], "period_end": d["pay_end"], "payout_date": d["payout"], "run_label": "Semi-monthly"})
        elif rule == "approve_run": self.post(h, "payroll/runs/1/approve")
        elif rule == "submit_review": self.post(h, "payroll/runs/1/lock")
        elif rule == "paid": self.post(h, "payroll/runs/1/mark-paid", {"confirmation": "MARK PAID", "reference": "TRAIN-PAY-001"})
        elif rule == "final_staff":
            for sub in ["ack", "shift_request", "leave_request"]: self.flow(sub, h, e, d)
        elif rule == "final_supervisor":
            for sub in ["schedule_edit", "publish", "rest_day"]: self.flow(sub, h, e, d)
        elif rule == "final_payroll":
            for sub in ["draft", "cash_request"]: self.flow(sub, h, e, d)
        elif rule == "final_owner":
            for sub in ["approve_run", "paid", "cash_release"]: self.flow(sub, h, e, d)
        else: self.fail("Untested rule " + rule)

    def test_published_video_requires_acknowledgement_and_two_answers(self):
        import hashlib
        media=self.data/"approved-media";media.mkdir(exist_ok=True)
        file=media/"fixture.mp4";file.write_bytes(b"test-only-not-a-real-video")
        sha=hashlib.sha256(file.read_bytes()).hexdigest()
        manifest=media/"manifest.json"
        lesson="personal-password"
        manifest.write_text(json.dumps({lesson:{"approved":True,"file":file.name,"sha256":sha}}))
        try:
            h=self.profile("staff")
            p={"lesson_id":lesson,"revision":sha}
            base="/api/v1/training"
            assert self.client.post(base+"/start",headers=h,json={"lesson_id":lesson}).status_code==409
            assert self.client.post(base+"/prelesson",headers=h,json={**p,"action":"check","answers":["yes","yes"]}).status_code==409
            assert self.client.get(base+"/video",headers=h,params={"lesson_id":lesson,"rev":sha}).status_code==200
            result=self.client.post(base+"/prelesson",headers=h,json={**p,"action":"acknowledge"}).json()
            self.assertEqual(len(result["questions"]),2)
            wrong=self.client.post(base+"/prelesson",headers=h,json={**p,"action":"check","answers":["yes","yes"]}).json()
            self.assertFalse(wrong["passed"])
            answer="Replace my assigned temporary password privately before opening Staff"
            good=self.client.post(base+"/prelesson",headers=h,json={**p,"action":"check","answers":[answer,"no"]}).json()
            self.assertTrue(good["passed"])
            self.assertEqual(self.client.post(base+"/start",headers=h,json={"lesson_id":lesson}).status_code,200)
            file.write_bytes(b"changed")
            self.assertEqual(self.client.get(base+"/video",headers=h,params={"lesson_id":lesson,"rev":sha}).status_code,404)
        finally:
            manifest.unlink(missing_ok=True);file.unlink(missing_ok=True)

    def unlock(self, h):
        # Only final-case setup. Positive lesson tests exercise real app writes.
        from training import store, catalogue, scenarios
        p = store.learner(h["X-Training-Profile"])
        for l in catalogue.ALL:
            if p["path"] in l["paths"] and not l["final"]:
                e = scenarios.start(p, l["id"])
                with store.connection() as c:
                    c.execute("INSERT INTO attempts(exercise_id,passed,checks,note,created_at) VALUES(?,1,'[]','Test prerequisite fixture',?)", (e["id"], store.now()))

    def test_every_practical_case_requires_and_accepts_actual_saved_work(self):
        from training.catalogue import ALL
        for lesson in ALL:
            if lesson["question"]: continue
            with self.subTest(lesson=lesson["id"]):
                profile = self.profile(lesson["paths"][0])
                if lesson["final"]: self.unlock(profile)
                h, e, d = self.start(lesson["id"], profile)
                self.checked(h, e, False)
                self.flow(lesson["rule"], h, e, d)
                self.checked(h, e)

    def test_employee_preview_retains_approved_pay_and_published_schedule_without_raw_time(self):
        from core.db import get_conn
        from training.scenarios import exercise_path
        from contextlib import closing
        h, e, d = self.start("payslip", self.profile("staff"))
        # Use fictional raw biometric evidence and private correction notes.
        with closing(get_conn(exercise_path(e["exercise_id"]))) as c, c:
            c.execute("UPDATE time_logs SET source='biometric', actual_in='08:11', actual_out='17:23', notes='PRIVATE_TRAINING_CORRECTION'")
        raw = self.client.get("/api/v1/me/published-self-service", headers=h)
        self.assertEqual(raw.status_code, 200, raw.text)
        data = raw.json()
        self.assertEqual(data["attendance"], [])
        for text in ("08:11", "17:23", "PRIVATE_TRAINING_CORRECTION"):
            self.assertNotIn(text, raw.text)
        self.assertIn(d["wed"], raw.text)
        pay = self.client.get("/api/v1/me/payroll", headers=h)
        self.assertEqual(pay.status_code, 200, pay.text)
        rows = pay.json()["items"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["regular_hours"], 8)
        self.assertEqual(rows[0]["net_pay"], 900)
        self.assertEqual(rows[0]["status"], "Approved")
        denied = self.client.get("/api/v1/attendance/exceptions", headers=h,
            params={"start_date": d["past_week"], "end_date": d["past_end"]})
        self.assertEqual(denied.status_code, 403)
        with closing(get_conn(exercise_path(e["exercise_id"]))) as c:
            row = c.execute("SELECT actual_in,actual_out,notes FROM time_logs").fetchone()
            self.assertEqual(tuple(row), ("08:11", "17:23", "PRIVATE_TRAINING_CORRECTION"))

    def test_payslip_prelesson_questions_teach_own_approved_record_and_help(self):
        from training.catalogue import BY_ID
        from training.prelesson import Prelesson
        lesson = BY_ID["payslip"]
        reviewer = object.__new__(Prelesson)
        reviewer.lessons = BY_ID
        questions = reviewer.questions("payslip")
        self.assertEqual(questions[0][1], "₱900")
        self.assertEqual(questions[1][1], "yes")
        self.assertIn("ask payroll", questions[1][0])
        self.assertIn("Approved hours", " ".join(lesson["steps"]))

    def test_supervisor_can_find_and_return_incomplete_attendance(self):
        h, e, d = self.start("review-attendance", self.profile("supervisor"))
        response = self.client.get(
            "/api/v1/attendance/exceptions", headers=h,
            params={"start_date": d["past_week"], "end_date": d["past_end"]},
        )
        self.assertEqual(response.status_code, 200, response.text)
        rows = response.json()
        self.assertEqual(len(rows), 1, rows)
        row = rows[0]
        self.assertEqual(row["full_name"], "Mara Santos")
        self.assertEqual(row["work_date"], d["past_day"])
        self.assertEqual(row["actual_in"], "08:00")
        self.assertIsNone(row["actual_out"])
        self.assertEqual(row["attendance_status"], "Needs Review")
        self.checked(h, e, False)
        self.post(h, f"attendance/time-logs/{row['id']}/decision", {
            "decision": "Needs Correction",
            "reason": "Missing clock-out; confirm with employee",
            "approved_ot_hours": 0,
        })
        self.checked(h, e)

    def test_decisions_have_no_answer_in_public_catalogue_and_wrong_answer_fails(self):
        from training.catalogue import ALL
        for lesson in ALL:
            if not lesson["question"]: continue
            h, e, _ = self.start(lesson["id"], self.profile(lesson["paths"][0]))
            self.assertNotIn("answer", e["lesson"]["question"])
            self.assertNotIn("rule", e["lesson"])
            answer = lesson["question"]["answer"]
            self.checked(h, e, False, answer=(answer + 1) % 3)
            self.checked(h, e, answer=answer)

    def test_profiles_contexts_and_real_roles_are_isolated(self):
        a, e, d = self.start("schedule-add")
        b, other, _ = self.start("schedule-add")
        self.flow("schedule_add", a, e, d)
        self.checked(a, e)
        self.checked(b, other, False)
        stolen = {**b, "X-Training-Exercise": e["exercise_id"]}
        self.assertEqual(self.client.get("/api/v1/schedules/employees", headers=stolen).status_code, 409)
        wrong_token = {**b, "Authorization": a["Authorization"]}
        self.assertEqual(self.client.get("/api/v1/schedules/employees", headers=wrong_token).status_code, 401)
        staff, _, _ = self.start("acknowledge")
        self.assertEqual(self.client.post("/api/v1/staff/employees", headers=staff, json={"employee_code": "X", "full_name": "Wrong", "hourly_rate": 1}).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/schedules/employees").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/integrations/health", headers=a).status_code, 403)

    def test_restart_preserves_attempts_and_resume_preserves_dates_and_drafts(self):
        profile = self.profile()
        h, e, dates = self.start("schedule-add", profile)
        self.flow("schedule_add", h, e, dates)
        self.checked(h, e)
        self.post(h, "training/draft", {"exercise_id": e["exercise_id"], "note": "Ask trainer about coverage", "answer": None})
        h2, same, dates2 = self.start("schedule-add", profile)
        self.assertEqual(e["exercise_id"], same["exercise_id"])
        self.assertEqual(dates, dates2)
        self.assertEqual(same["draft"]["note"], "Ask trainer about coverage")
        _, new, _ = self.start("schedule-add", profile, True)
        self.assertNotEqual(e["exercise_id"], new["exercise_id"])
        self.assertEqual(new["generation"], 2)
        result = self.client.get("/api/v1/training/report", headers=h2).json()
        self.assertEqual(len(result["attempts"]), 1)
        self.assertTrue(next(l for l in result["lessons"] if l["id"] == "schedule-add")["passed"])
        stale = self.client.post("/api/v1/training/draft", headers=h2, json={"exercise_id": new["exercise_id"], "note": "Wrong case"})
        self.assertEqual(stale.status_code, 409)

    def test_independent_gate_and_trainer_key(self):
        profile = self.profile("staff")
        self.assertEqual(self.client.post("/api/v1/training/start", headers=profile, json={"lesson_id": "final-staff"}).status_code, 409)
        self.assertEqual(self.client.get("/api/v1/training/trainer").status_code, 403)
        key = (self.data / "trainer-key").read_text()
        records = self.client.get("/api/v1/training/trainer", headers={"X-Training-Key": key}).json()["learners"]
        from training.store import learner
        p = learner(profile["X-Training-Profile"])
        review = {"learner_id": p["id"], "trainer_key": key, "trainer": "QA Trainer", "decision": "Ready for supervised work", "note": "Observed the independent workflow."}
        self.assertEqual(self.client.post("/api/v1/training/review", json=review).status_code, 409)
        self.unlock(profile)
        h, e, d = self.start("final-staff", profile)
        self.flow("final_staff", h, e, d)
        self.checked(h, e, assisted=True)
        self.assertEqual(self.client.post("/api/v1/training/review", json=review).status_code, 409)
        h, e, d = self.start("final-staff", profile, True)
        self.flow("final_staff", h, e, d)
        self.checked(h, e)
        self.assertEqual(self.client.post("/api/v1/training/review", json=review).status_code, 200)
        report = self.client.get("/api/v1/training/report", headers=h).json()
        self.assertTrue(report["trainer_signed_off"])
        self.assertFalse(any("pin_hash" in r for r in records))

    def test_backup_restore_and_corrupt_or_existing_destinations(self):
        from training.recovery import backup, restore
        from training import store
        import hashlib
        import zipfile
        h, e, d = self.start("schedule-add")
        self.flow("schedule_add", h, e, d)
        self.checked(h, e)
        folder = Path(self.temp.name).resolve()
        archive = folder / "recovery.zip"
        self.assertTrue(backup(archive))
        target = folder / "restored"
        restore(archive, target)
        import sqlite3
        with sqlite3.connect(target / "learning.sqlite") as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM attempts WHERE exercise_id=? AND passed=1", (e["exercise_id"],)).fetchone()[0], 1)
        with sqlite3.connect(target / "practice" / (e["exercise_id"] + ".sqlite")) as c:
            self.assertEqual(c.execute("SELECT shift_date FROM scheduled_shifts WHERE employee_id=2").fetchone()[0], d["wed"])
        before = hashlib.sha256((target / "learning.sqlite").read_bytes()).hexdigest()
        with self.assertRaises(RuntimeError): restore(archive, target)
        self.assertEqual(before, hashlib.sha256((target / "learning.sqlite").read_bytes()).hexdigest())
        corrupt = folder / "corrupt.zip"
        with zipfile.ZipFile(archive) as source, zipfile.ZipFile(corrupt, "w") as bad:
            for name in source.namelist(): bad.writestr(name, b"broken" if name == "learning.sqlite" else source.read(name))
        rejected = folder / "rejected"
        with self.assertRaises(RuntimeError): restore(corrupt, rejected)
        self.assertFalse(rejected.exists())

    def test_trainer_pin_recovery_keeps_work_and_revokes_old_sessions(self):
        from training import store
        h, e, d = self.start("schedule-add")
        self.flow("schedule_add", h, e, d)
        self.checked(h, e)
        p = store.learner(h["X-Training-Profile"])
        payload = {"learner_id": p["id"], "trainer_key": "wrong", "trainer": "QA Trainer", "note": "Learner identity verified for recovery.", "pin": "872941"}
        self.assertEqual(self.client.post("/api/v1/training/reset-pin", json=payload).status_code, 403)
        payload["trainer_key"] = (self.data / "trainer-key").read_text()
        self.assertEqual(self.client.post("/api/v1/training/reset-pin", json=payload).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/training/report", headers=h).status_code, 401)
        old = self.client.post("/api/v1/training/profile", json={"name": p["name"], "pin": "392841"})
        self.assertEqual(old.status_code, 400)
        fresh = self.client.post("/api/v1/training/profile", json={"name": p["name"], "pin": "872941"})
        self.assertEqual(fresh.status_code, 200)
        new_headers = {"X-Training-Profile": fresh.json()["profile_token"]}
        _, same, _ = self.start("schedule-add", new_headers)
        self.assertEqual(same["exercise_id"], e["exercise_id"])
        self.assertTrue(same["last_attempt"]["passed"])

    def test_cutoff_and_upcoming_dates_across_year_and_month_boundaries(self):
        from datetime import datetime, date
        from unittest.mock import patch
        from training.scenarios import dates_today
        from core.payroll_cutoff_calendar import cutoff_containing
        for iso in ["2026-12-01", "2027-01-01", "2027-01-14", "2027-01-15", "2027-02-28", "2028-02-29"]:
            fixed = datetime.fromisoformat(iso + "T12:00:00+08:00")
            with patch("training.scenarios.datetime") as clock:
                clock.now.return_value = fixed
                d = dates_today()
            self.assertGreater(date.fromisoformat(d["wed"]), fixed.date())
            self.assertLess(date.fromisoformat(d["pay_end"]), fixed.date())
            self.assertEqual(tuple(x.isoformat() for x in cutoff_containing(date.fromisoformat(d["pay_day"]))), (d["pay_start"], d["pay_end"]))
            self.assertGreaterEqual(d["payout"], d["pay_end"])

    def test_launcher_rejects_operational_settings_before_creating_data(self):
        import subprocess
        target = Path(self.temp.name).resolve() / "must-not-exist"
        code = "from pathlib import Path; from training.safety import configure; configure(Path(" + repr(str(target)) + "))"
        env = {**os.environ, "STAFF_PAYROLL_ENV": "production"}
        result = subprocess.run([os.sys.executable, "-c", code], env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("production settings", result.stderr)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
