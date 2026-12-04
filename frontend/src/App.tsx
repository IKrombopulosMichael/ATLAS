import { HashRouter, Navigate, Route, Routes } from "react-router-dom";
import { ToastProvider } from "./state/ToastProvider";
import { AppProvider } from "./state/AppProvider";
import { ChatProvider } from "./state/ChatProvider";
import { AppShell } from "./shell/AppShell";
import { ChatView } from "./chat/ChatView";
import { ModelsPanel } from "./panels/ModelsPanel";
import { AgentsPanel } from "./panels/AgentsPanel";
import { MemoryPanel } from "./panels/MemoryPanel";
import { ToolsPanel } from "./panels/ToolsPanel";
import { SettingsPanel } from "./panels/SettingsPanel";

export default function App() {
  return (
    <ToastProvider>
      <AppProvider>
        <ChatProvider>
          <HashRouter>
            <AppShell>
              <Routes>
                <Route path="/chat" element={<ChatView />} />
                <Route path="/chat/:conversationId" element={<ChatView />} />
                <Route path="/models" element={<ModelsPanel />} />
                <Route path="/agents" element={<AgentsPanel />} />
                <Route path="/memory" element={<MemoryPanel />} />
                <Route path="/tools" element={<ToolsPanel />} />
                <Route path="/settings" element={<SettingsPanel />} />
                <Route path="*" element={<Navigate to="/chat" replace />} />
              </Routes>
            </AppShell>
          </HashRouter>
        </ChatProvider>
      </AppProvider>
    </ToastProvider>
  );
}