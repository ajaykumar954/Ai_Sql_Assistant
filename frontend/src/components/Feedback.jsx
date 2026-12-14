import { AlertTriangle, CheckCircle2, Inbox, Info, XCircle } from "lucide-react";

const ERROR_HINTS = {
  database_not_connected: "Go to Settings and connect to a MySQL database first.",
  llm_unavailable: "Make sure Ollama is running locally (ollama serve) and the selected model is pulled.",
  permission_denied: "Switch to an authorized role and connect a write-enabled database account in Settings.",
  confirmation_required: "Review the SQL statement and explicitly confirm before executing write or schema changes.",
  query_timeout: "Try filtering with WHERE, adding LIMIT, or increasing QUERY_TIMEOUT_SECONDS.",
  sql_validation_failed: "Review the SQL syntax, table/column names, and permitted operations for your current role.",
};

export function Spinner({ label }) {
  return (
    <span className="row" style={{ gap: 8 }}>
      <span className="spinner" role="status" aria-label="Loading" />
      {label && <span className="muted">{label}</span>}
    </span>
  );
}

export function ErrorBanner({ error, title }) {
  if (!error) return null;
  const details = Array.isArray(error.details) ? error.details : Array.isArray(error.details?.errors) ? error.details.errors : [];
  const hint = error.code ? ERROR_HINTS[error.code] : null;
  return (
    <div className="banner err" role="alert">
      <XCircle size={16} style={{ flexShrink: 0, marginTop: 2 }} />
      <div>
        <strong>{title || error.message || String(error)}</strong>
        {title && <div>{error.message}</div>}
        {hint && <div className="small" style={{ marginTop: 4, opacity: 0.9 }}>{hint}</div>}
        {details.length > 0 && (
          <ul>{details.map((d, i) => <li key={i}>{typeof d === "string" ? d : `${d.field ? d.field + ": " : ""}${d.message}`}</li>)}</ul>
        )}
      </div>
    </div>
  );
}

export function Banner({ kind = "info", children }) {
  const Icon = kind === "ok" ? CheckCircle2 : kind === "warn" ? AlertTriangle : Info;
  return (
    <div className={`banner ${kind}`}>
      <Icon size={16} style={{ flexShrink: 0, marginTop: 2 }} />
      <div>{children}</div>
    </div>
  );
}

export function Empty({ icon: Icon = Inbox, children }) {
  return (
    <div className="empty">
      <Icon size={30} />
      <div>{children}</div>
    </div>
  );
}

export function SkeletonRows({ rows = 3 }) {
  return (
    <div className="stack">
      {Array.from({ length: rows }).map((_, i) => <div className="skeleton" key={i} style={{ width: `${90 - i * 12}%` }} />)}
    </div>
  );
}

export function StatCard({ icon: Icon, label, value, hint }) {
  return (
    <div className="card stat">
      <div className="stat-icon"><Icon size={20} /></div>
      <div>
        <div className="stat-value">{value}</div>
        <div className="stat-label">{label}</div>
        {hint && <div className="small muted">{hint}</div>}
      </div>
    </div>
  );
}

export function StatusBadge({ status }) {
  const kind = status === "success" ? "ok" : status === "generated" ? "info" : status === "failed" || status === "rejected" ? "err" : "";
  return <span className={`badge ${kind}`}>{status}</span>;
}
