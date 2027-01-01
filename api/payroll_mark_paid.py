from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from api.payroll_drafts import must_be_payroll_user, totals
from api.cash_advance_service import recalculate_balance
from core.cash_advance_payroll import apply_payroll_cash_advance_repayments
from core.db import DB_PATH, fetchone, get_conn, now_iso
from core.payroll_engine import create_accounting_queue_for_payroll
from core.payroll_revision_lifecycle import revision_parent_for_payment
from core.quality import build_payroll_preflight_checks

router = APIRouter(prefix="/api/v1")


class MarkPaidRequest(BaseModel):
    confirmation: str
    reference: str | None = None


@router.post("/payroll/runs/{run_id}/mark-paid")
def mark_payroll_run_paid(
    run_id: int,
    payload: MarkPaidRequest,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> dict[str, Any]:
    conn = None
    try:
        user = must_be_payroll_user(authorization, x_api_key)
        if user.get("role_key") != "owner":
            raise HTTPException(status_code=403, detail="Only owner can mark payroll as paid.")
        if (payload.confirmation or "").strip() != "MARK PAID":
            raise HTTPException(status_code=422, detail="Type MARK PAID to confirm.")
        conn = get_conn(DB_PATH)
        # Serialize the approved-state read, exact repayment plan, ledger
        # writes and Accounting event against competing payment/receipt writes.
        # Runtime startup has initialized both schemas.
        conn.execute("BEGIN IMMEDIATE")
        run = fetchone(conn, "SELECT * FROM payroll_runs WHERE id=?", (run_id,))
        if not run:
            raise HTTPException(status_code=404, detail="Payroll run not found.")
        if run.get("status") != "Approved":
            raise HTTPException(status_code=409, detail="Only approved payroll runs can be marked paid.")
        if run.get("paid_at"):
            raise HTTPException(status_code=409, detail="Payroll run is already marked paid.")
        try:
            revision_parent, revision_treatment = revision_parent_for_payment(conn, run)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        checks = build_payroll_preflight_checks(conn, run["period_start"], run["period_end"])
        blockers = [check for check in checks if check.get("severity") == "Blocker"]
        if blockers:
            raise HTTPException(status_code=409, detail=f"Payroll QA has {len(blockers)} blocker(s). Resolve them before marking paid.")

        actor = str(user.get("display_name") or "Owner")
        reference = payload.reference.strip() if payload.reference else None
        paid_at = now_iso()

        revision_of_run_id = int(run.get("revision_of_run_id") or 0)
        if revision_parent and revision_treatment == "adjust_paid":
            # A paid adjustment is a difference-only correction. The paid
            # original remains the authoritative source of cash-advance
            # repayments; the adjustment run deliberately does not apply
            # mirrored deductions again. Reversing the original here would
            # erase a genuine repayment without posting a replacement.
            conn.execute(
                "UPDATE payroll_runs SET superseded_by_run_id=? WHERE id=?",
                (run_id, revision_of_run_id),
            )
            conn.execute(
                "INSERT INTO audit_logs(actor, action, table_name, record_id, details, created_at) VALUES(?,?,?,?,?,?)",
                (
                    actor,
                    "Paid payroll superseded by revision",
                    "payroll_runs",
                    revision_of_run_id,
                    f"superseded_by_run_id={run_id}; original cash-advance repayments preserved",
                    paid_at,
                ),
            )
        elif revision_parent and revision_treatment == "replace_unpaid":
            conn.execute(
                "INSERT INTO audit_logs(actor, action, table_name, record_id, details, created_at) VALUES(?,?,?,?,?,?)",
                (
                    actor,
                    "Unpaid payroll replacement finalized",
                    "payroll_runs",
                    revision_of_run_id,
                    f"superseded_by_run_id={run_id}; original remained unpaid",
                    paid_at,
                ),
            )

        try:
            apply_payroll_cash_advance_repayments(conn, run_id, actor=actor, reference=reference, transactional=True)
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        conn.execute("UPDATE payroll_runs SET status='Paid', paid_at=? WHERE id=?", (paid_at, run_id))
        # Before Paid, planned payroll repayments are intentionally excluded
        # from the live balance. Recompute *after* Paid within this transaction,
        # so the persisted balance is accurate and one deduction is posted once.
        advanced_ids = conn.execute(
            "SELECT DISTINCT cash_advance_id FROM cash_advance_repayments "
            "WHERE payroll_run_id=? AND COALESCE(active,1)=1 AND source='Payroll'",
            (run_id,),
        ).fetchall()
        for advance_row in advanced_ids:
            recalculate_balance(conn, int(advance_row[0]))
        create_accounting_queue_for_payroll(conn, run_id)
        try:
            from core.integration_accounting import enqueue_payroll_run
            enqueue_payroll_run(conn, run_id, transactional=True)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail="Accounting review event could not be recorded. Payroll remains Approved; retry after recovery.",
            ) from exc
        conn.execute(
            "INSERT INTO audit_logs(actor, action, table_name, record_id, details, created_at) VALUES(?,?,?,?,?,?)",
            (actor, "Payroll status changed from Approved to Paid", "payroll_runs", run_id, reference or "", paid_at),
        )
        # Build the response under the same transaction. A lock on a separate
        # post-commit read must not turn a completed payment into a 500.
        updated = fetchone(conn, "SELECT * FROM payroll_runs WHERE id=?", (run_id,)) or {}
        updated["totals"] = totals(conn, run_id)
        conn.commit()
        return {"ok": True, "run": updated, "mode": "marked_paid_with_cash_advance_repayments"}
    except sqlite3.OperationalError as exc:
        if conn is not None:
            conn.rollback()
        code = getattr(exc, "sqlite_errorcode", None)
        busy = (isinstance(code, int) and code & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED))
        if busy or (code is None and str(exc).lower() in {"database is locked", "database table is locked"}):
            # A competing transaction is not authority to retry a real payment.
            # Refresh the original run before the owner decides what to do next.
            raise HTTPException(status_code=409, detail="Payroll is busy. Refresh the original run before any retry; do not repeat a disbursement.") from exc
        raise
    except Exception:
        if conn is not None:
            conn.rollback()
        raise
    finally:
        if conn is not None:
            conn.close()
