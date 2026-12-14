import { useEffect, useState } from "react";
import { CheckCircle2, Plug, Shield, Unplug } from "lucide-react";
import { api } from "../services/api";
import { useApp } from "../context/AppContext";
import { useTheme } from "../context/ThemeContext";
import { useAsync } from "../hooks/useAsync";
import { Banner, ErrorBanner, Spinner } from "../components/Feedback";
import { formatDate } from "../utils/format";

const EMPTY = { host: "localhost", port: 3306, username: "", password: "", database: "company_db" };
const EMPTY_WRITE = { username: "", password: "" };

export default function SettingsPage() {
  const { status, setStatus, refreshStatus, health, refreshHealth, prefs, setPrefs } = useApp();
  const { theme, setTheme } = useTheme();
  const [form, setForm] = useState(EMPTY);
  const [writeForm, setWriteForm] = useState(EMPTY_WRITE);
  const [models, setModels] = useState(null);
  const [chosenModel, setChosenModel] = useState("");
  const [testResult, setTestResult] = useState(null);
  const [modelNote, setModelNote] = useState(null);
  const [roleNote, setRoleNote] = useState(null);

  const body = () => ({ host: form.host, port: Number(form.port), username: form.username, password: form.password, database: form.database });
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }));

  const test = useAsync(async () => { setTestResult(null); setTestResult(await api.testConnection(body())); });
  const connect = useAsync(async () => {
    setTestResult(null);
    const s = await api.connect(body());
    setStatus(s);
    setForm((f) => ({ ...f, password: "" })); // the password is never kept in the page after use
    refreshHealth();
  });
  const disconnect = useAsync(async () => { setStatus(await api.disconnect()); });
  const connectWrite = useAsync(async () => {
    const s = await api.connectWrite({ username: writeForm.username, password: writeForm.password });
    setStatus(s);
    setWriteForm((f) => ({ ...f, password: "" }));
  });
  const disconnectWrite = useAsync(async () => { setStatus(await api.disconnectWrite()); });
  const changeRole = useAsync(async (role) => {
    const s = await api.setRole(role);
    setStatus(s);
    setRoleNote(`Active permission role updated to '${s.role}'.`);
    await loadModels.run();
  });

  const loadModels = useAsync(async () => { const m = await api.models(); setModels(m); setChosenModel(m.llm.configured_model); });
  const applyModel = useAsync(async () => {
    await api.selectModel(chosenModel);
    setModelNote(`Model set to ${chosenModel} for this server session. Set OLLAMA_MODEL in .env to make it permanent.`);
    await loadModels.run();
    refreshHealth();
  });

  useEffect(() => { loadModels.run(); refreshStatus(); }, [loadModels.run, refreshStatus]);

  const llm = models?.llm;
  const installed = llm?.installed_models || [];
  const options = Array.from(new Set([llm?.configured_model, ...installed, "qwen2.5-coder:7b", "qwen2.5-coder:3b", "llama3.2:3b"].filter(Boolean)));
  const cache = models?.embedding?.cache;

  return (
    <div className="stack">
      <div className="page-head"><div><h1>Settings</h1><p>Database connections, role-based access, language model, and RAG settings.</p></div></div>

      <div className="card">
        <div className="row between"><h2>Primary (Read-Only) Database Connection</h2>{status.connected ? <span className="badge ok">Connected</span> : <span className="badge warn">Not connected</span>}</div>
        {status.connected && (
          <div className="stack" style={{ marginBottom: 12 }}>
            <div className="small muted">{status.username}@{status.host}:{status.port}/{status.database} · MySQL {status.server_version} · since {formatDate(status.connected_at)}</div>
            {status.warnings?.map((w, i) => <Banner key={i} kind="warn">{w}</Banner>)}
            {status.indexing && <Banner kind={status.indexing.status === "failed" ? "warn" : "ok"}>Schema indexing: <strong>{status.indexing.status}</strong>{status.indexing.error ? ` (${status.indexing.error})` : ` · ${status.indexing.documents_total} documents`}</Banner>}
          </div>
        )}
        <form onSubmit={(e) => { e.preventDefault(); connect.run(); }} autoComplete="off">
          <div className="grid cols-3">
            <div className="field"><label htmlFor="h">Host</label><input id="h" value={form.host} onChange={set("host")} required /></div>
            <div className="field"><label htmlFor="p">Port</label><input id="p" type="number" min="1" max="65535" value={form.port} onChange={set("port")} required /></div>
            <div className="field"><label htmlFor="d">Database</label><input id="d" value={form.database} onChange={set("database")} required /></div>
            <div className="field"><label htmlFor="u">Username (use a SELECT-only account)</label><input id="u" value={form.username} onChange={set("username")} required autoComplete="off" /></div>
            <div className="field"><label htmlFor="pw">Password</label><input id="pw" type="password" value={form.password} onChange={set("password")} autoComplete="new-password" /></div>
          </div>
          <div className="row">
            <button type="button" className="btn" onClick={() => test.run()} disabled={test.loading || connect.loading || !form.username}>{test.loading ? <Spinner /> : <CheckCircle2 size={14} />} Test connection</button>
            <button type="submit" className="btn primary" disabled={connect.loading || test.loading || !form.username}>{connect.loading ? <Spinner label="Connecting & indexing…" /> : <><Plug size={14} /> Connect</>}</button>
            <button type="button" className="btn" onClick={() => disconnect.run()} disabled={!status.connected || disconnect.loading}><Unplug size={14} /> Disconnect</button>
          </div>
        </form>
        <div style={{ marginTop: 12 }}>
          <ErrorBanner error={test.error || connect.error || disconnect.error} />
          {testResult && <Banner kind="ok">{testResult.message} MySQL {testResult.server_version} · {testResult.latency_ms} ms</Banner>}
          {testResult?.warnings?.map((w, i) => <Banner key={i} kind="warn">{w}</Banner>)}
        </div>
        <p className="small muted">Credentials are sent once to the backend, held in server memory only, and never returned by any API response.</p>
      </div>

      <div className="card">
        <div className="row between">
          <h2><Shield size={16} style={{ verticalAlign: "text-bottom" }} /> Modification Account &amp; Role Permissions</h2>
          <span className={`badge ${status.has_write_account ? "ok" : "info"}`}>
            {status.has_write_account ? `Write account: ${status.write_username}` : "No separate write account"}
          </span>
        </div>
        <div className="field" style={{ maxWidth: 360 }}>
          <label htmlFor="role">Active Permission Role</label>
          <select id="role" value={status.role || "readonly"} onChange={(e) => changeRole.run(e.target.value)} disabled={changeRole.loading}>
            <option value="readonly">readonly — SELECT / WITH / UNION only</option>
            <option value="editor">editor — adds confirmed INSERT / UPDATE / DELETE</option>
            <option value="admin">admin — adds confirmed CREATE / ALTER / DROP / TRUNCATE</option>
          </select>
        </div>
        {roleNote && <div className="small muted" style={{ marginBottom: 10 }}>{roleNote}</div>}
        <form onSubmit={(e) => { e.preventDefault(); connectWrite.run(); }} autoComplete="off">
          <div className="grid cols-2">
            <div className="field"><label htmlFor="wu">Write Account Username (optional, e.g. sql_assistant_rw)</label><input id="wu" value={writeForm.username} onChange={(e) => setWriteForm((f) => ({ ...f, username: e.target.value }))} autoComplete="off" /></div>
            <div className="field"><label htmlFor="wpw">Write Account Password</label><input id="wpw" type="password" value={writeForm.password} onChange={(e) => setWriteForm((f) => ({ ...f, password: e.target.value }))} autoComplete="new-password" /></div>
          </div>
          <div className="row">
            <button type="submit" className="btn" disabled={!status.connected || connectWrite.loading || !writeForm.username}>{connectWrite.loading ? <Spinner /> : <Plug size={14} />} Connect write account</button>
            <button type="button" className="btn" onClick={() => disconnectWrite.run()} disabled={!status.has_write_account || disconnectWrite.loading}><Unplug size={14} /> Disconnect write account</button>
          </div>
        </form>
        <div style={{ marginTop: 10 }}>
          <ErrorBanner error={changeRole.error || connectWrite.error || disconnectWrite.error} />
          {status.write_warnings?.map((w, i) => <Banner key={i} kind="warn">{w}</Banner>)}
        </div>
        <p className="small muted">Read queries always use the primary read-only connection. Confirmed INSERT/UPDATE/DELETE/CREATE/ALTER queries use the separate write account (see <code>database/create_write_user.sql</code>).</p>
      </div>

      <div className="card">
        <h2>Language model (Ollama)</h2>
        <ErrorBanner error={loadModels.error || applyModel.error} />
        {llm && !llm.available && <Banner kind="warn">{llm.message}</Banner>}
        {llm?.available && !llm.model_installed && <Banner kind="warn">{llm.message}</Banner>}
        {llm?.available && llm.model_installed && <Banner kind="ok">Ollama is running and <strong>{llm.configured_model}</strong> is installed.</Banner>}
        <div className="row" style={{ alignItems: "flex-end", marginTop: 10 }}>
          <div style={{ minWidth: 260 }}>
            <label htmlFor="model">Model</label>
            <select id="model" value={chosenModel} onChange={(e) => setChosenModel(e.target.value)}>
              {options.map((m) => <option key={m} value={m}>{m}{installed.includes(m) ? " (installed)" : ""}</option>)}
            </select>
          </div>
          <button className="btn" onClick={() => applyModel.run()} disabled={applyModel.loading || !chosenModel || chosenModel === llm?.configured_model}>Apply</button>
        </div>
        {modelNote && <div className="small muted" style={{ marginTop: 8 }}>{modelNote}</div>}
        <div className="small muted" style={{ marginTop: 8 }}>On machines with limited memory use <code>qwen2.5-coder:3b</code> or <code>llama3.2:3b</code>.</div>
      </div>

      <div className="card">
        <h2>Embeddings &amp; retrieval</h2>
        {models ? (
          <div className="small">
            <div>Model: <strong>{models.embedding.model}</strong> ({models.embedding.device}) · {models.embedding.loaded ? "loaded" : "loads on first use"}</div>
            {cache && <div>Embedding cache: {cache.size}/{cache.maxsize} entries · hits {cache.hits} · hit rate {Math.round((cache.hit_rate || 0) * 100)}%</div>}
            <div>Schema top-k: {models.retrieval.schema_top_k} · Docs top-k: {models.retrieval.docs_top_k} · Hybrid alpha: {models.retrieval.hybrid_alpha} · Reranking: {models.retrieval.reranking ? "on" : "off"}</div>
            <div>Limits: {models.limits.max_rows} rows · SQL timeout {models.limits.query_timeout_seconds}s · Request timeout {models.limits.request_timeout_seconds}s</div>
          </div>
        ) : <Spinner />}
        <div className="small muted" style={{ marginTop: 6 }}>These defaults are set in the backend <code>.env</code> file.</div>
      </div>

      <div className="card">
        <h2>Preferences</h2>
        <div className="grid cols-2">
          <div className="field">
            <label htmlFor="theme">Theme</label>
            <select id="theme" value={theme} onChange={(e) => setTheme(e.target.value)}><option value="system">System</option><option value="light">Light</option><option value="dark">Dark</option></select>
          </div>
          <div className="field">
            <label htmlFor="ps">Default rows per table page</label>
            <select id="ps" value={prefs.pageSize} onChange={(e) => setPrefs({ pageSize: Number(e.target.value) })}>{[10, 25, 50, 100].map((n) => <option key={n} value={n}>{n}</option>)}</select>
          </div>
        </div>
        <label className="check"><input type="checkbox" checked={prefs.autoExecute} onChange={(e) => setPrefs({ autoExecute: e.target.checked })} /> Run generated read-only SELECT queries automatically (mutations always require confirmation)</label>
        <label className="check" style={{ marginTop: 8 }}><input type="checkbox" checked={prefs.showSources} onChange={(e) => setPrefs({ showSources: e.target.checked })} /> Show retrieved context under chat answers</label>
      </div>
      {health && <div className="small muted">Backend {health.version} · status {health.status}</div>}
    </div>
  );
}
