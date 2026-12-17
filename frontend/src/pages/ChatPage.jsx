import React, { useEffect, useMemo, useRef, useState } from "react";
import ChatSidebar from "../components/ChatSidebar.jsx";
import ChatHeader from "../components/ChatHeader.jsx";
import ChatMessage from "../components/ChatMessage.jsx";
import ProcessingMessage from "../components/ProcessingMessage.jsx";
import ChatComposer from "../components/ChatComposer.jsx";
import EmptyChat from "../components/EmptyChat.jsx";
import ReferenceModal from "../components/ReferenceModal.jsx";
import { useToast } from "../context/ToastContext.jsx";
import * as chatService from "../services/chatService.js";
import {
  CONTINUE_PROMPT,
  DEFAULT_PROMPT_ON_EMPTY,
  FOLLOW_UP_SUGGESTIONS,
  MAX_AUTO_CONTINUE,
  RESCREEN_PROMPT,
} from "../utils/prompts.js";
import { loadFixedFindings, saveFixedFindings } from "../utils/doneStore.js";
import { formatChatDate } from "../utils/format.js";

function makeMessageId() {
  return `pending_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

function deriveTitle({ text, file }) {
  if (file) return file.name.replace(/\.pdf$/i, "").slice(0, 80);
  const trimmed = (text || "").trim();
  if (!trimmed) return "Percakapan Baru";
  return trimmed.length > 60 ? `${trimmed.slice(0, 60)}...` : trimmed;
}

const INITIAL_PROCESSING = {
  active: false,
  step: 0,
  detail: "",
  findingCount: 0,
  batch: 0,
  batchTotal: 0,
  rejectedCount: 0,
  findings: [],
  streamedText: "",
  mode: "analysis",
};

export default function ChatPage() {
  const { showToast } = useToast();
  const [chatSummaries, setChatSummaries] = useState([]);
  const [activeChat, setActiveChat] = useState(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [referenceModalOpen, setReferenceModalOpen] = useState(false);
  const [pendingMessages, setPendingMessages] = useState([]);
  const [processing, setProcessing] = useState(INITIAL_PROCESSING);
  const [isSending, setIsSending] = useState(false);
  const [isCancelling, setIsCancelling] = useState(false);
  const [health, setHealth] = useState({
    ai: { status: "checking", message: "Memeriksa AI..." },
  });
  const [appConfig, setAppConfig] = useState({
    maxFileMb: 4,
    storagePersistent: null,
    storageMode: "checking",
  });
  const [fixedFindings, setFixedFindings] = useState(loadFixedFindings);
  const messagesEndRef = useRef(null);
  const activeRequestControllerRef = useRef(null);
  const cancelRequestedRef = useRef(false);
  // Server di Vercel dibatasi beberapa menit per permintaan, sehingga PDF
  // tebal berhenti di tengah (mis. AI baru sampai halaman 9 dari 130).
  // Lanjutkan otomatis dari halaman terakhir sampai seluruh dokumen selesai.
  const [autoContinue, setAutoContinue] = useState(null);
  const autoContinueRoundsRef = useRef(0);
  const lastResumePageRef = useRef(0);

  const refreshHistory = async () => {
    const chats = await chatService.getChatHistory();
    setChatSummaries(chats);
    return chats;
  };

  const refreshHealth = async () => {
    try {
      setHealth((current) => ({
        ...current,
        ai: { status: "checking", message: "Memeriksa AI..." },
      }));
      setHealth(await chatService.getHealth());
    } catch (error) {
      setHealth({
        ai: {
          status: "backend_offline",
          ready: false,
          message: "Backend belum berjalan.",
          detail: error.message,
        },
      });
    }
  };

  useEffect(() => {
    Promise.allSettled([
      refreshHistory(),
      refreshHealth(),
      chatService.getConfig().then(setAppConfig),
    ]).then((results) => {
      if (results[0].status === "rejected") {
        showToast("Backend belum dapat memuat riwayat. Periksa deployment atau server API.", "warning");
      }
    });
  }, []);

  const allMessages = useMemo(() => {
    const saved = activeChat?.messages || [];
    return [...saved, ...pendingMessages];
  }, [activeChat, pendingMessages]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [allMessages.length, processing.step, processing.detail, processing.findingCount]);

  const activeFindingsCount = useMemo(() => {
    const saved = activeChat?.messages || [];
    for (let index = saved.length - 1; index >= 0; index -= 1) {
      if (saved[index].kind === "findings") return (saved[index].findings || []).length;
    }
    return 0;
  }, [activeChat]);
  const hasFindings = activeFindingsCount > 0;

  const fixedByChat = useMemo(
    () =>
      Object.fromEntries(
        Object.entries(fixedFindings).map(([chatId, keys]) => [
          chatId,
          Object.values(keys || {}).filter(Boolean).length,
        ])
      ),
    [fixedFindings]
  );

  const handleToggleFixed = (findingId) => {
    if (!activeChat?.id) return;
    setFixedFindings((current) => {
      const chatMarks = { ...(current[activeChat.id] || {}) };
      if (chatMarks[findingId]) delete chatMarks[findingId];
      else chatMarks[findingId] = true;
      const next = { ...current, [activeChat.id]: chatMarks };
      saveFixedFindings(next);
      return next;
    });
  };

  const chatSubtitle = activeChat
    ? [
        activeChat.fileName,
        activeChat.analysisState?.totalPages
          ? `${activeChat.analysisState.totalPages} halaman`
          : null,
        activeChat.date ? `diperbarui ${formatChatDate(activeChat.date)}` : null,
      ]
        .filter(Boolean)
        .join(" · ")
    : "";

  const filteredChatSummaries = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    if (!query) return chatSummaries;
    return chatSummaries.filter((chat) => chat.title.toLowerCase().includes(query));
  }, [chatSummaries, searchQuery]);

  const handleNewChat = () => {
    if (isSending) return;
    setActiveChat(null);
    setPendingMessages([]);
    setProcessing(INITIAL_PROCESSING);
    setSidebarOpen(false);
  };

  const handleSelectChat = async (chatId) => {
    if (isSending) return;
    try {
      setActiveChat(await chatService.getChatById(chatId));
      setPendingMessages([]);
      setSidebarOpen(false);
    } catch (error) {
      showToast(error.message, "warning");
    }
  };

  const handleDeleteChat = async (chatId, chatTitle) => {
    if (isSending) {
      showToast("Tunggu proses AI selesai sebelum menghapus riwayat.", "warning");
      return;
    }
    const approved = window.confirm(
      `Hapus riwayat “${chatTitle}”? Percakapan, PDF tersimpan, dan temuannya akan dihapus.`
    );
    if (!approved) return;
    try {
      await chatService.deleteChat(chatId);
      if (activeChat?.id === chatId) setActiveChat(null);
      setFixedFindings((current) => {
        if (!current[chatId]) return current;
        const next = { ...current };
        delete next[chatId];
        saveFixedFindings(next);
        return next;
      });
      await refreshHistory();
      showToast("Riwayat berhasil dihapus.", "success");
    } catch (error) {
      showToast(error.message, "warning");
    }
  };

  const handleExport = async () => {
    if (!activeChat) return;
    try {
      const result = await chatService.exportAnalysis(activeChat.id);
      showToast(result.message, "success");
    } catch (error) {
      showToast(error.message, "warning");
    }
  };

  const handleCancel = async () => {
    if (!isSending || !activeChat?.id || isCancelling) return;
    cancelRequestedRef.current = true;
    setIsCancelling(true);
    setProcessing((current) => ({
      ...current,
      detail: "Menghentikan proses AI dan menyimpan hasil yang sudah selesai...",
    }));
    try {
      const result = await chatService.cancelAnalysis(activeChat.id);
      if (!result.cancelled) {
        showToast(result.message, "warning");
      }
    } catch (error) {
      showToast(error.message, "warning");
    } finally {
      // Jalur server tetap menjadi pembatalan utama agar checkpoint tersimpan.
      // Abort browser adalah pagar pengaman bila stream cloud belum menutup.
      const controller = activeRequestControllerRef.current;
      window.setTimeout(() => {
        if (activeRequestControllerRef.current === controller) controller?.abort();
      }, 1500);
    }
  };

  const handleSend = async ({ text, file, auto = false }) => {
    if (isSending || (!text && !file)) return;
    if (!auto) {
      autoContinueRoundsRef.current = 0;
      lastResumePageRef.current = 0;
    }
    setAutoContinue(null);
    const finalText = text || (file ? DEFAULT_PROMPT_ON_EMPTY : "");
    let chat = activeChat;
    try {
      if (!chat) {
        chat = await chatService.createChat({ title: deriveTitle({ text, file }) });
        setActiveChat(chat);
      }

      const optimisticUserMessage = {
        id: makeMessageId(),
        role: "user",
        kind: file ? "file" : "text",
        text: finalText,
        file: file ? { name: file.name, size: file.size } : null,
        timestamp: new Date().toISOString(),
      };
      setActiveChat((current) => {
        const base = current?.id === chat.id ? current : chat;
        return {
          ...base,
          messages: [...(base.messages || []), optimisticUserMessage],
        };
      });
      setIsSending(true);
      setIsCancelling(false);
      cancelRequestedRef.current = false;
      const requestController = new AbortController();
      activeRequestControllerRef.current = requestController;
      setSidebarOpen(false);
      setProcessing({
        active: true,
        step: 0,
        detail: file
          ? appConfig.uploadMode === "blob"
            ? "Mengunggah PDF ke penyimpanan sementara"
            : "Mengirim PDF ke backend"
          : "Mengirim instruksi ke Groq",
        findingCount: 0,
        batch: 0,
        batchTotal: 0,
        rejectedCount: 0,
        findings: [],
        streamedText: "",
        mode: file ? "analysis" : "followup",
      });
      setPendingMessages([{ id: "processing", kind: "processing" }]);

      await chatService.sendMessage(chat.id, finalText, file, async (event) => {
        if (event.type === "progress") {
          setProcessing((current) => ({
            ...current,
            step: event.step ?? current.step,
            detail: event.detail || event.label || current.detail,
            batch: event.batch ?? current.batch,
            batchTotal: event.batchTotal ?? current.batchTotal,
            mode: event.mode || current.mode,
          }));
        }
        if (event.type === "finding_batch") {
          setProcessing((current) => ({
            ...current,
            findingCount: event.count ?? current.findingCount,
            batch: event.batch ?? current.batch,
            batchTotal: event.batchTotal ?? current.batchTotal,
            rejectedCount: event.totalRejected ?? current.rejectedCount,
            findings: event.findings || current.findings,
            detail: `Kelompok ${event.batch}/${event.batchTotal} selesai diperiksa`,
            mode: "analysis",
          }));
        }
        if (event.type === "text_delta") {
          setProcessing((current) => ({
            ...current,
            step: 1,
            streamedText: `${current.streamedText || ""}${event.delta || ""}`,
            detail: "Jawaban sedang ditulis langsung oleh AI...",
          }));
        }
        if (event.type === "cancelled") {
          cancelRequestedRef.current = true;
        }
      }, {
        signal: requestController.signal,
        uploadMode: appConfig.uploadMode,
        onUploadProgress: (percentage) =>
          setProcessing((current) => ({
            ...current,
            detail: `Mengunggah PDF ke penyimpanan sementara · ${percentage}%`,
          })),
      });

      const refreshed = await chatService.getChatById(chat.id);
      setActiveChat(refreshed);
      await refreshHistory();
      const state = refreshed?.analysisState || {};
      const resumeFrom = Number(state.resumeFromPage) || 0;
      if (
        !cancelRequestedRef.current &&
        state.status === "partial" &&
        resumeFrom > lastResumePageRef.current &&
        autoContinueRoundsRef.current < MAX_AUTO_CONTINUE
      ) {
        autoContinueRoundsRef.current += 1;
        lastResumePageRef.current = resumeFrom;
        setAutoContinue({ chatId: chat.id, fromPage: resumeFrom });
      }
    } catch (error) {
      const wasCancelled = cancelRequestedRef.current || error?.name === "AbortError";
      if (!wasCancelled) showToast(error.message, "warning");
      if (chat?.id) {
        try {
          setActiveChat(await chatService.getChatById(chat.id));
          await refreshHistory();
        } catch {
          // Backend mungkin belum berjalan; biarkan pesan optimistis tetap terlihat.
        }
      }
      if (!wasCancelled) await refreshHealth();
    } finally {
      const wasCancelled = cancelRequestedRef.current;
      activeRequestControllerRef.current = null;
      setPendingMessages([]);
      setProcessing(INITIAL_PROCESSING);
      setIsSending(false);
      setIsCancelling(false);
      cancelRequestedRef.current = false;
      if (wasCancelled) {
        showToast(
          "Proses dibatalkan. Anda tetap berada di percakapan ini dan hasil yang sudah selesai tersimpan.",
          "success"
        );
      }
    }
  };

  useEffect(() => {
    if (!autoContinue || isSending) return;
    if (activeChat?.id !== autoContinue.chatId) {
      setAutoContinue(null);
      return;
    }
    const timer = window.setTimeout(
      () => handleSend({ text: CONTINUE_PROMPT, file: null, auto: true }),
      800
    );
    return () => window.clearTimeout(timer);
  }, [autoContinue, isSending, activeChat?.id]);

  return (
    <div className="chat-app-shell">
      <ChatSidebar
        chats={filteredChatSummaries}
        activeChatId={activeChat?.id}
        onSelectChat={handleSelectChat}
        onDeleteChat={handleDeleteChat}
        onNewChat={handleNewChat}
        onOpenReferences={() => setReferenceModalOpen(true)}
        searchQuery={searchQuery}
        onSearchChange={setSearchQuery}
        isOpen={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
        storagePersistent={appConfig.storagePersistent}
        storageMode={appConfig.storageMode}
        fixedByChat={fixedByChat}
      />

      <div className="chat-main">
        <ChatHeader
          onToggleSidebar={() => setSidebarOpen((value) => !value)}
          onOpenReferences={() => setReferenceModalOpen(true)}
          onRefreshHealth={refreshHealth}
          chatTitle={activeChat?.title}
          chatSubtitle={chatSubtitle}
          health={health}
          hasFindings={hasFindings}
          busy={isSending}
          onRescreen={() => handleSend({ text: RESCREEN_PROMPT, file: null })}
          onExport={handleExport}
        />

        <div className="chat-scroll-area">
          <div className="chat-content-inner">
            {allMessages.length === 0 ? (
              <EmptyChat
                onPickFile={(file) => handleSend({ text: "", file })}
                maxFileMb={appConfig.maxFileMb || 4}
                disabled={isSending}
              />
            ) : (
              <div className="chat-message-list">
                {allMessages.map((message) =>
                  message.kind === "processing" ? (
                    <ProcessingMessage
                      key={message.id}
                      activeStepIndex={processing.step}
                      detail={processing.detail}
                      findingCount={processing.findingCount}
                      batch={processing.batch}
                      batchTotal={processing.batchTotal}
                      rejectedCount={processing.rejectedCount}
                      findings={processing.findings}
                      streamedText={processing.streamedText}
                      mode={processing.mode}
                    />
                  ) : (
                    <ChatMessage
                      key={message.id}
                      message={message}
                      onExport={handleExport}
                      onAsk={isSending ? undefined : (text) => handleSend({ text, file: null })}
                      fixed={fixedFindings[activeChat?.id] || {}}
                      onToggleFixed={activeChat?.id ? handleToggleFixed : undefined}
                    />
                  )
                )}
                <div ref={messagesEndRef} />
              </div>
            )}
          </div>
        </div>

        <ChatComposer
          onSend={handleSend}
          disabled={isSending}
          isProcessing={isSending}
          onCancel={handleCancel}
          isCancelling={isCancelling}
          maxFileMb={appConfig.maxFileMb || 4}
          suggestions={hasFindings ? FOLLOW_UP_SUGGESTIONS : []}
        />
      </div>

      <ReferenceModal
        open={referenceModalOpen}
        onClose={() => setReferenceModalOpen(false)}
        onChanged={refreshHealth}
        maxFileMb={appConfig.referenceMaxFileMb || appConfig.maxFileMb || 4}
        storagePersistent={appConfig.storagePersistent}
      />
    </div>
  );
}
