import { ShieldAlert, Check, X } from "lucide-react";
import { highlightSql } from "../utils/sqlHighlight";
import { Spinner } from "./Feedback";

/** Explicit user confirmation panel required before executing INSERT/UPDATE/DELETE/CREATE/ALTER/DROP. */
export default function SqlConfirmationPanel({
  sql,
  statementType,
  riskLevel = "medium",
  tables = [],
  warnings = [],
  explanationSteps = [],
  executing = false,
  onConfirm,
  onCancel,
}) {
  const isHigh = riskLevel === "high";
  return (
    <div className={`confirm-panel ${isHigh ? "high" : "medium"}`} role="region" aria-label="SQL execution confirmation">
      <div className="row between">
        <div className="row">
          <ShieldAlert size={18} />
          <strong>Confirmation required before {statementType || "modification"}</strong>
          <span className={`badge ${isHigh ? "err" : "warn"}`}>{isHigh ? "High risk" : "Modifies data/schema"}</span>
        </div>
        {tables.length > 0 && <span className="small muted">Target: {tables.join(", ")}</span>}
      </div>

      {warnings.length > 0 && (
        <ul className="small" style={{ margin: "6px 0 0", paddingLeft: 18 }}>
          {warnings.map((w, i) => <li key={i}>{w}</li>)}
        </ul>
      )}

      <div className="code mono" style={{ marginTop: 8 }}>
        <pre>{highlightSql(sql)}</pre>
      </div>

      {explanationSteps.length > 0 && (
        <ul className="small muted" style={{ margin: "6px 0 0", paddingLeft: 18 }}>
          {explanationSteps.map((s, i) => <li key={i}>{s}</li>)}
        </ul>
      )}

      <div className="row" style={{ marginTop: 10 }}>
        <button className="btn primary" onClick={onConfirm} disabled={executing}>
          {executing ? <Spinner label="Executing…" /> : <><Check size={14} /> Confirm &amp; Execute {statementType || "SQL"}</>}
        </button>
        {onCancel && (
          <button className="btn" onClick={onCancel} disabled={executing}>
            <X size={14} /> Cancel
          </button>
        )}
      </div>
    </div>
  );
}
