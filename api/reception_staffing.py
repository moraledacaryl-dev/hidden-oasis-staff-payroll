"""Read-only operational staffing projection for Reception, not HR/payroll."""
from __future__ import annotations

import hmac
import os
import sqlite3
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response

from api.security import db_conn

router = APIRouter(prefix="/api/v1")
MANILA = ZoneInfo("Asia/Manila")
ACTIVE_EMPLOYEE_STATES = ("Active", "Probationary", "Regular")
KNOWN_ACTUAL_SOURCES = {"manual", "template_upload", "biometric import", "biometric_import", "biometric"}


def require_reception_read(
    request: Request,
    key: str | None = Header(default=None, alias="X-Staff-Reception-Key"),
) -> None:
    if (
        request.client is None
        or request.client.host not in {"127.0.0.1", "::1"}
        or any(request.headers.get(h, "").strip() for h in ("x-forwarded-for", "forwarded", "x-real-ip"))
    ):
        raise HTTPException(404, "Not found")
    if os.getenv("STAFF_RECEPTION_STATUS_ENABLED", "").strip().lower() != "true":
        raise HTTPException(503, "Reception staffing unavailable.")
    expected = os.getenv("STAFF_RECEPTION_STATUS_KEY", "").strip()
    existing = {
        os.getenv(name, "").strip()
        for name in ("STAFF_PAYROLL_API_KEY", "STAFF_PAYROLL_SESSION_SECRET", "STAFF_PAYROLL_AUTH_SECRET",
                     "STAFF_PAYROLL_SECRET_KEY", "INTEGRATION_API_KEY", "OPERATIONS_INTEGRATION_API_KEY")
    }
    if (
        len(expected) < 32
        or len(set(expected)) < 12
        or expected in existing
        or any(word in expected.lower() for word in ("placeholder", "changeme", "change-me", "example", "replace"))
    ):
        raise HTTPException(503, "Reception staffing unavailable.")
    if not key or not hmac.compare_digest(key.encode(), expected.encode()):
        raise HTTPException(401, "Invalid Reception service credential.")


def _week_start(day: date) -> str:
    return (day - timedelta(days=day.weekday())).isoformat()


def _local_clock(day: date, value: str) -> datetime:
    parsed = time.fromisoformat(value)
    if parsed.tzinfo is not None:
        raise ValueError("Unexpected timezone in local clock.")
    return datetime.combine(day, parsed, MANILA)


def _identity(row: dict) -> dict:
    return {
        "source_staff_id": row["employee_id"],
        "employee_code": row["employee_code"],
        "display_name": row["full_name"],
        "department": row["department"],
        "position": row["position"],
    }


def _published_schedule(conn, now: datetime) -> dict:
    today = now.date()
    yesterday = today - timedelta(days=1)
    weeks = sorted({_week_start(today), _week_start(yesterday)})
    publications = {
        row["week_start"]: dict(row)
        for row in conn.execute(
            "SELECT week_start,published_at FROM schedule_publications WHERE status='Published' AND week_start IN (?,?)",
            (weeks[0], weeks[-1]),
        )
        if row["published_at"]
    }
    if _week_start(today) not in publications:
        return {"state": "unavailable", "shifts_today": None}
    rows = conn.execute(
        """
        SELECT s.employee_id, e.employee_code, e.full_name,
               COALESCE(s.department,e.department) AS department, COALESCE(s.position,e.position) AS position, s.shift_date, s.start_time, s.end_time, s.week_start
        FROM schedule_publication_shifts s
        JOIN employees e ON e.id=s.employee_id
        WHERE s.shift_date IN (?,?) AND s.week_start IN (?,?)
          AND COALESCE(s.status,'Draft') NOT IN ('Cancelled','Deleted')
          AND e.status IN (?,?,?)
        ORDER BY s.shift_date, s.start_time, e.full_name
        """,
        (yesterday.isoformat(), today.isoformat(), weeks[0], weeks[-1], *ACTIVE_EMPLOYEE_STATES),
    )
    shifts = []
    for raw in rows:
        row = dict(raw)
        day = date.fromisoformat(row["shift_date"])
        if row["week_start"] != _week_start(day) or row["week_start"] not in publications:
            continue
        start, end = (_local_clock(day, row[k]) for k in ("start_time", "end_time"))
        if start == end:
            # A zero-duration shift may be erroneous, not a 24-hour coverage claim.
            raise ValueError("Ambiguous scheduled shift.")
        if end < start:
            end += timedelta(days=1)
        if end <= datetime.combine(today, time.min, MANILA):
            continue
        shifts.append({
            **_identity(row),
            "scheduled_start": start.isoformat(),
            "scheduled_end": end.isoformat(),
            "scheduled_now": start <= now < end,
        })
    return {
        "state": "published" if _week_start(yesterday) in publications else "partial",
        "publication_weeks": publications,
        "shifts_today": shifts,
    }


