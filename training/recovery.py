"""Trainer recovery tools. Restore only into a new empty data folder."""
from __future__ import annotations

import hashlib
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import zipfile

from training.safety import root


def backup(destination: Path):
    data = root()
    if not (data / "learning.sqlite").exists():
        return False
    if destination.exists() or destination.resolve().is_relative_to(data / "practice"):
        raise RuntimeError("Choose a new backup filename outside the practice folder.")
    with tempfile.TemporaryDirectory(prefix="staff-training-backup-") as temp:
        stage = Path(temp)
        paths = [data / "learning.sqlite", *sorted((data / "practice").glob("*.sqlite"))]
        for source in paths:
            if source.is_symlink():
                raise RuntimeError("Cannot archive linked practice records.")
            target = stage / source.relative_to(data)
            target.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original, closing(sqlite3.connect(target)) as copy:
                original.backup(copy)
                if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise RuntimeError("Practice records failed their integrity check.")
                copy.execute("PRAGMA journal_mode=DELETE")
        for name in ("training-only.json", "session-key", "trainer-key"):
            shutil.copyfile(data / name, stage / name)
        files = {str(p.relative_to(stage)).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest() for p in stage.rglob("*") if p.is_file()}
        (stage / "backup-manifest.json").write_text(json.dumps({"application": "staff-payroll-training", "format": 1, "files": files}, indent=2))
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(destination.suffix + ".partial")
        try:
            with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
                for file in stage.rglob("*"):
                    if file.is_file(): archive.write(file, file.relative_to(stage))
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
    return True


def restore(archive: Path, destination: Path):
    if destination.exists() and any(destination.iterdir()):
        raise RuntimeError("Restore into a new empty folder. Existing learning is never overwritten.")
    if destination.is_symlink() or any(p.is_symlink() for p in destination.parents):
        raise RuntimeError("Restore destination cannot use symbolic links.")
    with tempfile.TemporaryDirectory(prefix="staff-training-restore-") as temp:
        stage = Path(temp)
        with zipfile.ZipFile(archive) as source:
            manifest = json.loads(source.read("backup-manifest.json"))
            if manifest.get("application") != "staff-payroll-training" or manifest.get("format") != 1:
                raise RuntimeError("This is not a Staff training backup.")
            entries = source.infolist()
            if len(entries) > 10000 or sum(e.file_size for e in entries) > 2_000_000_000:
                raise RuntimeError("Backup exceeds the supported size.")
            expected = set(manifest["files"]) | {"backup-manifest.json"}
            if len(entries) != len(expected) or set(source.namelist()) != expected:
                raise RuntimeError("Backup contains missing, duplicate, or unexpected files.")
            required = {"training-only.json", "session-key", "trainer-key", "learning.sqlite"}
            if not required.issubset(manifest["files"]):
                raise RuntimeError("Backup is incomplete.")
            for name, checksum in manifest["files"].items():
                part = Path(name)
                if part.is_absolute() or ".." in part.parts or "\\" in name or ":" in name:
                    raise RuntimeError("Unsafe backup filename.")
                if name not in required and not (len(part.parts) == 2 and part.parts[0] == "practice" and part.suffix == ".sqlite" and len(part.stem) == 32 and all(c in "0123456789abcdef" for c in part.stem)):
                    raise RuntimeError("Unexpected backup filename.")
                content = source.read(name)
                if hashlib.sha256(content).hexdigest() != checksum:
                    raise RuntimeError("Backup checksum does not match.")
                target = stage / part
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                if target.suffix == ".sqlite":
                    with closing(sqlite3.connect(target)) as c:
                        if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                            raise RuntimeError("Backup database failed integrity checks.")
            if json.loads((stage / "training-only.json").read_text()).get("application") != "staff-payroll-training":
                raise RuntimeError("Backup folder identity does not match.")
            # Every saved exercise must have its practice database.
            with closing(sqlite3.connect(stage / "learning.sqlite")) as c:
                for (ident,) in c.execute("SELECT id FROM exercises"):
                    if not (stage / "practice" / (ident + ".sqlite")).is_file():
                        raise RuntimeError("Backup is missing a saved exercise.")
        # Validate completely before creating anything at the destination.
        shutil.copytree(stage, destination, dirs_exist_ok=True)
        for name in ("session-key", "trainer-key"):
            (destination / name).chmod(0o600)
    return destination
