import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { CheckCircle2, Database, FileText, ListChecks, Table2, XCircle } from "lucide-react";
import { api } from "../services/api";
import { useApp } from "../context/AppContext";
import { Banner, Empty, ErrorBanner, SkeletonRows, StatCard, StatusBadge } from "../components/Feedback";
import { formatDate, formatDuration } from "../utils/format";

export default function DashboardPage() {
  const { status, health, refreshStatus, refreshHealth } = useApp();
  const [stats, setStats] = useState(null);
  const [recent, setRecent] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let alive = true;
    refreshStatus();
    refreshHealth();
    Promise.all([api.stats(), api.history({ limit: 6 })])
      .then(([s, h]) => {
        if (alive) {
          setStats(s);
          setRecent(h.items);
        }
      })
      .catch((e) => alive && setError(e));
    return () => { alive = false; };
  }, [refreshStatus, refreshHealth]);

  const ollama = health?.ollama;
  return (
    <div className="stack">
      <div className="page-head">
        <div><h1>Dashboard</h1><p>Ask your database questions in plain English.</p></div>
        <Link to="/chat" className="btn primary">Open AI SQL Chat</Link>
      </div>
      <ErrorBanner error={error} />
      {!status.connected && <Banner kind="warn">No database connected. <Link to="/settings">Connect a MySQL database in Settings</Link> to start.</Banner>}
      {ollama && !ollama.available && <Banner kind="warn">{ollama.message}</Banner>}
      {ollama?.available && !ollama.model_installed && <Banner kind="warn">{ollama.message}</Banner>}
      {status.indexing?.status === "failed" && <Banner kind="warn">Schema indexing failed: {status.indexing.error}. Check RAG Management.</Banner>}
      {status.warnings?.map((w, i) => <Banner key={i} kind="warn">{w}</Banner>)}

      <div className="grid cols-4">
        <StatCard icon={Database} label="Database connection" value={status.connected ? "Connected" : "Offline"} hint={status.connected ? `${status.database} @ ${status.host}` : "Open Settings to connect"} />
        <StatCard icon={Table2} label="Discovered tables" value={status.connected ? status.table_count : "-"} />
        <StatCard icon={FileText} label="Indexed documents" value={status.indexed_documents ?? 0} hint="chunks in ChromaDB" />
        <StatCard icon={ListChecks} label="Total queries" value={stats ? stats.total_queries : "-"} />
      </div>
      <div className="grid cols-4">
        <StatCard icon={CheckCircle2} label="Successful queries" value={stats ? stats.successful_queries : "-"} />
        <StatCard icon={XCircle} label="Failed / rejected" value={stats ? stats.failed_queries : "-"} />
        <StatCard icon={ListChecks} label="Generated, not run" value={stats ? stats.generated_only : "-"} />
        <StatCard icon={Database} label="LLM" value={ollama?.available ? ollama.model : "Offline"} hint={ollama?.available && !ollama.model_installed ? "model not installed" : "Ollama"} />
      </div>

      <div className="card">
        <div className="row between"><h2>Recent queries</h2><Link to="/history">View all</Link></div>
        {recent === null && !error ? <SkeletonRows /> : recent && recent.length === 0 ? (
          <Empty>No queries yet. Try the AI SQL Chat.</Empty>
        ) : (
          <div className="table-wrap">
            <table className="data">
              <thead><tr><th>Time</th><th>Question / SQL</th><th>Status</th><th>Duration</th></tr></thead>
              <tbody>
                {(recent || []).map((h) => (
                  <tr key={h.id}>
                    <td className="nowrap">{formatDate(h.created_at)}</td>
                    <td>{h.question || <span className="mono small">{h.sql_text.slice(0, 90)}</span>}</td>
                    <td><StatusBadge status={h.status} /></td>
                    <td>{formatDuration(h.duration_ms)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
