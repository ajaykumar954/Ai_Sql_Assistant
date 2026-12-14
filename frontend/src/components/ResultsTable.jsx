import { useMemo, useState } from "react";
import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight, Search } from "lucide-react";
import { formatCell } from "../utils/format";

function compare(a, b) {
  if (a === b) return 0;
  if (a === null || a === undefined) return 1;
  if (b === null || b === undefined) return -1;
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b), undefined, { numeric: true });
}

/** Sortable, filterable, client-paginated table. Cells are rendered as text (never as HTML). */
export default function ResultsTable({ columns, rows, pageSize = 10 }) {
  const [page, setPage] = useState(0);
  const [sort, setSort] = useState(null); // {index, dir}
  const [size, setSize] = useState(pageSize);
  const [filterText, setFilterText] = useState("");

  const filtered = useMemo(() => {
    const q = filterText.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter((r) => r.some((cell) => cell !== null && cell !== undefined && String(cell).toLowerCase().includes(q)));
  }, [rows, filterText]);

  const sorted = useMemo(() => {
    if (!sort) return filtered;
    const copy = [...filtered];
    copy.sort((r1, r2) => compare(r1[sort.index], r2[sort.index]) * (sort.dir === "asc" ? 1 : -1));
    return copy;
  }, [filtered, sort]);

  const pages = Math.max(1, Math.ceil(sorted.length / size));
  const current = Math.min(page, pages - 1);
  const startIdx = current * size;
  const visible = sorted.slice(startIdx, startIdx + size);

  const toggleSort = (index) => {
    setPage(0);
    setSort((s) => (!s || s.index !== index ? { index, dir: "asc" } : s.dir === "asc" ? { index, dir: "desc" } : null));
  };

  if (!columns.length) return <div className="muted">The query returned no columns.</div>;

  return (
    <div>
      {rows.length > 5 && (
        <div className="row" style={{ marginBottom: 8 }}>
          <div style={{ position: "relative", maxWidth: 280, flex: 1 }}>
            <Search size={13} style={{ position: "absolute", left: 9, top: 10, color: "var(--muted)" }} />
            <input
              style={{ paddingLeft: 28, paddingTop: 5, paddingBottom: 5, fontSize: 12 }}
              placeholder="Filter rows…"
              value={filterText}
              onChange={(e) => { setFilterText(e.target.value); setPage(0); }}
              aria-label="Filter table rows"
            />
          </div>
          {filterText && <span className="small muted">{sorted.length} of {rows.length} matching</span>}
        </div>
      )}
      <div className="table-wrap">
        <table className="data">
          <thead>
            <tr>
              {columns.map((c, i) => (
                <th key={i} className="sortable" onClick={() => toggleSort(i)} title="Click to sort">
                  {c} {sort?.index === i ? (sort.dir === "asc" ? "▲" : "▼") : ""}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {visible.length === 0 && (
              <tr><td colSpan={columns.length} className="muted" style={{ textAlign: "center", padding: 18 }}>No rows returned.</td></tr>
            )}
            {visible.map((row, r) => (
              <tr key={r}>
                {row.map((cell, c) => {
                  const text = formatCell(cell);
                  return <td key={c}>{text === null ? <span className="null">NULL</span> : text}</td>;
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="pager">
        <span>
          {sorted.length === 0 ? "0 rows" : `Showing ${startIdx + 1}–${Math.min(startIdx + size, sorted.length)} of ${sorted.length}`}
        </span>
        <select value={size} onChange={(e) => { setSize(Number(e.target.value)); setPage(0); }} style={{ width: "auto", padding: "3px 6px" }} aria-label="Rows per page">
          {[10, 25, 50, 100].map((n) => <option key={n} value={n}>{n} / page</option>)}
        </select>
        <button className="btn sm icon" disabled={current === 0} onClick={() => setPage(0)} aria-label="First page"><ChevronsLeft size={14} /></button>
        <button className="btn sm icon" disabled={current === 0} onClick={() => setPage(current - 1)} aria-label="Previous page"><ChevronLeft size={14} /></button>
        <span>{current + 1} / {pages}</span>
        <button className="btn sm icon" disabled={current >= pages - 1} onClick={() => setPage(current + 1)} aria-label="Next page"><ChevronRight size={14} /></button>
        <button className="btn sm icon" disabled={current >= pages - 1} onClick={() => setPage(pages - 1)} aria-label="Last page"><ChevronsRight size={14} /></button>
      </div>
    </div>
  );
}
