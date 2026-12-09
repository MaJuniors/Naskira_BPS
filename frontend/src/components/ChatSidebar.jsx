import React from "react";
import {
  BookOpenText,
  FileCheck2,
  FileClock,
  MessageSquare,
  Plus,
  Search,
  Trash2,
} from "lucide-react";
import { formatChatDate } from "../utils/format.js";

export default function ChatSidebar({
  chats,
  activeChatId,
  onSelectChat,
  onDeleteChat,
  onNewChat,
  onOpenReferences,
  searchQuery,
  onSearchChange,
  isOpen,
  onClose,
  storagePersistent,
  storageMode,
}) {
  return (
    <>
      {isOpen && <div className="sidebar-overlay" onClick={onClose} />}
      <aside className={`chat-sidebar${isOpen ? " is-open" : ""}`}>
        <div className="sidebar-brand">
          <img
            className="sidebar-brand-image"
            src="/naskira-brand.webp"
            alt="Naskira — Asisten Standardisasi Publikasi BPS"
          />
        </div>

        <div className="sidebar-new-chat-wrap">
          <button type="button" className="btn btn-primary btn-block" onClick={onNewChat}>
            <Plus size={16} />
            Chat Baru
          </button>
        </div>

        <div className="sidebar-search">
          <Search size={14} className="sidebar-search-icon" />
          <input
            type="text"
            placeholder="Cari riwayat percakapan..."
            value={searchQuery}
            onChange={(event) => onSearchChange(event.target.value)}
          />
        </div>

        <div className="sidebar-history">
          {chats.length === 0 ? (
            <div className="sidebar-history-empty">
              <MessageSquare size={20} />
              <span>Belum ada riwayat percakapan.</span>
            </div>
          ) : (
            <ul className="sidebar-history-list">
              {chats.map((chat) => (
                <li key={chat.id} className="sidebar-history-row">
                  <button
                    type="button"
                    className={`sidebar-history-item${chat.id === activeChatId ? " active" : ""}`}
                    onClick={() => onSelectChat(chat.id)}
                    title={chat.title}
                  >
                    <span className="sidebar-history-item-title">{chat.title}</span>
                    <span className="sidebar-history-item-meta">
                      {chat.status === "final" ? <FileCheck2 size={12} /> : <FileClock size={12} />}
                      {formatChatDate(chat.date)}
                      {chat.findingCount > 0 ? ` · ${chat.findingCount} temuan` : ""}
                      {chat.analysisState?.runCount > 1
                        ? ` · ${chat.analysisState.runCount}x diperiksa`
                        : ""}
                    </span>
                  </button>
                  <button
                    type="button"
                    className="sidebar-history-delete"
                    onClick={() => onDeleteChat(chat.id, chat.title)}
                    aria-label={`Hapus riwayat ${chat.title}`}
                    title="Hapus riwayat"
                  >
                    <Trash2 size={14} />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="sidebar-footer">
          <button type="button" className="sidebar-reference-btn" onClick={onOpenReferences}>
            <BookOpenText size={15} />
            Referensi AI
          </button>
          <div>
            Internal &middot; Badan Pusat Statistik
            <br />
            Versi 2.2 &middot; Ollama Cloud
          </div>
          {storagePersistent !== null && (
            <div
              className={`sidebar-storage${storagePersistent ? " is-persistent" : " is-temporary"}`}
              title={
                storagePersistent
                  ? `Penyimpanan aktif: ${storageMode}`
                  : "Vercel tanpa DATABASE_URL dapat kehilangan riwayat saat cold start."
              }
            >
              <span />
              {storagePersistent ? "Riwayat tersimpan" : "Riwayat sementara"}
            </div>
          )}
        </div>
      </aside>
    </>
  );
}
