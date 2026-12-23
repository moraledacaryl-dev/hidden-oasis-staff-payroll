#!/usr/bin/env python3
"""Strict migration gate with one explicit, read-only v7-to-v8 rehearsal."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.db import MIGRATIONS, run_schema_migrations

# Only the additive, backwards-compatible migration 8 is eligible. Future
# migrations must opt in through their own reviewed rehearsal contract.
V8_PREDECESSORS = set(range(1, 8))
V8_EXPECTED = V8_PREDECESSORS | {8}
V8_COLUMN = "password_change_enforced"
MAX_REHEARSAL_BYTES = 256 * 1024 * 1024
MAX_BACKUP_SECONDS = 30


class SchemaGateError(RuntimeError):
    pass


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def readonly_connection(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True, timeout=15)
    conn.execute("PRAGMA query_only = ON")
    return conn


def versions(conn: sqlite3.Connection) -> set[int]:
    return {int(row[0]) for row in conn.execute("SELECT version FROM schema_migrations")}


def columns(conn: sqlite3.Connection, name: str) -> tuple[tuple, ...]:
    return tuple(tuple(row) for row in conn.execute(f"PRAGMA table_xinfo({quote_identifier(name)})"))


def v8_column_valid(conn: sqlite3.Connection) -> bool:
    matches = [row for row in columns(conn, "app_users") if row[1] == V8_COLUMN]
    return len(matches) == 1 and matches[0][2:] == ("INTEGER", 1, "0", 0, 0)


def schema_except_users(conn: sqlite3.Connection) -> tuple[tuple, ...]:
    return tuple(
        tuple(row) for row in conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_schema "
            "WHERE NOT (type='table' AND name='app_users') ORDER BY type, name"
        )
    )


def table_data_digest(conn: sqlite3.Connection, projection: dict[str, tuple[str, ...]]) -> dict[str, bytes]:
    """Compare all existing table rows without emitting or storing their values."""
    result = {}
    for name, fields in projection.items():
        if not fields:
            raise SchemaGateError("Rehearsal found an uninspectable table.")
        selected = ", ".join(quote_identifier(field) for field in fields)
        sql = f"SELECT {selected} FROM {quote_identifier(name)}"
        # The sole permitted ledger change is insertion of the new migration.
        if name == "schema_migrations":
            sql += " WHERE version < 8"
        digest = hashlib.sha256()
        for row in conn.execute(sql):
            digest.update(repr(tuple(row)).encode("utf-8"))
            digest.update(b"\n")
        result[name] = digest.digest()
    return result


def require_schema_current(conn: sqlite3.Connection) -> None:
    expected = {int(version) for version, _, _ in MIGRATIONS}
    if versions(conn) != expected:
        raise SchemaGateError("Database migration ledger does not exactly match this release.")
    if 8 in expected and not v8_column_valid(conn):
        raise SchemaGateError("Migration 8 ledger exists but the expected column definition does not.")
    if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise SchemaGateError("Database quick_check failed.")


def rehearse_v8(conn: sqlite3.Connection) -> None:
    """Run canonical pending migration on a bounded disposable memory snapshot."""
    expected = {int(version) for version, _, _ in MIGRATIONS}
    if expected != V8_EXPECTED or versions(conn) != V8_PREDECESSORS:
        raise SchemaGateError("Only an exact migration 1–7 predecessor is eligible for the version 8 rehearsal.")
    if any(row[1] == V8_COLUMN for row in columns(conn, "app_users")):
        raise SchemaGateError("Migration 8 column already exists without its ledger entry; reconciliation required.")

    page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
    page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
    if page_size * page_count > MAX_REHEARSAL_BYTES:
        raise SchemaGateError("Database exceeds the bounded in-memory rehearsal capacity.")
    deadline = time.monotonic() + MAX_BACKUP_SECONDS

    def progress(_status: int, _remaining: int, total: int) -> None:
        if total * page_size > MAX_REHEARSAL_BYTES or time.monotonic() > deadline:
            raise SchemaGateError("Read-only rehearsal snapshot exceeded its size or time bound.")

    clone = sqlite3.connect(":memory:")
    try:
        clone.execute("PRAGMA temp_store = MEMORY")
        conn.backup(clone, pages=128, progress=progress)
        if versions(clone) != V8_PREDECESSORS:
            raise SchemaGateError("Migration ledger changed while taking the rehearsal snapshot.")
        before_users = columns(clone, "app_users")
        if any(row[1] == V8_COLUMN for row in before_users):
            raise SchemaGateError("Migration 8 column changed while taking the rehearsal snapshot.")
        before_schema = schema_except_users(clone)
        tables = tuple(row[0] for row in clone.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name"
        ))
        projection = {
            table: tuple(row[1] for row in columns(clone, table))
            for table in tables
        }
        before_data = table_data_digest(clone, projection)
        # Only the memory database is written. Exercise the canonical
        # migration function and its real migration-ledger insertion.
        run_schema_migrations(clone)
        require_schema_current(clone)
        if columns(clone, "app_users") != before_users + (
            (len(before_users), V8_COLUMN, "INTEGER", 1, "0", 0, 0),
        ):
            raise SchemaGateError("Rehearsal changed more than the expected additive account column.")
        if schema_except_users(clone) != before_schema:
            raise SchemaGateError("Rehearsal unexpectedly changed another schema object.")
        if table_data_digest(clone, projection) != before_data:
            raise SchemaGateError("Rehearsal changed an existing table row.")
        if clone.execute(
            f"SELECT COUNT(*) FROM app_users WHERE {V8_COLUMN} != 0 OR {V8_COLUMN} IS NULL"
        ).fetchone()[0]:
            raise SchemaGateError("Rehearsal did not preserve existing accounts with the unenforced default.")
        migration_name = next(name for version, name, _ in MIGRATIONS if version == 8)
        if clone.execute("SELECT name FROM schema_migrations WHERE version=8").fetchone()[0] != migration_name:
            raise SchemaGateError("Rehearsal recorded an unexpected migration ledger entry.")
    finally:
        clone.close()


def check_migration_schema(conn: sqlite3.Connection, *, rehearse_pending_v8: bool = False) -> int:
    expected = {int(version) for version, _, _ in MIGRATIONS}
    try:
        if rehearse_pending_v8 and versions(conn) == V8_PREDECESSORS and expected == V8_EXPECTED:
            rehearse_v8(conn)
            print("OK   migration 8 pending; canonical rehearsal passed on read-only memory snapshot; existing schema and rows preserved")
        else:
            require_schema_current(conn)
            print(f"OK   schema migrations current through {max(expected)}")
        return 0
    except SchemaGateError as exc:
        print(f"FAIL schema migration gate: {exc}")
        return 1
    except (sqlite3.Error, OSError, ValueError, UnicodeError, MemoryError):
        # Never include exceptions containing actual production row values.
        print("FAIL schema migration gate: unable to verify the database safely")
        return 1


def main() -> int:
    # The staged-runtime CLI is strict-only and must never accept a predecessor
    # flag or fall back to a local database from an accidental environment.
    if len(sys.argv) != 1:
        print("FAIL post-activation schema gate does not accept arguments")
        return 1
    configured = os.getenv("STAFF_PAYROLL_DB_PATH", "").strip()
    path = Path(configured)
    if not configured or not path.is_absolute() or not path.is_file():
        print("FAIL post-activation database path missing or invalid")
        return 1
    try:
        conn = readonly_connection(path)
        try:
            return check_migration_schema(conn)
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        print("FAIL post-activation database could not be opened read-only")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
