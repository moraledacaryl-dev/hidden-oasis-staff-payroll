from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import secrets
from zoneinfo import ZoneInfo

from training.catalogue import BY_ID
from training.safety import practice_db, root
from training.store import connection, now


def dates_today():
    today = datetime.now(ZoneInfo("Asia/Manila")).date()
    current_week = today - timedelta(days=today.weekday())
    week = current_week + timedelta(days=7)
    # Last full week is always complete before a draft can be created.
    past = current_week - timedelta(days=7)
    if today.day >= 15:
        pay_start = today.replace(day=1) - timedelta(days=1)
        pay_end = today.replace(day=14)
        payout = today.replace(day=15)
    else:
        previous_last = today.replace(day=1) - timedelta(days=1)
        pay_start = previous_last.replace(day=15)
        pay_end = previous_last - timedelta(days=1)
        payout = previous_last
    return {"pay_start": pay_start.isoformat(), "pay_end": pay_end.isoformat(),
            "pay_day": (pay_start + timedelta(days=2)).isoformat(), "today": today.isoformat(), "week": week.isoformat(),
            "wed": (week + timedelta(days=2)).isoformat(), "sun": (week + timedelta(days=6)).isoformat(),
            "leave_day": (week + timedelta(days=9)).isoformat(),
            "past_week": past.isoformat(), "past_day": (past + timedelta(days=1)).isoformat(),
            "past_end": (past + timedelta(days=6)).isoformat(), "payout": payout.isoformat()}


def exercise_path(exercise_id):
    if len(exercise_id) != 32 or any(x not in "0123456789abcdef" for x in exercise_id):
        raise ValueError("Invalid exercise identifier")
    folder = root() / "practice"
    folder.mkdir(exist_ok=True)
    path = folder / (exercise_id + ".sqlite")
    if folder.is_symlink() or path.is_symlink():
        raise ValueError("Practice paths cannot use symbolic links")
    return path


def load(ident, learner_id=None):
    with connection() as c:
        row = c.execute("SELECT * FROM exercises WHERE id=?", (ident,)).fetchone()
    if not row or (learner_id is not None and row["learner_id"] != learner_id):
        return None
    result = dict(row)
    result["dates"] = json.loads(result["dates"])
    return result


def start(person, lesson_id, restart=False):
    with connection() as c:
        row = c.execute("SELECT * FROM exercises WHERE learner_id=? AND lesson_id=? ORDER BY generation DESC LIMIT 1", (person["id"], lesson_id)).fetchone()
        if row and not restart:
            result = dict(row)
            result["dates"] = json.loads(result["dates"])
            return result
        generation = row["generation"] + 1 if row else 1
        ident = secrets.token_hex(16)
        dates = dates_today()
        # Seed first. A failed seed must never produce a resumable broken task.
        seed(ident, BY_ID[lesson_id]["rule"], dates)
        c.execute("INSERT INTO exercises VALUES(?,?,?,?,?,?)", (ident, person["id"], lesson_id, generation, json.dumps(dates), now()))
    return load(ident, person["id"])


