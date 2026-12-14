import { useEffect, useRef, useState } from "react";
import { BookOpen, FileText, RefreshCw, Search, Trash2, Upload } from "lucide-react";
import { api } from "../services/api";
import { useAsync } from "../hooks/useAsync";
import { Banner, Empty, ErrorBanner, SkeletonRows, Spinner, StatCard } from "../components/Feedback";

const TYPE_LABEL = { schema_table: "schema table", schema_relationship: "relationship", sql_documentation: "documentation", sql_example: "examples", uploaded: "uploaded" };

export default function RagPage() {
  const [docs, setDocs] = useState(null);
  const [notice, setNotice] = useState(null);
  const [reindexDocs, setReindexDocs] = useState(false);
  const [query, setQuery] = useState("");
  const [topK, setTopK] = useState(4);
  const [docType, setDocType] = useState("");
  const [hits, setHits] = useState(null);
  const fileRef = useRef(null);

  const load = useAsync(async () => { setDocs(await api.ragDocuments()); });
  useEffect(() => { load.run(); }, [load.run]);

  const upload = useAsync(async (file) => {
    const r = await api.ragUpload(file);
    setNotice(`Ingested ${r.document_name}: ${r.chunks_added} new chunk(s), ${r.chunks_skipped_duplicate} duplicate(s) skipped.`);
    if (fileRef.current) fileRef.current.value = "";
    await load.run();
  });
  const ingest = useAsync(async () => {
    const r = await api.ragIngest({ include_documents: true, include_schema: true });
    const d = r.documents;
    setNotice(`Documents: ${d ? `${d.chunks_added} added, ${d.chunks_skipped_duplicate} already indexed` : "skipped"}. Schema: ${r.schema?.status ?? "n/a"}.`);
    await load.run();
  });
  const reindex = useAsync(async () => {
    const r = await api.ragReindex(reindexDocs);
    setNotice(`Re-index finished. Schema: ${r.schema?.status}${r.schema?.error ? ` (${r.schema.error})` : ""}${r.documents ? `; documents re-embedded: ${r.documents.chunks_added} chunks` : ""}.`);
    await load.run();
  });
  const remove = useAsync(async (name) => { await api.ragDelete(name); await load.run(); });
  const search = useAsync(async () => { setHits(await api.ragSearch({ query, top_k: Number(topK), document_type: docType || undefined })); });

  const stats = docs?.stats;
  const busy = upload.loading || ingest.loading || reindex.loading;
  return (
    <div className="stack">
      <div className="page-head"><div><h1>RAG Management</h1><p>Schema documents and SQL knowledge stored in ChromaDB.</p></div></div>
      <ErrorBanner error={load.error || upload.error || ingest.error || reindex.error || remove.error} />
      {notice && <Banner kind="ok">{notice}</Banner>}
      <div className="grid cols-3">
        <StatCard icon={FileText} label="Documents" value={stats ? stats.documents : "-"} />
        <StatCard icon={BookOpen} label="Chunks indexed" value={stats ? stats.chunks : "-"} />
        <StatCard icon={FileText} label="Chunks by type" value={stats ? Object.keys(stats.by_type).length : "-"} hint={stats ? Object.entries(stats.by_type).map(([k, v]) => `${TYPE_LABEL[k] || k}: ${v}`).join(" · ") : ""} />
      </div>

      <div className="card">
        <h2>Add knowledge</h2>
        <div className="row">
          <input ref={fileRef} type="file" accept=".txt,.pdf" style={{ maxWidth: 340 }} aria-label="Document file" />
          <button className="btn primary" disabled={busy} onClick={() => { const f = fileRef.current?.files?.[0]; if (f) upload.run(f); else setNotice("Choose a .txt or .pdf file first."); }}>
            {upload.loading ? <Spinner /> : <Upload size={14} />} Upload &amp; index
          </button>
          <button className="btn" disabled={busy} onClick={() => ingest.run()}>{ingest.loading ? <Spinner /> : <RefreshCw size={14} />} Ingest documents folder + schema</button>
        </div>
        <div className="small muted" style={{ marginTop: 6 }}>PDF and TXT only, up to the server's size limit. Chunks that are already stored are skipped, so re-ingesting never duplicates.</div>
        <div className="row" style={{ marginTop: 12 }}>
          <button className="btn" disabled={busy} onClick={() => reindex.run()}>{reindex.loading ? <Spinner /> : <RefreshCw size={14} />} Re-index schema</button>
          <label className="check"><input type="checkbox" checked={reindexDocs} onChange={(e) => setReindexDocs(e.target.checked)} /> also re-embed documents</label>
        </div>
      </div>

      <div className="card">
        <h2>Indexed documents</h2>
        {docs === null && !load.error ? <SkeletonRows /> : docs && docs.documents.length === 0 ? <Empty>No documents indexed yet.</Empty> : docs && (
          <div className="table-wrap">
            <table className="data">
              <thead><tr><th>Name</th><th>Type</th><th>Database</th><th>Chunks</th><th>Status</th><th /></tr></thead>
              <tbody>
                {docs.documents.map((d) => (
                  <tr key={`${d.document_type}-${d.document_name}-${d.database_name}`}>
                    <td>{d.document_name}</td>
                    <td><span className="badge">{TYPE_LABEL[d.document_type] || d.document_type}</span></td>
                    <td>{d.database_name}</td>
                    <td>{d.chunks}</td>
                    <td><span className="badge ok">indexed</span></td>
                    <td>{d.document_type === "uploaded" && <button className="btn sm icon danger" onClick={() => remove.run(d.document_name)} aria-label={`Delete ${d.document_name}`}><Trash2 size={13} /></button>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="card">
        <h2>Retrieval test</h2>
        <div className="row" style={{ alignItems: "flex-end" }}>
          <div className="grow"><label htmlFor="rq">Query</label><input id="rq" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="e.g. salary of employees in each department" onKeyDown={(e) => { if (e.key === "Enter" && query.trim()) search.run(); }} /></div>
          <div style={{ width: 110 }}><label htmlFor="rk">Top K</label><input id="rk" type="number" min="1" max="20" value={topK} onChange={(e) => setTopK(e.target.value)} /></div>
          <div style={{ width: 190 }}>
            <label htmlFor="rt">Type</label>
            <select id="rt" value={docType} onChange={(e) => setDocType(e.target.value)}>
              <option value="">All types</option>
              {Object.entries(TYPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </div>
          <button className="btn primary" onClick={() => search.run()} disabled={search.loading || !query.trim()}>{search.loading ? <Spinner /> : <Search size={14} />} Search</button>
        </div>
        <ErrorBanner error={search.error} />
        {hits && (
          <div className="stack" style={{ marginTop: 12 }}>
            {hits.results.length === 0 && <div className="muted">No results.</div>}
            {hits.results.map((r, i) => (
              <div className="card" key={i}>
                <div className="row between"><strong>{r.metadata.document_name}</strong><span className="badge info">{TYPE_LABEL[r.metadata.document_type] || r.metadata.document_type} · relevance {Number(r.relevance).toFixed(3)}</span></div>
                <div className="bar" style={{ margin: "6px 0" }}><div style={{ width: `${Math.max(2, Math.min(100, r.relevance * 100))}%` }} /></div>
                <pre className="mono small" style={{ whiteSpace: "pre-wrap", margin: 0 }}>{r.content}</pre>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
