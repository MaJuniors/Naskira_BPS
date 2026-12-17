const API_BASE = (import.meta.env.VITE_API_BASE || "").replace(/\/$/, "");
const BLOB_MULTIPART_THRESHOLD = 5 * 1024 * 1024;

async function parseError(response) {
  try {
    const payload = await response.json();
    return payload.detail || payload.message || `Permintaan gagal (${response.status}).`;
  } catch {
    if (response.status === 413) {
      return "File terlalu besar untuk dikirim langsung ke server. Aktifkan upload Vercel Blob atau gunakan PDF yang lebih kecil.";
    }
    if (response.status === 404) {
      return "Endpoint API tidak ditemukan di server (404). Periksa konfigurasi deployment.";
    }
    return `Permintaan gagal (${response.status}).`;
  }
}

function blobSafeName(name) {
  const base = (name || "publikasi.pdf")
    .replace(/\.pdf$/i, "")
    .normalize("NFKD")
    .replace(/[^A-Za-z0-9._-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 80);
  return `${base || "publikasi"}.pdf`;
}

async function uploadPdfToBlob(chatId, file, { signal, onUploadProgress } = {}) {
  try {
    // Loaded only when a large-PDF upload actually happens.
    const { upload: uploadToBlob } = await import("@vercel/blob/client");
    const result = await uploadToBlob(
      `naskira-uploads/${chatId}/${blobSafeName(file.name)}`,
      file,
      {
        access: "private",
        contentType: "application/pdf",
        handleUploadUrl: `${API_BASE}/api/uploads/blob-token`,
        clientPayload: JSON.stringify({ chatId }),
        multipart: file.size > BLOB_MULTIPART_THRESHOLD,
        abortSignal: signal,
        onUploadProgress: onUploadProgress
          ? ({ percentage }) => onUploadProgress(Math.round(percentage || 0))
          : undefined,
      }
    );
    return result.pathname;
  } catch (error) {
    if (error?.name === "AbortError" || signal?.aborted) throw error;
    const detail = (error?.message || "").replace(/^Vercel Blob:\s*/, "");
    throw new Error(`Upload PDF ke penyimpanan gagal${detail ? `: ${detail}` : "."}`);
  }
}

async function request(path, options = {}) {
  const response = await fetch(`${API_BASE}${path}`, options);
  if (!response.ok) throw new Error(await parseError(response));
  if (response.status === 204) return null;
  return response.json();
}

export function getHealth() {
  return request("/api/health");
}

export function getConfig() {
  return request("/api/config");
}

export function getChatHistory() {
  return request("/api/chats");
}

export function getChatById(chatId) {
  return request(`/api/chats/${encodeURIComponent(chatId)}`);
}

export function createChat({ title } = {}) {
  return request("/api/chats", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title: title || "Percakapan Baru" }),
  });
}

export function deleteChat(chatId) {
  return request(`/api/chats/${encodeURIComponent(chatId)}`, { method: "DELETE" });
}

export function cancelAnalysis(chatId) {
  return request(`/api/chats/${encodeURIComponent(chatId)}/cancel`, { method: "POST" });
}

export async function sendMessage(
  chatId,
  message,
  file,
  onEvent,
  { signal, uploadMode = "direct", onUploadProgress } = {}
) {
  const body = new FormData();
  body.append("message", message || "");
  if (file && uploadMode === "blob") {
    // PDFs up to 50 MB go straight from the browser to private Vercel Blob
    // storage; the function then receives only a small reference.
    const pathname = await uploadPdfToBlob(chatId, file, { signal, onUploadProgress });
    body.append("blob_pathname", pathname);
    body.append("file_name", file.name);
  } else if (file) {
    body.append("file", file, file.name);
  }

  const response = await fetch(
    `${API_BASE}/api/chats/${encodeURIComponent(chatId)}/messages/stream`,
    { method: "POST", body, signal }
  );
  if (!response.ok) throw new Error(await parseError(response));
  if (!response.body) throw new Error("Browser tidak mendukung respons streaming dari backend.");

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finalEvent = null;

  const consumeLine = async (line) => {
    if (!line.trim()) return;
    let event;
    try {
      event = JSON.parse(line);
    } catch {
      throw new Error("Backend mengirim respons yang tidak dapat dibaca.");
    }
    if (event.type === "error") throw new Error(event.message || "Analisis AI gagal.");
    finalEvent = event;
    if (onEvent) await onEvent(event);
  };

  while (true) {
    const { value, done } = await reader.read();
    buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
    const lines = buffer.split("\n");
    buffer = lines.pop() || "";
    for (const line of lines) await consumeLine(line);
    if (done) break;
  }
  if (buffer.trim()) await consumeLine(buffer);
  if (!finalEvent || !["complete", "cancelled"].includes(finalEvent.type)) {
    // The connection closed without a final answer, e.g. the hosting time
    // limit stopped the server. Never end silently.
    throw new Error(
      "Koneksi ke server terputus sebelum proses selesai (kemungkinan batas waktu server). " +
        "Muat ulang percakapan; bila hasil belum lengkap, ketik \"lanjutkan pemeriksaan\"."
    );
  }
  return finalEvent;
}

