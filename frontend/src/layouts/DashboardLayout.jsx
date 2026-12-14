import { useState } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { BookOpen, Database, History, LayoutDashboard, Menu, MessageSquare, Moon, Settings, Sun, Terminal } from "lucide-react";
import { useApp } from "../context/AppContext";
import { useTheme } from "../context/ThemeContext";
import { ErrorBanner } from "../components/Feedback";

const NAV = [
  { to: "/", label: "Dashboard", icon: LayoutDashboard, end: true },
  { to: "/chat", label: "AI SQL Chat", icon: MessageSquare },
  { to: "/explorer", label: "Database Explorer", icon: Database },
  { to: "/playground", label: "SQL Playground", icon: Terminal },
  { to: "/history", label: "Query History", icon: History },
  { to: "/rag", label: "RAG Management", icon: BookOpen },
  { to: "/settings", label: "Settings", icon: Settings },
];

export default function DashboardLayout() {
  const [open, setOpen] = useState(false);
  const { status, backendDown, health } = useApp();
  const { resolved, setTheme } = useTheme();

  return (
    <div className="app">
      <aside className={`sidebar ${open ? "open" : ""}`}>
        <div className="brand">
          <div className="brand-logo"><Database size={18} /></div>
          <span>SQL Assistant</span>
        </div>
        {NAV.map(({ to, label, icon: Icon, end }) => (
          <NavLink key={to} to={to} end={end} className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`} onClick={() => setOpen(false)}>
            <Icon size={17} /> {label}
          </NavLink>
        ))}
        <div className="sidebar-footer">
          <span className={`badge ${status.connected ? "ok" : "warn"}`}>{status.connected ? `Connected: ${status.database}` : "Not connected"}</span>
          <span className={`badge ${health?.ollama?.available ? "ok" : "warn"}`}>{health?.ollama?.available ? `LLM: ${health.ollama.model}` : "LLM offline"}</span>
          <button className="btn sm" onClick={() => setTheme(resolved === "dark" ? "light" : "dark")}>
            {resolved === "dark" ? <Sun size={14} /> : <Moon size={14} />} {resolved === "dark" ? "Light" : "Dark"} theme
          </button>
        </div>
      </aside>
      <div className="main">
        <div className="topbar">
          <button className="btn icon" aria-label="Open menu" onClick={() => setOpen((o) => !o)}><Menu size={18} /></button>
          <strong>SQL Assistant</strong>
        </div>
        <main className="content">
          {backendDown && <ErrorBanner error={new Error("Cannot reach the backend API. Start it with: uvicorn app.main:app --port 8000 (from the backend folder).")} />}
          <Outlet />
        </main>
      </div>
    </div>
  );
}