def seed(ident, rule, d):
    from api.server import initialize_runtime
    from api.cash_advance_service import ensure_schema as ensure_cash
    from api.cash_advances import _ensure_lifecycle_events as ensure_cash_events
    from api.staff_self_service import ensure_schema as ensure_requests
    from core.db import get_conn
    path = exercise_path(ident)
    if path.exists():
        raise RuntimeError("Refusing to replace saved practice.")
    ctx = practice_db.set(path)
    try:
        initialize_runtime()
        c = get_conn()
        try:
            ensure_cash(c)
            ensure_cash_events(c)
            ensure_requests(c)
            stamp = now()
            attendance_day = d["pay_day"] if rule in {"draft", "submit_review", "approve_run", "paid", "final_payroll", "final_owner"} else d["past_day"]
            people = [
                ("TRN-101", "Mara Santos", "Front Office", "Front Desk", 125),
                ("TRN-102", "Leo Cruz", "Housekeeping", "Room Attendant", 100),
                ("TRN-103", "Ana Reyes", "Kitchen", "Cook", 150),
                ("TRN-GM", "Training Manager", "Operations", "General Manager", 180),
            ]
            c.executemany("""INSERT INTO employees(employee_code,full_name,department,position,hourly_rate,
               employment_type,status,standard_shift_hours,unpaid_break_minutes,
               benefits_sss,benefits_philhealth,benefits_pagibig,benefits_tax,
               notes,created_at,updated_at) VALUES(?,?,?,?,?,'Hourly','Active',8,60,0,0,0,0,
               'Fictional training employee; never use for live payroll',?,?)""", [(*p, stamp, stamp) for p in people])
            c.executemany("""INSERT INTO app_users(id,display_name,role,active,created_at,
              must_change_password,employee_id,session_version) VALUES(?,?,?,1,?,0,?,1)""", [
                (1, "Training Owner", "Owner", stamp, None),
                (2, "Training Payroll", "Payroll", stamp, None),
                (3, "Training Manager", "General Manager", stamp, 4),
                (4, "Mara Santos", "Staff", stamp, 1),
            ])
            # Current Wednesday and an earlier completed shift use separate weeks.
            if rule != "schedule_add":
                c.execute("""INSERT INTO scheduled_shifts(employee_id,shift_date,start_time,end_time,
                  position,department,break_minutes,status) VALUES(1,?,'08:00','17:00','Receptionist','Front Office',60,'Draft')""", (d["wed"],))
            c.execute("""INSERT INTO scheduled_shifts(employee_id,shift_date,start_time,end_time,
              position,department,break_minutes,status) VALUES(1,?,'08:00','17:00','Receptionist','Front Office',60,'Draft')""", (attendance_day,))
            past_shift = c.execute("SELECT id FROM scheduled_shifts WHERE shift_date=?", (attendance_day,)).fetchone()[0]
            # Seed only the log needed for a case; actual-time recording starts empty.
            if rule != "actual":
                missing_out = rule == "review_attendance"
                c.execute("""INSERT INTO time_logs(employee_id,work_date,actual_in,actual_out,source,
                   attendance_status,scheduled_shift_id,created_at,updated_at)
                   VALUES(1,?,? ,?,'manual',?,?,?,?)""", (
                    attendance_day, "08:00", None if missing_out else "17:00",
                    "Needs Review" if missing_out else "Approved", past_shift, stamp, stamp))
            leave_type = c.execute("SELECT id FROM leave_types WHERE name='Vacation Leave'").fetchone()[0]
            year = int(d["leave_day"][:4])
            c.execute("""INSERT INTO employee_leave_entitlements(employee_id,leave_type_id,year,credits,entitled,
              effective_start,effective_end,created_at,updated_at) VALUES(1,?,?,5,1,?,?,?,?)""", (leave_type, year, f"{year}-01-01", f"{year}-12-31", stamp, stamp))
            if rule == "approve_leave":
                c.execute("""INSERT INTO leave_requests(employee_id,leave_type_id,start_date,end_date,days,
                  paid,status,reason,created_at) VALUES(1,?,?,?,1,1,'Pending','Training family appointment',?)""", (leave_type, d["leave_day"], d["leave_day"], stamp))
            if rule in {"ack", "shift_request", "leave_request", "final_staff", "decision"}:
                c.execute("INSERT INTO schedule_publications(week_start,status,published_by,notes) VALUES(?,'Published','Training Manager','Practice schedule')", (d["week"],))
                c.execute("""INSERT INTO schedule_publication_shifts(week_start,source_shift_id,employee_id,
                  shift_date,start_time,end_time,position,department,break_minutes,status,source)
                  SELECT ?,id,employee_id,shift_date,start_time,end_time,position,department,break_minutes,'Published',source
                  FROM scheduled_shifts WHERE shift_date=?""", (d["week"], d["wed"]))
            if rule == "cash_past_release":
                c.execute("""INSERT INTO cash_advances(employee_id,request_date,advance_date,amount,reason,status,
                   repayment_method,deduction_per_payroll,repayment_per_cutoff,ledger_opening_balance,
                   remaining_balance,outstanding_balance,release_confirmation_required,approved_by,
                   approved_by_user_id,approved_by_name,approved_at,created_at)
                   VALUES(1,?,?,500,'Training prior handover','Partially Paid','Payroll deduction',100,100,400,
                   400,400,1,'Training Owner',1,'Training Owner',?,?)""", (d["past_week"],d["past_week"],stamp,stamp))
            if rule in {"cash_release", "final_owner"}:
                c.execute("""INSERT INTO cash_advances(employee_id,request_date,advance_date,amount,reason,status,
                   repayment_method,deduction_per_payroll,repayment_per_cutoff,ledger_opening_balance,
                   remaining_balance,outstanding_balance,release_confirmation_required,approved_by,
                   approved_by_user_id,approved_by_name,approved_at,created_at)
                   VALUES(1,?,?,500,'Training transport advance','Approved','Payroll deduction',100,100,500,
                   500,500,1,'Training Owner',1,'Training Owner',?,?)""", (d["today"], d["today"], stamp, stamp))
            if rule in {"submit_review", "approve_run", "paid", "final_owner", "decision"}:
                status = "Approved" if rule in {"paid", "decision"} else "Draft" if rule == "submit_review" else "For Owner Review"
                c.execute("""INSERT INTO payroll_runs(period_start,period_end,payout_date,run_label,status,
                  prepared_by,approved_by,approved_at,created_at) VALUES(?,?,?,'Training approval case',?,
                  'Training Payroll',?,?,?)""", (d["pay_start"], d["pay_end"], d["payout"], status,
                  "Training Owner" if status == "Approved" else None, stamp if status == "Approved" else None, stamp))
                # Approved employee-copy example has a ₱100 example deduction.
                deduction = 100 if rule == "decision" else 0
                c.execute("""INSERT INTO payroll_items(payroll_run_id,employee_id,regular_hours,regular_pay,
                  gross_pay,total_deductions,other_deductions,net_pay,created_at)
                  VALUES(1,1,8,1000,1000,?,?,?,?)""", (deduction, deduction, 1000 - deduction, stamp))
            c.commit()
        finally:
            c.close()
    except BaseException:
        # This identifier was never made resumable. Keep failed seed out of use.
        for suffix in ("", "-wal", "-shm"):
            Path(str(path) + suffix).unlink(missing_ok=True)
        raise
    finally:
        practice_db.reset(ctx)


