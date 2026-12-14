import { Route, Routes } from "react-router-dom";
import DashboardLayout from "./layouts/DashboardLayout";
import ChatPage from "./pages/ChatPage";
import DashboardPage from "./pages/DashboardPage";
import ExplorerPage from "./pages/ExplorerPage";
import HistoryPage from "./pages/HistoryPage";
import PlaygroundPage from "./pages/PlaygroundPage";
import RagPage from "./pages/RagPage";
import SettingsPage from "./pages/SettingsPage";

export default function App() {
  return (
    <Routes>
      <Route element={<DashboardLayout />}>
        <Route index element={<DashboardPage />} />
        <Route path="chat" element={<ChatPage />} />
        <Route path="explorer" element={<ExplorerPage />} />
        <Route path="playground" element={<PlaygroundPage />} />
        <Route path="history" element={<HistoryPage />} />
        <Route path="rag" element={<RagPage />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="*" element={<div className="empty">Page not found.</div>} />
      </Route>
    </Routes>
  );
}
