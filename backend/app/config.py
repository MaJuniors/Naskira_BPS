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

_LEGACY_MODEL = os.getenv("OLLAMA_MODEL", "").strip()


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().casefold() in {"1", "true", "yes", "on", "ya"}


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

    # Direct Ollama Cloud native API. Direct API identifiers do not use the
    # CLI-only "-cloud" suffix.

    # Ollama Cloud configuration (kept for rollback)
    ollama_base_url: str = os.getenv(
        "OLLAMA_BASE_URL", "https://ollama.com"
    ).rstrip("/")
    ollama_api_key: str = os.getenv("OLLAMA_API_KEY", "").strip()

    ollama_analysis_model: str = os.getenv(
        "OLLAMA_ANALYSIS_MODEL", _LEGACY_MODEL or "gemma4:31b"
    ).strip()
    ollama_chat_model: str = os.getenv(
        "OLLAMA_CHAT_MODEL", _LEGACY_MODEL or "gpt-oss:20b"
    ).strip()
    ollama_verifier_model: str = os.getenv(
        "OLLAMA_VERIFIER_MODEL", _LEGACY_MODEL or "gpt-oss:20b"
    ).strip()
    ollama_model: str = os.getenv(
        "OLLAMA_ANALYSIS_MODEL", _LEGACY_MODEL or "gemma4:31b"
    ).strip()

    # Groq API configuration
    groq_base_url: str = os.getenv(
        "GROQ_BASE_URL",
        "https://api.groq.com/openai/v1"
    ).rstrip("/")
    groq_api_key: str = os.getenv(
        "GROQ_API_KEY", ""
    ).strip()

    # Groq model assignments
    groq_analysis_model: str = os.getenv(
        "GROQ_ANALYSIS_MODEL", "qwen/qwen3.8-27b"
    ).strip()
    groq_chat_model: str = os.getenv(
        "GROQ_CHAT_MODEL", "openai/gpt-oss-20b"
    ).strip()
    groq_verifier_model: str = os.getenv(
        "GROQ_VERIFIER_MODEL", "openai/gpt-oss-20b"
    ).strip()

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

    # A Vercel Function accepts at most 4.5 MB request bodies. Multipart adds
    # overhead, therefore the safe default there is 4 MB.
    max_file_mb: int = max(
        1, int(os.getenv("MAX_FILE_MB", "4" if IS_VERCEL else "50"))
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

    # Visual pages are selected by layout complexity rather than only by page
    # number. Limits below cap cost per batch/document.
    visual_analysis: bool = _as_bool(os.getenv("VISUAL_ANALYSIS"), True)
    visual_max_pages: int = max(0, int(os.getenv("VISUAL_MAX_PAGES", "12")))
    visual_pages_per_batch: int = max(
        1, min(3, int(os.getenv("VISUAL_PAGES_PER_BATCH", "2")))
    )
    visual_scale: float = max(0.7, min(1.5, float(os.getenv("VISUAL_SCALE", "1.0"))))

    rag_max_chunks: int = max(2, min(16, int(os.getenv("RAG_MAX_CHUNKS", "8"))))
    rag_chunk_chars: int = max(300, min(1600, int(os.getenv("RAG_CHUNK_CHARS", "900"))))
    crosscheck_enabled: bool = _as_bool(os.getenv("CROSSCHECK_ENABLED"), True)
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
    def max_file_bytes(self) -> int:
        return self.max_file_mb * 1024 * 1024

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
