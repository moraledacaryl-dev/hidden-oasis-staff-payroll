#!/usr/bin/env python3
"""Bundled training runtime. Contains no live server credentials or database."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen
import webbrowser

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT))


def default_data():
    if os.environ.get("STAFF_TRAINING_DATA"):
        return Path(os.environ["STAFF_TRAINING_DATA"]).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/HiddenOasis/StaffTraining"
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local/share"))) / "HiddenOasis/StaffTraining"


def assert_ports_free():
    for port in (3430, 8430):
        with socket.socket() as probe:
            if os.name != "nt": probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            elif hasattr(socket, "SO_EXCLUSIVEADDRUSE"): probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try: probe.bind(("127.0.0.1", port))
            except OSError: raise RuntimeError("Training is already running, or its local port is in use. Stop the other training window first.")


def writable_web(data):
    web = ROOT / "web"
    if not web.exists(): web = ROOT / "apps/web/.next/standalone"
    marker = web / "staff-training-build.json"
    if not marker.is_file() or json.loads(marker.read_text()).get("environment") != "isolated-training":
        raise RuntimeError("The verified training web build is missing. Ask your trainer for the complete package.")
    ident = hashlib.sha256((web / ".next/BUILD_ID").read_bytes()).hexdigest()[:20]
    target = data / ("web-runtime-" + ident)
    if target.is_symlink(): raise RuntimeError("Training runtime cannot use a symbolic link.")
    if not target.exists():
        with tempfile.TemporaryDirectory(prefix="web-prepare-", dir=data) as temp:
            stage = Path(temp) / "web"
            shutil.copytree(web, stage)
            stage.replace(target)
    if not (target / "server.js").is_file() or not (target / ".next/static").is_dir():
        raise RuntimeError("Training web files are incomplete. Ask your trainer to repair the app.")
    return target


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", action="store_true")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--data", type=Path, default=default_data())
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--restore", type=Path)
    args = parser.parse_args()
    clean_env = dict(os.environ)
    if args.restore:
        # Recovery validates first and never overwrites an existing data folder.
        from training.recovery import restore
        restore(args.restore, args.data)
        print("Training backup restored to " + str(args.data))
        return
    from training.safety import configure
    data = configure(args.data)
    if args.api:
        import uvicorn
        from training.main import create_app
        uvicorn.run(create_app(), host="127.0.0.1", port=8430, loop="asyncio", http="h11", access_log=False)
        return
    assert_ports_free()
    from training.recovery import backup
    if args.backup:
        if not backup(args.backup): raise RuntimeError("There is no saved learning to back up yet.")
        print("Training backup saved to " + str(args.backup))
        return
    web = writable_web(data)
    daily = data / "backups" / ("staff-training-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".zip")
    backup(daily)
    node = ROOT / "runtime" / ("node.exe" if os.name == "nt" else "node")
    if not node.is_file():
        node = Path(shutil.which("node") or "")
    if not node.is_file(): raise RuntimeError("The bundled web runtime is missing.")
    logdir = data / "logs"
    logdir.mkdir(exist_ok=True)
    children = []
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True
        for child in children:
            if child.poll() is None: child.terminate()
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    api_args = [sys.executable, "--api", "--data", str(data)] if getattr(sys, "frozen", False) else [sys.executable, str(Path(__file__).resolve()), "--api", "--data", str(data)]
    with (logdir / "api.log").open("w") as api_log, (logdir / "web.log").open("w") as web_log:
        try:
            children.append(subprocess.Popen(api_args, cwd=data, env=clean_env, stdout=api_log, stderr=api_log))
            env = {**clean_env, "STAFF_PAYROLL_TRAINING": "1", "NEXT_PUBLIC_STAFF_TRAINING": "1", "NEXT_TELEMETRY_DISABLED": "1", "HOSTNAME": "127.0.0.1", "PORT": "3430", "NODE_ENV": "production"}
            children.append(subprocess.Popen([str(node), "server.js"], cwd=web, env=env, stdout=web_log, stderr=web_log))
            for _ in range(120):
                if stopping: return
                if any(c.poll() is not None for c in children): raise RuntimeError("Training did not start. Open the logs folder for your trainer.")
                try:
                    with urlopen("http://127.0.0.1:3430/api/training/catalogue", timeout=1) as response:
                        if json.load(response).get("environment") == "isolated-training": break
                except OSError: time.sleep(.25)
            else: raise RuntimeError("Training took too long to start. Stop it and try again.")
            if not args.serve and os.getenv("STAFF_TRAINING_NO_BROWSER") != "1":
                webbrowser.open("http://127.0.0.1:3430/training")
            while not stopping:
                if any(c.poll() is not None for c in children): raise RuntimeError("A training service stopped. Your saved records are kept. Reopen the app.")
                time.sleep(.3)
        finally:
            stop()
            for child in children:
                try: child.wait(timeout=8)
                except subprocess.TimeoutExpired: child.kill(); child.wait()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(str(error), file=sys.stderr)
        path = default_data()
        if (path / "training-only.json").is_file() and not path.is_symlink():
            (path / "launcher-error.log").write_text(str(error))
        raise SystemExit(1)