function filenameFromDisposition(disposition) {
  if (!disposition) return "hasil-standardisasi.xlsx";
  const utfMatch = disposition.match(/filename\*=UTF-8''([^;]+)/i);
  if (utfMatch) {
    try {
      return decodeURIComponent(utfMatch[1]);
    } catch {
      return utfMatch[1];
    }
  }
  const match = disposition.match(/filename="?([^";]+)"?/i);
  return match?.[1] || "hasil-standardisasi.xlsx";
}

export async function exportAnalysis(chatId) {
  const response = await fetch(`${API_BASE}/api/chats/${encodeURIComponent(chatId)}/export`);
  if (!response.ok) throw new Error(await parseError(response));
  const blob = await response.blob();
  const fileName = filenameFromDisposition(response.headers.get("Content-Disposition"));
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = fileName;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return {
    success: true,
    fileName,
    message: "Hasil XLSX berhasil diunduh.",
  };
}

// Vercel limits each response to 4.5 MB, so the original PDF arrives in chunks
// and the server sends only the small comment layer that is appended to it.
export async function downloadCommentedPdf(chatId, onProgress) {
  const base = `${API_BASE}/api/chats/${encodeURIComponent(chatId)}/annotated-pdf`;
  const manifestResponse = await fetch(base);
  if (!manifestResponse.ok) throw new Error(await parseError(manifestResponse));
  const manifest = await manifestResponse.json();
  const fileQuery = `file=${encodeURIComponent(manifest.fileId)}`;
  const totalSteps = manifest.chunkCount + 1;

  onProgress?.(0, totalSteps);
  const commentsResponse = await fetch(`${base}/comments?${fileQuery}`);
  if (!commentsResponse.ok) throw new Error(await parseError(commentsResponse));
  const mode = commentsResponse.headers.get("X-Naskira-Mode") || "incremental";
  const placed = Number(commentsResponse.headers.get("X-Naskira-Placed") || 0);
  const notes = Number(commentsResponse.headers.get("X-Naskira-Notes") || 0);
  const commentLayer = await commentsResponse.blob();
  onProgress?.(1, totalSteps);

  const parts = [];
  if (mode === "incremental") {
    for (let index = 0; index < manifest.chunkCount; index += 1) {
      const response = await fetch(`${base}/source/${index}?${fileQuery}`);
      if (!response.ok) throw new Error(await parseError(response));
      parts.push(await response.blob());
      onProgress?.(index + 2, totalSteps);
    }
    const received = parts.reduce((sum, part) => sum + part.size, 0);
    if (received !== manifest.sourceSize) {
      throw new Error("Unduhan PDF tidak lengkap. Coba lagi.");
    }
  }
  parts.push(commentLayer);

  const blob = new Blob(parts, { type: "application/pdf" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = manifest.fileName || "publikasi - komentar Naskira.pdf";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
  return {
    success: true,
    fileName: anchor.download,
    message:
      notes > 0
        ? `PDF berkomentar diunduh: ${placed} temuan ditandai di teks, ${notes} sebagai catatan di pojok halaman.`
        : `PDF berkomentar diunduh: ${placed} temuan ditandai langsung di teks.`,
  };
}

export function getKnowledgeSources() {
  return request("/api/knowledge");
}

export function uploadKnowledgeSource(file, knowledgeKind = "auto") {
  const body = new FormData();
  body.append("file", file, file.name);
  body.append("knowledge_kind", knowledgeKind);
  return request("/api/knowledge", { method: "POST", body });
}

export function deleteKnowledgeSource(sourceId) {
  return request(`/api/knowledge/${encodeURIComponent(sourceId)}`, { method: "DELETE" });
}

export function reindexKnowledge() {
  return request("/api/knowledge/reindex", { method: "POST" });
}

export function searchKnowledge(query, limit = 6) {
  const params = new URLSearchParams({ q: query, limit: String(limit) });
  return request(`/api/knowledge/search?${params.toString()}`);
}
