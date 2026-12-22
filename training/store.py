from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import json
import secrets
import sqlite3
from datetime import datetime, timezone

from training.safety import root


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connection():
    conn = sqlite3.connect(root() / "learning.sqlite", timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def initialize():
    with connection() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS learners(
          id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
          salt TEXT NOT NULL, pin_hash TEXT NOT NULL, path TEXT NOT NULL,
          created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(
          token_hash TEXT PRIMARY KEY, learner_id TEXT NOT NULL REFERENCES learners(id),
          created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS exercises(
          id TEXT PRIMARY KEY, learner_id TEXT NOT NULL REFERENCES learners(id),
          lesson_id TEXT NOT NULL, generation INTEGER NOT NULL, dates TEXT NOT NULL,
          created_at TEXT NOT NULL, UNIQUE(learner_id,lesson_id,generation));
        CREATE TABLE IF NOT EXISTS attempts(
          id INTEGER PRIMARY KEY, exercise_id TEXT NOT NULL REFERENCES exercises(id),
          passed INTEGER NOT NULL, checks TEXT NOT NULL, answer INTEGER,
          note TEXT NOT NULL, assisted INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS drafts(
          exercise_id TEXT PRIMARY KEY REFERENCES exercises(id), note TEXT NOT NULL,
          answer INTEGER, assisted INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS reviews(
          id INTEGER PRIMARY KEY, learner_id TEXT NOT NULL REFERENCES learners(id),
          decision TEXT NOT NULL, trainer TEXT NOT NULL, note TEXT NOT NULL,
          report_digest TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS login_limits(
          name_key TEXT PRIMARY KEY, failures INTEGER NOT NULL DEFAULT 0,
          last_failed REAL NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS learner_events(
          id INTEGER PRIMARY KEY, learner_id TEXT NOT NULL REFERENCES learners(id),
          action TEXT NOT NULL, trainer TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL);
        """)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def pin_hash(pin, salt):
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000).hex()


def learner(token):
    if not token:
        return None
    with connection() as c:
        row = c.execute("SELECT l.* FROM learners l JOIN sessions s ON l.id=s.learner_id WHERE s.token_hash=?", (digest(token),)).fetchone()
    return dict(row) if row else None


def sign_in(name, pin, path, create=False):
    import time
    key = name.strip().casefold()
    with connection() as c:
        limit = c.execute("SELECT * FROM login_limits WHERE name_key=?", (key,)).fetchone()
        if limit and limit["failures"] >= 8 and time.time() - limit["last_failed"] < 300:
            return None, "Too many attempts. Wait five minutes, then try again."
        row = c.execute("SELECT * FROM learners WHERE name_key=?", (key,)).fetchone()
        if create:
            if row:
                return None, "That learner name already exists. Choose Resume and enter your PIN."
            ident, salt = secrets.token_hex(16), secrets.token_hex(16)
            c.execute("INSERT INTO learners VALUES(?,?,?,?,?,?,?)", (ident, name.strip(), key, salt, pin_hash(pin, salt), path, now()))
        elif not row or not hmac.compare_digest(row["pin_hash"], pin_hash(pin, row["salt"])):
            c.execute("INSERT INTO login_limits VALUES(?,1,?) ON CONFLICT(name_key) DO UPDATE SET failures=failures+1,last_failed=excluded.last_failed", (key, time.time()))
            return None, "Learner name or PIN does not match. Your saved work has been kept."
        else:
            ident = row["id"]
        c.execute("DELETE FROM login_limits WHERE name_key=?", (key,))
        token = secrets.token_urlsafe(32)
        c.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(token), ident, now()))
    return token, None


def progress(learner_id):
    with connection() as c:
        rows = c.execute("""SELECT e.lesson_id, MAX(a.passed) AS passed, COUNT(a.id) AS attempts,
          MAX(a.created_at) AS last_attempt, MAX(a.assisted) AS assisted
          FROM exercises e LEFT JOIN attempts a ON a.exercise_id=e.id
          WHERE e.learner_id=? GROUP BY e.lesson_id""", (learner_id,)).fetchall()
    return {r["lesson_id"]: dict(r) for r in rows}


def report(person):
    from training.catalogue import ALL, PATHS, VERSION
    p = progress(person["id"])
    required = [l for l in ALL if person["path"] in l["paths"]]
    with connection() as c:
        attempts = [dict(x) for x in c.execute("""SELECT e.lesson_id,e.generation,a.passed,a.checks,a.note,a.assisted,a.created_at
         FROM attempts a JOIN exercises e ON e.id=a.exercise_id WHERE e.learner_id=? ORDER BY a.id""", (person["id"],))]
        reviews = [dict(x) for x in c.execute("SELECT decision,trainer,note,report_digest,created_at FROM reviews WHERE learner_id=? ORDER BY id", (person["id"],))]
    base = {"application": "staff-payroll-training", "course_version": VERSION, "learner": person["name"],
            "path": person["path"], "path_name": PATHS[person["path"]],
            "required": len(required), "passed": sum(bool(p.get(l["id"], {}).get("passed")) for l in required),
            "lessons": [{"id": l["id"], "title": l["title"], "final": l["final"], **p.get(l["id"], {"passed": 0, "attempts": 0})} for l in required],
            "attempts": attempts}
    fingerprint = digest(json.dumps(base, sort_keys=True))
    return {**base, "digest": fingerprint, "reviews": reviews,
            "trainer_signed_off": any(r["decision"] == "Ready for supervised work" and r["report_digest"] == fingerprint for r in reviews[-1:]),
            "notice": "Practice completion is evidence for trainer review. It is not permission to run live payroll."}
