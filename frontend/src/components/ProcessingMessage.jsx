import React from "react";
import { Check, Loader2 } from "lucide-react";
import RichText from "./RichText.jsx";

const ANALYSIS_STEPS = [
  "Membaca dokumen",
  "Memetakan halaman",
  "Membandingkan dengan pedoman",
  "Memeriksa bahasa dan tata letak",
  "Menyusun temuan",
];
const FOLLOW_UP_STEPS = ["Memahami instruksi", "Menyusun jawaban"];

export default function ProcessingMessage({
  activeStepIndex,
  detail,
  findingCount,
  batch,
  batchTotal,
  rejectedCount,
  findings = [],
  streamedText = "",
  mode = "analysis",
}) {
  const steps = mode === "followup" ? FOLLOW_UP_STEPS : ANALYSIS_STEPS;
  const safeIndex = Math.min(activeStepIndex, steps.length - 1);
  return (
    <div className="chat-row chat-row-assistant">
      <img className="chat-avatar" src="/naskira-icon.png" alt="" />
      <div className="chat-bubble chat-bubble-assistant processing-bubble">
        <div className="processing-steps">
          {steps.map((step, index) => {
            const isDone = index < safeIndex;
            const isActive = index === safeIndex;
            return (
              <div
                key={step}
                className={`processing-step${isDone ? " is-done" : ""}${isActive ? " is-active" : ""}`}
              >
                <span className="processing-step-icon">
                  {isDone ? (
                    <Check size={13} />
                  ) : isActive ? (
                    <Loader2 size={13} className="spin" />
                  ) : (
                    <span className="processing-step-dot" />
                  )}
                </span>
                <span>{step}</span>
              </div>
            );
          })}
        </div>
        {mode === "analysis" && batchTotal > 0 && (
          <div className="processing-batch-progress">
            <div className="processing-batch-label">
              <span>Kelompok {batch || 1} dari {batchTotal}</span>
              <span>{Math.round(((batch || 1) / batchTotal) * 100)}%</span>
            </div>
            <div className="processing-progress-track" aria-hidden="true">
              <span
                className="processing-progress-value"
                style={{ width: `${Math.min(100, ((batch || 1) / batchTotal) * 100)}%` }}
              />
            </div>
          </div>
        )}
        {detail && <div className="processing-detail">{detail}</div>}
        {streamedText && <RichText className="processing-streamed-text" text={streamedText} />}
        {findingCount > 0 && (
          <div className="processing-count">{findingCount} kandidat temuan terkumpul</div>
        )}
        {mode === "analysis" && findings.length > 0 && (
          <div className="processing-findings-preview">
            <div className="processing-preview-title">Temuan sementara</div>
            <ol>
              {findings.slice(0, 6).map((finding, index) => (
                <li key={finding.id || `${finding.pdfPage}-${index}`}>
                  <span>Halaman PDF {finding.pdfPage}</span>
                  {finding.issue}
                </li>
              ))}
            </ol>
            {findings.length > 6 && (
              <div className="processing-preview-more">
                +{findings.length - 6} temuan lain sudah tersimpan sementara
              </div>
            )}
          </div>
        )}
        {rejectedCount > 0 && (
          <div className="processing-filtered">
            {rejectedCount} keluaran lemah otomatis disaring
          </div>
        )}
      </div>
    </div>
  );
}
