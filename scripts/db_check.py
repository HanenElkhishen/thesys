#!/usr/bin/env python3
"""فحص الاتصال بـ PostgreSQL المحلي + تهيئة الجداول (idempotent).

Usage:
    python scripts/db_check.py           # فحص الاتصال فقط
    python scripts/db_check.py --init    # فحص + إنشاء/تحديث الجداول
DATABASE_URL from environment or .env; default localhost:5432/thesys.
كلمة السر لا تُطبع أبدًا.
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_URL = "postgresql://thesys_user@localhost:5432/thesys"


def load_env():
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())


def main(argv=None):
    parser = argparse.ArgumentParser(description="فحص اتصال PostgreSQL")
    parser.add_argument("--init", action="store_true",
                        help="إنشاء/تحديث جداول النظام (آمن للتكرار)")
    args = parser.parse_args(argv)
    load_env()
    url = os.getenv("DATABASE_URL", DEFAULT_URL)
    try:
        import psycopg
    except ImportError:
        print("مكتبة psycopg مش مثبّتة. شغّل: pip install -r requirements.txt")
        return 2
    try:
        with psycopg.connect(url, connect_timeout=5) as conn:
            version = conn.execute("SELECT version()").fetchone()[0]
            db = conn.execute("SELECT current_database()").fetchone()[0]
            print(f"الاتصال ناجح بقاعدة البيانات: {db}")
            print(version.split(",")[0])
            if args.init:
                ddl = (ROOT / "migrations" / "postgres" / "001_init.sql").read_text(
                    encoding="utf-8")
                conn.execute(ddl)
                conn.commit()
                tables = conn.execute(
                    "SELECT count(*) FROM information_schema.tables "
                    "WHERE table_schema='public'").fetchone()[0]
                print(f"تمت تهيئة الجداول. عدد الجداول الآن: {tables}")
    except Exception as error:
        text = str(error).lower()
        if "password" in text or "authentication" in text:
            print("كلمة السر أو اسم المستخدم غلط. راجع DATABASE_URL في ملف .env.")
        elif "does not exist" in text:
            print("قاعدة البيانات thesys مش موجودة. أنشئها أولًا (شوف قسم PostgreSQL في README).")
        elif "connection refused" in text or "could not connect" in text or "timeout" in text:
            print("PostgreSQL مش شغال أو المنفذ غلط. تأكد إن الخدمة شغالة على localhost:5432.")
        else:
            print(f"تعذر الاتصال بقاعدة البيانات: {type(error).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
