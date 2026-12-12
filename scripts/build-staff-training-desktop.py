"""Build the self-contained runtime and native launcher on its target OS."""
from pathlib import Path
import os
import platform
import plistlib
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from staff_training_node import obtain

def run(args, **kw): subprocess.run([str(a) for a in args], check=True, cwd=ROOT, **kw)

if sys.platform not in {"darwin", "win32"}: raise SystemExit("Build on macOS or Windows")
web = ROOT / "apps/web/.next/standalone"
if not (web / "staff-training-build.json").exists(): raise SystemExit("Prepare the verified training web assets first")
stage = ROOT / "build/staff-training"
(stage / "runtime").mkdir(parents=True, exist_ok=True)
obtain(stage / "runtime" / ("node.exe" if os.name == "nt" else "node"))
run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--name", "StaffTrainingRuntime",
     "--paths", ROOT, "--collect-submodules", "api", "--collect-submodules", "core",
     "--collect-submodules", "training", "--collect-submodules", "uvicorn", "--collect-submodules", "tzdata", "--collect-data", "tzdata",
     "--collect-submodules", "boto3", "--collect-submodules", "botocore",
     "--add-data", str(web) + os.pathsep + "web",
     "--add-data", str(stage / "runtime") + os.pathsep + "runtime",
     ROOT / "scripts/start-staff-training.py"])
runtime = ROOT / "dist/StaffTrainingRuntime"
if sys.platform == "darwin":
    app = ROOT / "dist/Hidden Oasis Staff Training.app"
    if app.exists(): shutil.rmtree(app)
    (app / "Contents/MacOS").mkdir(parents=True)
    (app / "Contents/Resources").mkdir()
    shutil.copytree(runtime, app / "Contents/Resources/StaffTrainingRuntime")
    run(["swiftc", "-parse-as-library", "-O", "-framework", "SwiftUI", "-framework", "AppKit",
         ROOT / "deployment/staff-training/StaffTraining.swift", "-o", app / "Contents/MacOS/StaffTraining"])
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({
        "CFBundleName": "Hidden Oasis Staff Training", "CFBundleDisplayName": "Hidden Oasis Staff Training",
        "CFBundleIdentifier": "app.hiddenoasis.staff-training", "CFBundleExecutable": "StaffTraining",
        "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "1.0.0", "CFBundleVersion": "2026.12.01.1",
        "LSMinimumSystemVersion": "13.0", "NSHighResolutionCapable": True,
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
    }))
    # Local integrity signature follows the existing training distribution.
    run(["codesign", "--force", "--deep", "--sign", "-", app])
    run(["codesign", "--verify", "--deep", "--strict", app])
    package = ROOT / "dist" / ("Staff-Training-Mac-" + ("arm64" if platform.machine() == "arm64" else "x64"))
    package.mkdir(exist_ok=True)
    shutil.copytree(app, package / app.name, dirs_exist_ok=True, symlinks=True)
else:
    package = ROOT / "dist/Staff-Training-Windows-x64"
    package.mkdir(exist_ok=True)
    shutil.copytree(runtime, package / "StaffTrainingRuntime", dirs_exist_ok=True)
    run(["dotnet", "publish", ROOT / "deployment/staff-training/windows/StaffTraining.csproj", "-c", "Release", "-o", package])
shutil.copyfile(ROOT / "docs/staff-training/START-HERE.txt", package / "START-HERE.txt")
shutil.copytree(ROOT / "docs/staff-training/Trainer", package / "Trainer", dirs_exist_ok=True)
shutil.copyfile(web / "staff-training-build.json", package / "BUILD.json")
print("Standalone training package: " + str(package))
