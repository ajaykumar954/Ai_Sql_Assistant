"""Create company_db and load sample data using an ADMIN MySQL account (not used by the app at runtime).

Usage:
  python scripts/setup_database.py --host localhost --port 3306 --user root
Optional: --readonly-user sql_assistant_ro   (password from env READONLY_DB_PASSWORD) creates a SELECT-only account.
The admin password is read from env DB_ADMIN_PASSWORD or prompted; it is never stored.
"""
from __future__ import annotations

import argparse
import getpass
import os
import re
import sys
from pathlib import Path

import pymysql

DB_DIR = Path(__file__).resolve().parents[1] / "database"


def split_statements(sql: str) -> list[str]:
    """Split on ';' outside quotes; drops '--' comment lines."""
    statements, buf, quote = [], [], None
    for line in sql.splitlines():
        if quote is None and line.strip().startswith("--"):
            continue
        for ch in line + "\n":
            if quote:
                buf.append(ch)
                if ch == quote:
                    quote = None
            elif ch in ("'", '"', "`"):
                quote = ch
                buf.append(ch)
            elif ch == ";":
                stmt = "".join(buf).strip()
                if stmt:
                    statements.append(stmt)
                buf = []
            else:
                buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def run_file(cur, path: Path) -> int:
    count = 0
    for stmt in split_statements(path.read_text(encoding="utf-8")):
        cur.execute(stmt)
        count += 1
    return count


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=3306)
    ap.add_argument("--user", default="root")
    ap.add_argument("--readonly-user", default=None)
    args = ap.parse_args()
    password = os.environ.get("DB_ADMIN_PASSWORD") or getpass.getpass(f"MySQL password for {args.user}: ")
    try:
        conn = pymysql.connect(host=args.host, port=args.port, user=args.user, password=password, autocommit=True)
    except pymysql.MySQLError as exc:
        print(f"Could not connect: {exc.args[0] if exc.args else type(exc).__name__}", file=sys.stderr)
        return 1
    with conn.cursor() as cur:
        for name in ("schema.sql", "sample_data.sql"):
            print(f"Running {name}: {run_file(cur, DB_DIR / name)} statements")
        if args.readonly_user:
            ro_password = os.environ.get("READONLY_DB_PASSWORD")
            if not ro_password:
                print("Set READONLY_DB_PASSWORD to create the read-only user.", file=sys.stderr)
                return 1
            if not re.fullmatch(r"[A-Za-z0-9_]{1,32}", args.readonly_user):
                print("Invalid read-only user name.", file=sys.stderr)
                return 1
            cur.execute(f"CREATE USER IF NOT EXISTS '{args.readonly_user}'@'%%' IDENTIFIED BY %s", (ro_password,))
            cur.execute(f"GRANT SELECT ON company_db.* TO '{args.readonly_user}'@'%%'")
            cur.execute("FLUSH PRIVILEGES")
            print(f"Read-only user '{args.readonly_user}' ready (SELECT on company_db.*).")
        cur.execute("SELECT (SELECT COUNT(*) FROM company_db.employees), (SELECT COUNT(*) FROM company_db.departments),"
                    " (SELECT COUNT(*) FROM company_db.projects), (SELECT COUNT(*) FROM company_db.salaries)")
        e, d, p, s = cur.fetchone()
        print(f"Loaded: {e} employees, {d} departments, {p} projects, {s} salary records.")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
