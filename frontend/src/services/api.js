import axios from "axios";

const API_BASE = import.meta.env.VITE_API_BASE || "/api";

// Every endpoint below exists in backend/app/api/*.py. Paths are relative to /api.
const http = axios.create({ baseURL: API_BASE, timeout: 10 * 60 * 1000 });

http.interceptors.response.use(
  (r) => r,
  (err) => {
    const body = err.response?.data?.error;
    let message = body?.message;
    if (!message) {
      if (err.code === "ECONNABORTED") message = "The request timed out.";
      else if (err.response) message = `Request failed (HTTP ${err.response.status}).`;
      else message = "Cannot reach the backend. Is it running on port 8000?";
    }
    const e = new Error(message);
    e.code = body?.code || err.code;
    e.details = body?.details;
    e.status = err.response?.status;
    return Promise.reject(e);
  }
);

const data = (p) => p.then((r) => r.data);
const MAX_UI_PAGES = 20;

export const api = {
  // system
  health: () => data(http.get("/health")),
  models: () => data(http.get("/models")),
  selectModel: (model) => data(http.put("/models/llm", { model })),
  stats: () => data(http.get("/stats")),
  // database
  testConnection: (body) => data(http.post("/database/test", body)),
  connect: (body) => data(http.post("/database/connect", body)),
  connectWrite: (body) => data(http.post("/database/connect-write", body)),
  disconnectWrite: () => data(http.post("/database/disconnect-write")),
  setRole: (role) => data(http.put("/database/role", { role })),
  disconnect: () => data(http.post("/database/disconnect")),
  dbStatus: () => data(http.get("/database/status")),
  schema: (refresh = false) => data(http.get("/database/schema", { params: { refresh } })),
  tables: () => data(http.get("/database/tables")),
  // rag
  ragIngest: (body = {}) => data(http.post("/rag/ingest", body)),
  ragUpload: (file) => {
    const form = new FormData();
    form.append("file", file);
    return data(http.post("/rag/upload", form));
  },
  ragDocuments: () => data(http.get("/rag/documents")),
  ragDelete: (name) => data(http.delete(`/rag/documents/${encodeURIComponent(name)}`)),
  ragReindex: (include_documents = false) => data(http.post("/rag/reindex", { include_documents })),
  ragSearch: (body) => data(http.post("/rag/search", body)),
  // ai / sql
  chat: (body, config = {}) => data(http.post("/chat", body, config)),
  cancelChat: (requestId) => data(http.post(`/chat/cancel/${encodeURIComponent(requestId)}`)),
  chatStream: async (body, { signal, timeoutMs = 180000, onEvent } = {}) => {
    const controller = new AbortController();
    const onAbort = () => controller.abort();
    if (signal) {
      if (signal.aborted) controller.abort();
      else signal.addEventListener("abort", onAbort, { once: true });
    }
    const timer = timeoutMs > 0 ? window.setTimeout(() => controller.abort("timeout"), timeoutMs) : null;
    try {
      const res = await fetch(`${API_BASE}/chat/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal: controller.signal,
      });
      if (!res.ok) {
        let parsed = null;
        try {
          parsed = await res.json();
        } catch {
          parsed = null;
        }
        const err = new Error(parsed?.error?.message || `Request failed (HTTP ${res.status}).`);
        err.code = parsed?.error?.code;
        err.details = parsed?.error?.details;
        err.status = res.status;
        throw err;
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      let finalResult = null;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) !== -1) {
          const block = buf.slice(0, idx).trim();
          buf = buf.slice(idx + 2);
          for (const line of block.split("\n")) {
            if (!line.startsWith("data:")) continue;
            const rawJson = line.slice(5).trim();
            if (!rawJson) continue;
            const evt = JSON.parse(rawJson);
            onEvent?.(evt);
            if (evt.event === "result") finalResult = evt.data;
            else if (evt.event === "cancelled") {
              const ce = new Error(evt.message || "Request cancelled.");
              ce.code = "ERR_CANCELED";
              throw ce;
            } else if (evt.event === "error") {
              const err = new Error(evt.error?.message || "Streaming request failed.");
              err.code = evt.error?.code;
              err.details = evt.error?.details;
              throw err;
            }
          }
        }
      }
      if (!finalResult) throw new Error("Stream ended before a response was received.");
      return finalResult;
    } catch (e) {
      if (controller.signal.aborted && controller.signal.reason === "timeout") {
        const te = new Error(`Request timed out after ${Math.round(timeoutMs / 1000)}s.`);
        te.code = "ECONNABORTED";
        throw te;
      }
      if (e.name === "AbortError" || e.code === "ERR_CANCELED") {
        const ce = new Error("Request cancelled.");
        ce.code = "ERR_CANCELED";
        throw ce;
      }
      throw e;
    } finally {
      if (timer) window.clearTimeout(timer);
      if (signal) signal.removeEventListener("abort", onAbort);
    }
  },
  chatMessages: (sessionId) => data(http.get(`/chat/${sessionId}`)),
  chatReset: (sessionId) => data(http.delete(`/chat/${sessionId}`)),
  generate: (body) => data(http.post("/sql/generate", body)),
  validate: (sql, role) => data(http.post("/sql/validate", { sql, role })),
  execute: (body) => data(http.post("/sql/execute", body)),
  explain: (body) => data(http.post("/sql/explain", body)),
  optimize: (body) => data(http.post("/sql/optimize", body)),
  // history
  history: (params) => data(http.get("/history", { params })),
  historyItem: (id) => data(http.get(`/history/${id}`)),
  historyDelete: (id) => data(http.delete(`/history/${id}`)),
  historyClear: () => data(http.delete("/history")),
  // export
  exportCsv: async (columns, rows, filename) => {
    const res = await http.post("/export/csv", { columns, rows, filename }, { responseType: "blob" });
    const header = res.headers["content-disposition"] || "";
    const match = /filename="([^"]+)"/.exec(header);
    return { blob: res.data, filename: match ? match[1] : "query_results.csv" };
  },
};

/**
 * Execute SQL through the backend (which re-validates it) and gather all pages the backend allows
 * (page size 500, at most 20 pages). Follow-up pages reuse the history_id so history is not duplicated.
 */
export async function executeAll(payload) {
  const first = await api.execute({ ...payload, page: 1, page_size: 500 });
  if (first.operation_category && first.operation_category !== "read") {
    return first;
  }
  const rows = [...first.rows];
  const pages = Math.min(first.total_pages, MAX_UI_PAGES);
  for (let p = 2; p <= pages; p += 1) {
    const next = await api.execute({ ...payload, history_id: first.history_id, page: p, page_size: 500 });
    rows.push(...next.rows);
  }
  const warnings = [...first.warnings];
  if (first.total_pages > MAX_UI_PAGES) warnings.push(`Only the first ${rows.length} rows are shown in the browser.`);
  return { ...first, rows, row_count: rows.length, page: 1, total_pages: 1, warnings };
}

export function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export function safeSqlFilename(name = "query") {
  const stem = String(name).replace(/[^A-Za-z0-9_-]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 60) || "query";
  return `${stem}.sql`;
}
