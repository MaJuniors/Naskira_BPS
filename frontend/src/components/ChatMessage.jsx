import React from "react";
import ReferenceSources from "./ReferenceSources.jsx";
import FileAttachment from "./FileAttachment.jsx";
import FindingsMessage from "./FindingsMessage.jsx";
import RichText from "./RichText.jsx";
import { formatTime } from "../utils/format.js";

export default function ChatMessage({
  message,
  onExport,
  onDownloadPdf,
  downloadingPdf = false,
  onAsk,
  fixed,
  onToggleFixed,
}) {
  const isUser = message.role === "user";
  const isError = message.kind === "error";
  const isFindings = message.kind === "findings";
  return (
    <div className={`chat-row ${isUser ? "chat-row-user" : "chat-row-assistant"}`}>
      {!isUser && <img className="chat-avatar" src="/naskira-icon.png" alt="" />}
      <div
        className={`chat-bubble ${
          isUser ? "chat-bubble-user" : isError ? "chat-bubble-error" : "chat-bubble-assistant"
        }${isFindings ? " chat-bubble-findings" : ""}`}
      >
        {message.kind === "typing" ? (
          <div className="typing-indicator">
            <span />
            <span />
            <span />
          </div>
        ) : (
          <>
            {message.file && (
              <div className="chat-bubble-file">
                <FileAttachment file={message.file} compact />
              </div>
            )}
            {message.text && !isFindings && (
              isUser ? (
                <p className="chat-bubble-text">{message.text}</p>
              ) : (
                <RichText className="chat-bubble-text" text={message.text} />
              )
            )}
            {!isUser && message.references?.length > 0 && (
              <ReferenceSources references={message.references} />
            )}
            {isFindings && (
              <FindingsMessage
                summary={message.summary || message.text}
                findings={message.findings || []}
                onExport={onExport}
                onDownloadPdf={onDownloadPdf}
                downloadingPdf={downloadingPdf}
                onAsk={onAsk}
                fixed={fixed}
                onToggleFixed={onToggleFixed}
              />
            )}
          </>
        )}
        {message.timestamp && message.kind !== "typing" && (
          <div className="chat-bubble-time">{formatTime(message.timestamp)}</div>
        )}
      </div>
    </div>
  );
}
