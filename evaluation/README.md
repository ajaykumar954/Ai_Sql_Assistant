# Evaluation

`questions.json` holds 18 natural-language questions with expected MySQL SQL for the sample `company_db`
(16 answerable questions covering SELECT/WHERE/JOIN/GROUP BY/HAVING/aggregates/subqueries/window functions/self-joins,
plus 2 that should trigger a clarification: one ambiguous, one about a table that does not exist).
The 16 expected queries were executed against a SQLite copy of the sample data; their row counts and first rows are documented in
`expected_results.md` / `expected_results.json` (regenerate with `python evaluation/expected_results.py`). They have not been run on MySQL.

## Run

```bash
# MySQL running with company_db loaded, Ollama running with the configured model, .env filled in
python evaluation/evaluate.py
python evaluation/evaluate.py --limit 5        # quick smoke run
```

The script writes `evaluation/results.json` (git-ignored) containing every generated SQL and these metrics:

| Metric | Definition |
|---|---|
| Valid SQL rate | generated SQL passed the SQLGlot validator (for questions that expect SQL) |
| Query execution success rate | validated SQL ran on MySQL without error |
| Execution accuracy | generated and expected SQL return the same rows (order-insensitive unless the expected SQL has `ORDER BY`; column names ignored) |
| Exact match accuracy | SQLGlot-normalised text equality (strict; equivalent SQL can differ textually) |
| Retrieval precision@K / recall@K | retrieved tables vs. `relevant_tables`; K = size of the retrieved table set |
| Answer relevance (proxy) | fraction of expected tables referenced by the generated SQL. A cheap proxy, not an LLM-judged score |
| Clarification accuracy | ambiguous/impossible questions answered with a clarification (or rejection) instead of executable SQL |

If Ollama or MySQL is unreachable the script aborts and prints no scores. **No results are included in this
repository; run the script on your machine to obtain real numbers.**
