from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException

from api.security import current_user_from_token, require_api_key
from core.active_employee_status import is_active_employee_status
from core.db import DB_PATH, fetchall, fetchone, get_conn

router = APIRouter(prefix="/api/v1")


def employee_name(row: dict[str, Any]) -> str:
    return str(row.get("full_name") or row.get("name") or row.get("employee_name") or "")


@router.get("/me/payroll")
def my_payroll(
    user: dict[str, Any] = Depends(current_user_from_token),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> dict[str, Any]:
    require_api_key(x_api_key)
    conn = get_conn(DB_PATH)
    try:
        account = fetchone(conn, "SELECT employee_id, session_version FROM app_users WHERE id=? AND active=1", (user.get("id"),))
        if account and user.get("session_version") != int(account.get("session_version") or 1):
            raise HTTPException(status_code=401, detail="Session has been revoked.")
        employee_id = int(account.get("employee_id") or 0) if account else 0
        if not employee_id:
            raise HTTPException(status_code=403, detail="Account is not linked to an employee record.")
        employee = fetchone(conn, "SELECT * FROM employees WHERE id=?", (employee_id,))
        if not employee or not is_active_employee_status(employee.get("status")):
            raise HTTPException(status_code=403, detail="Linked employee record is inactive or missing.")
        employee_id = int(employee.get("id"))
        # Runtime schema carries immutable payroll revision references. On
        # older stores, preserve own published history without guessing
        # which version is current.
        run_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(payroll_runs)").fetchall()}
        revision_fields = ("revision_of_run_id", "revision_treatment", "superseded_by_run_id")
        version_evidence_available = all(field in run_columns for field in revision_fields)
        revision_select = ", ".join(f"pr.{field}" if field in run_columns else f"NULL AS {field}" for field in revision_fields)
        rows = fetchall(
            conn,
            f"""
            SELECT pi.id, pi.payroll_run_id, pi.employee_id,
                   pi.regular_hours, pi.approved_ot_hours, pi.night_diff_hours,
                   pi.regular_pay, pi.ot_pay, pi.night_diff_pay, pi.holiday_pay,
                   pi.paid_leave_pay, pi.freelance_pay, pi.other_earnings, pi.gross_pay,
                   pi.sss_ee, pi.philhealth_ee, pi.pagibig_ee, pi.tax,
                   pi.cash_advance_deduction, pi.other_deductions, pi.total_deductions,
                   pi.net_pay, pr.period_start, pr.period_end, pr.payout_date, pr.run_label, pr.status,
                   {revision_select}
            FROM payroll_items pi
            JOIN payroll_runs pr ON pr.id = pi.payroll_run_id
            WHERE pi.employee_id = ? AND pr.status IN ('Approved', 'Paid', 'Released', 'Locked')
            ORDER BY pr.period_end DESC, pr.id DESC
            """,
            (employee_id,),
        )
        return {"ok": True, "employee": {"id": employee_id, "name": employee_name(employee), "department": employee.get("department") or employee.get("department_name") or "Unassigned"}, "items": rows, "version_evidence_available": version_evidence_available}
    finally:
        conn.close()
