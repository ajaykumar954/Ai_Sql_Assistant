import { useCallback, useEffect, useState } from "react";
import { History as HistoryIcon, Play, Search, Trash2 } from "lucide-react";
import { api, executeAll } from "../services/api";
import { useAsync } from "../hooks/useAsync";
import { useApp } from "../context/AppContext";
import { Empty, ErrorBanner, SkeletonRows, Spinner, StatusBadge } from "../components/Feedback";
import ResultView from "../components/ResultView";
import SqlBlock from "../components/SqlBlock";
import { formatDate, formatDuration } from "../utils/format";

const PAGE = 25;

export default function HistoryPage() {
  const { status } = useApp();
  const [query, setQuery] = useState("");
  const [debounced, setDebounced] = useState("");
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [expanded, setExpanded] = useState(null);
  const [rerunId, setRerunId] = useState(null);
  const [rerunResult, setRerunResult] = useState(null);

  useEffect(() => {
    const t = setTimeout(() => { setDebounced(query.trim()); setOffset(0); }, 300);
    return () => clearTimeout(t);
  }, [query]);

  const load = useCallback(async () => {
    try {
      setData(await api.history({ q: debounced || undefined, limit: PAGE, offset }));
      setError(null);
    } catch (e) { setError(e); }
  }, [debounced, offset]);
  useEffect(() => { load(); }, [load]);

  const rerun = useAsync(async (item) => {
    setRerunId(item.id);
    setRerunResult(null);
    // The backend validates the stored SQL again before executing it.
    const result = await executeAll({ sql: item.sql_text, question: item.question || undefined });
    setRerunResult({ id: item.id, result });
    load();
  });
  const remove = useAsync(async (id) => { await api.historyDelete(id); await load(); });
  const clear = useAsync(async () => {
    if (!window.confirm("Delete the entire query history?")) return;
    await api.historyClear();
    setRerunResult(null);
    await load();
  });

  return (
    <div className="stack">
      <div className="page-head">
        <div><h1>Query History</h1><p>{data ? `${data.total} entr${data.total === 1 ? "y" : "ies"}` : "Previously generated and executed queries"}</p></div>
        <button className="btn danger" onClick={() => clear.run()} disabled={clear.loading || !data?.total}><Trash2 size={14} /> Clear history</button>
      </div>
      <ErrorBanner error={error || rerun.error || remove.error || clear.error} />
      <div className="card">
        <div className="field" style={{ position: "relative" }}>
          <Search size={14} style={{ position: "absolute", left: 10, top: 11 }} />
          <input style={{ paddingLeft: 30 }} placeholder="Search questions, SQL or status" value={query} onChange={(e) => setQuery(e.target.value)} />
        </div>
        {data === null && !error ? <SkeletonRows rows={4} /> : data && data.items.length === 0 ? <Empty icon={HistoryIcon}>{debounced ? "No matching history." : "Nothing here yet."}</Empty> : data && (
          <>
            <div className="table-wrap" style={{ maxHeight: "none" }}>
              <table className="data">
                <thead><tr><th>Time</th><th>Question</th><th>SQL</th><th>Op / Role</th><th>Status</th><th>Duration</th><th>Rows</th><th /></tr></thead>
                <tbody>
                  {data.items.map((h) => (
                    <tr key={h.id}>
                      <td className="nowrap">{formatDate(h.created_at)}</td>
                      <td>{h.question || <span className="muted">(manual SQL)</span>}</td>
                      <td style={{ maxWidth: 360 }}>
                        <button className="btn sm" onClick={() => setExpanded(expanded === h.id ? null : h.id)}>{expanded === h.id ? "Hide" : "Show"} SQL</button>
                        {expanded === h.id && <div style={{ marginTop: 6 }}><SqlBlock sql={h.sql_text} filename={`query_${h.id}`} /></div>}
                        {h.error && <div className="small" style={{ color: "var(--err)", marginTop: 4 }}>{h.error}</div>}
                      </td>
                      <td className="nowrap">
                        <span className="badge">{h.statement_type || h.operation_category || "SELECT"}</span>
                        {h.confirmed && <span className="badge ok" style={{ marginLeft: 4 }}>confirmed</span>}
                        {h.user_role && <div className="small muted">{h.user_role}{h.db_user ? ` (${h.db_user})` : ""}</div>}
                      </td>
                      <td><StatusBadge status={h.status} /></td>
                      <td>{formatDuration(h.duration_ms)}</td>
                      <td>{h.affected_rows ?? h.row_count ?? "-"}</td>
                      <td className="nowrap">
                        <button className="btn sm" onClick={() => rerun.run(h)} disabled={rerun.loading || !status.connected || (h.operation_category && h.operation_category !== "read")} title={!status.connected ? "Connect a database first" : (h.operation_category && h.operation_category !== "read") ? "Re-run mutating queries via Playground with confirmation" : "Validate and run again"}>
                          {rerun.loading && rerunId === h.id ? <Spinner /> : <Play size={13} />} Rerun
                        </button>{" "}
                        <button className="btn sm icon danger" onClick={() => remove.run(h.id)} aria-label="Delete entry"><Trash2 size={13} /></button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="pager">
              <button className="btn sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
              <span>{offset + 1}-{Math.min(offset + PAGE, data.total)} of {data.total}</span>
              <button className="btn sm" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Next</button>
            </div>
          </>
        )}
      </div>
      {rerunResult && <div className="card"><h2>Rerun result (entry #{rerunResult.id})</h2><ResultView result={rerunResult.result} title={`history_${rerunResult.id}`} /></div>}
    </div>
  );
}
