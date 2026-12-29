"""Overtime request authorization only; never writes attendance or payroll."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from api.security import current_user_from_token, require_api_key, role_to_key
from api.staff_self_service import employee_for_user
from core.active_employee_status import is_active_employee_status
from core.db import DB_PATH, fetchall, fetchone, get_conn

router = APIRouter(prefix="/api/v1")


class OvertimeRequest(BaseModel):
    shift_id: int = Field(gt=0, strict=True)
    minutes: int = Field(ge=1, le=720, strict=True)
    reason: str = Field(min_length=3, max_length=500)
    request_key: str = Field(min_length=16, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")


class OvertimeDecision(BaseModel):
    decision: str = Field(pattern=r"^(Approved|Rejected)$")
    reason: str = Field(min_length=3, max_length=500)


def ensure_schema(conn):
    # Additive, initialized only at application startup (never GET).
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS overtime_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER NOT NULL,
            shift_id INTEGER NOT NULL,
            shift_date TEXT NOT NULL,
            scheduled_start TEXT NOT NULL,
            scheduled_end TEXT NOT NULL,
            requested_minutes INTEGER NOT NULL CHECK(requested_minutes BETWEEN 1 AND 720),
            reason TEXT NOT NULL,
            request_key TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending','Approved','Rejected','Withdrawn')),
            submitted_by_user_id INTEGER NOT NULL,
            submitted_at TEXT NOT NULL,
            reviewed_by_user_id INTEGER,
            reviewed_at TEXT,
            decision_reason TEXT,
            UNIQUE(employee_id, request_key)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS overtime_requests_one_active
            ON overtime_requests(employee_id, shift_id, shift_date)
            WHERE status IN ('Pending','Approved');
        CREATE TABLE IF NOT EXISTS overtime_request_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id INTEGER NOT NULL,
            actor_user_id INTEGER NOT NULL,
            state TEXT NOT NULL,
            reason TEXT,
            occurred_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS overtime_requests_status ON overtime_requests(status, shift_date);
    """)


def _stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _actor(conn, user: dict[str, Any], allowed: set[str], x_api_key, *, write=False):
    require_api_key(x_api_key)
    if user.get("role_key") not in allowed or (write and user.get("is_impersonating")):
        raise HTTPException(403, "This action requires your own authorized account.")
    current = fetchone(conn, "SELECT id,role,employee_id,session_version FROM app_users WHERE id=? AND active=1", (user.get("id"),))
    if not current or user.get("session_version") != int(current.get("session_version") or 1):
        raise HTTPException(401, "Session has been revoked.")
    if role_to_key(current.get("role")) not in allowed:
        raise HTTPException(403, "This action requires your own authorized account.")
    return current


def _published_shift(conn, shift_id, employee_id):
    return fetchone(conn, """
        SELECT s.shift_date,s.start_time,s.end_time
        FROM scheduled_shifts s JOIN schedule_publication_shifts p
          ON p.source_shift_id=s.id AND p.employee_id=s.employee_id
         AND p.shift_date=s.shift_date AND p.start_time=s.start_time AND p.end_time=s.end_time
        JOIN schedule_publications w ON w.week_start=p.week_start AND w.status='Published'
        WHERE s.id=? AND s.employee_id=?
          AND COALESCE(s.status,'Draft') NOT IN ('Cancelled','Deleted','Draft')
          AND COALESCE(p.status,'Draft') NOT IN ('Cancelled','Deleted','Draft')
        LIMIT 1
    """, (shift_id, employee_id))


def _public(row, *, reviewer=False):
    fields = ("id", "shift_id", "shift_date", "scheduled_start", "scheduled_end",
              "requested_minutes", "reason", "status", "submitted_at", "reviewed_at", "decision_reason")
    data = {k: row[k] for k in fields}
    if reviewer:
        data.update(employee_id=row["employee_id"], employee_name=row.get("employee_name"),
                    department=row.get("department"))
    return data


def _audit(conn, request_id, user_id, state, reason=None):
    conn.execute("INSERT INTO overtime_request_audit(request_id,actor_user_id,state,reason,occurred_at) VALUES(?,?,?,?,?)",
                 (request_id, user_id, state, reason, _stamp()))


