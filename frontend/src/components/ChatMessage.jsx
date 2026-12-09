import React from "react";
import FileAttachment from "./FileAttachment.jsx";
import FindingsMessage from "./FindingsMessage.jsx";
import { formatTime } from "../utils/format.js";

export default function ChatMessage({ message, onExport }) {
  const isUser = message.role === "user";
  const isError = message.kind === "error";
  return (
    <div className={`chat-row ${isUser ? "chat-row-user" : "chat-row-assistant"}`}>
      <div
        className={`chat-bubble ${
          isUser ? "chat-bubble-user" : isError ? "chat-bubble-error" : "chat-bubble-assistant"
        }`}
      >
        {message.kind === "typing" ? (
          <div className="typing-indicator">
            <span />
            <span />
            <span />
          </div>
        ) : (
          <>
            {message.text && <p className="chat-bubble-text">{message.text}</p>}
            {message.file && (
              <div className="chat-bubble-file">
                <FileAttachment file={message.file} compact />
              </div>
            )}
            {message.kind === "findings" && (
              <FindingsMessage
                summary={message.summary}
                findings={message.findings || []}
                onExport={onExport}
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
