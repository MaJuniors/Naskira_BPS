from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .analysis_service import (
    AnalysisService,
    reference_to_frontend,
    select_relevant_references,
)
from .blob_upload import (
    CLIENT_TOKEN_EVENT,
    BlobStorage,
    BlobUploadError,
    generate_client_token,
    normalize_blob_pathname,
    validate_token_request,
)
from .config import settings
from .database import Database
from .export_service import build_xlsx
from .knowledge_service import ALLOWED_REFERENCE_EXTENSIONS, KnowledgeService, safe_filename
from .groq_provider import GroqProvider
from .pdf_annotation_service import AnnotationError, build_commented_pdf
from .pdf_service import validate_pdf
from .postgres_database import PostgresDatabase
from .schemas import ChatCreate


DEFAULT_ANALYSIS_PROMPT = (
    "Periksa seluruh publikasi ini berdasarkan standardisasi publikasi BPS. "
    "Tampilkan setiap temuan beserta halaman, bukti, masalah, dan saran perbaikannya."
)

settings.ensure_directories()
database = (
    PostgresDatabase(settings.database_url)
    if settings.database_url
    else Database(settings.database_path)
)

provider = GroqProvider(
    settings.groq_base_url,
    settings.groq_analysis_model,
    api_key=settings.groq_api_key,
    timeout_seconds=settings.ollama_timeout_seconds,
    num_ctx=settings.ollama_num_ctx,
    num_predict=settings.ollama_num_predict,
)

analysis_service = AnalysisService(database, provider, settings)
blob_storage = BlobStorage(settings.blob_access)
knowledge_service = KnowledgeService(
    database, settings.knowledge_dir, settings.rag_chunk_chars
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    database.initialize()
    if settings.auto_index_knowledge:
        await asyncio.to_thread(knowledge_service.sync_folder)
    yield


app = FastAPI(
    title=settings.app_name,
    version="2.2.0",
    lifespan=lifespan,
)
if settings.cors_origins or not settings.is_vercel:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(
            settings.cors_origins
            or ("http://localhost:5173", "http://127.0.0.1:5173")
        ),
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type"],
        expose_headers=["X-Naskira-Mode", "X-Naskira-Placed", "X-Naskira-Notes"],
    )


def _get_chat_or_404(chat_id: str) -> dict:
    chat = database.get_chat(chat_id)
    if not chat:
        raise HTTPException(status_code=404, detail="Riwayat percakapan tidak ditemukan.")
    return chat


def _clean_title(value: str) -> str:
    title = re.sub(r"\s+", " ", value or "").strip()
    return title[:140] or "Percakapan Baru"


@app.get("/api/live")
def live():
    """Liveness probe that does not depend on the AI provider or database."""
    return {"status": "ready", "version": app.version}


async def _save_upload(upload: UploadFile, destination: Path, max_bytes: int) -> tuple[int, str]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    total = 0
    try:
        with destination.open("wb") as target:
            while chunk := await upload.read(1024 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=(
                            "Ukuran file melebihi batas "
                            f"{max_bytes // (1024 * 1024)} MB."
                        ),
                    )
                digest.update(chunk)
                target.write(chunk)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()
    return total, digest.hexdigest()


@app.get("/api/health")
async def health():
    result = await asyncio.to_thread(
        provider.health,
        list(
            dict.fromkeys(
                (
                    settings.groq_chat_model,
                    settings.groq_analysis_model,
                    settings.groq_verifier_model,
                )
            )
        ),
    )
    return {
        "app": "ready",
        "ai": result,
        "database": "ready",
        "storage": {
            "mode": settings.storage_mode,
            "persistent": bool(settings.database_url or not settings.is_vercel),
            "warning": (
                None
                if settings.database_url or not settings.is_vercel
                else "Mode uji Vercel: riwayat dan referensi dapat hilang saat cold start."
            ),
        },
        "knowledgeCount": len(database.list_knowledge_sources()),
    }


