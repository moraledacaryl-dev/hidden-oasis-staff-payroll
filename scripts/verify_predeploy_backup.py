"""Verify a newly created encrypted release backup without exposing its data."""
from __future__ import annotations
from pathlib import Path

from core.backups import BackupVerificationError, backup_directory, verify_backup


def verify_predeploy_backup(result: dict, *, expected_package: bool) -> None:
    def need(condition):
        if not condition:
            raise BackupVerificationError('Encrypted database and upload package incomplete')
    need(result.get('encrypted') is True and isinstance(result.get('bytes'), int) and result['bytes'] > 0)
    path=Path(result.get('path',''))
    expected=backup_directory().resolve()
    need(path.is_absolute() and path.parent.resolve()==expected and path.is_file() and not path.is_symlink())
    need(path.name==result.get('name') and path.stat().st_size==result['bytes'] and not path.stat().st_mode & 0o077)
    need(path.name.endswith('.zip.fernet' if expected_package else '.sqlite.fernet'))
    if expected_package: need(result.get('missing_attachment_paths')==[])
    proof=verify_backup(path)
    need(proof.get('ok') is True and proof.get('encrypted') is True and proof.get('table_count',0)>0)
    if expected_package:
        manifest=proof.get('manifest') or {}
        need(manifest.get('format')=='staff-payroll-operational-backup-v1' and manifest.get('encrypted') is True)
        need(manifest.get('missing_attachment_paths')==[] and manifest.get('attachment_count')==result.get('attachment_count')==proof.get('attachment_count'))
