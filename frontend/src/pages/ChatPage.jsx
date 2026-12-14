import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { RotateCcw, Send, Shield, Sparkles, X } from "lucide-react";
import { api, executeAll } from "../services/api";
import { useApp } from "../context/AppContext";
import { Banner, ErrorBanner, Spinner } from "../components/Feedback";
import SqlBlock from "../components/SqlBlock";
import SqlConfirmationPanel from "../components/SqlConfirmationPanel";
import ResultView from "../components/ResultView";

const EXAMPLES = [
  "Find the top 5 highest-paid employees in the IT department.",
  "How many employees are in each department?",
  "What is the average salary per department?",
  "Which employees work on the CRM Rollout project?",
];

const WRITE_EXAMPLES = [
  "Insert a new department named Legal in Pune with annual_budget 500000",
  "Update annual_budget to 600000 for the Legal department",
  "Delete the Legal department",
];

const ADMIN_EXAMPLES = [
  "Create a table named audit_notes with note_id INT PRIMARY KEY and note_text VARCHAR(200)",
  "Alter table audit_notes to add column created_by VARCHAR(80)",
  "Truncate table audit_notes",
  "Drop table audit_notes",
];

const PIPELINE_STAGES = [
  ["intent_classification", "Intent"],
  ["retrieval", "RAG Retrieval"],
  ["generating", "Generate SQL"],
  ["validating", "Validate AST"],
  ["explaining", "Explain"],
];

