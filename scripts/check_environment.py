"""Checks the local environment: Python, packages, MySQL, Ollama, writable storage.

Usage:  python scripts/check_environment.py
Reads connection settings from the environment / .env (DB_*, OLLAMA_*).
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

PACKAGES = [
    "fastapi", "uvicorn", "pydantic", "pydantic_settings", "sqlalchemy", "pymysql", "pandas", "sqlglot",
    "langchain_core", "langchain_community", "langchain_chroma", "langchain_huggingface", "langchain_ollama",
    "langchain_text_splitters", "sentence_transformers", "chromadb", "pypdf", "httpx", "multipart", "pytest",
]
failures = 0


def report(ok: bool, label: str, detail: str = "") -> None:
    global failures
    failures += 0 if ok else 1
    print(f"[{'OK' if ok else 'FAIL'}] {label}" + (f" - {detail}" if detail else ""))


def main() -> int:
    report(sys.version_info >= (3, 10), "Python version", sys.version.split()[0])
    for name in PACKAGES:
        try:
            module = importlib.import_module(name)
            report(True, f"package {name}", getattr(module, "__version__", ""))
        except Exception as exc:  # noqa: BLE001
            report(False, f"package {name}", f"{type(exc).__name__}: install with pip install -r backend/requirements.txt")
    try:
        from app.config import get_settings

        s = get_settings()
    except Exception as exc:  # noqa: BLE001
        report(False, "load settings", type(exc).__name__)
        return 1
    for label, path in (("chroma dir", s.chroma_dir), ("upload dir", s.upload_dir), ("history dir", s.history_db_path.parent)):
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".write_test"
            probe.write_text("x")
            probe.unlink()
            report(True, f"{label} writable", str(path))
        except OSError as exc:
            report(False, f"{label} writable", str(exc))
    # MySQL
    if s.db_user:
        try:
            import pymysql

            conn = pymysql.connect(host=s.db_host, port=s.db_port, user=s.db_user, password=s.db_password,
                                   database=s.db_name, connect_timeout=s.db_connect_timeout)
            with conn.cursor() as cur:
                cur.execute("SELECT VERSION()")
                version = cur.fetchone()[0]
                cur.execute("SHOW GRANTS FOR CURRENT_USER()")
                grants = " ".join(r[0] for r in cur.fetchall())
            conn.close()
            report(True, "MySQL connection", f"server {version}")
            risky = any(w in grants.upper() for w in ("ALL PRIVILEGES", "INSERT", "UPDATE", "DELETE", "DROP", "ALTER"))
            report(not risky, "MySQL account is read-only", "has write privileges!" if risky else "SELECT-only")
        except Exception as exc:  # noqa: BLE001
            report(False, "MySQL connection", f"{type(exc).__name__}: check DB_* in .env and that MySQL is running")
    else:
        print("[SKIP] MySQL connection - DB_USER is not set")
    # Ollama
    try:
        with urllib.request.urlopen(s.ollama_base_url.rstrip("/") + "/api/tags", timeout=3) as resp:
            models = [m["name"] for m in json.load(resp).get("models", [])]
        report(True, "Ollama reachable", s.ollama_base_url)
        wanted = {s.ollama_model, s.ollama_model + ":latest"}
        report(any(m in wanted for m in models), f"model {s.ollama_model} installed",
               "" if any(m in wanted for m in models) else f"run: ollama pull {s.ollama_model}")
    except Exception as exc:  # noqa: BLE001
        report(False, "Ollama reachable", f"{type(exc).__name__}: start it with 'ollama serve'")
    print(f"\n{failures} check(s) failed." if failures else "\nAll checks passed.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
