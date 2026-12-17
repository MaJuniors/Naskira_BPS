from __future__ import annotations

from contextlib import contextmanager

from .database import Database


class _ConnectionAdapter:
    """Expose the tiny SQLite-like interface used by Database on psycopg."""

    def __init__(self, connection):
        self.connection = connection

    @staticmethod
    def _sql(statement: str) -> str:
        return statement.replace("?", "%s")

    def execute(self, statement: str, parameters=()):
        return self.connection.execute(self._sql(statement), parameters)

    def commit(self) -> None:
        self.connection.commit()

    def rollback(self) -> None:
        self.connection.rollback()

    def close(self) -> None:
        self.connection.close()


class PostgresDatabase(Database):
    """Persistent Database implementation for stateless Vercel Functions."""

    def __init__(self, database_url: str):
        self.database_url = database_url

    @contextmanager
    def connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:  # pragma: no cover - deployment dependency
            raise RuntimeError(
                "DATABASE_URL diatur tetapi psycopg belum terpasang."
            ) from exc
        connection = psycopg.connect(self.database_url, row_factory=dict_row)
        adapter = _ConnectionAdapter(connection)
        try:
            yield adapter
            adapter.commit()
        except Exception:
            adapter.rollback()
            raise
        finally:
            adapter.close()

    @staticmethod
    def _fts_available(_db) -> bool:
        return False

    def initialize(self) -> None:
        with self.connect() as db:
            statements = (
                """
                CREATE TABLE IF NOT EXISTS chats (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft', file_name TEXT,
                    model TEXT, analysis_status TEXT NOT NULL DEFAULT 'idle',
                    total_pages INTEGER NOT NULL DEFAULT 0,
                    checked_pages INTEGER NOT NULL DEFAULT 0,
                    failed_pages INTEGER NOT NULL DEFAULT 0,
                    analysis_run_count INTEGER NOT NULL DEFAULT 0,
                    resume_from_page INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                    role TEXT NOT NULL, kind TEXT NOT NULL, text TEXT,
                    payload_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
                )
                """,
                "CREATE INDEX IF NOT EXISTS idx_messages_chat_time ON messages(chat_id, created_at)",
                """
                CREATE TABLE IF NOT EXISTS uploaded_files (
                    id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                    original_name TEXT NOT NULL, stored_path TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL, page_count INTEGER,
                    sha256 TEXT NOT NULL, content_blob BYTEA, created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS findings (
                    id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL, pdf_page INTEGER NOT NULL,
                    book_page TEXT, section TEXT NOT NULL, severity TEXT NOT NULL,
                    evidence TEXT, issue TEXT NOT NULL, suggestion TEXT NOT NULL,
                    guide_ref TEXT, needs_verification INTEGER NOT NULL DEFAULT 0,
                    review_status TEXT NOT NULL DEFAULT 'candidate', fingerprint TEXT,
                    evidence_source TEXT NOT NULL DEFAULT 'text', evidence_region TEXT,
                    confidence TEXT NOT NULL DEFAULT 'medium', last_seen_at TEXT,
                    anchor_boxes TEXT,
                    created_at TEXT NOT NULL
                )
                """,
                "CREATE INDEX IF NOT EXISTS idx_findings_chat_ordinal ON findings(chat_id, ordinal)",
                """
                CREATE TABLE IF NOT EXISTS knowledge_sources (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, source_type TEXT NOT NULL,
                    knowledge_kind TEXT NOT NULL DEFAULT 'supporting',
                    stored_path TEXT NOT NULL, sha256 TEXT NOT NULL UNIQUE,
                    chunk_count INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS knowledge_chunks (
                    id TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL REFERENCES knowledge_sources(id) ON DELETE CASCADE,
                    page_label TEXT, content TEXT NOT NULL, created_at TEXT NOT NULL
                )
                """,
                "CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_source ON knowledge_chunks(source_id)",
            )
            for statement in statements:
                db.execute(statement)
            db.execute(
                "ALTER TABLE knowledge_sources ADD COLUMN IF NOT EXISTS "
                "knowledge_kind TEXT NOT NULL DEFAULT 'supporting'"
            )
            migrations = (
                "ALTER TABLE chats ADD COLUMN IF NOT EXISTS analysis_status TEXT NOT NULL DEFAULT 'idle'",
                "ALTER TABLE chats ADD COLUMN IF NOT EXISTS total_pages INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE chats ADD COLUMN IF NOT EXISTS checked_pages INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE chats ADD COLUMN IF NOT EXISTS failed_pages INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE chats ADD COLUMN IF NOT EXISTS analysis_run_count INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE chats ADD COLUMN IF NOT EXISTS resume_from_page INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE uploaded_files ADD COLUMN IF NOT EXISTS content_blob BYTEA",
                "ALTER TABLE findings ADD COLUMN IF NOT EXISTS fingerprint TEXT",
                "ALTER TABLE findings ADD COLUMN IF NOT EXISTS evidence_source TEXT NOT NULL DEFAULT 'text'",
                "ALTER TABLE findings ADD COLUMN IF NOT EXISTS evidence_region TEXT",
                "ALTER TABLE findings ADD COLUMN IF NOT EXISTS confidence TEXT NOT NULL DEFAULT 'medium'",
                "ALTER TABLE findings ADD COLUMN IF NOT EXISTS last_seen_at TEXT",
                "ALTER TABLE findings ADD COLUMN IF NOT EXISTS anchor_boxes TEXT",
            )
            for statement in migrations:
                db.execute(statement)

    def get_knowledge_sources_by_name(self, name: str) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                """
                SELECT * FROM knowledge_sources
                WHERE LOWER(name) = LOWER(?)
                ORDER BY created_at DESC
                """,
                (name,),
            ).fetchall()
        return [self._source_row(row) for row in rows]


__all__ = ["PostgresDatabase"]
