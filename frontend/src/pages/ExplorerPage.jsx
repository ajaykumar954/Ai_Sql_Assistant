import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, Key, Link2, RefreshCw, Search } from "lucide-react";
import { api } from "../services/api";
import { useApp } from "../context/AppContext";
import { Banner, Empty, ErrorBanner, SkeletonRows } from "../components/Feedback";

export default function ExplorerPage() {
  const { status } = useApp();
  const [schema, setSchema] = useState(null);
  const [selected, setSelected] = useState(null);
  const [filter, setFilter] = useState("");
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async (refresh = false) => {
    setLoading(true);
    setError(null);
    try {
      const s = await api.schema(refresh);
      setSchema(s);
      setSelected((cur) => (cur && s.tables.some((t) => t.name === cur) ? cur : s.tables[0]?.name ?? null));
    } catch (e) {
      setError(e);
      setSchema(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { if (status.connected) load(false); }, [status.connected, load]);

  const table = useMemo(() => schema?.tables.find((t) => t.name === selected), [schema, selected]);
  const fkCols = useMemo(() => new Set((table?.foreign_keys || []).flatMap((f) => f.columns)), [table]);
  const visible = (schema?.tables || []).filter((t) => t.name.toLowerCase().includes(filter.toLowerCase()));

  if (!status.connected) return <div><h1>Database Explorer</h1><Banner kind="warn">No database connected. <Link to="/settings">Connect one in Settings.</Link></Banner></div>;

  return (
    <div>
      <div className="page-head">
        <div><h1>Database Explorer</h1><p>{schema ? <>Database <strong>{schema.database}</strong> · {schema.tables.length} tables · {schema.relationships.length} relationships</> : "Discovered schema"}</p></div>
        <button className="btn" onClick={() => load(true)} disabled={loading}><RefreshCw size={14} /> Refresh schema</button>
      </div>
      <ErrorBanner error={error} />
      {loading && !schema && <SkeletonRows rows={5} />}
      {schema && (
        <div className="explorer">
          <div className="card">
            <div className="field"><div className="row" style={{ position: "relative" }}><Search size={14} style={{ position: "absolute", left: 10 }} /><input style={{ paddingLeft: 30 }} placeholder="Filter tables" value={filter} onChange={(e) => setFilter(e.target.value)} /></div></div>
            <div className="table-list">
              {visible.map((t) => (
                <button key={t.name} className={`table-item ${t.name === selected ? "active" : ""}`} onClick={() => setSelected(t.name)}>
                  <span>{t.name}</span><span className="muted small">{t.columns.length} cols</span>
                </button>
              ))}
              {visible.length === 0 && <div className="muted small">No matching tables.</div>}
            </div>
          </div>
          <div className="stack">
            {table ? (
              <>
                <div className="card">
                  <h2>{table.name}</h2>
                  <div className="table-wrap">
                    <table className="data">
                      <thead><tr><th>Column</th><th>Type</th><th>Nullable</th><th>Keys</th><th>Example values</th></tr></thead>
                      <tbody>
                        {table.columns.map((c) => (
                          <tr key={c.name}>
                            <td><strong>{c.name}</strong></td>
                            <td className="mono">{c.type}</td>
                            <td>{c.nullable ? "yes" : "no"}</td>
                            <td>
                              {c.primary_key && <span className="badge info"><Key size={11} /> PK</span>}{" "}
                              {fkCols.has(c.name) && <span className="badge warn"><Link2 size={11} /> FK</span>}
                            </td>
                            <td className="small muted">{c.sample_values?.length ? c.sample_values.join(", ") : ""}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
                <div className="grid cols-2">
                  <div className="card">
                    <h3>Foreign keys</h3>
                    {table.foreign_keys.length === 0 ? <div className="muted small">None</div> : table.foreign_keys.map((f, i) => (
                      <div className="rel" key={i}>{table.name}.{f.columns.join(", ")} <ArrowRight size={13} /> {f.referred_table}.{f.referred_columns.join(", ")}</div>
                    ))}
                  </div>
                  <div className="card">
                    <h3>Indexes</h3>
                    {table.indexes.length === 0 ? <div className="muted small">None</div> : table.indexes.map((ix, i) => (
                      <div className="rel" key={i}>{ix.name} ({ix.columns.join(", ")}){ix.unique && <span className="badge info">unique</span>}</div>
                    ))}
                  </div>
                </div>
              </>
            ) : <Empty>Select a table.</Empty>}
            <div className="card">
              <h3>All table relationships</h3>
              {schema.relationships.length === 0 ? <div className="muted small">No foreign keys were discovered.</div> : schema.relationships.map((r, i) => (
                <div className="rel" key={i}>{r.from_table}.{r.from_columns.join(", ")} <ArrowRight size={13} /> {r.to_table}.{r.to_columns.join(", ")}</div>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
