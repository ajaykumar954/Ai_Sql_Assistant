import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { api } from "../services/api";

const AppContext = createContext(null);
const SESSION_KEY = "sqla.session";
const PREFS_KEY = "sqla.prefs";
const DEFAULT_PREFS = { pageSize: 10, autoExecute: true, showSources: true };

function newSessionId() {
  if (window.crypto?.randomUUID) return window.crypto.randomUUID();
  return `s${Date.now().toString(36)}${Math.random().toString(36).slice(2, 12)}`;
}

export function AppProvider({ children }) {
  const [status, setStatus] = useState({ connected: false });
  const [health, setHealth] = useState(null);
  const [backendDown, setBackendDown] = useState(false);
  const [sessionId, setSessionId] = useState(() => {
    const existing = localStorage.getItem(SESSION_KEY);
    if (existing) return existing;
    const id = newSessionId();
    localStorage.setItem(SESSION_KEY, id);
    return id;
  });
  const [prefs, setPrefsState] = useState(() => {
    try {
      return { ...DEFAULT_PREFS, ...JSON.parse(localStorage.getItem(PREFS_KEY) || "{}") };
    } catch {
      return DEFAULT_PREFS;
    }
  });

  const refreshStatus = useCallback(async () => {
    try {
      const s = await api.dbStatus();
      setStatus(s);
      setBackendDown(false);
      return s;
    } catch (e) {
      if (!e.status) setBackendDown(true);
      return null;
    }
  }, []);

  const refreshHealth = useCallback(async () => {
    try {
      const h = await api.health();
      setHealth(h);
      setBackendDown(false);
      return h;
    } catch {
      setBackendDown(true);
      return null;
    }
  }, []);

  useEffect(() => {
    refreshStatus();
    refreshHealth();
  }, [refreshStatus, refreshHealth]);

  const setPrefs = useCallback((patch) => {
    setPrefsState((prev) => {
      const next = { ...prev, ...patch };
      localStorage.setItem(PREFS_KEY, JSON.stringify(next));
      return next;
    });
  }, []);

  const resetSession = useCallback(() => {
    const id = newSessionId();
    localStorage.setItem(SESSION_KEY, id);
    setSessionId(id);
    return id;
  }, []);

  const value = useMemo(
    () => ({ status, setStatus, refreshStatus, health, refreshHealth, backendDown, sessionId, resetSession, prefs, setPrefs }),
    [status, refreshStatus, health, refreshHealth, backendDown, sessionId, resetSession, prefs, setPrefs]
  );
  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}

export const useApp = () => useContext(AppContext);
