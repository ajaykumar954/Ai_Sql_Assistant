"""Regenerates expected_results.json/.md by running every expected_sql on a SQLite copy of the sample data.

    python evaluation/expected_results.py

Uses only the standard library. Output is documentation of the *expected* answers, not a measurement of the assistant.
"""
import json
import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ddl = re.search(r'DDL = """(.*?)"""', (ROOT / "backend/tests/sqlite_fixture.py").read_text(), re.S).group(1)
data = re.sub(r"^\s*(--.*|USE\s+\w+;)\s*$", "", (ROOT / "database/sample_data.sql").read_text(), flags=re.M)
con = sqlite3.connect(":memory:")
con.executescript(ddl)
con.executescript(data)
results = []
for q in json.loads((ROOT / "evaluation/questions.json").read_text()):
    if not q["expected_sql"]:
        results.append({"id": q["id"], "question": q["question"], "expect_clarification": True})
        continue
    cur = con.execute(q["expected_sql"])
    cols = [d[0] for d in cur.description]
    rows = [[round(c, 2) if isinstance(c, float) else c for c in r] for r in cur.fetchall()]
    results.append({"id": q["id"], "question": q["question"], "expected_sql": q["expected_sql"], "columns": cols, "row_count": len(rows), "first_rows": rows[:5]})
(ROOT / "evaluation/expected_results.json").write_text(json.dumps({"source": "SQLite copy of database/sample_data.sql", "results": results}, indent=2))
print(f"{sum('row_count' in r for r in results)} expected queries executed")
