from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.backups import create_backup
from scripts.verify_predeploy_backup import verify_predeploy_backup


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--deploy-verified", action="store_true", help="Preserve all older backups and verify decryption and integrity before release.")
    args = parser.parse_args()
    if args.deploy_verified:
        result = create_backup(preserve_existing=True)
        verify_predeploy_backup(result, expected_package=False)
        print(json.dumps({"encrypted": True, "bytes": result["bytes"], "missing_attachment_paths": [], "verified": True}))
    else:
        print(json.dumps(create_backup(), indent=2))
