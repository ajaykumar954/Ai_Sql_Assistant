import { useState } from "react";
import { Link } from "react-router-dom";
import { Gauge, HelpCircle, Play, Shield, ShieldCheck } from "lucide-react";
import { api, executeAll } from "../services/api";
import { useApp } from "../context/AppContext";
import { useAsync } from "../hooks/useAsync";
import { Banner, ErrorBanner, Spinner } from "../components/Feedback";
import ResultView from "../components/ResultView";
import SqlBlock from "../components/SqlBlock";
import SqlConfirmationPanel from "../components/SqlConfirmationPanel";
import OptimizationPanel from "../components/OptimizationPanel";

const DEFAULT_SQL = "SELECT e.employee_name, d.department_name, e.salary\nFROM employees e\nJOIN departments d ON e.department_id = d.department_id\nORDER BY e.salary DESC\nLIMIT 10;";

export default function PlaygroundPage() {
  const { status, refreshStatus } = useApp();
  const [sql, setSql] = useState(DEFAULT_SQL);
  const [validation, setValidation] = useState(null);
  const [pendingConfirm, setPendingConfirm] = useState(null);
  const [result, setResult] = useState(null);
  const [explanation, setExplanation] = useState(null);
  const [report, setReport] = useState(null);

  const validate = useAsync(async () => {
    setPendingConfirm(null);
    setValidation(await api.validate(sql));
  });
  const run = useAsync(async (confirmed = false) => {
    setResult(null);
    try {
      const res = await executeAll({ sql, confirmed });
      setPendingConfirm(null);
      setResult(res);
      refreshStatus();
    } catch (e) {
      if (e.code === "confirmation_required" && e.details?.requires_confirmation) {
        setPendingConfirm(e.details);
        return;
      }
      throw e;
    }
  });
  const explain = useAsync(async () => { setExplanation(await api.explain({ sql, use_llm: false })); });
  const optimize = useAsync(async () => { setReport(await api.optimize({ sql })); });
  const busy = validate.loading || run.loading || explain.loading || optimize.loading;
  const error = run.error || validate.error || explain.error || optimize.error;

  const onKeyDown = (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); if (!busy && sql.trim()) run.run(false); }
  };

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <div className="row">
            <h1>SQL Playground</h1>
            <span className={`badge ${status.role === "readonly" ? "info" : "warn"}`}><Shield size={12} /> Role: {status.role || "readonly"}</span>
          </div>
          <p>Write SQL and validate it on the server. Mutations require an authorized role and explicit confirmation.</p>
        </div>
      </div>
      {!status.connected && <Banner kind="warn">Connect a database first in <Link to="/settings">Settings</Link>.</Banner>}
      <div className="card">
        <textarea className="editor mono" value={sql} onChange={(e) => { setSql(e.target.value); setPendingConfirm(null); }} onKeyDown={onKeyDown} spellCheck={false} aria-label="SQL editor" maxLength={20000} />
        <div className="row" style={{ marginTop: 10 }}>
          <button className="btn primary" onClick={() => run.run(false)} disabled={busy || !sql.trim() || !status.connected}>{run.loading ? <Spinner /> : <Play size={14} />} Run query</button>
          <button className="btn" onClick={() => validate.run()} disabled={busy || !sql.trim()}>{validate.loading ? <Spinner /> : <ShieldCheck size={14} />} Validate</button>
          <button className="btn" onClick={() => explain.run()} disabled={busy || !sql.trim() || !status.connected}>{explain.loading ? <Spinner /> : <HelpCircle size={14} />} Explain</button>
          <button className="btn" onClick={() => optimize.run()} disabled={busy || !sql.trim() || !status.connected}>{optimize.loading ? <Spinner /> : <Gauge size={14} />} Analyze</button>
          <span className="muted small">Ctrl+Enter to run</span>
        </div>
      </div>
      <ErrorBanner error={error} />
      {pendingConfirm && (
        <SqlConfirmationPanel
          sql={pendingConfirm.normalized_sql || sql}
          statementType={pendingConfirm.statement_type}
          riskLevel={pendingConfirm.risk_level}
          executing={run.loading}
          onConfirm={() => run.run(true)}
          onCancel={() => setPendingConfirm(null)}
        />
      )}
      {validation && (
        <div className="card">
          {validation.is_valid ? (
            <Banner kind={validation.requires_confirmation ? "warn" : "ok"}>
              <strong>Valid {validation.statement_type} statement ({validation.operation_category}).</strong> Tables: {validation.tables.join(", ") || "none"}
            </Banner>
          ) : (
            <div className="banner err"><div><strong>Rejected by the validator</strong><ul>{validation.errors.map((e, i) => <li key={i}>{e}</li>)}</ul></div></div>
          )}
          {validation.warnings.map((w, i) => <Banner key={i} kind="warn">{w}</Banner>)}
          {validation.schema_issues.length > 0 && <Banner kind="warn">Schema check: {validation.schema_issues.join(" ")}</Banner>}
          {validation.normalized_sql && <div style={{ marginTop: 10 }}><h3>SQL that would be executed</h3><SqlBlock sql={validation.normalized_sql} filename="validated_query" /></div>}
        </div>
      )}
      {explanation && (
        <div className="card"><h2>Explanation</h2><ol className="steps">{explanation.steps.map((s, i) => <li key={i}>{s}</li>)}</ol></div>
      )}
      {report && <div className="card"><h2>Optimization suggestions</h2><OptimizationPanel report={report} /></div>}
      {result && <div className="card"><h2>Results</h2><ResultView result={result} title="playground" /></div>}
    </div>
  );
}
