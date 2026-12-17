from __future__ import annotations

import json
import hashlib
import re
import sqlite3
import uuid
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Iterable

from .schemas import finding_to_frontend, finding_to_internal


def _anchor_json(finding: dict) -> str | None:
    """JSON for the finding's PDF rectangles, or None when it has none."""
    boxes = finding.get("anchor_boxes") or []
    return json.dumps(boxes, separators=(",", ":")) if boxes else None


def _row_value(row, key: str):
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS chats (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft',
                    file_name TEXT,
                    model TEXT,
                    analysis_status TEXT NOT NULL DEFAULT 'idle',
                    total_pages INTEGER NOT NULL DEFAULT 0,
                    checked_pages INTEGER NOT NULL DEFAULT 0,
                    failed_pages INTEGER NOT NULL DEFAULT 0,
                    analysis_run_count INTEGER NOT NULL DEFAULT 0,
                    resume_from_page INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    text TEXT,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_messages_chat_time
                    ON messages(chat_id, created_at);

                CREATE TABLE IF NOT EXISTS uploaded_files (
                    id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                    original_name TEXT NOT NULL,
                    stored_path TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    page_count INTEGER,
                    sha256 TEXT NOT NULL,
                    content_blob BLOB,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS findings (
                    id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL,
                    pdf_page INTEGER NOT NULL,
                    book_page TEXT,
                    section TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    evidence TEXT,
                    issue TEXT NOT NULL,
                    suggestion TEXT NOT NULL,
                    guide_ref TEXT,
                    needs_verification INTEGER NOT NULL DEFAULT 0,
                    review_status TEXT NOT NULL DEFAULT 'candidate',
                    fingerprint TEXT,
                    evidence_source TEXT NOT NULL DEFAULT 'text',
                    evidence_region TEXT,
                    confidence TEXT NOT NULL DEFAULT 'medium',
                    anchor_boxes TEXT,
                    last_seen_at TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_findings_chat_ordinal
                    ON findings(chat_id, ordinal);

                CREATE TABLE IF NOT EXISTS knowledge_sources (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    knowledge_kind TEXT NOT NULL DEFAULT 'supporting',
                    stored_path TEXT NOT NULL,
                    sha256 TEXT NOT NULL UNIQUE,
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_chunks (
                    id TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL REFERENCES knowledge_sources(id) ON DELETE CASCADE,
                    page_label TEXT,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_source
                    ON knowledge_chunks(source_id);
                """
            )
            source_columns = {
                row["name"]
                for row in db.execute("PRAGMA table_info(knowledge_sources)").fetchall()
            }
            if "knowledge_kind" not in source_columns:
                db.execute(
                    "ALTER TABLE knowledge_sources ADD COLUMN knowledge_kind TEXT "
                    "NOT NULL DEFAULT 'supporting'"
                )
            migrations = {
                "chats": {
                    "analysis_status": "TEXT NOT NULL DEFAULT 'idle'",
                    "total_pages": "INTEGER NOT NULL DEFAULT 0",
                    "checked_pages": "INTEGER NOT NULL DEFAULT 0",
                    "failed_pages": "INTEGER NOT NULL DEFAULT 0",
                    "analysis_run_count": "INTEGER NOT NULL DEFAULT 0",
                    "resume_from_page": "INTEGER NOT NULL DEFAULT 0",
                },
                "uploaded_files": {"content_blob": "BLOB"},
                "findings": {
                    "fingerprint": "TEXT",
                    "evidence_source": "TEXT NOT NULL DEFAULT 'text'",
                    "evidence_region": "TEXT",
                    "confidence": "TEXT NOT NULL DEFAULT 'medium'",
                    "last_seen_at": "TEXT",
                    "anchor_boxes": "TEXT",
                },
            }
            for table, columns in migrations.items():
                existing = {
                    row["name"]
                    for row in db.execute(f"PRAGMA table_info({table})").fetchall()
                }
                for column, definition in columns.items():
                    if column not in existing:
                        db.execute(
                            f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
                        )
            try:
                db.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
                        chunk_id UNINDEXED,
                        source_id UNINDEXED,
                        content,
                        tokenize='unicode61 remove_diacritics 2'
                    )
                    """
                )
            except sqlite3.OperationalError:
                # Some custom SQLite builds omit FTS5. LIKE-search remains available.
                pass

    def create_chat(self, title: str, model: str | None = None) -> dict:
        chat_id = new_id("chat")
        now = utc_now()
        clean_title = (title or "Percakapan Baru").strip()[:140]
        with self.connect() as db:
            db.execute(
                "INSERT INTO chats(id, title, status, model, created_at, updated_at) VALUES(?,?,?,?,?,?)",
                (chat_id, clean_title, "draft", model, now, now),
            )
        return self.get_chat(chat_id)

    def update_chat(self, chat_id: str, **fields) -> None:
        allowed = {
            "title", "status", "file_name", "model", "analysis_status",
            "total_pages", "checked_pages", "failed_pages", "analysis_run_count",
            "resume_from_page",
        }
        selected = {key: value for key, value in fields.items() if key in allowed}
        selected["updated_at"] = utc_now()
        assignments = ", ".join(f"{key}=?" for key in selected)
        values = [*selected.values(), chat_id]
        with self.connect() as db:
            db.execute(f"UPDATE chats SET {assignments} WHERE id=?", values)

    def list_chats(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                """
                SELECT c.*,
                       (SELECT COUNT(*) FROM messages m WHERE m.chat_id=c.id) AS message_count,
                       (SELECT COUNT(*) FROM findings f WHERE f.chat_id=c.id AND f.review_status != 'rejected') AS finding_count
                FROM chats c
                ORDER BY c.updated_at DESC
                """
            ).fetchall()
        return [
            {
                "id": row["id"],
                "title": row["title"],
                "date": row["updated_at"],
                "createdAt": row["created_at"],
                "fileName": row["file_name"],
                "status": row["status"],
                "model": row["model"],
                "messageCount": row["message_count"],
                "findingCount": row["finding_count"],
                "analysisState": {
                    "status": row["analysis_status"],
                    "totalPages": row["total_pages"],
                    "checkedPages": row["checked_pages"],
                    "failedPages": row["failed_pages"],
                    "runCount": row["analysis_run_count"],
                    "resumeFromPage": row["resume_from_page"],
                },
            }
            for row in rows
        ]

    def get_chat(self, chat_id: str) -> dict | None:
        with self.connect() as db:
            chat = db.execute("SELECT * FROM chats WHERE id=?", (chat_id,)).fetchone()
            if chat is None:
                return None
            messages = db.execute(
                "SELECT * FROM messages WHERE chat_id=? ORDER BY created_at, id", (chat_id,)
            ).fetchall()
            findings = db.execute(
                "SELECT * FROM findings WHERE chat_id=? AND review_status != 'rejected' ORDER BY ordinal", (chat_id,)
            ).fetchall()

        parsed_messages = []
        for row in messages:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except json.JSONDecodeError:
                payload = {}
            message = {
                "id": row["id"],
                "role": row["role"],
                "kind": row["kind"],
                "text": row["text"],
                "timestamp": row["created_at"],
            }
            message.update(payload)
            parsed_messages.append(message)

        active_findings = [self._finding_row_to_frontend(row) for row in findings]
        return {
            "id": chat["id"],
            "title": chat["title"],
            "date": chat["updated_at"],
            "createdAt": chat["created_at"],
            "fileName": chat["file_name"],
            "status": chat["status"],
            "model": chat["model"],
            "messages": parsed_messages,
            "activeFindings": active_findings,
            "analysisState": {
                "status": chat["analysis_status"],
                "totalPages": chat["total_pages"],
                "checkedPages": chat["checked_pages"],
                "failedPages": chat["failed_pages"],
                "runCount": chat["analysis_run_count"],
                "resumeFromPage": chat["resume_from_page"],
            },
        }

    def delete_chat(self, chat_id: str) -> list[str]:
        with self.connect() as db:
            paths = [
                row["stored_path"]
                for row in db.execute(
                    "SELECT stored_path FROM uploaded_files WHERE chat_id=?", (chat_id,)
                ).fetchall()
            ]
            db.execute("DELETE FROM chats WHERE id=?", (chat_id,))
        return paths

    def add_message(
        self,
        chat_id: str,
        role: str,
        kind: str,
        text: str | None = None,
        payload: dict | None = None,
    ) -> dict:
        message_id = new_id("msg")
        now = utc_now()
        payload_json = json.dumps(payload or {}, ensure_ascii=False)
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO messages(id, chat_id, role, kind, text, payload_json, created_at)
                VALUES(?,?,?,?,?,?,?)
                """,
                (message_id, chat_id, role, kind, text, payload_json, now),
            )
            db.execute("UPDATE chats SET updated_at=? WHERE id=?", (now, chat_id))
        message = {
            "id": message_id,
            "role": role,
            "kind": kind,
            "text": text,
            "timestamp": now,
        }
        message.update(payload or {})
        return message

    def add_uploaded_file(
        self,
        chat_id: str,
        original_name: str,
        stored_path: Path,
        size_bytes: int,
        sha256: str,
        content: bytes | None = None,
    ) -> dict:
        file_id = new_id("file")
        now = utc_now()
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO uploaded_files(
                    id, chat_id, original_name, stored_path, size_bytes, sha256,
                    content_blob, created_at
                ) VALUES(?,?,?,?,?,?,?,?)
                """,
                (
                    file_id, chat_id, original_name, str(stored_path), size_bytes,
                    sha256, content, now,
                ),
            )
        return {
            "id": file_id,
            "name": original_name,
            "path": str(stored_path),
            "size": size_bytes,
            "sha256": sha256,
            "createdAt": now,
        }

    def update_uploaded_file_page_count(self, file_id: str, page_count: int) -> None:
        with self.connect() as db:
            db.execute(
                "UPDATE uploaded_files SET page_count=? WHERE id=?", (page_count, file_id)
            )

    def set_uploaded_file_content(self, file_id: str, content: bytes) -> None:
        """Persist PDF bytes after the stream has started (large files are slow)."""
        with self.connect() as db:
            db.execute(
                "UPDATE uploaded_files SET content_blob=? WHERE id=?", (content, file_id)
            )

    def has_uploaded_file(self, chat_id: str) -> bool:
        """Existence check that does not pull the stored PDF bytes."""
        with self.connect() as db:
            row = db.execute(
                "SELECT id FROM uploaded_files WHERE chat_id=? LIMIT 1", (chat_id,)
            ).fetchone()
        return row is not None

    def get_latest_file(self, chat_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM uploaded_files WHERE chat_id=? ORDER BY created_at DESC LIMIT 1",
                (chat_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_latest_file_meta(self, chat_id: str) -> dict | None:
        """Latest upload of a chat without pulling the stored PDF bytes."""
        with self.connect() as db:
            row = db.execute(
                """
                SELECT id, original_name, stored_path, size_bytes, sha256, created_at,
                    CASE WHEN content_blob IS NULL THEN 0 ELSE 1 END AS has_content
                FROM uploaded_files WHERE chat_id=? ORDER BY created_at DESC LIMIT 1
                """,
                (chat_id,),
            ).fetchone()
        if row is None:
            return None
        meta = dict(row)
        meta["has_content"] = bool(meta.get("has_content"))
        return meta

    def read_uploaded_file_chunk(self, file_id: str, offset: int, length: int) -> bytes:
        """Return ``length`` bytes of a stored PDF starting at ``offset`` (0-based)."""
        with self.connect() as db:
            row = db.execute(
                "SELECT substr(content_blob, ?, ?) AS part FROM uploaded_files WHERE id=?",
                (int(offset) + 1, int(length), file_id),
            ).fetchone()
        if row is None:
            return b""
        part = dict(row).get("part")
        if isinstance(part, memoryview):
            part = part.tobytes()
        return bytes(part or b"")

    def update_analysis_state(
        self,
        chat_id: str,
        *,
        status: str,
        total_pages: int | None = None,
        checked_pages: int | None = None,
        failed_pages: int | None = None,
        increment_run: bool = False,
        resume_from_page: int | None = None,
    ) -> None:
        fields: dict[str, object] = {"analysis_status": status}
        if total_pages is not None:
            fields["total_pages"] = max(0, int(total_pages))
        if checked_pages is not None:
            fields["checked_pages"] = max(0, int(checked_pages))
        if failed_pages is not None:
            fields["failed_pages"] = max(0, int(failed_pages))
        if resume_from_page is not None:
            fields["resume_from_page"] = max(0, int(resume_from_page))
        if increment_run:
            chat = self.get_chat(chat_id)
            current = (chat or {}).get("analysisState", {}).get("runCount", 0)
            fields["analysis_run_count"] = int(current) + 1
        self.update_chat(chat_id, **fields)

    @staticmethod
    def _finding_fingerprint(finding: dict) -> str:
        normalized = finding_to_internal(finding)
        identity = "|".join(
            (
                str(normalized["pdf_page"]),
                re.sub(r"\W+", "", normalized["section"].casefold()),
                re.sub(r"\W+", "", normalized["evidence"].casefold())[:320],
                re.sub(r"\W+", "", normalized["issue"].casefold())[:320],
            )
        )
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    @staticmethod
    def _similar_finding(left: dict, right: dict) -> bool:
        """Match harmless AI paraphrases without collapsing distinct issues."""
        first = finding_to_internal(left)
        second = finding_to_internal(right)
        if first["pdf_page"] != second["pdf_page"]:
            return False
        section_left = re.sub(r"\W+", "", first["section"].casefold())
        section_right = re.sub(r"\W+", "", second["section"].casefold())
        if section_left != section_right:
            return False

        evidence_left = re.sub(r"\W+", "", first["evidence"].casefold())
        evidence_right = re.sub(r"\W+", "", second["evidence"].casefold())
        issue_left = re.sub(r"\W+", "", first["issue"].casefold())
        issue_right = re.sub(r"\W+", "", second["issue"].casefold())
        if evidence_left and evidence_left == evidence_right:
            return True
        if min(len(evidence_left), len(evidence_right)) >= 8 and (
            evidence_left in evidence_right or evidence_right in evidence_left
        ):
            return True
        evidence_score = SequenceMatcher(None, evidence_left, evidence_right).ratio()
        issue_score = SequenceMatcher(None, issue_left, issue_right).ratio()
        return (evidence_score >= 0.90 and issue_score >= 0.72) or (
            issue_score >= 0.94 and evidence_score >= 0.62
        )

    def merge_findings(self, chat_id: str, findings: Iterable[dict]) -> list[dict]:
        """Add newly discovered findings without silently removing old ones."""
        normalized = [finding_to_internal(item) for item in findings]
        now = utc_now()
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM findings WHERE chat_id=? ORDER BY ordinal", (chat_id,)
            ).fetchall()
            known: dict[str, object] = {}
            max_ordinal = 0
            for row in rows:
                row_dict = dict(row)
                fingerprint = row_dict.get("fingerprint") or self._finding_fingerprint(
                    row_dict
                )
                known[fingerprint] = row
                max_ordinal = max(max_ordinal, int(row_dict.get("ordinal") or 0))
            for finding in normalized:
                fingerprint = self._finding_fingerprint(finding)
                existing = known.get(fingerprint)
                if existing is None:
                    existing = next(
                        (
                            row
                            for row in rows
                            if self._similar_finding(dict(row), finding)
                        ),
                        None,
                    )
                if existing is not None:
                    db.execute(
                        """
                        UPDATE findings SET last_seen_at=?, needs_verification=?,
                            confidence=?, evidence_source=?, evidence_region=?,
                            anchor_boxes=COALESCE(?, anchor_boxes)
                        WHERE id=?
                        """,
                        (
                            now,
                            int(finding["needs_verification"]),
                            finding["confidence"],
                            finding["evidence_source"],
                            finding["evidence_region"],
                            _anchor_json(finding),
                            dict(existing)["id"],
                        ),
                    )
                    continue
                max_ordinal += 1
                finding_id = new_id("finding")
                db.execute(
                    """
                    INSERT INTO findings(
                        id, chat_id, ordinal, pdf_page, book_page, section, severity,
                        evidence, issue, suggestion, guide_ref, needs_verification,
                        review_status, fingerprint, evidence_source, evidence_region,
                        confidence, last_seen_at, created_at, anchor_boxes
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        finding_id, chat_id, max_ordinal, finding["pdf_page"],
                        finding["book_page"], finding["section"], finding["severity"],
                        finding["evidence"], finding["issue"], finding["suggestion"],
                        finding["guide_ref"], int(finding["needs_verification"]),
                        "candidate", fingerprint, finding["evidence_source"],
                        finding["evidence_region"], finding["confidence"], now, now,
                        _anchor_json(finding),
                    ),
                )
                known[fingerprint] = {"id": finding_id}
            db.execute("UPDATE chats SET updated_at=? WHERE id=?", (now, chat_id))
        chat = self.get_chat(chat_id)
        return chat["activeFindings"] if chat else []

    def replace_findings(self, chat_id: str, findings: Iterable[dict]) -> list[dict]:
        normalized = [finding_to_internal(item) for item in findings]
        now = utc_now()
        with self.connect() as db:
            db.execute("DELETE FROM findings WHERE chat_id=?", (chat_id,))
            for index, finding in enumerate(normalized, start=1):
                db.execute(
                    """
                    INSERT INTO findings(
                        id, chat_id, ordinal, pdf_page, book_page, section, severity,
                        evidence, issue, suggestion, guide_ref, needs_verification,
                        review_status, fingerprint, evidence_source, evidence_region,
                        confidence, last_seen_at, created_at, anchor_boxes
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        new_id("finding"),
                        chat_id,
                        index,
                        finding["pdf_page"],
                        finding["book_page"],
                        finding["section"],
                        finding["severity"],
                        finding["evidence"],
                        finding["issue"],
                        finding["suggestion"],
                        finding["guide_ref"],
                        int(finding["needs_verification"]),
                        "candidate",
                        self._finding_fingerprint(finding),
                        finding["evidence_source"],
                        finding["evidence_region"],
                        finding["confidence"],
                        now,
                        now,
                        _anchor_json(finding),
                    ),
                )
            db.execute("UPDATE chats SET updated_at=? WHERE id=?", (now, chat_id))
        chat = self.get_chat(chat_id)
        return chat["activeFindings"] if chat else []

    @staticmethod
    def _finding_row_to_frontend(row: sqlite3.Row) -> dict:
        return finding_to_frontend(
            {
                "id": row["id"],
                "pdf_page": row["pdf_page"],
                "book_page": row["book_page"],
                "section": row["section"],
                "severity": row["severity"],
                "evidence": row["evidence"],
                "issue": row["issue"],
                "suggestion": row["suggestion"],
                "guide_ref": row["guide_ref"],
                "needs_verification": bool(row["needs_verification"]),
                "evidence_source": row["evidence_source"],
                "evidence_region": row["evidence_region"],
                "confidence": row["confidence"],
                "anchor_boxes": _row_value(row, "anchor_boxes"),
            },
            finding_id=row["id"],
        )

    def get_source_by_hash(self, sha256: str) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM knowledge_sources WHERE sha256=?", (sha256,)
            ).fetchone()
        return self._source_row(row) if row else None

    def add_knowledge_source(
        self,
        name: str,
        source_type: str,
        stored_path: Path,
        sha256: str,
        chunks: list[dict],
        knowledge_kind: str = "supporting",
    ) -> dict:
        existing = self.get_source_by_hash(sha256)
        if existing:
            return existing
        source_id = new_id("source")
        now = utc_now()
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO knowledge_sources(
                    id, name, source_type, knowledge_kind, stored_path, sha256,
                    chunk_count, created_at
                ) VALUES(?,?,?,?,?,?,?,?)
                """,
                (
                    source_id,
                    name,
                    source_type,
                    knowledge_kind,
                    str(stored_path),
                    sha256,
                    len(chunks),
                    now,
                ),
            )
            fts_available = self._fts_available(db)
            for chunk in chunks:
                chunk_id = new_id("chunk")
                content = str(chunk.get("content") or "").strip()
                if not content:
                    continue
                db.execute(
                    """
                    INSERT INTO knowledge_chunks(id, source_id, page_label, content, created_at)
                    VALUES(?,?,?,?,?)
                    """,
                    (chunk_id, source_id, chunk.get("page_label"), content, now),
                )
                if fts_available:
                    db.execute(
                        "INSERT INTO knowledge_fts(chunk_id, source_id, content) VALUES(?,?,?)",
                        (chunk_id, source_id, content),
                    )
        return self.get_knowledge_source(source_id)

    @staticmethod
    def _fts_available(db: sqlite3.Connection) -> bool:
        return (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_fts'"
            ).fetchone()
            is not None
        )

    @staticmethod
    def _source_row(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "name": row["name"],
            "type": row["source_type"],
            "kind": row["knowledge_kind"],
            "path": row["stored_path"],
            "sha256": row["sha256"],
            "chunkCount": row["chunk_count"],
            "createdAt": row["created_at"],
        }

    def get_knowledge_source(self, source_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM knowledge_sources WHERE id=?", (source_id,)
            ).fetchone()
        return self._source_row(row) if row else None

    def list_knowledge_sources(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM knowledge_sources ORDER BY created_at DESC"
            ).fetchall()
        return [self._source_row(row) for row in rows]

    def get_knowledge_sources_by_name(self, name: str) -> list[dict]:
        """Return every indexed version that uses the same user-facing filename."""
        with self.connect() as db:
            rows = db.execute(
                """
                SELECT * FROM knowledge_sources
                WHERE name = ? COLLATE NOCASE
                ORDER BY created_at DESC
                """,
                (name,),
            ).fetchall()
        return [self._source_row(row) for row in rows]

    def delete_knowledge_source(self, source_id: str) -> str | None:
        source = self.get_knowledge_source(source_id)
        if not source:
            return None
        with self.connect() as db:
            if self._fts_available(db):
                db.execute("DELETE FROM knowledge_fts WHERE source_id=?", (source_id,))
            db.execute("DELETE FROM knowledge_sources WHERE id=?", (source_id,))
        return source["path"]

    def search_knowledge(self, query: str, limit: int = 8) -> list[dict]:
        ignored = {
            "berdasarkan", "bukti", "dalam", "dan", "dengan", "halaman",
            "masalah", "pada", "pdf", "pemeriksaan", "perbaikan", "periksa",
            "publikasi", "saran", "seluruh", "setiap", "standardisasi",
            "temuan", "tampilkan", "untuk", "yang",
        }
        token_counts: Counter[str] = Counter()
        for raw_token in re.findall(r"[A-Za-zÀ-ÿ0-9_]+", query or ""):
            token = raw_token.lower()
            if len(token) < 3 or token in ignored:
                continue
            token_counts[token] += 1
        # Rank the whole query rather than taking only its opening lines. This
        # lets a long batch retrieve references for tables/pages near the end.
        tokens = [
            token
            for token, _count in sorted(
                token_counts.items(),
                key=lambda item: (-item[1], -len(item[0]), item[0]),
            )[:20]
        ]
        if not tokens:
            return []
        raw_limit = max(limit * 10, limit)
        with self.connect() as db:
            rows = []
            if self._fts_available(db):
                fts_query = " OR ".join(f'"{token.replace(chr(34), "")}"' for token in tokens)
                try:
                    rows = db.execute(
                        """
                        SELECT kc.id, kc.page_label, kc.content, ks.id AS source_id,
                               ks.name, ks.source_type, ks.knowledge_kind, ks.created_at,
                               bm25(knowledge_fts) AS score
                        FROM knowledge_fts
                        JOIN knowledge_chunks kc ON kc.id=knowledge_fts.chunk_id
                        JOIN knowledge_sources ks ON ks.id=kc.source_id
                        WHERE knowledge_fts MATCH ?
                        ORDER BY score,
                            CASE ks.knowledge_kind
                                WHEN 'official' THEN 0
                                WHEN 'reviewer' THEN 1
                                ELSE 2
                            END,
                            ks.created_at DESC
                        LIMIT ?
                        """,
                        (fts_query, raw_limit),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
            if not rows:
                clauses = " OR ".join("LOWER(kc.content) LIKE ?" for _ in tokens)
                params = [f"%{token}%" for token in tokens]
                rows = db.execute(
                    f"""
                    SELECT kc.id, kc.page_label, kc.content, ks.id AS source_id,
                           ks.name, ks.source_type, ks.knowledge_kind,
                           ks.created_at, 0 AS score
                    FROM knowledge_chunks kc
                    JOIN knowledge_sources ks ON ks.id=kc.source_id
                    WHERE {clauses}
                    ORDER BY
                        CASE ks.knowledge_kind
                            WHEN 'official' THEN 0
                            WHEN 'reviewer' THEN 1
                            ELSE 2
                        END,
                        ks.created_at DESC
                    LIMIT ?
                    """,
                    (*params, raw_limit),
                ).fetchall()
        # Hindari satu workbook besar memenuhi seluruh konteks. Maksimal dua
        # cuplikan per sumber membuat pedoman dan contoh pemantauan sama-sama
        # berpeluang masuk tanpa menambah token prompt.
        selected: list[dict] = []
        per_source: Counter[str] = Counter()
        for row in rows:
            item = dict(row)
            source_id = str(item.get("source_id") or item.get("name") or "")
            per_source_limit = 3 if item.get("knowledge_kind") == "official" else 2
            if per_source[source_id] >= per_source_limit:
                continue
            selected.append(item)
            per_source[source_id] += 1
            if len(selected) >= limit:
                break
        return selected


__all__ = ["Database", "new_id", "utc_now"]
