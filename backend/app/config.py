from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = BACKEND_DIR.parent
IS_VERCEL = bool(os.getenv("VERCEL"))


def _load_env_file(path: Path) -> None:
    """Load local development variables without another dependency."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_env_file(PROJECT_DIR / ".env")

def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().casefold() in {"1", "true", "yes", "on", "ya"}


DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"
# Pemeriksaan dokumen memakai model yang lebih besar (lebih teliti, ~500 token/detik);
# chat tetap memakai 20b agar jawaban cepat.
DEFAULT_GROQ_ANALYSIS_MODEL = "openai/gpt-oss-120b"

# Ollama-style IDs that were used before the Groq migration. Groq rejects them,
# so they are mapped to the Groq ID instead of being sent to the API.
_OLLAMA_TO_GROQ_MODEL = {
    "gpt-oss:20b": "openai/gpt-oss-20b",
    "gpt-oss:120b": "openai/gpt-oss-120b",
}


def _groq_model(name: str, default: str = DEFAULT_GROQ_MODEL) -> str:
    value = (os.getenv(name) or "").strip() or default
    return _OLLAMA_TO_GROQ_MODEL.get(value, value)


def _csv(value: str | None) -> tuple[str, ...]:
    return tuple(item.strip().rstrip("/") for item in (value or "").split(",") if item.strip())


_DEFAULT_DATA_DIR = (
    Path(tempfile.gettempdir()) / "bps-standardisasi"
    if IS_VERCEL
    else BACKEND_DIR / "data"
)


@dataclass(frozen=True)
class Settings:
    app_name: str = "Naskira — Asisten Standardisasi Publikasi BPS"
    is_vercel: bool = IS_VERCEL
    data_dir: Path = Path(os.getenv("BPS_DATA_DIR") or str(_DEFAULT_DATA_DIR)).resolve()
    knowledge_dir: Path = Path(
        os.getenv("BPS_KNOWLEDGE_DIR") or str(BACKEND_DIR / "knowledge")
    ).resolve()
    frontend_dist: Path = Path(
        os.getenv("BPS_FRONTEND_DIST") or str(PROJECT_DIR / "frontend" / "dist")
    ).resolve()

    # Groq API (OpenAI-compatible). The key is read from the environment only.
    groq_base_url: str = os.getenv(
        "GROQ_BASE_URL", "https://api.groq.com/openai/v1"
    ).rstrip("/")
    groq_api_key: str = os.getenv("GROQ_API_KEY", "").strip()

    # Groq model IDs must use the full Groq form, e.g. "openai/gpt-oss-20b".
    groq_analysis_model: str = _groq_model("GROQ_ANALYSIS_MODEL", DEFAULT_GROQ_ANALYSIS_MODEL)
    groq_chat_model: str = _groq_model("GROQ_CHAT_MODEL")
    groq_verifier_model: str = _groq_model("GROQ_VERIFIER_MODEL", DEFAULT_GROQ_ANALYSIS_MODEL)

    # These tuning names predate the Groq migration; the Groq provider uses
    # them for timeout and max_completion_tokens.
    ollama_timeout_seconds: int = max(15, int(os.getenv("OLLAMA_TIMEOUT_SECONDS", "90")))
    ollama_num_ctx: int = max(4096, int(os.getenv("OLLAMA_NUM_CTX", "16384")))
    ollama_num_predict: int = max(1024, int(os.getenv("OLLAMA_NUM_PREDICT", "4096")))
    ollama_followup_num_predict: int = max(
        96, int(os.getenv("OLLAMA_FOLLOWUP_NUM_PREDICT", "640"))
    )
    ollama_quick_num_predict: int = max(
        48, int(os.getenv("OLLAMA_QUICK_NUM_PREDICT", "160"))
    )

    # Optional persistent database for Vercel (for example, managed Postgres).
    # Without this variable Vercel uses /tmp SQLite for a single-user preview;
    # its data can disappear on a cold start.
    database_url: str = os.getenv("DATABASE_URL", "").strip()
    cors_origins: tuple[str, ...] = _csv(os.getenv("CORS_ORIGINS"))

    # Maximum PDF size for publication analysis.
    max_file_mb: int = max(1, min(50, int(os.getenv("MAX_FILE_MB", "50"))))
    # Largest body that may be sent straight to the function. Vercel Functions
    # reject request bodies above 4.5 MB, so 4 MB leaves room for multipart
    # overhead. Larger PDFs go browser -> Vercel Blob (see blob_upload.py).
    direct_upload_max_mb: int = max(
        1, int(os.getenv("DIRECT_UPLOAD_MAX_MB", "4" if IS_VERCEL else "50"))
    )
    blob_read_write_token: str = os.getenv("BLOB_READ_WRITE_TOKEN", "").strip()
    blob_access: str = (
        "public"
        if os.getenv("BLOB_ACCESS", "private").strip().casefold() == "public"
        else "private"
    )
    first_batch_pages: int = max(1, int(os.getenv("FIRST_BATCH_PAGES", "3")))
    pages_per_batch: int = max(1, int(os.getenv("PAGES_PER_BATCH", "6")))
    max_chars_per_batch: int = max(4000, int(os.getenv("MAX_CHARS_PER_BATCH", "14000")))
    max_chars_per_page: int = max(800, int(os.getenv("MAX_CHARS_PER_PAGE", "2400")))
    max_findings_per_batch: int = max(
        1, min(30, int(os.getenv("MAX_FINDINGS_PER_BATCH", "20")))
    )
    progress_interval_seconds: int = max(
        1, int(os.getenv("PROGRESS_INTERVAL_SECONDS", "2"))
    )
    max_analysis_minutes: int = max(
        0, int(os.getenv("MAX_ANALYSIS_MINUTES", "4" if IS_VERCEL else "20"))
    )
    max_analysis_pages: int = max(0, int(os.getenv("MAX_ANALYSIS_PAGES", "0")))
    # Whole-request budget. Vercel kills the function at maxDuration (300 s in
    # vercel.json) without any message, so analysis stops itself before that,
    # saves partial findings and tells the user how to continue. 0 = no limit.
    request_budget_seconds: int = max(
        0, int(os.getenv("REQUEST_BUDGET_SECONDS", "270" if IS_VERCEL else "0"))
    )
    # Do not start another page group with less time than this left.
    batch_reserve_seconds: int = max(
        0, int(os.getenv("BATCH_RESERVE_SECONDS", "100"))
    )

    # Visual pages are selected by layout complexity rather than only by page
    # number. Limits below cap cost per batch/document.
    # Off by default: the default Groq model (openai/gpt-oss-20b) is text-only.
    # Enable only with a Groq vision model as GROQ_ANALYSIS_MODEL.
    visual_analysis: bool = _as_bool(os.getenv("VISUAL_ANALYSIS"), False)
    visual_max_pages: int = max(0, int(os.getenv("VISUAL_MAX_PAGES", "12")))
    visual_pages_per_batch: int = max(
        1, min(3, int(os.getenv("VISUAL_PAGES_PER_BATCH", "2")))
    )
    visual_scale: float = max(0.7, min(1.5, float(os.getenv("VISUAL_SCALE", "1.0"))))

    # Pemeriksaan visual terpisah (bendera, gambar buram, teks terpotong) dengan
    # model vision Groq. Satu permintaan per dokumen, maks. 3 halaman bergambar.
    visual_check_enabled: bool = _as_bool(os.getenv("VISUAL_CHECK"), True)
    groq_vision_model: str = (os.getenv("GROQ_VISION_MODEL") or "qwen/qwen3.8-27b").strip()
    visual_check_max_pages: int = max(0, min(3, int(os.getenv("VISUAL_CHECK_MAX_PAGES", "3"))))

    rag_max_chunks: int = max(2, min(16, int(os.getenv("RAG_MAX_CHUNKS", "8"))))
    rag_chunk_chars: int = max(300, min(1600, int(os.getenv("RAG_CHUNK_CHARS", "900"))))
    crosscheck_enabled: bool = _as_bool(os.getenv("CROSSCHECK_ENABLED"), True)
    # Aturan tata letak/tipografi dari struktur PDF (Pedoman + pola reviewer).
    style_rules_enabled: bool = _as_bool(os.getenv("STYLE_RULES_ENABLED"), True)
    # Font utama publikasi (bab lain). Kosongkan HOUSE_FONTS untuk mematikan cek.
    house_fonts: frozenset = frozenset(
        item.strip() for item in (os.getenv("HOUSE_FONTS", "Metropolis")).split(",") if item.strip()
    )
    auto_index_knowledge: bool = _as_bool(os.getenv("AUTO_INDEX_KNOWLEDGE"), True)
    persist_uploads_in_database: bool = _as_bool(
        os.getenv("PERSIST_UPLOADS_IN_DATABASE"), True
    )

    @property
    def database_path(self) -> Path:
        return self.data_dir / "bps_assistant.sqlite3"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def blob_upload_enabled(self) -> bool:
        return bool(self.blob_read_write_token)

    @property
    def upload_mode(self) -> str:
        return "blob" if self.blob_upload_enabled else "direct"

    @property
    def direct_upload_mb(self) -> int:
        return min(self.max_file_mb, self.direct_upload_max_mb)

    @property
    def pdf_max_mb(self) -> int:
        """Effective PDF limit for the chat, given the available upload path."""
        return self.max_file_mb if self.blob_upload_enabled else self.direct_upload_mb

    @property
    def max_file_bytes(self) -> int:
        return self.max_file_mb * 1024 * 1024

    @property
    def direct_upload_bytes(self) -> int:
        return self.direct_upload_mb * 1024 * 1024

    @property
    def storage_mode(self) -> str:
        if self.database_url:
            return "postgres-persistent"
        if self.is_vercel:
            return "sqlite-temporary"
        return "sqlite-local"

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)


settings = Settings()