def _actual_attendance(conn, now: datetime) -> dict:
    """Approved records are evidence of recorded attendance, not live presence.

    A source without a device heartbeat cannot establish which employee is
    physically on site now. Missing or unapproved logs are not absences.
    """
    today = now.date()
    rows = conn.execute(
        """
        SELECT t.employee_id, e.employee_code, e.full_name, e.department, e.position,
               t.actual_in,t.actual_out,t.source,t.verification_type,t.attendance_status,t.updated_at
        FROM time_logs t JOIN employees e ON e.id=t.employee_id
        WHERE t.work_date=? AND COALESCE(t.is_absent,0)=0
          AND COALESCE(t.attendance_status,'')!='Rejected'
          AND e.status IN (?,?,?)
        ORDER BY e.full_name,t.id
        """,
        (today.isoformat(), *ACTIVE_EMPLOYEE_STATES),
    )
    records = []
    held = set()
    intervals = {}
    for row_value in rows:
        row = dict(row_value)
        source = str(row["source"] or "").strip().lower()
        verification = str(row["verification_type"] or "").strip().lower()
        if source not in KNOWN_ACTUAL_SOURCES or verification == "legacy schedule":
            continue
        if row["attendance_status"] != "Approved" or not row["actual_in"]:
            held.add(row["employee_id"])
            continue
        try:
            start = _local_clock(today, row["actual_in"])
            end = _local_clock(today, row["actual_out"]) if row["actual_out"] else None
            if end is not None and end <= start:
                raise ValueError("Ambiguous or overnight actual record.")
            # An imported future punch, or even a future end, is not evidence.
            if start > now or (end is not None and end > now):
                raise ValueError("Future attendance record.")
        except (ValueError, TypeError):
            held.add(row["employee_id"])
            continue
        intervals.setdefault(row["employee_id"], []).append((start, end))
        records.append({
            **_identity(row),
            "recorded_in": start.isoformat(),
            "recorded_out": end.isoformat() if end else None,
            "record_state": "closed_record" if end else "open_record",
        })
    # Different sources can report the same punch. Never choose a winner or
    # let one duplicate invalidate the receiver's entire staffing projection.
    for staff_id, spans in intervals.items():
        spans.sort(key=lambda span: span[0])
        for (_, end), (next_start, _) in zip(spans, spans[1:]):
            if end is None or next_start < end:
                held.add(staff_id)
                break
    records = [row for row in records if row["source_staff_id"] not in held]
    return {
        "state": "records_available" if records else "unverified",
        "scope": "current_business_date_only",
        "physical_presence_verified": False,
        "records": records if records else None,
    }


def build_reception_staffing(conn, now: datetime) -> dict:
    now = now.astimezone(MANILA)
    return {
        "observed_at": now.astimezone(UTC).isoformat(),
        "business_date": now.date().isoformat(),
        "schedule": _published_schedule(conn, now),
        "attendance": _actual_attendance(conn, now),
    }


@router.get("/integrations/reception/staffing")
def reception_staffing(
    response: Response,
    _authorized: None = Depends(require_reception_read),
):
    # One read snapshot, never the mutable connection that initializes schema.
    try:
        with db_conn(read_only=True) as conn:
            conn.execute("BEGIN")
            result = build_reception_staffing(conn, datetime.now(MANILA))
    except (ValueError, TypeError, sqlite3.Error):
        raise HTTPException(503, "Reception staffing unavailable.") from None
    response.headers["Cache-Control"] = "no-store"
    return result
