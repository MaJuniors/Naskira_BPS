import React from "react";
import { FileText, X } from "lucide-react";
import { formatFileSize } from "../utils/format.js";

/**
 * Kartu kecil menampilkan nama, ukuran, dan ikon file PDF.
 * Bila `onRemove` diberikan, tombol hapus akan ditampilkan (dipakai pada
 * pratinjau di kotak prompt sebelum pesan dikirim).
 */
export default function FileAttachment({ file, onRemove, compact = false }) {
  if (!file) return null;

  return (
    <div className={`file-attachment${compact ? " file-attachment-compact" : ""}`}>
      <div className="file-attachment-icon">
        <FileText size={18} />
      </div>
      <div className="file-attachment-info">
        <div className="file-attachment-name" title={file.name}>
          {file.name}
        </div>
        <div className="file-attachment-size">{formatFileSize(file.size)}</div>
      </div>
      {onRemove && (
        <button
          type="button"
          className="file-attachment-remove"
          onClick={onRemove}
          aria-label="Hapus lampiran"
        >
          <X size={15} />
        </button>
      )}
    </div>
  );
}