@app.get("/api/config")
def config():
    return {
        "model": settings.groq_analysis_model,
        "chatModel": settings.groq_chat_model,
        "analysisModel": settings.groq_analysis_model,
        "verifierModel": settings.groq_verifier_model,
        "maxFileMb": settings.pdf_max_mb,
        "uploadMode": settings.upload_mode,
        "directUploadMaxMb": settings.direct_upload_mb,
        "referenceMaxFileMb": settings.direct_upload_mb,
        "visualAnalysis": settings.visual_analysis,
        "visualMaxPages": settings.visual_max_pages,
        "maxAnalysisPages": settings.max_analysis_pages,
        "pagesPerBatch": settings.pages_per_batch,
        "firstBatchPages": settings.first_batch_pages,
        "maxFindingsPerBatch": settings.max_findings_per_batch,
        "maxAnalysisMinutes": settings.max_analysis_minutes,
        "profile": "layout-vision-cumulative",
        "provider": "groq",
        "storageMode": settings.storage_mode,
        "storagePersistent": bool(
            settings.database_url or not settings.is_vercel
        ),
    }


@app.get("/api/chats")
def list_chats():
    return database.list_chats()


@app.post("/api/chats", status_code=201)
def create_chat(payload: ChatCreate):
    return database.create_chat(
        _clean_title(payload.title), model=settings.groq_analysis_model
    )


@app.get("/api/chats/{chat_id}")
def get_chat(chat_id: str):
    return _get_chat_or_404(chat_id)


@app.delete("/api/chats/{chat_id}", status_code=204)
def delete_chat(chat_id: str):
    _get_chat_or_404(chat_id)
    stored_paths = database.delete_chat(chat_id)
    for stored_path in stored_paths:
        try:
            path = Path(stored_path).resolve()
            if path.is_relative_to(settings.uploads_dir.resolve()):
                path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
    chat_dir = settings.uploads_dir / chat_id
    if chat_dir.exists():
        shutil.rmtree(chat_dir, ignore_errors=True)
    return Response(status_code=204)


@app.post("/api/chats/{chat_id}/cancel")
def cancel_chat_operation(chat_id: str):
    _get_chat_or_404(chat_id)
    cancelled = analysis_service.cancel(chat_id)
    return {
        "cancelled": cancelled,
        "message": (
    "Perintah pembatalan dikirim ke Groq."
    if cancelled
    else "Tidak ada proses aktif pada percakapan ini."
),
    }


@app.post("/api/uploads/blob-token")
async def create_blob_upload_token(request: Request):
    """Sign a short-lived Vercel Blob client token for one chat PDF upload.

    Implements the request/response contract of ``@vercel/blob/client``'s
    ``upload(..., { handleUploadUrl })`` without a Node.js function.
    """
    if not settings.blob_upload_enabled:
        raise HTTPException(
            status_code=503,
            detail=(
                "Upload PDF besar belum aktif: BLOB_READ_WRITE_TOKEN belum diatur "
                f"pada backend. Batas saat ini {settings.direct_upload_mb} MB."
            ),
        )
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Permintaan upload tidak valid.") from exc
    try:
        chat_id, pathname = validate_token_request(body)
    except BlobUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    _get_chat_or_404(chat_id)
    await asyncio.to_thread(blob_storage.delete_stale)
    try:
        client_token = generate_client_token(
            settings.blob_read_write_token,
            pathname=pathname,
            maximum_size_in_bytes=settings.max_file_bytes,
            allowed_content_types=["application/pdf"],
        )
    except BlobUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"type": CLIENT_TOKEN_EVENT, "clientToken": client_token}


async def _receive_blob_upload(pathname: str, destination: Path) -> tuple[int, str]:
    try:
        return await asyncio.to_thread(
            blob_storage.download, pathname, destination, settings.max_file_bytes
        )
    except BlobUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    finally:
        # The temporary blob is never kept: the local copy is processed and
        # (optionally) persisted in the database for later re-checks.
        await asyncio.to_thread(blob_storage.delete, pathname)


