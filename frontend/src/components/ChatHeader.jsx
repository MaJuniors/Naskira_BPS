import React from "react";
import { BookOpenText, Menu, RefreshCw } from "lucide-react";

function statusText(ai) {
  if (!ai || ai.status === "checking") return "Memeriksa AI...";
  if (ai.status === "ready") return "Naskira AI siap";
  if (ai.status === "missing_key") return "API key belum diatur";
  if (ai.status === "authentication_error") return "API key ditolak";
  if (ai.status === "missing_model") return "Model Cloud tidak tersedia";
  if (ai.status === "backend_offline") return "Backend belum berjalan";
  return "Ollama Cloud belum terhubung";
}

export default function ChatHeader({
  onToggleSidebar,
  onOpenReferences,
  onRefreshHealth,
  chatTitle,
  health,
}) {
  const ai = health?.ai || { status: "checking" };
  return (
    <header className="chat-header">
      <div className="chat-header-left">
        <button
          type="button"
          className="chat-header-menu-btn"
          onClick={onToggleSidebar}
          aria-label="Buka atau tutup daftar percakapan"
        >
          <Menu size={20} />
        </button>
        <div className="chat-header-heading">
          <div className="chat-header-title">Naskira</div>
          {chatTitle && <div className="chat-header-subtitle">{chatTitle}</div>}
        </div>
      </div>
      <div className="chat-header-actions">
        <button
          type="button"
          className="chat-header-reference-btn"
          onClick={onOpenReferences}
          title="Kelola sumber pedoman dan contoh pemantauan"
        >
          <BookOpenText size={15} />
          <span>Referensi</span>
        </button>
        <button
          type="button"
          className={`chat-header-status status-${ai.status || "offline"}`}
          onClick={onRefreshHealth}
          title={`${ai.message || statusText(ai)} Klik untuk memeriksa ulang.`}
        >
          <span className="status-dot" />
          <span>{statusText(ai)}</span>
          {ai.status !== "ready" && <RefreshCw size={12} />}
        </button>
      </div>
    </header>
  );
}
