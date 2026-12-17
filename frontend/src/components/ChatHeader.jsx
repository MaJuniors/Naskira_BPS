import React from "react";
import { BookOpenText, Download, FileText, Menu, RefreshCw, RotateCcw } from "lucide-react";

function statusText(ai) {
  if (!ai || ai.status === "checking") return "Memeriksa AI...";
  if (ai.status === "ready") return "Naskira AI siap";
  if (ai.status === "missing_key") return "API key belum diatur";
  if (ai.status === "authentication_error") return "API key ditolak";
  if (ai.status === "missing_model") return "Model Cloud tidak tersedia";
  if (ai.status === "backend_offline") return "Backend belum berjalan";
  return "Groq belum terhubung";
}

export default function ChatHeader({
  onToggleSidebar,
  onOpenReferences,
  onRefreshHealth,
  chatTitle,
  chatSubtitle,
  health,
  hasFindings = false,
  busy = false,
  onRescreen,
  onExport,
  onDownloadPdf,
  downloadingPdf = false,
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
          <div className="chat-header-title">{chatTitle || "Naskira"}</div>
          {chatSubtitle && <div className="chat-header-subtitle">{chatSubtitle}</div>}
        </div>
      </div>
      <div className="chat-header-actions">
        {hasFindings && (
          <>
            <button
              type="button"
              className="btn btn-secondary btn-sm chat-header-action"
              onClick={onRescreen}
              disabled={busy}
              aria-label="Periksa ulang"
              title="Periksa ulang PDF untuk mencari temuan yang terlewat"
            >
              <RotateCcw size={14} />
              <span>Periksa ulang</span>
            </button>
            <button
              type="button"
              className="btn btn-orange btn-sm chat-header-action"
              onClick={onExport}
              disabled={busy}
              aria-label="Export Excel"
            >
              <Download size={14} />
              <span>Export Excel</span>
            </button>
            {onDownloadPdf && (
              <button
                type="button"
                className="btn btn-secondary btn-sm chat-header-action"
                onClick={onDownloadPdf}
                disabled={busy || downloadingPdf}
                aria-label="Unduh PDF berkomentar"
                title="Unduh PDF asli dengan komentar temuan di bagian yang salah"
              >
                <FileText size={14} />
                <span>{downloadingPdf ? "Menyiapkan..." : "PDF berkomentar"}</span>
              </button>
            )}
          </>
        )}
        <button
          type="button"
          className="chat-header-reference-btn"
          onClick={onOpenReferences}
          aria-label="Referensi"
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