@app.post("/api/chats/{chat_id}/messages/stream")
async def send_message(
    chat_id: str,
    message: str = Form(default=""),
    file: UploadFile | None = File(default=None),
    blob_pathname: str = Form(default=""),
    file_name: str = Form(default=""),
):
    request_started = time.monotonic()
    deadline = (
        request_started + settings.request_budget_seconds
        if settings.request_budget_seconds > 0
        else None
    )
    chat = _get_chat_or_404(chat_id)
    clean_message = (message or "").strip()
    blob_reference = (blob_pathname or "").strip()
    if file is not None and blob_reference:
        raise HTTPException(status_code=400, detail="Kirim satu PDF saja per pesan.")
    has_upload = file is not None or bool(blob_reference)
    if not clean_message and not has_upload:
        raise HTTPException(status_code=400, detail="Pesan atau file PDF harus diisi.")
    if blob_reference:
        if not settings.blob_upload_enabled:
            raise HTTPException(
                status_code=503,
                detail="Upload melalui Vercel Blob belum dikonfigurasi pada backend.",
            )
        try:
            # Only a PDF under this chat's upload prefix is accepted (and may
            # later be deleted); anything else in the store is never touched.
            blob_reference = normalize_blob_pathname(chat_id, blob_reference)
        except BlobUploadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    if has_upload:
        raw_name = (file.filename if file is not None else file_name) or "publikasi.pdf"
        original_name = safe_filename(raw_name)
        if Path(original_name).suffix.lower() != ".pdf":
            if blob_reference:
                await asyncio.to_thread(blob_storage.delete, blob_reference)
            raise HTTPException(status_code=400, detail="Lampiran publikasi harus berupa PDF.")
        destination = settings.uploads_dir / chat_id / f"{uuid.uuid4().hex}.pdf"
        if file is not None:
            size, digest = await _save_upload(
                file, destination, settings.direct_upload_bytes
            )
        else:
            size, digest = await _receive_blob_upload(blob_reference, destination)
        try:
            await asyncio.to_thread(validate_pdf, destination)
        except ValueError as exc:
            destination.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # Menulis 24 MB ke Postgres sebelum stream dimulai membuat pengguna
        # menunggu tanpa tanggapan. Catatan file dibuat dulu (cepat); isi PDF
        # disimpan di thread terpisah sambil analisis berjalan.
        file_record = await asyncio.to_thread(
            database.add_uploaded_file,
            chat_id,
            original_name,
            destination,
            size,
            digest,
        )
        # A newly uploaded publication starts a fresh finding set. Subsequent
        # requests such as "screening lagi" merge into it and never silently
        # remove earlier findings.
        database.replace_findings(chat_id, [])
        prompt = clean_message or DEFAULT_ANALYSIS_PROMPT
        database.add_message(
            chat_id,
            role="user",
            kind="file",
            text=prompt,
            payload={"file": {"name": original_name, "size": size}},
        )
        if chat.get("title") in {"Percakapan Baru", "Chat Baru"}:
            database.update_chat(chat_id, title=_clean_title(Path(original_name).stem))
        source_generator = analysis_service.analyze_pdf(
            chat_id, prompt, file_record, destination, deadline=deadline
        )

        async def persist_content() -> None:
            content = await asyncio.to_thread(destination.read_bytes)
            await asyncio.to_thread(
                database.set_uploaded_file_content, file_record["id"], content
            )

        async def stream_with_cleanup():
            persist_task = (
                asyncio.create_task(persist_content())
                if settings.persist_uploads_in_database
                else None
            )
            try:
                async for payload in source_generator:
                    yield payload
            finally:
                if persist_task is not None:
                    try:
                        await persist_task
                    except Exception:
                        # Analisis tetap selesai; hanya pemeriksaan ulang tanpa
                        # unggah ulang yang tidak tersedia.
                        pass
                if settings.persist_uploads_in_database or settings.is_vercel:
                    destination.unlink(missing_ok=True)
                    try:
                        destination.parent.rmdir()
                    except OSError:
                        pass
        generator = stream_with_cleanup()
    else:
        database.add_message(chat_id, role="user", kind="text", text=clean_message)
        generator = analysis_service.follow_up(
            chat_id, clean_message, deadline=deadline
        )

    return StreamingResponse(
        generator,
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/chats/{chat_id}/export")
def export_chat(chat_id: str):
    chat = _get_chat_or_404(chat_id)
    content = build_xlsx(chat, "result", settings.groq_analysis_model)
    safe_title = re.sub(r"[^A-Za-z0-9_-]+", "-", chat["title"]).strip("-")[:80]
    filename = f"hasil-standardisasi-{safe_title or 'publikasi'}.xlsx"
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": (
                "attachment; filename=hasil-standardisasi.xlsx; "
                f"filename*=UTF-8''{quote(filename)}"
            )
        },
    )


