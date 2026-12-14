import { Banner } from "./Feedback";
import SqlBlock from "./SqlBlock";

const KIND = { high: "err", warning: "warn", info: "info" };

/** Renders the /api/sql/optimize response. Everything shown is advisory; nothing is applied. */
export default function OptimizationPanel({ report }) {
  const planKeys = report.plan.length ? Object.keys(report.plan[0]) : [];
  return (
    <div className="stack">
      <Banner kind="info">{report.note}</Banner>
      {report.issues.length === 0 && <Banner kind="ok">No static issues found.</Banner>}
      {report.issues.map((i, n) => (
        <div key={n} className={`banner ${KIND[i.severity] || "info"}`}>
          <div><strong>{i.message}</strong>{i.suggestion && <div>{i.suggestion}</div>}</div>
        </div>
      ))}
      {report.index_suggestions.length > 0 && (
        <div>
          <h3>Suggested indexes (not applied)</h3>
          <SqlBlock sql={report.index_suggestions.join("\n")} filename="index_suggestions" />
        </div>
      )}
      {report.plan_error && <Banner kind="warn">{report.plan_error}</Banner>}
      {report.plan_findings.length > 0 && (
        <div>
          <h3>Execution plan findings</h3>
          <ul>{report.plan_findings.map((f, i) => <li key={i}>{f}</li>)}</ul>
        </div>
      )}
      {report.plan.length > 0 && (
        <div>
          <h3>EXPLAIN</h3>
          <div className="table-wrap">
            <table className="data">
              <thead><tr>{planKeys.map((k) => <th key={k}>{k}</th>)}</tr></thead>
              <tbody>{report.plan.map((row, i) => <tr key={i}>{planKeys.map((k) => <td key={k}>{row[k] === null ? <span className="null">NULL</span> : String(row[k])}</td>)}</tr>)}</tbody>
            </table>
          </div>
        </div>
      )}
      {report.comparison && <Banner kind="info"><strong>{report.comparison.verdict}</strong> <span className="small">{report.comparison.note}</span></Banner>}
      {report.llm_notes && <div><h3>Model suggestions</h3><div style={{ whiteSpace: "pre-wrap" }}>{report.llm_notes}</div></div>}
    </div>
  );
}
