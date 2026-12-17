import React, { useMemo, useState } from "react";
import {
  BookOpenText,
  Check,
  CheckCheck,
  Copy,
  Download,
  FileText,
  MessageCircleQuestion,
  ShieldAlert,
} from "lucide-react";
import { useToast } from "../context/ToastContext.jsx";
import RichText from "./RichText.jsx";
import { findingKey } from "../utils/doneStore.js";

const SEVERITIES = ["urgent", "major", "minor"];

function displayBookPage(value) {
  const text = String(value ?? "").trim();
  return text && text !== "-" && !/^tidak tercantum/i.test(text) ? text : "";
}

function displayGuideRef(value) {
  const text = String(value ?? "").trim();
  return text && !/^belum ditemukan/i.test(text) ? text : "";
}

function findingToText(finding, index) {
  const bookPage = displayBookPage(finding.bookPage);
  return [
    `${index + 1}. ${finding.section}`,
    `   Halaman PDF: ${finding.pdfPage}${bookPage ? ` | Halaman buku: ${bookPage}` : ""}`,
    `   Tingkat: ${finding.severity || "minor"}`,
    finding.evidence ? `   Bukti: ${finding.evidence}` : null,
    `   Temuan: ${finding.issue}`,
    `   Saran perbaikan: ${finding.suggestion}`,
    displayGuideRef(finding.guideRef) ? `   Acuan: ${displayGuideRef(finding.guideRef)}` : null,
    finding.needsVerification ? "   Status: Perlu verifikasi" : null,
  ]
    .filter(Boolean)
    .join("\n");
}

async function copyText(text, showToast, successMessage) {
  try {
    await navigator.clipboard.writeText(text);
    showToast(successMessage, "success");
  } catch {
    showToast("Gagal menyalin teks. Coba salin secara manual.", "warning");
  }
}

