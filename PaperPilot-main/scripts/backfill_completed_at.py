"""Safe one-shot migration: set compliance_scans/*/completed_at when missing.

Usage (from repo root, with Firebase creds configured for the API):

  PYTHONPATH=api .venv/Scripts/python.exe scripts/backfill_completed_at.py <owner_uid>
  PYTHONPATH=api .venv/Scripts/python.exe scripts/backfill_completed_at.py --all

Only fills finished scans (done/failed) that lack completed_at, copying updated_at.
Never overwrites an existing completed_at.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app import compliance_db  # noqa: E402


def main(argv: list[str]) -> int:
    compliance_db.init_db()
    if len(argv) < 2:
        print(__doc__.strip())
        return 2
    if argv[1] == "--all":
        owners = compliance_db._reference(f"{compliance_db.ROOT}/compliance_scans").get(shallow=True) or {}
        if not isinstance(owners, dict):
            print("No owners found.")
            return 0
        total = 0
        for owner_uid in owners:
            n = compliance_db.backfill_completed_at_for_owner(owner_uid)
            print(f"{owner_uid}: patched {n}")
            total += n
        print(f"total patched: {total}")
        return 0
    owner_uid = argv[1]
    n = compliance_db.backfill_completed_at_for_owner(owner_uid)
    print(f"{owner_uid}: patched {n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
