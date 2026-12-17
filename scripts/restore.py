#!/usr/bin/env python3
"""Restore a backup made by scripts/backup.py, verifying checksums first.

SQLite: verifies sha256 vs manifest + integrity_check, restores, then
verifies row counts match the backup. Refuses to overwrite an existing
destination without --force. PostgreSQL (.dump): pg_restore after the
same checksum verification (--clean drops existing objects first).

    python scripts/restore.py backups/the-system-....db --dest opportunities.db
    DATABASE_URL=postgresql://... python scripts/restore.py backup.dump --clean
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import infra  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup")
    parser.add_argument("--dest", default=os.getenv("OPPORTUNITIES_DB",
                                                     "opportunities.db"))
    parser.add_argument("--database-url", default=os.getenv("DATABASE_URL", ""))
    parser.add_argument("--force", action="store_true",
                        help="overwrite an existing SQLite destination")
    parser.add_argument("--clean", action="store_true",
                        help="pg_restore --clean (drop objects before restore)")
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.verify_only:
            report = infra.verify_backup(args.backup)
        elif args.backup.endswith(".dump") or args.database_url.startswith(
                ("postgresql://", "postgres://")):
            if not args.database_url:
                parser.error("DATABASE_URL (or --database-url) is required "
                             "for a PostgreSQL restore")
            report = infra.restore_postgres(args.backup, args.database_url,
                                            clean=args.clean)
        else:
            report = infra.restore_sqlite(args.backup, args.dest,
                                          overwrite=args.force)
    except infra.InfraError as exc:
        print(f"restore failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
