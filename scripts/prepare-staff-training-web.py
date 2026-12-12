"""Mark and stage the training build only after its compiled UI is present."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
web = ROOT / "apps/web"
standalone = web / ".next/standalone"
if not (standalone / "server.js").is_file(): raise SystemExit("Build the training frontend first")
chunks = "\n".join(p.read_text(errors="ignore") for p in (web / ".next/static/chunks").rglob("*.js"))
if "PRACTICE ONLY" not in chunks or "Check my saved work" not in chunks:
    raise SystemExit("This is not a compiled training frontend. Build with NEXT_PUBLIC_STAFF_TRAINING=1.")
shutil.copytree(web / ".next/static", standalone / ".next/static", dirs_exist_ok=True)
if (web / "public").exists(): shutil.copytree(web / "public", standalone / "public", dirs_exist_ok=True)
for path in standalone.rglob("*"):
    if path.is_file() and (path.name.startswith(".env") or path.suffix in {".sqlite", ".db"}):
        raise SystemExit("Private runtime data must not enter a training package")
try:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
except subprocess.CalledProcessError:
    revision = "source-package"
(standalone / "staff-training-build.json").write_text(json.dumps({
    "environment": "isolated-training", "application": "staff-payroll-training",
    "source": revision, "course_version": "2026.12.01.1",
    "build_id_sha256": hashlib.sha256((web / ".next/BUILD_ID").read_bytes()).hexdigest(),
}, indent=2) + "\n")
print("Training web assets prepared and marked")
