"""Fail-closed, local-only runtime configuration for the separate training app."""
from __future__ import annotations

from contextvars import ContextVar
import json
import os
from pathlib import Path
import secrets

practice_db: ContextVar[Path | None] = ContextVar("staff_training_database", default=None)
DATA: Path | None = None


def configure(data: Path) -> Path:
    global DATA
    if os.getenv("STAFF_PAYROLL_ENV", "").lower() in {"prod", "production"}:
        raise RuntimeError("Training cannot run with production settings.")
    # The launcher is separate from operational services. Refuse inherited
    # database paths, credentials and integration endpoints before importing API.
    allowed = {"STAFF_TRAINING_NO_BROWSER", "STAFF_TRAINING_DATA"}
    contaminated = [k for k, v in os.environ.items() if v and k not in allowed and (
        k.startswith("STAFF_PAYROLL_") or k.startswith("NEXT_PUBLIC_")
        or k.startswith(("AWS_", "ACCOUNTING_STAFF_PURCHASE_", "INVENTORY_DELIVERY_")) or k in {"DATABASE_URL", "OPERATIONS_API_URL", "ACCOUNTING_API_URL"}
    )]
    if contaminated:
        raise RuntimeError("Open the standalone training app without operational environment settings: " + ", ".join(sorted(contaminated)))
    data = data.expanduser().absolute()
    if data.is_symlink() or any(p.is_symlink() for p in data.parents):
        raise RuntimeError("Training data cannot use symbolic links.")
    marker = data / "training-only.json"
    if data.exists() and any(data.iterdir()) and not marker.is_file():
        raise RuntimeError("Use an empty folder or an existing Staff training folder.")
    data.mkdir(parents=True, exist_ok=True)
    if marker.exists():
        if json.loads(marker.read_text()).get("application") != "staff-payroll-training":
            raise RuntimeError("This folder belongs to another application.")
    else:
        marker.write_text(json.dumps({"application": "staff-payroll-training", "format": 1}) + "\n")
    for name in ("session-key", "trainer-key"):
        path = data / name
        if path.is_symlink():
            raise RuntimeError("Training keys cannot use symbolic links.")
        if not path.exists():
            path.write_text(secrets.token_urlsafe(32))
            path.chmod(0o600)
    DATA = data.resolve()
    os.environ.update({
        "STAFF_PAYROLL_ENV": "training", "STAFF_PAYROLL_TRAINING": "1",
        "STAFF_PAYROLL_DB_PATH": str(DATA / "bootstrap.sqlite"),
        "STAFF_PAYROLL_SESSION_SECRET": (data / "session-key").read_text(),
        "STAFF_PAYROLL_REQUIRE_PRIVILEGED_MFA": "false",
    })
    return DATA


def root() -> Path:
    if DATA is None or os.getenv("STAFF_PAYROLL_ENV") != "training":
        raise RuntimeError("Training is not configured.")
    return DATA