export default function FindingsMessage({
  summary,
  findings,
  onExport,
  onDownloadPdf,
  downloadingPdf = false,
  onAsk,
  fixed = {},
  onToggleFixed,
}) {
  const { showToast } = useToast();
  const [severityFilter, setSeverityFilter] = useState("all");

  const counts = useMemo(() => {
    const result = { urgent: 0, major: 0, minor: 0, verify: 0 };
    for (const finding of findings) {
      const severity = SEVERITIES.includes(finding.severity) ? finding.severity : "minor";
      result[severity] += 1;
      if (finding.needsVerification) result.verify += 1;
    }
    return result;
  }, [findings]);

  const entries = useMemo(
    () =>
      findings
        .map((finding, index) => ({ finding, index, key: findingKey(finding, index) }))
        .filter(({ finding }) => {
          if (severityFilter === "all") return true;
          if (severityFilter === "verify") return finding.needsVerification;
          return (finding.severity || "minor") === severityFilter;
        })
        .sort((left, right) => (Number(left.finding.pdfPage) || 0) - (Number(right.finding.pdfPage) || 0)),
    [findings, severityFilter]
  );

  const fixedCount = findings.filter((finding, index) => fixed[findingKey(finding, index)]).length;
  const progress = findings.length ? Math.round((fixedCount / findings.length) * 100) : 0;

  const filterOptions = [
    { value: "all", label: "Semua", count: findings.length },
    { value: "urgent", label: "Urgent", count: counts.urgent },
    { value: "major", label: "Major", count: counts.major },
    { value: "minor", label: "Minor", count: counts.minor },
    { value: "verify", label: "Perlu verifikasi", count: counts.verify },
  ];

  const handleCopyAll = () =>
    copyText(
      [summary, "", ...findings.map((finding, index) => findingToText(finding, index))].join("\n\n"),
      showToast,
      "Semua temuan disalin ke clipboard."
    );

  return (
    <div className="findings-message">
      {summary && <RichText className="findings-summary" text={summary} />}

      {findings.length === 0 ? (
        <p className="findings-empty">Tidak ada kandidat kesalahan yang tersimpan.</p>
      ) : (
        <>
          <div className="findings-stats">
            <div className="findings-stat stat-urgent">
              <span>Urgent</span>
              <strong>{counts.urgent}</strong>
            </div>
            <div className="findings-stat stat-major">
              <span>Major</span>
              <strong>{counts.major}</strong>
            </div>
            <div className="findings-stat stat-minor">
              <span>Minor</span>
              <strong>{counts.minor}</strong>
            </div>
            <div className="findings-stat stat-verify">
              <span>Perlu verifikasi</span>
              <strong>{counts.verify}</strong>
            </div>
          </div>

          <div className="findings-progress">
            <div className="findings-progress-label">
              <span>Progres perbaikan</span>
              <span>
                {fixedCount} dari {findings.length} sudah diperbaiki
              </span>
            </div>
            <div className="findings-progress-track" aria-hidden="true">
              <span style={{ width: `${progress}%` }} />
            </div>
          </div>

          <div className="findings-filter" role="group" aria-label="Filter tingkat temuan">
            {filterOptions.map((option) => (
              <button
                key={option.value}
                type="button"
                className={`findings-filter-btn${severityFilter === option.value ? " is-active" : ""}`}
                onClick={() => setSeverityFilter(option.value)}
                disabled={option.count === 0 && option.value !== "all"}
              >
                {option.label} <span>{option.count}</span>
              </button>
            ))}
          </div>

          {entries.length === 0 ? (
            <p className="findings-empty">Tidak ada temuan pada filter ini.</p>
          ) : (
            <ol className="finding-card-list">
              {entries.map(({ finding, index, key }) => {
                const isFixed = Boolean(fixed[key]);
                const bookPage = displayBookPage(finding.bookPage);
                const guideRef = displayGuideRef(finding.guideRef);
                const severity = finding.severity || "minor";
                return (
                  <li key={key} className={`finding-card${isFixed ? " is-fixed" : ""}`}>
                    <div className="finding-card-head">
                      <span className="finding-card-number">#{index + 1}</span>
                      <span className="finding-card-page">
                        Hal {finding.pdfPage}
                        {bookPage ? ` · buku ${bookPage}` : ""}
                      </span>
                      <strong className="finding-card-section">{finding.section}</strong>
                      <span className={`finding-severity severity-${severity}`}>{severity}</span>
                      {finding.needsVerification && (
                        <span className="finding-verify-tag">
                          <ShieldAlert size={12} />
                          Perlu verifikasi
                        </span>
                      )}
                    </div>

                    <div className={`finding-diff${finding.evidence ? "" : " is-single"}`}>
                      {finding.evidence && (
                        <div className="finding-diff-before">
                          <span className="finding-diff-label">Tertulis</span>
                          <p>{finding.evidence}</p>
                        </div>
                      )}
                      <div className="finding-diff-after">
                        <span className="finding-diff-label">Saran perbaikan</span>
                        <p>{finding.suggestion}</p>
                      </div>
                    </div>

                    <p className="finding-card-issue">
                      <strong>Temuan:</strong> {finding.issue}
                    </p>

                    {guideRef && (
                      <p className="finding-card-ref" title="Dasar dari Referensi AI">
                        <BookOpenText size={13} />
                        <span>
                          <strong>Acuan:</strong> {guideRef}
                        </span>
                      </p>
                    )}

                    <div className="finding-card-actions">
                      <button
                        type="button"
                        className="finding-action-btn"
                        onClick={() =>
                          copyText(finding.suggestion, showToast, "Saran perbaikan disalin.")
                        }
                      >
                        <Copy size={13} />
                        Salin saran
                      </button>
                      {onAsk && (
                        <button
                          type="button"
                          className="finding-action-btn"
                          onClick={() =>
                            onAsk(
                              `Jelaskan temuan nomor ${index + 1} (${finding.section}) beserta dasar pedomannya.`
                            )
                          }
                        >
                          <MessageCircleQuestion size={13} />
                          Tanya AI
                        </button>
                      )}
                      {onToggleFixed && (
                        <button
                          type="button"
                          className={`finding-action-btn finding-fix-btn${isFixed ? " is-active" : ""}`}
                          onClick={() => onToggleFixed(key)}
                          aria-pressed={isFixed}
                        >
                          <Check size={13} />
                          {isFixed ? "Sudah diperbaiki" : "Tandai selesai"}
                        </button>
                      )}
                    </div>
                  </li>
                );
              })}
            </ol>
          )}

          <div className="findings-actions">
            <button type="button" className="btn btn-secondary btn-sm" onClick={handleCopyAll}>
              <CheckCheck size={14} />
              Salin semua temuan
            </button>
            <button type="button" className="btn btn-orange btn-sm" onClick={onExport}>
              <Download size={14} />
              Export Excel
            </button>
            {onDownloadPdf && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={onDownloadPdf}
                disabled={downloadingPdf}
                title="Unduh PDF asli dengan komentar temuan di bagian yang salah"
              >
                <FileText size={14} />
                {downloadingPdf ? "Menyiapkan PDF..." : "Unduh PDF berkomentar"}
              </button>
            )}
          </div>
        </>
      )}
    </div>
  );
}