let counter = 0;
const nextId = () => `m${Date.now()}-${counter++}`;
const newRequestId = () => `req-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;

function formatTimings(timings) {
  if (!timings) return [];
  const labels = [
    ["schema_lookup", "Schema"],
    ["intent_classification", "Intent"],
    ["embedding", "Embed"],
    ["retrieval", "RAG"],
    ["reranking", "Rerank"],
    ["prompt_construction", "Prompt"],
    ["llm_inference", "LLM"],
    ["sql_validation", "Validate"],
    ["explanation", "Explain"],
    ["execution", "Exec"],
  ];
  return labels
    .filter(([k]) => timings[k] != null)
    .map(([k, label]) => `${label} ${Math.round(timings[k])} ms`);
}

function AssistantMessage({ msg, onExecute, onCancelConfirm, showSources }) {
  const d = msg.data;
  if (msg.loading) {
    const activeIdx = PIPELINE_STAGES.findIndex(([key]) => key === msg.stageKey);
    return (
      <div className="bubble-ai">
        <Spinner label={msg.stage || "Understanding question…"} />
        <div className="progress-steps">
          {PIPELINE_STAGES.map(([key, label], i) => {
            const state = activeIdx === -1 ? (i === 0 ? "active" : "") : i < activeIdx ? "done" : i === activeIdx ? "active" : "";
            return <span key={key} className={`step-pill ${state}`}>{label}</span>;
          })}
        </div>
        {msg.liveTables?.length > 0 && (
          <div className="small muted">Retrieved tables: {msg.liveTables.join(", ")}</div>
        )}
        {msg.streamChars > 0 && (
          <div className="small muted">Streaming model output ({msg.streamChars} chars)…</div>
        )}
      </div>
    );
  }
  if (msg.error) return <div className="bubble-ai"><ErrorBanner error={msg.error} /></div>;
  const warnings = d.validation?.warnings || [];
  const timingParts = formatTimings(d.timings_ms);
  const needsConfirm = d.status === "ok" && d.requires_confirmation && !msg.result && !msg.confirmDismissed;

  return (
    <div className="bubble-ai">
      {d.status === "needs_clarification" && <Banner kind="info"><strong>I need a bit more detail:</strong> {d.clarification_question}</Banner>}
      {d.status === "invalid_sql" && (
        <Banner kind="err">
          <strong>{d.message || "The generated SQL was not accepted."}</strong>
          <ul>{(d.validation?.errors || []).map((e, i) => <li key={i}>{e}</li>)}</ul>
        </Banner>
      )}
      {d.status === "restored" && <div className="muted">{d.message}</div>}
      {d.status === "error" && <Banner kind="err">{d.message || "Something went wrong."}</Banner>}
      {d.reasoning && d.status === "ok" && (
        <div className="row between">
          <span className="muted">{d.reasoning}</span>
          {d.statement_type && (
            <span className={`badge ${d.operation_category === "read" ? "info" : "warn"}`}>{d.statement_type}</span>
          )}
        </div>
      )}
      {d.metadata?.kind === "table" && <div className="table-wrap"><table><thead><tr><th>Column</th><th>Type</th><th>Nullable</th><th>Key</th></tr></thead><tbody>{d.metadata.columns.map((c) => <tr key={c.name}><td>{c.name}</td><td>{c.type}</td><td>{c.nullable ? "Yes" : "No"}</td><td>{c.primary_key ? "Primary key" : ""}</td></tr>)}</tbody></table></div>}
      {d.metadata?.kind === "tables" && <ul>{d.metadata.tables.map((name) => <li key={name}>{name}</li>)}</ul>}
      {d.metadata?.kind === "relationships" && <ul>{d.metadata.relationships.map((r, i) => <li key={i}>{r.from_table}.{r.from_columns.join(", ")} → {r.to_table}.{r.referred_columns.join(", ")}</li>)}</ul>}
      {d.metadata?.kind === "columns" && <ul>{Object.entries(d.metadata.columns_by_table).map(([name, cols]) => <li key={name}><strong>{name}:</strong> {cols.join(", ")}</li>)}</ul>}

      {d.sql && !needsConfirm && (
        <SqlBlock
          sql={d.sql}
          filename={d.question || "query"}
          onExecute={d.status === "ok" && !d.requires_confirmation ? () => onExecute(msg, false) : undefined}
          executing={msg.executing}
        />
      )}

      {needsConfirm && (
        <SqlConfirmationPanel
          sql={d.sql}
          statementType={d.statement_type}
          riskLevel={d.risk_level}
          tables={d.validation?.tables || d.tables || []}
          warnings={warnings}
          explanationSteps={d.explanation?.steps || []}
          executing={msg.executing}
          onConfirm={() => onExecute(msg, true)}
          onCancel={() => onCancelConfirm(msg.id)}
        />
      )}

      {msg.confirmDismissed && !msg.result && (
        <Banner kind="info">Execution cancelled by user. The database was not modified.</Banner>
      )}

      {!needsConfirm && warnings.map((w, i) => <Banner key={i} kind="warn">{w}</Banner>)}
      {d.validation?.schema_issues?.length > 0 && d.status === "ok" && <Banner kind="warn">{d.validation.schema_issues.join(" ")}</Banner>}
      {d.explanation?.steps?.length > 0 && !needsConfirm && (
        <details open>
          <summary>How this query works</summary>
          <ol className="steps">{d.explanation.steps.map((s, i) => <li key={i}>{s}</li>)}</ol>
        </details>
      )}
      {d.duration_ms > 0 && (
        <div className="small muted">
          Total: {Math.round(d.duration_ms)} ms{timingParts.length > 0 ? ` (${timingParts.join(" · ")})` : ""}
        </div>
      )}
      <ErrorBanner error={msg.execError} />
      {msg.result && <ResultView result={msg.result} title={d.question || "query_results"} />}
      {showSources && d.sources?.length > 0 && (
        <details>
          <summary>Retrieved context ({d.sources.length}){d.model ? ` · model ${d.model}` : ""}</summary>
          <ul className="small">
            {d.sources.map((s, i) => (
              <li key={i}>
                <strong>{s.type}</strong> · {s.name}
                {s.relevance != null ? ` · relevance ${Number(s.relevance).toFixed(2)}` : ""}
                {s.via ? ` · via ${s.via}` : ""}
                {s.preview ? <div className="muted" style={{ marginTop: 2 }}>{s.preview}</div> : null}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

const _MUTATION_SQL_RE = /^\s*(?:with\b[\s\S]*?\)\s*)?(insert|update|delete|create|alter|drop|truncate)\b/i;

function detectMutationType(sql) {
  const m = _MUTATION_SQL_RE.exec(sql || "");
  return m ? m[1].toUpperCase() : null;
}

export default function ChatPage() {
  const { status, setStatus, refreshStatus, sessionId, resetSession, prefs } = useApp();
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [roleBusy, setRoleBusy] = useState(false);
  const [loadError, setLoadError] = useState(null);
  const endRef = useRef(null);
  const busyRef = useRef(false);
  const requestRef = useRef(null);
  const activeReqIdRef = useRef(null);

  // Restore this session's conversation from the backend.
  useEffect(() => {
    let alive = true;
    api.chatMessages(sessionId)
      .then((r) => {
        if (!alive) return;
        setMessages(
          r.messages.map((m) => {
            const mutType = m.sql_text ? detectMutationType(m.sql_text) : null;
            return {
              id: `srv-${m.id}`,
              role: m.role,
              text: m.content,
              data: m.role === "assistant"
                ? {
                    status: m.sql_text ? "ok" : "restored",
                    message: m.content,
                    sql: m.sql_text,
                    question: "",
                    clarification_question: null,
                    reasoning: m.sql_text ? m.content : null,
                    history_id: m.history_id,
                    sources: [],
                    validation: null,
                    explanation: null,
                    requires_confirmation: Boolean(mutType),
                    statement_type: mutType,
                    operation_category: mutType ? (["CREATE", "ALTER", "DROP", "TRUNCATE"].includes(mutType) ? "ddl" : "write") : "read",
                    risk_level: mutType && ["DELETE", "DROP", "TRUNCATE", "ALTER"].includes(mutType) ? "high" : "medium",
                  }
                : null,
            };
          })
        );
      })
      .catch((e) => alive && setLoadError(e));
    return () => { alive = false; };
  }, [sessionId]);

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: "smooth" }); }, [messages]);

  const patch = useCallback((id, changes) => setMessages((ms) => ms.map((m) => (m.id === id ? { ...m, ...changes } : m))), []);

  const execute = useCallback(async (msg, confirmed = false) => {
    patch(msg.id, { executing: true, execError: null });
    try {
      const result = await executeAll({
        sql: msg.data.sql,
        question: msg.data.question || undefined,
        session_id: sessionId,
        history_id: msg.data.history_id || undefined,
        confirmed,
        confirmation_token: confirmed ? msg.data.confirmation_token || undefined : undefined,
      });
      patch(msg.id, { executing: false, result });
      if (result.schema_refreshed) refreshStatus();
    } catch (e) {
      if (e.code === "confirmation_required" && e.details?.requires_confirmation) {
        patch(msg.id, {
          executing: false,
          confirmDismissed: false,
          data: {
            ...msg.data,
            requires_confirmation: true,
            statement_type: e.details.statement_type || msg.data.statement_type,
            operation_category: e.details.operation_category || msg.data.operation_category,
            risk_level: e.details.risk_level || msg.data.risk_level,
          },
        });
        return;
      }
      patch(msg.id, { executing: false, execError: e });
    }
  }, [patch, sessionId, refreshStatus]);

  const cancelConfirm = useCallback((id) => {
    patch(id, { confirmDismissed: true });
  }, [patch]);

  const send = useCallback(async (text) => {
    const message = (text ?? input).trim();
    if (!message || busyRef.current) return;
    busyRef.current = true;
    setInput("");
    setBusy(true);
    const reqId = newRequestId();
    activeReqIdRef.current = reqId;
    const userMsg = { id: nextId(), role: "user", text: message };
    const aiMsg = { id: nextId(), role: "assistant", loading: true, stageKey: "intent_classification", stage: "Understanding question…", liveTables: [], streamChars: 0 };
    setMessages((ms) => [...ms, userMsg, aiMsg]);
    const controller = new AbortController();
    requestRef.current = controller;
    let charCount = 0;

    try {
      const data = await api.chatStream(
        { session_id: sessionId, message, execute: false, request_id: reqId },
        {
          signal: controller.signal,
          onEvent: (evt) => {
            if (evt.event === "stage") {
              patch(aiMsg.id, { stageKey: evt.stage, stage: evt.label || evt.stage });
            } else if (evt.event === "context") {
              patch(aiMsg.id, { liveTables: evt.tables || [] });
            } else if (evt.event === "token") {
              charCount += (evt.text || "").length;
              if (charCount % 16 < (evt.text || "").length + 1) {
                patch(aiMsg.id, { streamChars: charCount });
              }
            }
          },
        }
      );
      patch(aiMsg.id, { loading: false, data });
      if (prefs.autoExecute && data.status === "ok" && data.sql && !data.requires_confirmation) {
        await execute({ id: aiMsg.id, data }, false);
      }
    } catch (e) {
      if (e.code === "ERR_CANCELED" || e.name === "CanceledError") {
        patch(aiMsg.id, { loading: false, data: { status: "error", message: "Request cancelled." } });
      } else {
        patch(aiMsg.id, { loading: false, error: e });
      }
    } finally {
      requestRef.current = null;
      activeReqIdRef.current = null;
      busyRef.current = false;
      setBusy(false);
    }
  }, [input, sessionId, patch, execute, prefs.autoExecute]);

  const cancel = () => {
    const reqId = activeReqIdRef.current;
    requestRef.current?.abort();
    if (reqId) api.cancelChat(reqId).catch(() => {});
  };

  const reset = async () => {
    try { await api.chatReset(sessionId); } catch (e) { setLoadError(e); return; }
    setMessages([]);
    resetSession();
  };

  const changeRole = async (nextRole) => {
    setRoleBusy(true);
    setLoadError(null);
    try {
      const s = await api.setRole(nextRole);
      setStatus(s);
    } catch (e) {
      setLoadError(e);
    } finally {
      setRoleBusy(false);
    }
  };

  const role = status.role || "readonly";
  const visibleExamples = [
    ...EXAMPLES,
    ...(role === "editor" || role === "admin" ? WRITE_EXAMPLES : []),
    ...(role === "admin" ? ADMIN_EXAMPLES : []),
  ];

  return (
    <div>
      <div className="page-head">
        <div>
          <div className="row">
            <h1>AI SQL Chat</h1>
            <label className="row small muted" style={{ gap: 6, margin: 0 }}>
              <Shield size={13} />
              <select
                value={role}
                onChange={(e) => changeRole(e.target.value)}
                disabled={busy || roleBusy}
                style={{ width: "auto", padding: "3px 8px", fontSize: 12 }}
                aria-label="Permission role"
              >
                <option value="readonly">Role: readonly (SELECT)</option>
                <option value="editor">Role: editor (+INSERT/UPDATE/DELETE)</option>
                <option value="admin">Role: admin (+CREATE/ALTER/DROP/TRUNCATE)</option>
              </select>
            </label>
          </div>
          <p>Ask questions or request SQL operations in plain English (or enter SQL directly). Mutations always require confirmation.</p>
        </div>
        <button className="btn" onClick={reset} disabled={busy}><RotateCcw size={14} /> Reset conversation</button>
      </div>
      {!status.connected && <Banner kind="warn">Connect a database first in <Link to="/settings">Settings</Link>.</Banner>}
      {status.connected && role !== "readonly" && !status.has_write_account && status.warnings?.length > 0 && (
        <Banner kind="info">Tip: For least-privilege security, you can also configure a separate write account in <Link to="/settings">Settings</Link>.</Banner>
      )}
      <ErrorBanner error={loadError} />
      <div className="card chat">
        <div className="chat-scroll">
          {messages.length === 0 && (
            <div className="empty">
              <Sparkles size={30} />
              <div>Ask a question about your data, or try an example:</div>
              <div className="chips" style={{ justifyContent: "center", marginTop: 12 }}>
                {visibleExamples.map((q) => <button key={q} className="chip" onClick={() => send(q)} disabled={!status.connected || busy}>{q}</button>)}
              </div>
            </div>
          )}
          {messages.map((m) =>
            m.role === "user" ? (
              <div key={m.id} className="bubble-user">{m.text}</div>
            ) : (
              <AssistantMessage key={m.id} msg={m} onExecute={execute} onCancelConfirm={cancelConfirm} showSources={prefs.showSources} />
            )
          )}
          <div ref={endRef} />
        </div>
        <div className="chat-input">
          <textarea
            value={input}
            rows={1}
            placeholder="e.g. Show employees hired after 2022 with their department"
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } }}
            maxLength={2000}
            aria-label="Question"
          />
          <button className="btn primary" onClick={busy ? cancel : () => send()} disabled={!busy && (!input.trim() || !status.connected)}>
            {busy ? <><X size={15} /> Cancel</> : <><Send size={15} /> Ask</>}
          </button>
        </div>
      </div>
    </div>
  );
}