def checks(exercise):
    """Inspect saved records, exact people/dates/amounts, and unchanged source fields."""
    from core.db import get_conn
    rule = BY_ID[exercise["lesson_id"]]["rule"]
    d = exercise["dates"]
    c = get_conn(exercise_path(exercise["id"]))
    results = []

    def check(label, sql, params=()):
        results.append({"label": label, "passed": bool(c.execute(sql, params).fetchone()[0])})

    def schedule_edit():
        check("Mara’s Wednesday shift is 10:00–19:00, 60-minute break, same employee/date", """SELECT COUNT(*)=1 FROM scheduled_shifts WHERE employee_id=1 AND shift_date=?
          AND start_time='10:00' AND end_time='19:00' AND break_minutes=60""", (d["wed"],))
        check("No extra Mara shift was created in the current week", "SELECT COUNT(*)=1 FROM scheduled_shifts WHERE employee_id=1 AND shift_date BETWEEN ? AND ?", (d["week"], d["sun"]))

    def published():
        check("Assigned week published with the coverage note", "SELECT COUNT(*)=1 FROM schedule_publications WHERE week_start=? AND status='Published' AND notes='Training coverage checked'", (d["week"],))
        expected_start = "10:00" if rule == "final_supervisor" else "08:00"
        expected_end = "19:00" if rule == "final_supervisor" else "17:00"
        check("Employee’s published copy contains the expected Wednesday hours", "SELECT COUNT(*)=1 FROM schedule_publication_shifts WHERE employee_id=1 AND week_start=? AND shift_date=? AND start_time=? AND end_time=? AND break_minutes=60", (d["week"], d["wed"], expected_start, expected_end))

    def rest():
        check("Leo’s Sunday is an active Rest Day", "SELECT COUNT(*)=1 FROM schedule_day_markers WHERE employee_id=2 AND work_date=? AND marker_type='Rest Day' AND active=1", (d["sun"],))
        check("No Sunday shift conflicts with Leo’s rest day", "SELECT COUNT(*)=0 FROM scheduled_shifts WHERE employee_id=2 AND shift_date=?", (d["sun"],))

    def ack():
        check("Mara acknowledged the assigned published week", "SELECT COUNT(*)=1 FROM schedule_acknowledgements WHERE employee_id=1 AND week_start=?", (d["week"],))

    def shift_request():
        check("Mara’s time-change request has the assigned date, hours, reason, and Pending status", """SELECT COUNT(*)=1 FROM shift_change_requests WHERE employee_id=1 AND original_date=?
         AND requested_date=? AND requested_start_time='09:00' AND requested_end_time='18:00'
         AND lower(request_type)='time adjustment' AND reason='Training transport change' AND status='Pending'""", (d["wed"], d["wed"]))
        check("Published shift remains unchanged until reviewed", "SELECT COUNT(*)=1 FROM schedule_publication_shifts WHERE employee_id=1 AND shift_date=? AND start_time='08:00' AND end_time='17:00'", (d["wed"],))

    def leave():
        check("Mara’s one-day Vacation Leave request is Pending with the assigned reason", """SELECT COUNT(*)=1 FROM leave_requests lr JOIN leave_types lt ON lt.id=lr.leave_type_id
          WHERE employee_id=1 AND lt.name='Vacation Leave' AND start_date=? AND end_date=? AND days=1
          AND status='Pending' AND reason='Training family appointment'""", (d["leave_day"], d["leave_day"]))

    def cash_request():
        check("Mara’s ₱500 Pending advance has the assigned date, ₱100 repayment, and note", """SELECT COUNT(*)=1 FROM cash_advances WHERE employee_id=1 AND amount=500 AND advance_date=?
          AND deduction_per_payroll=100 AND status='Pending' AND notes='Training transport advance'
          AND released_at IS NULL""", (d["today"],))

    def released():
        check("Mara’s advance was released by bank transfer with the assigned reference", """SELECT COUNT(*)=1 FROM cash_advances WHERE employee_id=1 AND amount=500
          AND release_method='Bank Transfer' AND release_reference='TRAIN-CA-001'
          AND released_at IS NOT NULL AND deduction_per_payroll=100 AND status IN ('Released','Active')""")
        check("Exactly one release event was recorded", "SELECT COUNT(*)=1 FROM cash_advance_lifecycle_events WHERE cash_advance_id=1 AND to_status='Released'")

    def draft():
        check("Draft has the assigned dates, payout, and label", """SELECT COUNT(*)=1 FROM payroll_runs WHERE period_start=? AND period_end=?
          AND payout_date=? AND run_label='Semi-monthly' AND status='Draft' AND prepared_by='Training Payroll'""", (d["pay_start"], d["pay_end"], d["payout"]))
        check("Draft contains Mara’s computed 8 regular hours and ₱1,000 gross pay", """SELECT COUNT(*)=1 FROM payroll_items pi JOIN payroll_runs r ON r.id=pi.payroll_run_id
          WHERE r.run_label='Semi-monthly' AND employee_id=1 AND regular_hours=8 AND gross_pay=1000""")

    def paid():
        check("Assigned run is Paid, with approval and payment timestamps", "SELECT COUNT(*)=1 FROM payroll_runs WHERE id=1 AND status='Paid' AND approved_by='Training Owner' AND approved_at IS NOT NULL AND paid_at IS NOT NULL")
        check("Payment reference is in the saved audit trail", "SELECT COUNT(*)>=1 FROM audit_logs WHERE table_name='payroll_runs' AND record_id=1 AND details LIKE '%TRAIN-PAY-001%'")

    try:
        if rule == "add_person":
            check("Nia’s identity, department, position, Active status, Hourly type, and ₱110 rate saved", """SELECT COUNT(*)=1 FROM employees WHERE employee_code='TRN-NEW' AND full_name='Nia Mendoza'
             AND department='Housekeeping' AND position='Room Attendant' AND status='Active' AND employment_type='Hourly' AND hourly_rate=110""")
        elif rule == "update_person":
            check("Mara’s hourly rate is ₱130", "SELECT COUNT(*)=1 FROM employees WHERE id=1 AND employee_code='TRN-101' AND hourly_rate=130")
            check("Other employee rates are unchanged", "SELECT COUNT(*)=3 FROM employees WHERE (id=2 AND hourly_rate=100) OR (id=3 AND hourly_rate=150) OR (id=4 AND hourly_rate=180)")
        elif rule == "hr_note":
            check("Issued Memo saved for Mara with date, subject, and useful detail", """SELECT COUNT(*)=1 FROM hr_records WHERE employee_id=1 AND record_type='Memo' AND record_date=?
             AND subject='Training handover' AND lower(details) LIKE '%orientation%' AND lower(details) LIKE '%front desk%' AND status='Issued'""", (d["today"],))
        elif rule == "schedule_add":
            check("Leo’s Wednesday planned shift has 09:00–18:00, 60-minute break, Housekeeping / Housekeeper", """SELECT COUNT(*)=1 FROM scheduled_shifts WHERE employee_id=2 AND shift_date=?
             AND start_time='09:00' AND end_time='18:00' AND break_minutes=60 AND department='Housekeeping'
             AND position='Housekeeper'""", (d["wed"],))
            check("Week remains unpublished", "SELECT COUNT(*)=0 FROM schedule_publications WHERE week_start=? AND status='Published'", (d["week"],))
            check("No shift was added to a different day for Leo", "SELECT COUNT(*)=1 FROM scheduled_shifts WHERE employee_id=2")
        elif rule == "schedule_edit":
            schedule_edit()
            check("Week remains unpublished", "SELECT COUNT(*)=0 FROM schedule_publications WHERE week_start=? AND status='Published'", (d["week"],))
        elif rule == "publish": published()
        elif rule == "rest_day": rest()
        elif rule == "actual":
            check("Mara’s actual time is 08:10–17:00 on the assigned day, with no approved OT", """SELECT COUNT(*)=1 FROM time_logs WHERE employee_id=1 AND work_date=?
             AND substr(actual_in,1,5)='08:10' AND substr(actual_out,1,5)='17:00' AND approved_ot_hours=0""", (d["past_day"],))
            check("Planned hours remain 08:00–17:00", "SELECT COUNT(*)=1 FROM scheduled_shifts WHERE employee_id=1 AND shift_date=? AND start_time='08:00' AND end_time='17:00'", (d["past_day"],))
        elif rule == "review_attendance":
            check("Missing clock-out returned with assigned correction reason and zero approved OT", """SELECT COUNT(*)=1 FROM attendance_reviews ar JOIN time_logs tl ON tl.id=ar.time_log_id
             WHERE tl.employee_id=1 AND tl.work_date=? AND ar.decision='Needs Correction'
             AND ar.reason='Missing clock-out; confirm with employee' AND ar.approved_ot_hours=0 AND tl.actual_out IS NULL""", (d["past_day"],))
        elif rule == "ack": ack()
        elif rule == "shift_request": shift_request()
        elif rule == "leave_request": leave()
        elif rule == "approve_leave":
            check("Mara’s assigned Vacation Leave approved with coverage note", """SELECT COUNT(*)=1 FROM leave_requests WHERE employee_id=1 AND start_date=? AND end_date=? AND days=1
             AND status='Approved' AND reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL""", (d["leave_day"], d["leave_day"]))
            # HR stores the review note in its audit record.
            check("Review note retained", "SELECT COUNT(*)>=1 FROM audit_logs WHERE details LIKE '%Training coverage confirmed%'")
        elif rule == "cash_request": cash_request()
        elif rule == "cash_release": released()
        elif rule == "cash_past_release":
            check("Past handover recorded with actual date and evidence; outstanding remains ₱400", """SELECT COUNT(*)=1 FROM cash_advances WHERE employee_id=1 AND amount=500 AND ledger_opening_balance=400 AND remaining_balance=400 AND outstanding_balance=400 AND released_at=? AND historical_release_reason='Training past handover verified' AND status='Partially Paid'""", (d["past_day"],))
            check("Exactly one source audit event, no new repayment", "SELECT COUNT(*)=1 FROM cash_advance_lifecycle_events WHERE cash_advance_id=1 AND reason LIKE 'Past release recorded%'")
            check("No new repayment was posted", "SELECT COUNT(*)=0 FROM cash_advance_repayments WHERE cash_advance_id=1")
        elif rule == "draft": draft()
        elif rule == "submit_review":
            check("Payroll-prepared draft is For Owner Review, without approval or payment", "SELECT COUNT(*)=1 FROM payroll_runs WHERE id=1 AND status='For Owner Review' AND prepared_by='Training Payroll' AND approved_at IS NULL AND paid_at IS NULL")
        elif rule == "approve_run":
            check("Payroll-prepared run approved by Owner, and not marked Paid", "SELECT COUNT(*)=1 FROM payroll_runs WHERE id=1 AND status='Approved' AND prepared_by='Training Payroll' AND approved_by='Training Owner' AND approved_at IS NOT NULL AND paid_at IS NULL")
        elif rule == "paid": paid()
        elif rule == "final_staff": ack(); shift_request(); leave()
        elif rule == "final_supervisor": schedule_edit(); published(); rest()
        elif rule == "final_payroll": draft(); cash_request()
        elif rule == "final_owner": paid(); released()
        else:
            raise ValueError("Decision lessons use the answer verifier.")
        return results
    finally:
        c.close()
