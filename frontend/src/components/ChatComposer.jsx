import React, { useRef, useState } from "react";
import { Paperclip, ArrowUp, FileUp, Loader2, Square } from "lucide-react";
import FileAttachment from "./FileAttachment.jsx";
import { useToast } from "../context/ToastContext.jsx";

export default function ChatComposer({
  onSend,
  disabled,
  isProcessing = false,
  onCancel,
  isCancelling = false,
  maxFileMb = 4,
  suggestions = [],
}) {
  const [text, setText] = useState("");
  const [file, setFile] = useState(null);
  const [isDragging, setIsDragging] = useState(false);
  const fileInputRef = useRef(null);
  const textareaRef = useRef(null);
  const { showToast } = useToast();

  const validateAndSetFile = (candidate) => {
    if (!candidate) return;
    if (candidate.type !== "application/pdf" && !candidate.name.toLowerCase().endsWith(".pdf")) {
      showToast("Hanya file PDF yang dapat diunggah.", "warning");
      return;
    }
    if (candidate.size > maxFileMb * 1024 * 1024) {
      showToast(`Ukuran file melebihi batas maksimal ${maxFileMb} MB.`, "warning");
      return;
    }
    setFile(candidate);
  };

  const handleFileInputChange = (e) => {
    validateAndSetFile(e.target.files?.[0]);
    e.target.value = "";
  };

  const handleDrop = (e) => {
    e.preventDefault();
    setIsDragging(false);
    validateAndSetFile(e.dataTransfer.files?.[0]);
  };

  const autoGrow = (el) => {
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  };

  const handleSend = () => {
    if (disabled) return;
    if (!text.trim() && !file) return;
    onSend({ text: text.trim(), file });
    setText("");
    setFile(null);
    if (textareaRef.current) {
      textareaRef.current.style.height = "auto";
    }
  };

  const handleKeyDown = (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const canSend = !disabled && (text.trim().length > 0 || !!file);

  return (
    <div className="composer-wrap">
      {suggestions.length > 0 && !disabled && (
        <div className="composer-suggestions" aria-label="Saran pertanyaan">
          {suggestions.map((suggestion) => (
            <button
              key={suggestion}
              type="button"
              className="composer-suggestion"
              onClick={() => onSend({ text: suggestion, file: null })}
            >
              {suggestion}
            </button>
          ))}
        </div>
      )}
      <div
        className={`composer${isDragging ? " composer-dragging" : ""}`}
        onDragOver={(e) => {
          e.preventDefault();
          setIsDragging(true);
        }}
        onDragLeave={() => setIsDragging(false)}
        onDrop={handleDrop}
      >
        {isDragging && (
          <div className="composer-drop-overlay">
            <FileUp size={22} />
            <span>Lepaskan file PDF di sini</span>
          </div>
        )}

        {file && (
          <div className="composer-file-preview">
            <FileAttachment file={file} onRemove={() => setFile(null)} />
          </div>
        )}

        <div className="composer-input-row">
          <button
            type="button"
            className="composer-icon-btn"
            onClick={() => fileInputRef.current?.click()}
            aria-label="Lampirkan file PDF"
            disabled={disabled}
          >
            <Paperclip size={19} />
          </button>

          <input
            ref={fileInputRef}
            type="file"
            accept="application/pdf,.pdf"
            hidden
            onChange={handleFileInputChange}
          />

          <textarea
            ref={textareaRef}
            className="composer-textarea"
            placeholder="Tanya pedoman atau unggah PDF..."
            rows={1}
            value={text}
            disabled={disabled}
            onChange={(e) => {
              setText(e.target.value);
              autoGrow(e.target);
            }}
            onKeyDown={handleKeyDown}
          />

          {isProcessing ? (
            <button
              type="button"
              className="composer-stop-btn"
              onClick={onCancel}
              disabled={isCancelling}
              aria-label="Batalkan proses AI"
              title="Batalkan proses AI"
            >
              {isCancelling ? <Loader2 size={17} className="spin" /> : <Square size={14} />}
            </button>
          ) : (
            <button
              type="button"
              className="composer-send-btn"
              onClick={handleSend}
              disabled={!canSend}
              aria-label="Kirim pesan"
            >
              <ArrowUp size={18} />
            </button>
          )}
        </div>
      </div>
      <div className="composer-hint">
        {isProcessing
          ? "AI sedang memproses. Tombol berhenti tersedia di kanan bawah."
          : `Hanya menerima file PDF, maksimal ${maxFileMb} MB.`}
      </div>
    </div>
  );
}
