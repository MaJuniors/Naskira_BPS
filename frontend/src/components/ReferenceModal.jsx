import React, { useEffect, useRef, useState } from "react";
import { BookOpenText, FileSpreadsheet, RefreshCw, Search, Trash2, Upload, X } from "lucide-react";
import { useToast } from "../context/ToastContext.jsx";
import * as chatService from "../services/chatService.js";
import { formatChatDate } from "../utils/format.js";

export default function ReferenceModal({
  open,
  onClose,
  onChanged,
  maxFileMb = 4,
  storagePersistent = null,
}) {
  const { showToast } = useToast();
  const inputRef = useRef(null);
  const [sources, setSources] = useState([]);
  const [loading, setLoading] = useState(false);
  const [knowledgeKind, setKnowledgeKind] = useState("auto");
  const [query, setQuery] = useState("");
  const [results, setResults] = useState(null);
  const [searching, setSearching] = useState(false);

  const loadSources = async () => {
    try {
      setLoading(true);
      setSources(await chatService.getKnowledgeSources());
    } catch (error) {
      showToast(error.message, "warning");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open) loadSources();
  }, [open]);

  if (!open) return null;

  const handleUpload = async (event) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (file.size > maxFileMb * 1024 * 1024) {
      showToast(
        `Ukuran referensi melebihi batas ${maxFileMb} MB pada deployment ini.`,
        "warning"
      );
      return;
    }
    try {
      setLoading(true);
      const source = await chatService.uploadKnowledgeSource(file, knowledgeKind);
      await loadSources();
      await onChanged?.();
      showToast(
        source.replacedCount > 0
          ? "Referensi versi lama diganti dan indeks AI sudah diperbarui."
          : "Referensi berhasil diindeks dan langsung siap dipakai AI.",
        "success"
      );
    } catch (error) {
      showToast(error.message, "warning");
      setLoading(false);
    }
  };

  const handleDelete = async (source) => {
    if (!window.confirm(`Hapus referensi “${source.name}”?`)) return;
    try {
      await chatService.deleteKnowledgeSource(source.id);
      await loadSources();
      await onChanged?.();
      showToast("Referensi berhasil dihapus.", "success");
    } catch (error) {
      showToast(error.message, "warning");
    }
  };

  const handleSearch = async (event) => {
    event.preventDefault();
    const text = query.trim();
    if (!text) return;
    try {
      setSearching(true);
      setResults(await chatService.searchKnowledge(text));
    } catch (error) {
      showToast(error.message, "warning");
    } finally {
      setSearching(false);
    }
  };

  const handleReindex = async () => {
    try {
      setLoading(true);
      await chatService.reindexKnowledge();
      await loadSources();
      showToast("Folder referensi selesai diperiksa ulang.", "success");
    } catch (error) {
      showToast(error.message, "warning");
      setLoading(false);
    }
  };

  return (
    <div className="modal-backdrop" role="presentation" onMouseDown={onClose}>
      <section
        className="reference-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="reference-modal-title"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="reference-modal-head">
          <div>
            <h2 id="reference-modal-title">
              <BookOpenText size={19} /> Referensi AI
            </h2>
            <p>Pedoman dan contoh pemantauan yang telah diverifikasi.</p>
          </div>
          <button type="button" className="modal-close-btn" onClick={onClose} aria-label="Tutup">
            <X size={18} />
          </button>
        </div>

        <div className="reference-modal-info">
          <strong>Dipakai AI untuk:</strong>
          <ul>
            <li>Memeriksa PDF: tiap temuan dicocokkan ke referensi dan acuannya tampil di kartu temuan.</li>
            <li>Menjawab pertanyaan di chat: jawaban menyertakan cuplikan sumber yang dipakai.</li>
            <li>Pedoman resmi menjadi aturan, contoh reviewer menjadi pola koreksi.</li>
          </ul>
          File dengan nama sama otomatis mengganti versi lama. Format PDF, XLSX, TXT, MD;
          maksimal {maxFileMb} MB.
        </div>

        <form className="reference-search" onSubmit={handleSearch}>
          <label htmlFor="reference-search-input">Cek isi referensi</label>
          <div className="reference-search-row">
            <Search size={14} className="reference-search-icon" />
            <input
              id="reference-search-input"
              type="text"
              placeholder="Contoh: penulisan satuan rupiah, judul tabel"
              value={query}
              onChange={(event) => {
                setQuery(event.target.value);
                if (!event.target.value.trim()) setResults(null);
              }}
            />
            <button type="submit" className="btn btn-secondary btn-sm" disabled={searching || !query.trim()}>
              {searching ? <RefreshCw size={14} className="spin" /> : "Cari"}
            </button>
          </div>
          {results && (
            <div className="reference-search-results">
              {results.length === 0 ? (
                <p className="reference-search-empty">
                  Tidak ada cuplikan yang cocok. AI tidak punya acuan untuk topik ini.
                </p>
              ) : (
                results.map((result, index) => (
                  <div className="reference-search-result" key={`${result.sourceId}-${index}`}>
                    <div className="reference-sources-head">
                      <strong>{result.name}</strong>
                      {result.pageLabel && <span>· {result.pageLabel}</span>}
                      <span className={`reference-kind-badge kind-${result.kind}`}>
                        {result.kindLabel}
                      </span>
                    </div>
                    <p>{result.excerpt}</p>
                  </div>
                ))
              )}
            </div>
          )}
        </form>

        {storagePersistent === false && (
          <div className="reference-storage-warning">
            Mode Vercel sementara: referensi yang diunggah dapat hilang saat cold start.
            Atur <code>DATABASE_URL</code> agar indeks dan riwayat tersimpan permanen.
          </div>
        )}

        <div className="reference-toolbar">
          <label className="reference-kind-field">
            <span>Jenis</span>
            <select value={knowledgeKind} onChange={(event) => setKnowledgeKind(event.target.value)}>
              <option value="auto">Deteksi otomatis</option>
              <option value="official">Pedoman resmi BPS</option>
              <option value="reviewer">Hasil pemantauan reviewer</option>
              <option value="supporting">Referensi pendukung</option>
            </select>
          </label>
          <button type="button" className="btn btn-primary btn-sm" onClick={() => inputRef.current?.click()}>
            <Upload size={14} /> Tambah Referensi
          </button>
          <button type="button" className="btn btn-secondary btn-sm" onClick={handleReindex} disabled={loading}>
            <RefreshCw size={14} className={loading ? "spin" : ""} /> Indeks Ulang
          </button>
          <input
            ref={inputRef}
            type="file"
            accept=".pdf,.xlsx,.txt,.md,application/pdf,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,text/plain"
            hidden
            onChange={handleUpload}
          />
        </div>

        <div className="reference-list">
          {loading && sources.length === 0 ? (
            <div className="reference-empty">
              <RefreshCw size={18} className="spin" /> Memuat referensi...
            </div>
          ) : sources.length === 0 ? (
            <div className="reference-empty">
              <FileSpreadsheet size={22} />
              <span>Belum ada referensi. Tambahkan PDF pedoman atau XLSX pemantauan lama.</span>
            </div>
          ) : (
            sources.map((source) => (
              <div className="reference-item" key={source.id}>
                <div className="reference-item-icon">
                  {source.type === "xlsx" ? <FileSpreadsheet size={17} /> : <BookOpenText size={17} />}
                </div>
                <div className="reference-item-info">
                  <strong>{source.name}</strong>
                  <span>
                    {source.kind === "official"
                      ? "PEDOMAN RESMI"
                      : source.kind === "reviewer"
                        ? "CONTOH REVIEWER"
                        : "PENDUKUNG"} · {source.type.toUpperCase()} · {source.chunkCount} bagian · {formatChatDate(source.createdAt)}
                  </span>
                </div>
                <button
                  type="button"
                  className="reference-delete-btn"
                  onClick={() => handleDelete(source)}
                  aria-label={`Hapus ${source.name}`}
                >
                  <Trash2 size={15} />
                </button>
              </div>
            ))
          )}
        </div>
      </section>
    </div>
  );
}
