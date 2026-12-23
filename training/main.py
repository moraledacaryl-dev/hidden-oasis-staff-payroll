"""Separate API entry point; the operational api.server does not mount this router."""
from __future__ import annotations

import hmac
import json
import time
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from training import catalogue, scenarios, store
from training.safety import practice_db, root


def person(token):
    result = store.learner(token)
    if not result:
        raise HTTPException(401, "Open your learner profile to continue.")
    return result


def current(token, ident):
    p = person(token)
    e = scenarios.load(ident, p["id"]) if ident else None
    if not e:
        raise HTTPException(409, "Choose a lesson from Training home.")
    return p, e


class Login(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    pin: str = Field(min_length=6, max_length=64)
    path: Literal["staff", "supervisor", "payroll", "owner"] = "staff"
    create: bool = False


class Start(BaseModel):
    lesson_id: str = Field(max_length=80)
    restart: bool = False


class VideoCheck(BaseModel):
    lesson_id: str = Field(max_length=80)
    revision: str = Field(max_length=64)
    action: Literal["acknowledge","check"]
    answers: list[str] = Field(default_factory=list,max_length=2)


class Work(BaseModel):
    exercise_id: str = Field(min_length=32, max_length=32)
    answer: int | None = Field(default=None, ge=0, le=10)
    note: str = Field(default="", max_length=2000)
    assisted: bool = False


class Review(BaseModel):
    learner_id: str
    trainer_key: str = Field(max_length=200)
    trainer: str = Field(min_length=2, max_length=80)
    decision: Literal["More practice needed", "Ready for supervised work"]
    note: str = Field(min_length=10, max_length=2000)


class ResetPin(BaseModel):
    learner_id: str
    trainer_key: str = Field(max_length=200)
    trainer: str = Field(min_length=2, max_length=80)
    note: str = Field(min_length=10, max_length=2000)
    pin: str = Field(min_length=6, max_length=64, pattern=r"^[0-9]+$")


router = APIRouter(prefix="/api/v1/training")


@router.get("/catalogue")
def catalogue_view(x_training_profile: str | None = Header(default=None)):
    p = store.learner(x_training_profile)
    dates = scenarios.dates_today()
    return {"environment": "isolated-training", "version": catalogue.VERSION,"videos":media_registry().videos(),
            "paths": catalogue.PATHS,
            "lessons": [catalogue.public(l, dates) for l in catalogue.ALL],
            "learner": {"name": p["name"], "path": p["path"]} if p else None,
            "progress": store.progress(p["id"]) if p else {}}


def media_registry():
    from training.prelesson import Prelesson
    return Prelesson(root(),catalogue.BY_ID,store.connection)


def assigned_video(token,lesson_id):
    p=person(token)
    lesson=catalogue.BY_ID.get(lesson_id)
    if not lesson or p["path"] not in lesson["paths"]:
        raise HTTPException(404,"This lesson is outside your assigned path.")
    return p


@router.get("/video")
def video(lesson_id: str, rev: str, x_training_profile: str | None = Header(default=None)):
    assigned_video(x_training_profile,lesson_id)
    return media_registry().video(lesson_id,rev)


@router.get("/prelesson")
def prelesson_state(lesson_id: str, rev: str,x_training_profile: str | None = Header(default=None)):
    p=assigned_video(x_training_profile,lesson_id)
    return media_registry().state(p["id"],p["path"],lesson_id,rev)


@router.post("/prelesson")
def prelesson_check(payload: VideoCheck,x_training_profile: str | None = Header(default=None)):
    p=assigned_video(x_training_profile,payload.lesson_id)
    registry=media_registry()
    args=(p["id"],p["path"],payload.lesson_id,payload.revision)
    if payload.action=="acknowledge":return registry.acknowledge(*args)
    return registry.check(*args,payload.answers)


@router.post("/profile")
def profile(payload: Login):
    if len(payload.name.strip()) < 2 or not payload.pin.isdigit():
        raise HTTPException(422, "Use a learner name and a PIN of at least six digits.")
    token, error = store.sign_in(payload.name, payload.pin, payload.path, payload.create)
    if error:
        raise HTTPException(400, error)
    p = person(token)
    return {"ok": True, "profile_token": token, "learner": {"name": p["name"], "path": p["path"]}}


@router.post("/logout")
def logout(x_training_profile: str | None = Header(default=None)):
    if x_training_profile:
        with store.connection() as c:
            c.execute("DELETE FROM sessions WHERE token_hash=?", (store.digest(x_training_profile),))
    return {"ok": True}


def exercise_view(p, e):
    lesson = catalogue.BY_ID[e["lesson_id"]]
    with store.connection() as c:
        draft = c.execute("SELECT note,answer,assisted FROM drafts WHERE exercise_id=?", (e["id"],)).fetchone()
        last = c.execute("SELECT passed,checks,created_at FROM attempts WHERE exercise_id=? ORDER BY id DESC LIMIT 1", (e["id"],)).fetchone()
    return {"environment": "isolated-training", "learner": {"name": p["name"], "path": p["path"]},
            "exercise_id": e["id"], "generation": e["generation"], "lesson": catalogue.public(lesson, e["dates"]),
            "draft": dict(draft) if draft else {"note": "", "answer": None, "assisted": False},
            "last_attempt": {**dict(last), "checks": json.loads(last["checks"])} if last else None}


@router.post("/start")
def start(payload: Start, x_training_profile: str | None = Header(default=None)):
    p = person(x_training_profile)
    lesson = catalogue.BY_ID.get(payload.lesson_id)
    if not lesson or p["path"] not in lesson["paths"]:
        raise HTTPException(404, "That lesson is not in your assigned path.")
    media_registry().require(p["id"],p["path"],lesson["id"])
    # Independent check requires completion of the guided path first.
    if lesson["final"]:
        progress = store.progress(p["id"])
        missing = [l["title"] for l in catalogue.ALL if p["path"] in l["paths"] and not l["final"] and not progress.get(l["id"], {}).get("passed")]
        if missing:
            raise HTTPException(409, "Complete the practice lessons before the independent check.")
    e = scenarios.start(p, payload.lesson_id, payload.restart)
    from api.security import sign_payload
    role = lesson["role"]
    uid = {"owner": 1, "payroll": 2, "supervisor": 3, "staff": 4}[role]
    token = sign_payload({"sub": uid, "role": role, "sv": 1, "iat": int(time.time()),
                          "exp": int(time.time()) + 43200, "training_exercise": e["id"]})
    return {**exercise_view(p, e), "access_token": token,
            "user": {"role_key": role, "display_name": {"owner": "Training Owner", "payroll": "Training Payroll", "supervisor": "Training Manager", "staff": "Mara Santos"}[role]}}


@router.get("/current")
def get_current(x_training_profile: str | None = Header(default=None), x_training_exercise: str | None = Header(default=None)):
    p, e = current(x_training_profile, x_training_exercise)
    return exercise_view(p, e)


@router.post("/draft")
def save_draft(payload: Work, x_training_profile: str | None = Header(default=None), x_training_exercise: str | None = Header(default=None)):
    _, e = current(x_training_profile, x_training_exercise)
    if payload.exercise_id != e["id"]:
        raise HTTPException(409, "The lesson changed. Reopen the earlier case to save its draft.")
    with store.connection() as c:
        c.execute("""INSERT INTO drafts VALUES(?,?,?,?,?) ON CONFLICT(exercise_id) DO UPDATE SET
          note=excluded.note,answer=excluded.answer,assisted=MAX(drafts.assisted,excluded.assisted),updated_at=excluded.updated_at""",
          (e["id"], payload.note, payload.answer, int(payload.assisted), store.now()))
    return {"ok": True, "message": "Draft saved on this computer."}


@router.post("/check")
def check(payload: Work, x_training_profile: str | None = Header(default=None), x_training_exercise: str | None = Header(default=None)):
    _, e = current(x_training_profile, x_training_exercise)
    if payload.exercise_id != e["id"]:
        raise HTTPException(409, "The lesson changed. Reopen the assigned case before checking.")
    lesson = catalogue.BY_ID[e["lesson_id"]]
    if lesson["question"]:
        if payload.answer is None or payload.answer >= len(lesson["question"]["options"]):
            raise HTTPException(422, "Choose an answer before checking.")
        checks = [{"label": lesson["question"]["why"] if payload.answer == lesson["question"]["answer"] else "Reread the situation, then choose the action that preserves the record and the proper review.",
                   "passed": payload.answer == lesson["question"]["answer"]}]
    else:
        checks = scenarios.checks(e)
    passed = bool(checks) and all(c["passed"] for c in checks)
    with store.connection() as c:
        draft = c.execute("SELECT assisted FROM drafts WHERE exercise_id=?", (e["id"],)).fetchone()
        assisted = payload.assisted or bool(draft and draft["assisted"])
        c.execute("INSERT INTO attempts(exercise_id,passed,checks,answer,note,assisted,created_at) VALUES(?,?,?,?,?,?,?)",
                  (e["id"], int(passed), json.dumps(checks), payload.answer, payload.note, int(assisted), store.now()))
    save_draft(payload, x_training_profile, x_training_exercise)
    return {"ok": True, "passed": passed, "checks": checks,
            "message": "Saved work passed. Your trainer can review this evidence." if passed else "Keep practicing. The unchecked items show what still needs saving."}


@router.get("/report")
def report(x_training_profile: str | None = Header(default=None)):
    return store.report(person(x_training_profile))


def trainer_auth(key):
    if not hmac.compare_digest(key, (root() / "trainer-key").read_text().strip()):
        raise HTTPException(403, "Trainer key does not match. Ask the trainer for help.")


@router.get("/trainer")
def trainer(x_training_key: str = Header(default="")):
    trainer_auth(x_training_key)
    with store.connection() as c:
        people = [dict(r) for r in c.execute("SELECT * FROM learners ORDER BY name")]
    return {"learners": [{"id": p["id"], **store.report(p)} for p in people]}


@router.post("/review")
def review(payload: Review):
    trainer_auth(payload.trainer_key)
    with store.connection() as c:
        row = c.execute("SELECT * FROM learners WHERE id=?", (payload.learner_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Learner not found")
    report = store.report(dict(row))
    if payload.decision == "Ready for supervised work" and report["passed"] != report["required"]:
        raise HTTPException(409, "The assigned lessons and independent check must pass before sign-off.")
    if payload.decision == "Ready for supervised work":
        final_attempts = [a for a in report["attempts"] if a["lesson_id"] == "final-" + row["path"]]
        if not final_attempts or not final_attempts[-1]["passed"] or final_attempts[-1]["assisted"]:
            raise HTTPException(409, "Record an independent check without help before sign-off.")
    with store.connection() as c:
        c.execute("INSERT INTO reviews(learner_id,decision,trainer,note,report_digest,created_at) VALUES(?,?,?,?,?,?)",
                  (payload.learner_id, payload.decision, payload.trainer.strip(), payload.note, report["digest"], store.now()))
    return {"ok": True}


@router.post("/reset-pin")
def reset_pin(payload: ResetPin):
    import secrets
    trainer_auth(payload.trainer_key)
    with store.connection() as c:
        if not c.execute("SELECT id FROM learners WHERE id=?", (payload.learner_id,)).fetchone():
            raise HTTPException(404, "Learner not found")
        salt = secrets.token_hex(16)
        c.execute("UPDATE learners SET salt=?,pin_hash=? WHERE id=?", (salt, store.pin_hash(payload.pin, salt), payload.learner_id))
        c.execute("DELETE FROM sessions WHERE learner_id=?", (payload.learner_id,))
        c.execute("INSERT INTO learner_events(learner_id,action,trainer,note,created_at) VALUES(?,'PIN reset',?,?,?)", (payload.learner_id, payload.trainer.strip(), payload.note, store.now()))
    return {"ok": True, "message": "PIN reset. Saved work is kept. The learner can resume with the new PIN."}


def create_app():
    from api.server import create_app as operational_app
    root()  # Refuse import/use without the isolated launcher configuration.
    store.initialize()
    app = operational_app()
    app.include_router(router)

    @app.middleware("http")
    async def isolated_context(request: Request, call_next):
        if request.client and request.client.host not in {"127.0.0.1", "::1", "testclient"}:
            return JSONResponse({"detail": "Training is available on this computer only."}, status_code=403)
        path = request.url.path
        if path.startswith("/api/v1/training/") or path == "/health":
            return await call_next(request)
        if not path.startswith("/api/v1/"):
            return JSONResponse({"detail": "Training endpoint unavailable."}, status_code=404)
        try:
            _, e = current(request.headers.get("x-training-profile"), request.headers.get("x-training-exercise"))
            authorization = request.headers.get("authorization", "")
            from api.security import verify_token
            payload = verify_token(authorization.removeprefix("Bearer ")) if authorization.startswith("Bearer ") else None
            if not payload or payload.get("training_exercise") != e["id"]:
                raise HTTPException(401, "Resume the lesson from Training home to refresh your practice session.")
        except HTTPException as error:
            return JSONResponse({"detail": error.detail}, status_code=error.status_code)
        if any(x in path for x in ("/integrations", "/production", "/auth/login", "/users", "/attachments", "/import", "/upload")):
            return JSONResponse({"detail": "This action is outside this training exercise. Use fictional records in the assigned lesson."}, status_code=403)
        ctx = practice_db.set(scenarios.exercise_path(e["id"]))
        try:
            return await call_next(request)
        finally:
            practice_db.reset(ctx)
    return app
