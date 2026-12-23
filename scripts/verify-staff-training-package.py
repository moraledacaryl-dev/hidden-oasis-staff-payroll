"""Verify the frozen runtime via the same-origin web routes, including restart/recovery."""
from __future__ import annotations

import argparse
import hashlib
from http.cookiejar import CookieJar
import json
import os
import runpy
from pathlib import Path
import socket
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPCookieProcessor, Request, urlopen

parser = argparse.ArgumentParser()
parser.add_argument("--runtime", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
runtime = args.runtime.resolve()
browser = build_opener(HTTPCookieProcessor(CookieJar()))

def request(action, body=None):
    url = "http://127.0.0.1:3430" + action
    req = Request(url, data=None if body is None else json.dumps(body).encode(), headers={"Content-Type": "application/json", "Origin": "http://127.0.0.1:3430"})
    with browser.open(req, timeout=20) as response:
        data = response.read()
        return json.loads(data) if "json" in response.headers.get("Content-Type", "") else data.decode()

def start(data):
    child = subprocess.Popen([str(runtime), "--serve", "--data", str(data)])
    for _ in range(140):
        if child.poll() is not None: raise RuntimeError("Packaged launcher exited before startup")
        try:
            result = request("/api/training/catalogue")
            if result.get("environment") == "isolated-training": return child
        except (OSError, URLError): time.sleep(.3)
    stop(child)
    raise RuntimeError("Packaged app did not become ready")

def stop(child):
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        child.terminate()
    try: child.wait(timeout=20)
    except subprocess.TimeoutExpired: child.kill(); child.wait()
    for _ in range(80):
        active = False
        for port in (3430, 8430):
            with socket.socket() as probe:
                probe.settimeout(.2)
                active |= probe.connect_ex(("127.0.0.1", port)) == 0
        if not active: return
        time.sleep(.2)
    raise RuntimeError("Training services remained after launcher shutdown")

proof = {"application": "staff-payroll-training", "checks": {}}
with tempfile.TemporaryDirectory(prefix="staff-package-smoke-") as temp:
    work = Path(temp).resolve()
    data = work / "learning"
    child = start(data)
    try:
        catalogue = request("/api/training/catalogue")
        source = runpy.run_path(str(Path(__file__).resolve().parents[1] / "training/catalogue.py"))
        expected_ids = [lesson["id"] for lesson in source["ALL"]]
        actual_ids = [lesson["id"] for lesson in catalogue["lessons"]]
        assert catalogue["version"] == source["VERSION"], catalogue["version"]
        assert {"personal-password", "cash-past-release"} <= set(expected_ids)
        assert len(expected_ids) == len(set(expected_ids)), "Duplicate lesson IDs in source"
        assert actual_ids == expected_ids, (expected_ids, actual_ids)
        request("/api/training/profile", {"name": "Package learner", "pin": "385924", "path": "owner", "create": True})
        exercise = request("/api/training/start", {"lesson_id": "schedule-add"})
        assert "access_token" not in exercise
        route = exercise["lesson"]["route"]
        html = request(route)
        assert "Leo Cruz" in html and "Schedule" in html
        from urllib.parse import urlparse, parse_qs
        day = parse_qs(urlparse(route).query)["day"][0]
        before = request("/api/training/check", {"exercise_id": exercise["exercise_id"]})
        assert before["passed"] is False
        request("/api/schedule/shifts", {"employee_id": 2, "shift_date": day, "start_time": "09:00", "end_time": "18:00", "break_minutes": 60, "department": "Housekeeping", "position": "Housekeeper"})
        request("/api/training/draft", {"exercise_id": exercise["exercise_id"], "note": "Package saved-work recovery check"})
        result = request("/api/training/check", {"exercise_id": exercise["exercise_id"], "note": "Package saved-work recovery check"})
        assert result["passed"] is True, result
        proof["checks"].update({"compiled_course": True, "same_origin_session_cookies": True, "actual_staff_screen": True, "actual_schedule_write": True, "blank_case_does_not_pass": True, "saved_work_verification": True})
    finally: stop(child)
    child = start(data)
    try:
        current = request("/api/training/current")
        assert current["exercise_id"] == exercise["exercise_id"]
        assert current["draft"]["note"] == "Package saved-work recovery check"
        assert current["lesson"]["route"] == route
        assert request("/api/training/check", {"exercise_id": exercise["exercise_id"]})["passed"]
        proof["checks"]["saved_work_and_dates_after_restart"] = True
    finally: stop(child)
    backup = work / "learning-backup.zip"
    subprocess.run([str(runtime), "--backup", str(backup), "--data", str(data)], check=True)
    restored = work / "restored"
    subprocess.run([str(runtime), "--restore", str(backup), "--data", str(restored)], check=True)
    child = start(restored)
    try:
        assert request("/api/training/check", {"exercise_id": exercise["exercise_id"]})["passed"]
        assert request("/api/training/report")["passed"] == 1
        proof["checks"]["full_backup_restore"] = True
    finally: stop(child)
    assert list((data / "backups").glob("*.zip"))
    proof["checks"].update({"automatic_backup": True, "local_services_stopped": True})
proof["runtime_sha256"] = hashlib.sha256(runtime.read_bytes()).hexdigest()
args.output.parent.mkdir(parents=True, exist_ok=True)
args.output.write_text(json.dumps(proof, indent=2) + "\n")
print(json.dumps(proof))
