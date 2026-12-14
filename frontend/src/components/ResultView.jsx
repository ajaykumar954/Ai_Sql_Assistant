import { useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Download, Timer } from "lucide-react";
import { useApp } from "../context/AppContext";
import { api, saveBlob } from "../services/api";
import { useAsync } from "../hooks/useAsync";
import { CHART_COLORS, analyzeResult, buildChartData, summarize } from "../utils/charts";
import { formatDuration, formatNumber } from "../utils/format";
import { Banner, ErrorBanner, Spinner } from "./Feedback";
import ResultsTable from "./ResultsTable";

const VIEWS = [
  ["table", "Table"],
  ["bar", "Bar chart"],
  ["line", "Line chart"],
  ["pie", "Pie chart"],
  ["summary", "Summary"],
];

/** Result table + charts + summary cards + DML/DDL confirmation summary + CSV export. */
export default function ResultView({ result, title = "query_results" }) {
  const { prefs } = useApp();
  const [chosen, setChosen] = useState("table");
  const analysis = useMemo(() => analyzeResult(result.columns, result.rows), [result]);
  const [valueIdx, setValueIdx] = useState(null);
  const exporter = useAsync(async () => {
    const { blob, filename } = await api.exportCsv(result.columns, result.rows, title);
    saveBlob(blob, filename);
  });

  const isMutation = result.operation_category && result.operation_category !== "read";
  const view = ["bar", "line", "pie"].includes(chosen) && analysis.reasons[chosen] ? "table" : chosen;
  const setView = setChosen;
  const activeValue = valueIdx !== null && analysis.valueCols.includes(valueIdx) ? valueIdx : analysis.valueCols[0];
  const chartData = useMemo(
    () => (activeValue === undefined ? [] : buildChartData(result.columns, result.rows, analysis.labelIndex, [activeValue])),
    [result, analysis, activeValue]
  );
  const valueName = activeValue === undefined ? "" : result.columns[activeValue];
  const stats = useMemo(() => summarize(result.columns, result.rows, analysis.numericCols), [result, analysis]);

  return (
    <div className="stack">
      <div className="row between">
        <div className="row">
          {isMutation ? (
            <span className="badge ok">{result.statement_type || "Write"} · {result.affected_rows ?? 0} row(s) affected</span>
          ) : (
            <span className="badge ok">{result.total_rows} row{result.total_rows === 1 ? "" : "s"}</span>
          )}
          <span className="badge"><Timer size={12} /> {formatDuration(result.duration_ms)}</span>
          {result.truncated && <span className="badge warn">truncated</span>}
          {result.schema_refreshed && <span className="badge info">schema refreshed</span>}
        </div>
        {!isMutation && (
          <button className="btn sm" onClick={() => exporter.run()} disabled={exporter.loading || result.rows.length === 0}>
            {exporter.loading ? <Spinner /> : <Download size={14} />} Export CSV
          </button>
        )}
      </div>
      {isMutation && result.message && <Banner kind="ok">{result.message}</Banner>}
      <ErrorBanner error={exporter.error} />
      {result.warnings?.map((w, i) => <Banner key={i} kind="warn">{w}</Banner>)}

      {!isMutation && (
        <>
          <div className="tabs">
            {VIEWS.map(([key, label]) => {
              const reason = analysis.reasons[key];
              const disabled = Boolean(reason) && ["bar", "line", "pie"].includes(key);
              return (
                <button key={key} className={`tab ${view === key ? "active" : ""}`} disabled={!!disabled} title={disabled ? reason : ""} onClick={() => setView(key)}>
                  {label}
                </button>
              );
            })}
            {analysis.valueCols.length > 1 && ["bar", "line", "pie"].includes(view) && (
              <select value={activeValue} onChange={(e) => setValueIdx(Number(e.target.value))} style={{ width: "auto", padding: "3px 8px" }} aria-label="Value column">
                {analysis.valueCols.map((i) => <option key={i} value={i}>{result.columns[i]}</option>)}
              </select>
            )}
          </div>

          {view === "table" && <ResultsTable columns={result.columns} rows={result.rows} pageSize={prefs.pageSize} />}
          {view === "bar" && !analysis.reasons.bar && (
            <ResponsiveContainer width="100%" height={320}>
              <BarChart data={chartData}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
                <XAxis dataKey="name" tick={{ fill: "var(--muted)", fontSize: 12 }} interval={0} angle={chartData.length > 8 ? -35 : 0} textAnchor={chartData.length > 8 ? "end" : "middle"} height={chartData.length > 8 ? 80 : 30} />
                <YAxis tick={{ fill: "var(--muted)", fontSize: 12 }} />
                <Tooltip />
                <Legend />
                <Bar dataKey={valueName} fill={CHART_COLORS[0]} radius={[4, 4, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          )}
          {view === "line" && !analysis.reasons.line && (
            <ResponsiveContainer width="100%" height={320}>
              <LineChart data={chartData}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
                <XAxis dataKey="name" tick={{ fill: "var(--muted)", fontSize: 12 }} />
                <YAxis tick={{ fill: "var(--muted)", fontSize: 12 }} />
                <Tooltip />
                <Legend />
                <Line type="monotone" dataKey={valueName} stroke={CHART_COLORS[0]} strokeWidth={2} dot={chartData.length < 40} />
              </LineChart>
            </ResponsiveContainer>
          )}
          {view === "pie" && !analysis.reasons.pie && (
            <ResponsiveContainer width="100%" height={320}>
              <PieChart>
                <Pie data={chartData} dataKey={valueName} nameKey="name" outerRadius={110} label>
                  {chartData.map((_, i) => <Cell key={i} fill={CHART_COLORS[i % CHART_COLORS.length]} />)}
                </Pie>
                <Tooltip />
                <Legend />
              </PieChart>
            </ResponsiveContainer>
          )}
          {view === "summary" && (
            <div className="grid cols-4">
              <div className="card"><div className="stat-value">{formatNumber(result.total_rows)}</div><div className="stat-label">rows returned</div></div>
              <div className="card"><div className="stat-value">{result.columns.length}</div><div className="stat-label">columns</div></div>
              {stats.map((s) => (
                <div className="card" key={s.column}>
                  <div className="stat-label">{s.column}</div>
                  <div className="small">sum <strong>{formatNumber(s.sum)}</strong></div>
                  <div className="small">avg <strong>{formatNumber(s.avg)}</strong></div>
                  <div className="small">min <strong>{formatNumber(s.min)}</strong> · max <strong>{formatNumber(s.max)}</strong></div>
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
