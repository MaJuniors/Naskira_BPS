import React, { useRef, useState } from "react";
import { UploadCloud } from "lucide-react";
import { useToast } from "../context/ToastContext.jsx";

export default function EmptyChat({ onPickFile, maxFileMb = 4, disabled = false }) {
  const inputRef = useRef(null);
  const [isDragging, setIsDragging] = useState(false);
  const { showToast } = useToast();

  const accept = (file) => {
    if (!file) return;
    if (file.type !== "application/pdf" && !file.name.toLowerCase().endsWith(".pdf")) {
      showToast("Hanya file PDF yang dapat diunggah.", "warning");
      return;
    }
    if (file.size > maxFileMb * 1024 * 1024) {
      showToast(`Ukuran file melebihi batas maksimal ${maxFileMb} MB.`, "warning");
      return;
    }
    onPickFile?.(file);
  };

  return (
    <div className="empty-chat">
      <img className="empty-chat-logo" src="/naskira-icon.png" alt="" />
      <h1 className="empty-chat-title">Periksa publikasi sesuai pedoman BPS</h1>
      <p className="empty-chat-greeting">
        Unggah PDF publikasi, lalu Naskira menandai bagian yang belum sesuai Pedoman
        Publikasi BPS.
      </p>
      <button
        type="button"
        className={`empty-dropzone${isDragging ? " is-dragging" : ""}`}
        onClick={() => inputRef.current?.click()}
        onDragOver={(event) => {
          event.preventDefault();
          setIsDragging(true);
        }}
        onDragLeave={() => setIsDragging(false)}
        onDrop={(event) => {
          event.preventDefault();
          setIsDragging(false);
          accept(event.dataTransfer.files?.[0]);
        }}
        disabled={disabled}
      >
        <UploadCloud size={36} aria-hidden="true" />
        <strong>Tarik PDF ke sini atau klik untuk memilih</strong>
        <span>Maksimal {maxFileMb} MB · pemeriksaan langsung dimulai</span>
      </button>
      <input
        ref={inputRef}
        type="file"
        accept="application/pdf,.pdf"
        hidden
        onChange={(event) => {
          accept(event.target.files?.[0]);
          event.target.value = "";
        }}
      />
    </div>
  );
}
