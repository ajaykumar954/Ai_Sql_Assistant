"""CSV export with spreadsheet formula-injection protection and safe filenames."""
from __future__ import annotations

import datetime as dt
from typing import Any, List, Sequence

import pandas as pd

from app.core.exceptions import BadRequestError
from app.core.security import sanitize_filename

_FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r", "\n")


def neutralize_cell(value: Any) -> Any:
    """Prefix text cells that a spreadsheet could interpret as a formula (OWASP CSV injection)."""
    if isinstance(value, str) and value:
        first = value.lstrip(" ")[:1]
        if value[0] in _FORMULA_TRIGGERS or first in _FORMULA_TRIGGERS:
            return "'" + value
    return value


def build_csv(columns: Sequence[str], rows: Sequence[Sequence[Any]], max_rows: int = 100000) -> bytes:
    if not columns:
        raise BadRequestError("No columns to export.")
    if len(rows) > max_rows:
        raise BadRequestError(f"Too many rows to export (limit {max_rows}).")
    width = len(columns)
    safe_rows: List[List[Any]] = []
    for row in rows:
        if len(row) != width:
            raise BadRequestError("Every row must have the same number of cells as there are columns.")
        safe_rows.append([neutralize_cell(c) for c in row])
    header = [str(neutralize_cell(str(c))) for c in columns]
    frame = pd.DataFrame(safe_rows, columns=header, dtype=object)
    text = frame.to_csv(index=False, lineterminator="\r\n")
    return text.encode("utf-8-sig")  # BOM so Excel detects UTF-8


def safe_download_name(name: str | None, extension: str = "csv") -> str:
    base = sanitize_filename(name or "", default="query_results")
    stem = base.rsplit(".", 1)[0] if "." in base else base
    stem = stem or "query_results"
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{stem}_{stamp}.{extension}"
