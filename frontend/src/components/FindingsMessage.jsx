import React, { useMemo, useState } from "react";
import { CheckCheck, Copy, Download, ShieldAlert } from "lucide-react";
import { useToast } from "../context/ToastContext.jsx";

function displayBookPage(value) {
  const text = String(value ?? "").trim();
  return text && text !== "-" ? text : "Tidak tercantum/tidak terdeteksi";
}

function findingToText(finding, index) {
  return [
    `${index + 1}. ${finding.section}`,
    `   Halaman PDF: ${finding.pdfPage} | Halaman buku: ${displayBookPage(finding.bookPage)}`,
    `   Tingkat: ${finding.severity || "minor"}`,
    finding.evidence ? `   Bukti: ${finding.evidence}` : null,
    `   Temuan: ${finding.issue}`,
    `   Saran perbaikan: ${finding.suggestion}`,
    finding.needsVerification ? "   Status: Perlu verifikasi" : null,
  ]
    .filter(Boolean)
    .join("\n");
}

export default function FindingsMessage({ summary, findings, onExport }) {
  const { showToast } = useToast();
  const [copied, setCopied] = useState(false);
  const [severityFilter, setSeverityFilter] = useState("all");

  const filterOptions = useMemo(() => {
    const counts = findings.reduce(
      (result, finding) => {
        const severity = finding.severity || "minor";
        result[severity] = (result[severity] || 0) + 1;
        return result;
      },
      { urgent: 0, major: 0, minor: 0 }
    );
    return [
      { value: "all", label: "Semua", count: findings.length },
      { value: "urgent", label: "Urgent", count: counts.urgent },
      { value: "major", label: "Major", count: counts.major },
      { value: "minor", label: "Minor", count: counts.minor },
    ];
  }, [findings]);

  const groupedFindings = useMemo(() => {
    const entries = findings
      .map((finding, originalIndex) => ({ finding, originalIndex }))
      .filter(({ finding }) =>
        severityFilter === "all" ? true : (finding.severity || "minor") === severityFilter
      );
    const groups = new Map();
    for (const entry of entries) {
      const page = Number(entry.finding.pdfPage) || 1;
      if (!groups.has(page)) groups.set(page, []);
      groups.get(page).push(entry);
    }
    return [...groups.entries()].sort(([left], [right]) => left - right);
  }, [findings, severityFilter]);

  const handleCopy = async () => {
    const text = [summary, "", ...findings.map((finding, index) => findingToText(finding, index))].join(
      "\n\n"
    );
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      showToast("Ringkasan temuan disalin ke clipboard.", "success");
      setTimeout(() => setCopied(false), 2000);
    } catch {
      showToast("Gagal menyalin teks. Coba salin secara manual.", "warning");
    }
  };

  return (
    <div className="findings-message">
      <p className="findings-summary">{summary}</p>
      {findings.length === 0 ? (
        <p className="findings-empty">Tidak ada kandidat kesalahan yang tersimpan.</p>
      ) : (
        <>
          <div className="findings-filter" role="group" aria-label="Filter tingkat temuan">
            {filterOptions.map((option) => (
              <button
                key={option.value}
                type="button"
                className={`findings-filter-btn${severityFilter === option.value ? " is-active" : ""}`}
                onClick={() => setSeverityFilter(option.value)}
                disabled={option.count === 0}
              >
                {option.label} <span>{option.count}</span>
              </button>
            ))}
          </div>

          {groupedFindings.length === 0 ? (
            <p className="findings-empty">Tidak ada temuan pada filter ini.</p>
          ) : (
            <div className="findings-page-list">
              {groupedFindings.map(([pdfPage, entries]) => {
                const bookPages = [
                  ...new Set(entries.map(({ finding }) => displayBookPage(finding.bookPage))),
                ];
                return (
                  <section className="findings-page-group" key={pdfPage}>
                    <div className="findings-page-header">
                      <strong>Halaman PDF {pdfPage}</strong>
                      <span>Halaman buku {bookPages.join(", ")}</span>
                      <span>{entries.length} kesalahan</span>
                    </div>
                    <ol className="findings-list">
                      {entries.map(({ finding, originalIndex }) => (
                        <li key={finding.id || originalIndex} className="finding-item">
                          <div className="finding-item-head">
                            <span className="finding-item-number">{originalIndex + 1}.</span>
                            <span className="finding-item-section">{finding.section}</span>
                            <span className={`finding-severity severity-${finding.severity || "minor"}`}>
                              {finding.severity || "minor"}
                            </span>
                            {finding.needsVerification && (
                              <span className="finding-verify-tag">
                                <ShieldAlert size={12} />
                                Perlu verifikasi
                              </span>
                            )}
                          </div>
                          {finding.evidence && (
                            <p className="finding-item-row finding-item-evidence">
                              <span className="finding-item-label">Bukti: </span>
                              {finding.evidence}
                            </p>
                          )}
                          <p className="finding-item-row">
                            <span className="finding-item-label">Temuan: </span>
                            {finding.issue}
                          </p>
                          <p className="finding-item-row">
                            <span className="finding-item-label">Saran perbaikan: </span>
                            {finding.suggestion}
                          </p>
                        </li>
                      ))}
                    </ol>
                  </section>
                );
              })}
            </div>
          )}
        </>
      )}

      <div className="findings-actions">
        <button type="button" className="btn btn-secondary btn-sm" onClick={handleCopy}>
          {copied ? <CheckCheck size={14} /> : <Copy size={14} />}
          Salin
        </button>
        <button type="button" className="btn btn-orange btn-sm" onClick={onExport}>
          <Download size={14} />
          Unduh Hasil XLSX
        </button>
      </div>
    </div>
  );
}