# Vercel Functions reject response bodies above 4.5 MB, so the original PDF is
# served in chunks below that and the browser appends the comment layer.
ANNOTATED_PDF_CHUNK_BYTES = 3 * 1024 * 1024


def _latest_file_or_error(chat_id: str, file_id: str | None = None) -> dict:
    meta = database.get_latest_file_meta(chat_id)
    if not meta:
        raise HTTPException(
            status_code=404, detail="Belum ada PDF pada percakapan ini."
        )
    if file_id and meta["id"] != file_id:
        raise HTTPException(
            status_code=409,
            detail="PDF pada percakapan ini sudah berganti. Ulangi unduhan.",
        )
    stored = Path(str(meta.get("stored_path") or ""))
    meta["local_path"] = stored if stored.is_file() else None
    if meta["local_path"] is None and not meta["has_content"]:
        raise HTTPException(
            status_code=410,
            detail=(
                "PDF asli tidak lagi tersimpan di server, jadi komentar tidak bisa "
                "ditempelkan. Unggah ulang PDF lalu periksa kembali."
            ),
        )
    return meta


def _commented_file_name(original_name: str) -> str:
    stem = Path(original_name or "publikasi.pdf").stem or "publikasi"
    return f"{stem} - komentar Naskira.pdf"


@app.get("/api/chats/{chat_id}/annotated-pdf")
def annotated_pdf_manifest(chat_id: str):
    """Describe how the browser assembles the PDF with Naskira's comments."""
    chat = _get_chat_or_404(chat_id)
    findings = chat.get("activeFindings") or []
    if not findings:
        raise HTTPException(status_code=409, detail="Belum ada temuan untuk ditempel ke PDF.")
    meta = _latest_file_or_error(chat_id)
    size = int(meta["size_bytes"])
    return {
        "fileId": meta["id"],
        "fileName": _commented_file_name(meta["original_name"]),
        "sourceSize": size,
        "chunkSize": ANNOTATED_PDF_CHUNK_BYTES,
        "chunkCount": max(1, -(-size // ANNOTATED_PDF_CHUNK_BYTES)),
        "findingCount": len(findings),
    }


@app.get("/api/chats/{chat_id}/annotated-pdf/source/{index}")
def annotated_pdf_source_chunk(chat_id: str, index: int, file: str = ""):
    """One chunk of the original, unmodified PDF bytes."""
    _get_chat_or_404(chat_id)
    meta = _latest_file_or_error(chat_id, file or None)
    size = int(meta["size_bytes"])
    offset = index * ANNOTATED_PDF_CHUNK_BYTES
    if index < 0 or offset >= max(size, 1):
        raise HTTPException(status_code=404, detail="Bagian PDF tidak ditemukan.")
    length = min(ANNOTATED_PDF_CHUNK_BYTES, size - offset)
    if meta["local_path"] is not None:
        with meta["local_path"].open("rb") as source:
            source.seek(offset)
            data = source.read(length)
    else:
        data = database.read_uploaded_file_chunk(meta["id"], offset, length)
    if len(data) != length:
        raise HTTPException(status_code=500, detail="Isi PDF asli tidak lengkap di server.")
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/chats/{chat_id}/annotated-pdf/comments")
def annotated_pdf_comments(chat_id: str, file: str = ""):
    """The comment layer: an incremental PDF update to append to the original."""
    chat = _get_chat_or_404(chat_id)
    findings = chat.get("activeFindings") or []
    if not findings:
        raise HTTPException(status_code=409, detail="Belum ada temuan untuk ditempel ke PDF.")
    meta = _latest_file_or_error(chat_id, file or None)
    temporary: Path | None = None
    try:
        source = meta["local_path"]
        if source is None:
            record = database.get_latest_file(chat_id) or {}
            content = record.get("content_blob")
            if isinstance(content, memoryview):
                content = content.tobytes()
            if not content:
                raise HTTPException(status_code=410, detail="PDF asli tidak lagi tersimpan di server.")
            descriptor, name = tempfile.mkstemp(prefix="naskira-source-", suffix=".pdf")
            temporary = Path(name)
            with open(descriptor, "wb", closefd=True) as target:
                target.write(bytes(content))
            source = temporary
        try:
            result = build_commented_pdf(
                source, findings, max_full_bytes=ANNOTATED_PDF_CHUNK_BYTES
            )
        except AnnotationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return Response(
        content=result.data,
        media_type="application/octet-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Naskira-Mode": result.mode,
            "X-Naskira-Placed": str(result.placed),
            "X-Naskira-Notes": str(result.notes),
        },
    )


@app.get("/api/knowledge")
def list_knowledge():
    return database.list_knowledge_sources()


@app.post("/api/knowledge", status_code=201)
async def upload_knowledge(
    file: UploadFile = File(...),
    knowledge_kind: str = Form(default="auto"),
):
    original_name = safe_filename(file.filename or "referensi")
    extension = Path(original_name).suffix.lower()
    if extension not in ALLOWED_REFERENCE_EXTENSIONS:
        raise HTTPException(
            status_code=400, detail="Referensi harus berupa PDF, XLSX, TXT, atau MD."
        )
    file_descriptor, temporary_name = tempfile.mkstemp(
        prefix="bps-reference-", suffix=extension
    )
    os.close(file_descriptor)
    temporary = Path(temporary_name)
    try:
        await _save_upload(file, temporary, settings.direct_upload_bytes)
        source = await asyncio.to_thread(
            knowledge_service.import_file,
            temporary,
            original_name,
            False,
            None if knowledge_kind == "auto" else knowledge_kind,
        )
        return source
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        temporary.unlink(missing_ok=True)


@app.get("/api/knowledge/search")
def search_knowledge_sources(q: str = "", limit: int = 6):
    """Show which reference passages the AI would retrieve for a question."""
    query = (q or "").strip()[:500]
    if not query:
        return []
    limit = max(1, min(10, limit))
    chunks = database.search_knowledge(query, limit=limit * 2)
    relevant = select_relevant_references(query, chunks, limit=limit, min_overlap=1)
    return [reference_to_frontend(chunk, query) for chunk in relevant]


@app.post("/api/knowledge/reindex")
async def reindex_knowledge():
    sources = await asyncio.to_thread(knowledge_service.sync_folder)
    return {"indexed": len(sources), "sources": database.list_knowledge_sources()}


@app.delete("/api/knowledge/{source_id}", status_code=204)
def delete_knowledge(source_id: str):
    if not knowledge_service.delete_source(source_id):
        raise HTTPException(status_code=404, detail="Sumber referensi tidak ditemukan.")
    return Response(status_code=204)


@app.api_route(
    "/api/{unknown_path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    include_in_schema=False,
)
def unknown_api_endpoint(unknown_path: str):
    # Without this, unknown POSTs under /api fall through to the static
    # frontend mount and answer a misleading 405. Registered after every real
    # API route so it only catches paths that do not exist.
    raise HTTPException(
        status_code=404, detail=f"Endpoint API tidak ditemukan: /api/{unknown_path}"
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(_request, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


if settings.frontend_dist.exists():
    app.mount("/", StaticFiles(directory=settings.frontend_dist, html=True), name="frontend")
