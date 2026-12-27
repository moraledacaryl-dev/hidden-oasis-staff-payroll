"""Named staff requests; approval is not attendance verification or payment."""
from __future__ import annotations

import hashlib
import json
from contextlib import closing
from datetime import date, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from api.security import configured_db_path, require_api_key, require_roles, role_to_key
from api.staff_self_service import employee_for_user
from core.active_employee_status import is_active_employee_status
from core.db import fetchall, fetchone, get_conn, get_setting
from core.observability import manila_now, utc_storage_iso as now_iso
from core.payroll_engine import compute_overlap, shift_window
from core.schedule_source import trusted_schedule_rows

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_api_key)])


class HoursRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    work_date: date
    kind: Literal["Overtime", "Hours correction"] = "Overtime"
    requested_minutes: int | None = Field(default=None, ge=1, le=1440)
    reason: str = Field(min_length=3, max_length=1000)


class HoursDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["Approved", "Declined"]
    reason: str = Field(min_length=3, max_length=1000)


def ensure_schema(conn: Any) -> None:
    # Startup only; request reads and writes never create schema.
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS staff_hours_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER NOT NULL REFERENCES employees(id),
            work_date TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('Overtime','Hours correction')),
            requested_minutes INTEGER,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending'
                CHECK(status IN ('Pending','Approved','Declined','Withdrawn')),
            submitted_by_user_id INTEGER NOT NULL REFERENCES app_users(id),
            submitted_at TEXT NOT NULL,
            reviewed_by_user_id INTEGER REFERENCES app_users(id),
            reviewed_at TEXT,
            decision_note TEXT,
            withdrawn_at TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_staff_hours_active
            ON staff_hours_requests(employee_id,work_date,kind)
            WHERE status IN ('Pending','Approved');
        CREATE TABLE IF NOT EXISTS staff_hours_request_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id INTEGER NOT NULL REFERENCES staff_hours_requests(id),
            actor_user_id INTEGER NOT NULL REFERENCES app_users(id),
            actor_employee_id INTEGER,
            action TEXT NOT NULL,
            note TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS staff_hours_request_verifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id INTEGER NOT NULL REFERENCES staff_hours_requests(id),
            time_log_id INTEGER NOT NULL,
            attendance_review_id INTEGER NOT NULL,
            verified_ot_hours REAL NOT NULL,
            evidence_version TEXT NOT NULL,
            verified_by_user_id INTEGER NOT NULL REFERENCES app_users(id),
            verified_at TEXT NOT NULL,
            UNIQUE(request_id,time_log_id)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_staff_hours_verified_source
            ON staff_hours_request_verifications(time_log_id);
    """)


def _account(conn, user: dict, *, allow_view: bool = False) -> dict:
    if user.get("is_impersonating") and not allow_view:
        raise HTTPException(403, "Return to your own account before reviewing or submitting requests.")
    account = fetchone(conn, "SELECT * FROM app_users WHERE id=? AND active=1", (user.get("id"),))
    if not account or role_to_key(account.get("role")) != user.get("role_key"):
        raise HTTPException(403, "The active account or role could not be verified.")
    return account


def reviewer_allowed(conn, user: dict, employee_id: int, *, allow_view: bool = False) -> bool:
    account = _account(conn, user, allow_view=allow_view)
    if int(account.get("employee_id") or 0) == int(employee_id):
        return False
    if user.get("role_key") == "owner":
        return True
    if user.get("role_key") != "supervisor":
        return False
    # The current General Manager/supervisor role is globally scoped in Staff.
    # A legacy department-head alias is narrower: explicit linked department.
    stored_role = str(account.get("role") or "").lower().replace(" ", "_").replace("-", "_")
    if stored_role in {"general_manager", "manager", "supervisor"}:
        return True
    assigned = fetchone(conn, "SELECT department,status FROM employees WHERE id=?", (account.get("employee_id"),))
    target = fetchone(conn, "SELECT department,status FROM employees WHERE id=?", (employee_id,))
    return bool(
        assigned and target and is_active_employee_status(assigned.get("status"))
        and str(assigned.get("department") or "").strip()
        and str(assigned["department"]).strip().casefold() == str(target.get("department") or "").strip().casefold()
    )


def _row(conn, request_id: int) -> dict:
    row = fetchone(conn, """
        SELECT r.*, e.full_name AS employee_name,e.employee_code,e.department
        FROM staff_hours_requests r JOIN employees e ON r.employee_id=e.id WHERE r.id=?
    """, (request_id,))
    if not row:
        raise HTTPException(404, "Hours request not found.")
    return row


def _audit(conn, row: dict, account: dict, action: str, note: str | None = None) -> None:
    conn.execute(
        """INSERT INTO staff_hours_request_audit(request_id,actor_user_id,actor_employee_id,action,note,created_at)
           VALUES(?,?,?,?,?,?)""",
        (row["id"], account["id"], account.get("employee_id"), action, note, now_iso()),
    )


def locked_cutoff(conn, work_date: str) -> bool:
    # A request can be recorded after cutoff, but this workflow cannot rewrite
    # an already submitted, approved, or paid payroll period.
    return bool(fetchone(conn, """
        SELECT id FROM payroll_runs WHERE date(?) BETWEEN date(period_start) AND date(period_end)
          AND (status IN ('For Owner Review','Reviewed','Approved','Paid','Released','Locked')
               OR paid_at IS NOT NULL OR locked_at IS NOT NULL)
          AND (superseded_by_run_id IS NULL OR paid_at IS NOT NULL OR locked_at IS NOT NULL)
        LIMIT 1
    """, (work_date,)))


def evidence_version(row: dict) -> str:
    values = tuple(row.get(key) for key in (
        "id", "employee_id", "work_date", "scheduled_shift_id", "actual_in", "actual_out",
        "is_absent", "attendance_status", "approved_ot_hours", "ot_status", "reviewed_by", "reviewed_at",
    ))
    return hashlib.sha256(json.dumps(values, default=str).encode()).hexdigest()


def _public(conn, row: dict, management: bool = False) -> dict:
    # Deliberate allowlist: no raw punches, time-log ids, staff identifiers of
    # reviewers, review narratives, or private source record data in self-service.
    fields = ("id", "work_date", "kind", "requested_minutes", "reason", "status",
              "submitted_at", "reviewed_at", "decision_note", "withdrawn_at")
    result = {key: row.get(key) for key in fields}
    linked = fetchall(conn, "SELECT * FROM staff_hours_request_verifications WHERE request_id=?", (row["id"],))
    current = []
    for link in linked:
        log = fetchone(conn, "SELECT * FROM time_logs WHERE id=?", (link["time_log_id"],))
        if log and evidence_version(log) == link["evidence_version"]:
            current.append(link)
    if linked and len(current) != len(linked):
        state = "Needs recheck"
    elif linked:
        state = "Verified"
    else:
        state = "Not verified"
    result["verification_status"] = state
    result["verified_ot_hours"] = round(sum(float(item["verified_ot_hours"]) for item in current), 4) if state == "Verified" else None
    result["cutoff_locked"] = locked_cutoff(conn, row["work_date"])
    if management:
        result.update({key: row.get(key) for key in ("employee_id","employee_name","employee_code","department")})
    return result


@router.get("/me/hours-requests")
def own_requests(user: dict = Depends(require_roles("staff"))):
    with closing(get_conn(configured_db_path())) as conn, conn:
        employee = employee_for_user(conn, user)
        rows = fetchall(conn, "SELECT * FROM staff_hours_requests WHERE employee_id=? ORDER BY work_date DESC,id DESC", (employee["id"],))
        return {"items": [_public(conn, row) for row in rows]}


@router.post("/me/hours-requests")
def submit_request(payload: HoursRequest, user: dict = Depends(require_roles("staff"))):
    reason = payload.reason.strip()
    if len(reason) < 3 or (payload.kind == "Overtime" and payload.requested_minutes is None):
        raise HTTPException(422, "Enter a reason and requested duration for overtime.")
    with closing(get_conn(configured_db_path())) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        account = _account(conn, user)
        employee = employee_for_user(conn, user)
        existing = fetchone(conn, """
            SELECT id FROM staff_hours_requests WHERE employee_id=? AND work_date=? AND kind=?
              AND status IN ('Pending','Approved')
        """, (employee["id"],payload.work_date.isoformat(),payload.kind))
        if existing:
            raise HTTPException(409, "An active request already exists for this date and type. Use Hours correction if an earlier request needs review.")
        cursor = conn.execute(
            """INSERT INTO staff_hours_requests(employee_id,work_date,kind,requested_minutes,reason,submitted_by_user_id,submitted_at)
               VALUES(?,?,?,?,?,?,?)""",
            (employee["id"],payload.work_date.isoformat(),payload.kind,payload.requested_minutes,reason,account["id"],now_iso()),
        )
        row = _row(conn, int(cursor.lastrowid))
        _audit(conn,row,account,"Submitted",reason)
        conn.commit()
        return {"ok": True, "item": _public(conn,row)}


@router.post("/me/hours-requests/{request_id}/withdraw")
def withdraw_request(request_id: int, user: dict = Depends(require_roles("staff"))):
    with closing(get_conn(configured_db_path())) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        account = _account(conn,user)
        employee = employee_for_user(conn,user)
        row = _row(conn,request_id)
        if row["employee_id"] != employee["id"]:
            raise HTTPException(404, "Hours request not found.")
        if row["status"] != "Pending":
            raise HTTPException(409, "Only a pending request can be withdrawn.")
        conn.execute("UPDATE staff_hours_requests SET status='Withdrawn',withdrawn_at=? WHERE id=?", (now_iso(),request_id))
        _audit(conn,row,account,"Withdrawn")
        row = _row(conn,request_id)
        conn.commit()
        return {"ok": True, "item": _public(conn,row)}


@router.get("/schedule/hours-requests")
def review_requests(user: dict = Depends(require_roles("owner","supervisor","payroll"))):
    with closing(get_conn(configured_db_path())) as conn, conn:
        rows = fetchall(conn, """
            SELECT r.*,e.full_name AS employee_name,e.employee_code,e.department
            FROM staff_hours_requests r JOIN employees e ON e.id=r.employee_id
            ORDER BY CASE WHEN r.status='Pending' THEN 0 ELSE 1 END,r.work_date DESC,r.id DESC
        """)
        result = []
        for row in rows:
            # Payroll sees authorized review history, but never decides requests.
            if user.get("role_key") == "supervisor" and not reviewer_allowed(conn,user,row["employee_id"],allow_view=True):
                continue
            item = _public(conn,row,True)
            item["may_review"] = not bool(user.get("is_impersonating")) and reviewer_allowed(conn,user,row["employee_id"],allow_view=True)
            result.append(item)
        return {"items":result}


@router.post("/schedule/hours-requests/{request_id}/decision")
def decide_request(request_id: int, payload: HoursDecision, user: dict = Depends(require_roles("owner","supervisor"))):
    note = payload.reason.strip()
    if len(note) < 3:
        raise HTTPException(422, "A decision reason is required.")
    with closing(get_conn(configured_db_path())) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        account = _account(conn,user)
        row = _row(conn,request_id)
        if not reviewer_allowed(conn,user,row["employee_id"]):
            raise HTTPException(403, "This employee request is outside your review permissions.")
        if row["status"] != "Pending":
            raise HTTPException(409, "This request has already been decided or withdrawn.")
        # Permission/review status only. No attendance, payroll, or expense write.
        conn.execute("""
            UPDATE staff_hours_requests SET status=?,reviewed_by_user_id=?,reviewed_at=?,decision_note=? WHERE id=?
        """, (payload.decision,account["id"],now_iso(),note,request_id))
        _audit(conn,row,account,payload.decision,note)
        row = _row(conn,request_id)
        conn.commit()
        return {"ok": True,"item":_public(conn,row,True)}


def _actual_interval(log: dict) -> tuple[Any,Any]:
    if log.get("is_absent") or log.get("attendance_status")=="Rejected" or not log.get("actual_in") or not log.get("actual_out") or str(log["actual_in"])[:5]==str(log["actual_out"])[:5]:
        raise HTTPException(409, "A complete actual attendance record is required; correct the source first.")
    try:
        started, ended = shift_window(log["work_date"], log["actual_in"], log["actual_out"])
    except (ValueError, TypeError):
        raise HTTPException(409, "Invalid attendance evidence; correct the source first.")
    if started >= ended or ended > manila_now().replace(tzinfo=None):
        raise HTTPException(409, "The recorded work has not finished.")
    return started, ended


def eligible_ot(conn, log: dict) -> float:
    """Same outside-shift / unscheduled-excess basis as payroll, no new hours."""
    start, end = _actual_interval(log)
    for other in fetchall(conn, """
        SELECT * FROM time_logs WHERE employee_id=? AND id<>?
          AND date(work_date) BETWEEN date(?,'-1 day') AND date(?,'+1 day')
          AND COALESCE(attendance_status,'')<>'Rejected' AND COALESCE(is_absent,0)=0
    """,(log["employee_id"],log["id"],log["work_date"],log["work_date"])):
        if not other.get("actual_in") or not other.get("actual_out"):
            if str(other["work_date"]) == str(log["work_date"]):
                raise HTTPException(409, "Resolve the other incomplete attendance record for this date first.")
            continue
        try:
            os, oe = shift_window(other["work_date"],other["actual_in"],other["actual_out"])
        except (TypeError,ValueError):
            raise HTTPException(409, "Correct the other attendance record before verifying hours.")
        if start < oe and os < end:
            raise HTTPException(409, "Overlapping attendance records must be reconciled first.")
    employee = fetchone(conn,"SELECT * FROM employees WHERE id=?", (log["employee_id"],))
    if not employee:
        raise HTTPException(409, "Employee record unavailable.")
    date_text = str(log["work_date"])
    schedules = trusted_schedule_rows(conn,date_text,date_text,int(log["employee_id"]))
    sid = int(log.get("scheduled_shift_id") or 0)
    matched = next((x for x in schedules if sid and int(x.get("scheduled_shift_id") or 0)==sid),None)
    if not matched and not sid and len(schedules)==1:
        matched=schedules[0]
    if not matched and (schedules or sid):
        raise HTTPException(409, "Link the actual attendance to its scheduled shift first.")
    break_minutes = int((matched or {}).get("break_minutes") if (matched or {}).get("break_minutes") is not None else employee.get("unpaid_break_minutes") or 0)
    if matched:
        comp=compute_overlap(str(matched["shift_start"]),str(matched["shift_end"]),date_text,log["actual_in"],log["actual_out"],break_minutes)
        return round(max(0.0,float(comp["paid_actual_hours"])-float(comp["worked_inside_schedule_hours"])),4)
    paid=max(0.0,(end-start).total_seconds()/3600-break_minutes/60)
    standard=float(get_setting(conn,"standard_daily_paid_hours","8") or 8)
    # Multiple unscheduled records on a day need source reconciliation instead
    # of guessing the daily regular OT bucket for individual records.
    count=fetchone(conn,"""SELECT COUNT(*) AS n FROM time_logs WHERE employee_id=? AND work_date=?
        AND COALESCE(attendance_status,'')<>'Rejected' AND COALESCE(is_absent,0)=0""",(log["employee_id"],date_text))
    if int((count or {}).get("n",0))>1:
        raise HTTPException(409, "Multiple unscheduled logs need attendance review outside this request.")
    return round(max(0.0,paid-standard),4)


@router.get("/schedule/hours-requests/{request_id}/actual")
def actual_options(request_id:int,user:dict=Depends(require_roles("owner","supervisor"))):
    with closing(get_conn(configured_db_path())) as conn, conn:
        row=_row(conn,request_id)
        if not reviewer_allowed(conn,user,row["employee_id"]):
            raise HTTPException(403,"This employee request is outside your review permissions.")
        if row["status"] not in {"Approved","Declined"}:
            raise HTTPException(409,"Decide the request before linking actual attendance review.")
        rows=fetchall(conn,"""SELECT t.id,t.scheduled_shift_id,t.employee_id,e.employee_code,e.full_name,e.department,e.position,
             t.work_date,t.actual_in,t.actual_out,t.is_absent,t.absence_type,t.attendance_status,
             t.detected_ot_hours,t.approved_ot_hours,t.ot_status,t.notes
             FROM time_logs t JOIN employees e ON t.employee_id=e.id
             WHERE t.employee_id=? AND t.work_date=? AND COALESCE(t.attendance_status,'')<>'Rejected' ORDER BY t.id""",
             (row["employee_id"],row["work_date"]))
        locked=locked_cutoff(conn,row["work_date"])
        for log in rows:
            try:
                if locked:
                    raise HTTPException(409,"This cutoff is locked. Use controlled payroll correction.")
                log["eligible_ot_hours"]=eligible_ot(conn,log)
                log["verification_blocker"]=None
            except HTTPException as exc:
                log["eligible_ot_hours"]=None
                log["verification_blocker"]=exc.detail
        return {"items":rows,"cutoff_locked":locked}


def check_attendance_verification(conn, request_id:int, log:dict, user:dict, decision:str, hours:float, reason:str|None) -> tuple[dict,bool]:
    """Called inside the canonical attendance-decision transaction."""
    row=_row(conn,request_id)
    if row["employee_id"] != log["employee_id"] or row["work_date"] != log["work_date"]:
        raise HTTPException(409,"The request and actual attendance do not match.")
    if not reviewer_allowed(conn,user,row["employee_id"]):
        raise HTTPException(403,"This employee request is outside your review permissions.")
    if row["status"] not in {"Approved","Declined"} or decision!="Approved":
        raise HTTPException(409,"Verify completed actual attendance separately from the request decision.")
    if not reason or len(reason.strip())<3:
        raise HTTPException(422,"Verification evidence or reason is required.")
    if locked_cutoff(conn,row["work_date"]):
        raise HTTPException(409,"This cutoff is locked. Use controlled payroll correction.")
    prior=fetchone(conn,"SELECT * FROM staff_hours_request_verifications WHERE request_id=? AND time_log_id=?", (request_id,log["id"]))
    if prior and prior["evidence_version"]==evidence_version(log) and abs(float(prior["verified_ot_hours"])-hours)<0.0001:
        return row,True
    if prior:
        raise HTTPException(409,"This verified record changed. Review the existing source through controlled correction instead.")
    if fetchone(conn,"SELECT request_id FROM staff_hours_request_verifications WHERE time_log_id=?",(log["id"],)):
        raise HTTPException(409,"This attendance is already linked to a verified request. Review the existing approval or use controlled correction.")
    max_hours=eligible_ot(conn,log)
    if not (0<=hours<=max_hours+0.0001):
        raise HTTPException(422,"Approved outside-shift overtime exceeds the actual eligible worked time.")
    if hours+0.0001<float(log.get("approved_ot_hours") or 0):
        raise HTTPException(409,"Request verification cannot reduce previously approved hours. Use controlled attendance correction.")
    return row,False


def record_attendance_verification(conn,row:dict,updated_log:dict,review_id:int,user:dict) -> None:
    account=_account(conn,user)
    conn.execute("""INSERT INTO staff_hours_request_verifications(request_id,time_log_id,attendance_review_id,verified_ot_hours,
                    evidence_version,verified_by_user_id,verified_at) VALUES(?,?,?,?,?,?,?)""",
                 (row["id"],updated_log["id"],review_id,float(updated_log.get("approved_ot_hours") or 0),
                  evidence_version(updated_log),account["id"],now_iso()))
    _audit(conn,row,account,"Actual attendance verified","Canonical attendance decision recorded; payroll remains separate.")


def guard_related_attendance_decision(conn, log:dict, user:dict, decision:str, hours:float, reason:str|None) -> None:
    """Prevent bypassing request safeguards via the ordinary review URL.

    No request approval is required for the worked time itself; ordinary
    attendance review remains independent. Existing non-request workflows
    remain untouched.
    """
    if not fetchone(conn,"SELECT id FROM staff_hours_requests WHERE employee_id=? AND work_date=? LIMIT 1",(log["employee_id"],log["work_date"])):
        return
    if not reviewer_allowed(conn,user,log["employee_id"]):
        raise HTTPException(403,"This employee request is outside your review permissions.")
    if locked_cutoff(conn,log["work_date"]):
        raise HTTPException(409,"This cutoff is locked. Use controlled payroll correction.")
    if not reason or len(reason.strip())<3:
        raise HTTPException(422,"A documented attendance review reason is required.")
    if decision=="Approved" and (hours>0 or float(log.get("approved_ot_hours") or 0)>0):
        max_hours=eligible_ot(conn,log)
        if not (0<=hours<=max_hours+0.0001):
            raise HTTPException(422,"Approved overtime exceeds the actual eligible worked time.")
        if hours+0.0001<float(log.get("approved_ot_hours") or 0):
            raise HTTPException(409,"Use controlled attendance correction to reduce previously approved hours.")


def guard_schedule_actual_entry(conn, employee_id: int, work_date: str, user: dict, existing: dict | None, status: str, hours: float) -> None:
    """A request-linked date must not bypass independent attendance review.

    Ordinary attendance entry without a request is unchanged. Authorized
    manual evidence may still be saved as Needs Review, including when
    permission was declined or remains pending. Existing approved overtime
    and finalized cutoff snapshots require controlled corrections.
    """
    if not fetchone(conn,"SELECT id FROM staff_hours_requests WHERE employee_id=? AND work_date=? LIMIT 1",(employee_id,work_date)):
        return
    account=_account(conn,user)
    if int(account.get("employee_id") or 0)==employee_id:
        raise HTTPException(403,"You cannot review your own hours.")
    if user.get("role_key")!="payroll" and not reviewer_allowed(conn,user,employee_id):
        raise HTTPException(403,"This employee is outside your review permissions.")
    if locked_cutoff(conn,work_date):
        raise HTTPException(409,"This cutoff is locked. Use controlled payroll correction.")
    if status=="Approved" or hours>0:
        raise HTTPException(409,"Save the actual evidence as Needs Review, then approve the worked hours in Attendance Decisions.")
    if existing and (float(existing.get("approved_ot_hours") or 0)>0 or str(existing.get("ot_status") or "")=="Approved"
        or fetchone(conn,"SELECT id FROM staff_hours_request_verifications WHERE time_log_id=?",(existing["id"],))):
        raise HTTPException(409,"Existing approved hours require controlled attendance correction; do not overwrite them in the schedule popup.")