@router.get("/me/overtime-requests")
def list_my_overtime(user: dict[str, Any] = Depends(current_user_from_token),
                     x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    with closing(get_conn(DB_PATH)) as conn, conn:
        _actor(conn, user, {"staff"}, x_api_key)
        employee_id = employee_for_user(conn, user)["id"]
        rows = fetchall(conn, "SELECT * FROM overtime_requests WHERE employee_id=? ORDER BY id DESC LIMIT 100", (employee_id,))
        return {"ok": True, "items": [_public(row) for row in rows]}


@router.post("/me/overtime-requests")
def submit_overtime(payload: OvertimeRequest, user: dict[str, Any] = Depends(current_user_from_token),
                    x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    reason = payload.reason.strip()
    if len(reason) < 3:
        raise HTTPException(422, "Enter an overtime reason.")
    with closing(get_conn(DB_PATH)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        actor = _actor(conn, user, {"staff"}, x_api_key, write=True)
        employee_id = employee_for_user(conn, user)["id"]
        replay = fetchone(conn, "SELECT * FROM overtime_requests WHERE employee_id=? AND request_key=?", (employee_id, payload.request_key))
        if replay:
            if (replay["shift_id"], replay["requested_minutes"], replay["reason"]) != (payload.shift_id, payload.minutes, reason):
                raise HTTPException(409, "Request key was already used for different details.")
            return {"ok": True, "item": _public(replay)}
        shift = _published_shift(conn, payload.shift_id, employee_id)
        if not shift:
            raise HTTPException(404, "Select a current published shift assigned to you.")
        existing = fetchone(conn, "SELECT id FROM overtime_requests WHERE employee_id=? AND shift_id=? AND shift_date=? AND status IN ('Pending','Approved')", (employee_id, payload.shift_id, shift["shift_date"]))
        if existing:
            raise HTTPException(409, "An active overtime request already exists for this shift.")
        cursor = conn.execute("""INSERT INTO overtime_requests(employee_id,shift_id,shift_date,scheduled_start,scheduled_end,
            requested_minutes,reason,request_key,submitted_by_user_id,submitted_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (employee_id, payload.shift_id, shift["shift_date"], shift["start_time"], shift["end_time"], payload.minutes, reason, payload.request_key, actor["id"], _stamp()))
        request_id = cursor.lastrowid
        _audit(conn, request_id, actor["id"], "Pending", reason)
        return {"ok": True, "item": _public(fetchone(conn, "SELECT * FROM overtime_requests WHERE id=?", (request_id,)))}


@router.post("/me/overtime-requests/{request_id}/withdraw")
def withdraw_overtime(request_id: int, user: dict[str, Any] = Depends(current_user_from_token),
                      x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    with closing(get_conn(DB_PATH)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        actor = _actor(conn, user, {"staff"}, x_api_key, write=True)
        employee_id = employee_for_user(conn, user)["id"]
        row = fetchone(conn, "SELECT * FROM overtime_requests WHERE id=? AND employee_id=?", (request_id, employee_id))
        if not row:
            raise HTTPException(404, "Request not found.")
        if row["status"] == "Withdrawn":
            return {"ok": True, "item": _public(row)}
        if row["status"] != "Pending":
            raise HTTPException(409, "Only pending requests can be withdrawn.")
        conn.execute("UPDATE overtime_requests SET status='Withdrawn' WHERE id=?", (request_id,))
        _audit(conn, request_id, actor["id"], "Withdrawn")
        return {"ok": True, "item": _public(fetchone(conn, "SELECT * FROM overtime_requests WHERE id=?", (request_id,)))}


def _independent_reviewer(actor, row):
    return actor["id"] != row["submitted_by_user_id"] and actor.get("employee_id") != row["employee_id"]


@router.get("/schedule/overtime-requests")
def review_queue(user: dict[str, Any] = Depends(current_user_from_token),
                 x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    with closing(get_conn(DB_PATH)) as conn, conn:
        actor = _actor(conn, user, {"owner", "supervisor"}, x_api_key)
        rows = fetchall(conn, """SELECT r.*, e.full_name AS employee_name, e.department FROM overtime_requests r
            JOIN employees e ON e.id=r.employee_id ORDER BY CASE WHEN r.status='Pending' THEN 0 ELSE 1 END, r.id DESC LIMIT 200""")
        return {"ok": True, "items": [
            {**_public(row, reviewer=True), "independent_reviewer": _independent_reviewer(actor, row)}
            for row in rows
        ]}


@router.post("/schedule/overtime-requests/{request_id}/decision")
def decide_overtime(request_id: int, payload: OvertimeDecision, user: dict[str, Any] = Depends(current_user_from_token),
                    x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    reason = payload.reason.strip()
    if len(reason) < 3:
        raise HTTPException(422, "Enter a decision reason.")
    with closing(get_conn(DB_PATH)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        actor = _actor(conn, user, {"owner", "supervisor"}, x_api_key, write=True)
        row = fetchone(conn, "SELECT * FROM overtime_requests WHERE id=?", (request_id,))
        if not row:
            raise HTTPException(404, "Request not found.")
        if not _independent_reviewer(actor, row):
            raise HTTPException(403, "An independent reviewer must decide your request.")
        if row["status"] == payload.decision and row["reviewed_by_user_id"] == actor["id"] and row["decision_reason"] == reason:
            return {"ok": True, "item": _public(row)}
        if row["status"] != "Pending":
            raise HTTPException(409, "This request already has a decision.")
        if payload.decision == "Approved":
            employee = fetchone(conn, "SELECT status FROM employees WHERE id=?", (row["employee_id"],))
            if not employee or not is_active_employee_status(employee.get("status")):
                raise HTTPException(409, "The employee is no longer active. Reject this request.")
            shift = _published_shift(conn, row["shift_id"], row["employee_id"])
            if not shift or (shift["shift_date"], shift["start_time"], shift["end_time"]) != (row["shift_date"], row["scheduled_start"], row["scheduled_end"]):
                raise HTTPException(409, "The published shift changed. Reject this request and ask staff to submit a new one.")
        conn.execute("UPDATE overtime_requests SET status=?, reviewed_by_user_id=?, reviewed_at=?, decision_reason=? WHERE id=?",
                     (payload.decision, actor["id"], _stamp(), reason, request_id))
        _audit(conn, request_id, actor["id"], payload.decision, reason)
        return {"ok": True, "item": _public(fetchone(conn, "SELECT * FROM overtime_requests WHERE id=?", (request_id,)))}
