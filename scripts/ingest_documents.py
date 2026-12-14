"""Ingest the documents/ folder (and optionally the connected database's schema) into ChromaDB.

Usage:
  python scripts/ingest_documents.py                 # documents only
  python scripts/ingest_documents.py --with-schema   # also index schema using DB_* from .env
Re-running is safe: chunks that are already stored are skipped.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from pydantic import SecretStr  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.core.logging import setup_logging  # noqa: E402
from app.dependencies import Container  # noqa: E402
from app.schemas.database import ConnectionRequest  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--with-schema", action="store_true", help="also discover and index the database schema")
    args = ap.parse_args()
    settings = get_settings()
    setup_logging(settings.log_level)
    container = Container(settings)
    report = container.pipeline.ingest_directory()
    print(f"Documents: {report.documents}, chunks added: {report.chunks_added}, duplicates skipped: {report.chunks_skipped_duplicate}")
    if args.with_schema:
        container.connections.connect(
            ConnectionRequest(host=settings.db_host, port=settings.db_port, username=settings.db_user,
                              password=SecretStr(settings.db_password), database=settings.db_name)
        )
        status = container.db_service.after_connect()
        print(f"Schema indexing: {status.indexing.model_dump() if status.indexing else 'n/a'}")
        container.connections.disconnect()
    print("Vector store:", container.pipeline.stats())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
