#!/usr/bin/env python3
"""Back up The System database with a sha256 manifest (finding 17).

SQLite (default): consistent online backup via the sqlite backup API.
PostgreSQL: pg_dump custom format when --database-url / DATABASE_URL is a
postgresql:// URL. Prints the manifest JSON (path, sha256, counts).

    python scripts/backup.py --sqlite opportunities.db --out-dir backups/
    DATABASE_URL=postgresql://... python scripts/backup.py --out-dir backups/
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import infra  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite", default=os.getenv("OPPORTUNITIES_DB",
                                                       "opportunities.db"))
    parser.add_argument("--database-url", default=os.getenv("DATABASE_URL", ""))
    parser.add_argument("--out", help="explicit backup file path")
    parser.add_argument("--out-dir", default="backups")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args(argv)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    try:
        if args.database_url.startswith(("postgresql://", "postgres://")):
            dest = Path(args.out) if args.out else (
                Path(args.out_dir) / f"the-system-{stamp}.dump")
            manifest = infra.backup_postgres(args.database_url, dest,
                                             overwrite=args.overwrite)
        else:
            dest = Path(args.out) if args.out else (
                Path(args.out_dir) / f"the-system-{stamp}.db")
            manifest = infra.backup_sqlite(args.sqlite, dest,
                                           overwrite=args.overwrite)
    except infra.InfraError as exc:
        print(f"backup failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
