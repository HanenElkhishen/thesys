#!/usr/bin/env python3
"""فحص الاتصال بـ PostgreSQL المحلي + تهيئة جداول النظام (idempotent).

Usage:
    python scripts/db_check.py           # فحص الاتصال والجداول فقط
    python scripts/db_check.py --init    # فحص + إنشاء/تحديث كل جداول النظام
DATABASE_URL from environment or .env; default localhost:5432/thesys.
كلمة السر لا تُطبع أبدًا (الرابط يظهر منقّحًا).
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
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
    parser.add_argument("--database-url", default=None,
                        help="رابط PostgreSQL (افتراضيًا DATABASE_URL)")
    args = parser.parse_args(argv)
    load_env()
    url = args.database_url or os.getenv("DATABASE_URL", DEFAULT_URL)
    try:
        import psycopg  # noqa: F401
    except ImportError:
        print("مكتبة psycopg مش مثبّتة. شغّل: pip install -r requirements.txt")
        return 2
    from store import RUNTIME_TABLES, Store, redact_database_url
    print(f"قاعدة البيانات: {redact_database_url(url)}")
    try:
        if args.init:
            # Store(url) creates every runtime table + seeds RBAC.
            store = Store(url)
            conn = store.connection
            print("تمت تهيئة جداول النظام (آمن للتكرار).")
        else:
            import psycopg
            raw = psycopg.connect(url, connect_timeout=5)
            from store import PostgresConnection
            conn = PostgresConnection.wrap(raw, url)
        version = conn.execute("SELECT version()").fetchone()[0]
        db = conn.execute("SELECT current_database()").fetchone()[0]
        print(f"الاتصال ناجح بقاعدة البيانات: {db}")
        print(version.split(",")[0])
        existing = {r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = current_schema()")}
        missing = [t for t in RUNTIME_TABLES if t not in existing]
        print(f"جداول النظام الموجودة: "
              f"{len(RUNTIME_TABLES) - len(missing)}/{len(RUNTIME_TABLES)}")
        if missing:
            print("جداول ناقصة: " + ", ".join(missing))
            print("شغّل: python scripts/db_check.py --init")
            return 1
        roles = {r[0] for r in conn.execute("SELECT name FROM roles")}
        print("الأدوار المهيأة: " + ", ".join(sorted(roles)))
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if users == 0:
            print("لسه ما فيش مستخدمين: افتح صفحة تسجيل الدخول وأنشئ "
                  "حساب المدير الأول (bootstrap).")
        else:
            print(f"عدد المستخدمين: {users}")
        conn.close()
    except Exception as error:
        text = str(error).lower()
        if "password" in text or "authentication" in text:
            print("كلمة السر أو اسم المستخدم غلط. راجع DATABASE_URL في ملف .env.")
        elif "does not exist" in text:
            print("قاعدة البيانات thesys مش موجودة. أنشئها أولًا (شوف قسم PostgreSQL في README).")
        elif "connection refused" in text or "could not connect" in text \
                or "timeout" in text or "could not translate" in text:
            print("PostgreSQL مش شغال أو المنفذ غلط. تأكد إن الخدمة شغالة على localhost:5432.")
        else:
            print(f"تعذر الاتصال بقاعدة البيانات: {type(error).__name__}: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
