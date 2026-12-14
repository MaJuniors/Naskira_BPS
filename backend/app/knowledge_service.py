from __future__ import annotations

import hashlib
import re
from pathlib import Path

from openpyxl import load_workbook

from .database import Database
from .pdf_service import extract_pdf


ALLOWED_REFERENCE_EXTENSIONS = {".pdf", ".xlsx", ".txt", ".md"}
INDEX_FORMAT_VERSION = "typed-rag-v5-reviewer-notes-only"
_NUMBERED_ITEM_RE = re.compile(r"(?m)(?=^\s*\d{1,3}\s*[.)，,]\s+)")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def safe_filename(name: str) -> str:
    return Path(name).name.replace("\x00", "")[:180] or "referensi"


def _clean_reference_value(value: object) -> str:
    """Keep reference text useful while removing chat-style formatting noise."""
    text = str(value or "").replace("\u00a0", " ")
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"[*_`]+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _clean_reference_block(value: object) -> str:
    """Preserve list boundaries before splitting a reviewer comment cell."""
    text = str(value or "").replace("\u00a0", " ").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"[*_`]+", "", text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _split_numbered_items(value: object) -> list[str]:
    block = _clean_reference_block(value)
    if not block:
        return []
    parts = [part.strip() for part in _NUMBERED_ITEM_RE.split(block) if part.strip()]
    numbered = [part for part in parts if re.match(r"^\d{1,3}\s*[.)，,]\s+", part)]
    return numbered if numbered else []


class KnowledgeService:
    def __init__(self, database: Database, knowledge_dir: Path, chunk_chars: int = 900):
        self.database = database
        self.knowledge_dir = Path(knowledge_dir)
        self.chunk_chars = max(300, min(1600, int(chunk_chars)))

    @staticmethod
    def infer_kind(name: str, extension: str) -> str:
        lowered = name.casefold()
        if any(word in lowered for word in ("pedoman", "panduan", "standar", "perka", "peraturan")):
            return "official"
        if extension == ".xlsx" or any(
            word in lowered for word in ("pemantauan", "review", "reviewer", "koreksi")
        ):
            return "reviewer"
        return "supporting"

    def import_file(
        self,
        source_path: Path,
        original_name: str | None = None,
        copy: bool = False,
        knowledge_kind: str | None = None,
    ) -> dict:
        source_path = Path(source_path)
        display_name = safe_filename(original_name or source_path.name)
        extension = Path(display_name).suffix.lower()
        if extension not in ALLOWED_REFERENCE_EXTENSIONS:
            raise ValueError("Referensi harus berupa PDF, XLSX, TXT, atau MD.")
        kind = knowledge_kind or self.infer_kind(display_name, extension)
        if kind not in {"official", "reviewer", "supporting"}:
            raise ValueError("Jenis referensi harus official, reviewer, atau supporting.")
        # Include parser version and role: the same bytes can legitimately be
        # re-indexed when their authority is corrected by the user.
        digest = f"{sha256_file(source_path)}:{INDEX_FORMAT_VERSION}:{kind}"
        existing = self.database.get_source_by_hash(digest)
        if existing:
            return existing
        # Reference originals are intentionally not persisted on the function
        # filesystem. The searchable text is stored in the configured DB.
        # `copy` remains accepted for backward-compatible callers only.
        del copy
        chunks = self._extract_chunks(source_path, extension)
        if not chunks:
            raise ValueError("Tidak ada teks yang dapat diindeks dari file referensi.")
        created = self.database.add_knowledge_source(
            name=display_name,
            source_type=extension.lstrip("."),
            stored_path=Path(f"indexed://{display_name}"),
            sha256=digest,
            chunks=chunks,
            knowledge_kind=kind,
        )
        replaced_count = 0
        # Nama file diperlakukan sebagai identitas versi. Bila pengguna
        # mengunggah revisi dengan nama sama, versi lama dibuang agar retrieval
        # tidak mencampur aturan lama dan baru.
        for old_source in self.database.get_knowledge_sources_by_name(display_name):
            if old_source["id"] == created["id"]:
                continue
            self.database.delete_knowledge_source(old_source["id"])
            replaced_count += 1
        return {**created, "replacedCount": replaced_count}

    def sync_folder(self) -> list[dict]:
        imported = []
        if not self.knowledge_dir.exists():
            return imported
        for path in sorted(self.knowledge_dir.iterdir()):
            if not path.is_file() or path.name.startswith("."):
                continue
            if path.name.lower() == "readme.md":
                continue
            if path.suffix.lower() not in ALLOWED_REFERENCE_EXTENSIONS:
                continue
            try:
                imported.append(
                    self.import_file(
                        path,
                        original_name=path.name,
                        knowledge_kind=self.infer_kind(path.name, path.suffix.lower()),
                    )
                )
            except ValueError:
                continue
        return imported

    def delete_source(self, source_id: str) -> bool:
        return self.database.delete_knowledge_source(source_id) is not None

    def _monitoring_note_chunks(self, workbook) -> list[dict]:
        """Index only reviewer notes from ARC monitoring sheets."""
        chunks: list[dict] = []
        for sheet in workbook.worksheets:
            note_col = title_col = None
            region = ""
            for row_index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                cells = [_clean_reference_value(value) for value in row]
                if note_col is None:
                    lowered = [cell.casefold() for cell in cells]
                    if "catatan" in lowered and any(
                        cell.startswith("judul publikasi") for cell in lowered
                    ):
                        note_col = lowered.index("catatan")
                        title_col = next(
                            index
                            for index, cell in enumerate(lowered)
                            if cell.startswith("judul publikasi")
                        )
                    elif any(cell.startswith("BPS ") for cell in cells):
                        region = next(cell for cell in cells if cell.startswith("BPS "))[:120]
                    continue
                if note_col >= len(row):
                    continue
                raw_note = row[note_col]
                note = _clean_reference_value(raw_note)
                if len(note) < 15 or re.fullmatch(r"[\d\s:/-]+", note):
                    continue
                title = cells[title_col] if title_col is not None and title_col < len(cells) else ""
                items = _split_numbered_items(raw_note) or [_clean_reference_block(raw_note)]
                for point_index, item in enumerate(items, start=1):
                    content_parts = [f"Sheet: {sheet.title}", f"Baris {row_index}"]
                    context = " | ".join(part for part in (region, title) if part)
                    if context:
                        content_parts.append(f"Konteks publikasi: {context[:300]}")
                    content_parts.append(f"Komentar reviewer: {item[: self.chunk_chars]}")
                    chunks.append(
                        {
                            "page_label": (
                                f"Sheet {sheet.title}, baris {row_index}, poin {point_index}"
                            ),
                            "content": "\n".join(content_parts),
                        }
                    )
        return chunks

    def _extract_chunks(self, path: Path, extension: str) -> list[dict]:
        if extension == ".pdf":
            document = extract_pdf(path)
            chunks = []
            for page in document.pages:
                text = page.text.strip()
                for index, start in enumerate(
                    range(0, len(text), max(1, self.chunk_chars - 120)), start=1
                ):
                    content = text[start : start + self.chunk_chars].strip()
                    if content:
                        chunks.append(
                            {
                                "page_label": f"PDF {page.number}, bagian {index}",
                                "content": content,
                            }
                        )
            return chunks
        if extension == ".xlsx":
            workbook = load_workbook(path, read_only=True, data_only=True)
            monitoring_chunks = self._monitoring_note_chunks(workbook)
            if monitoring_chunks:
                # Lembar hasil pemantauan (seperti Lampiran 6 Juli) berisi
                # ribuan baris tanggal rilis/jumlah halaman. Hanya kolom
                # Catatan reviewer yang relevan untuk pemeriksaan naskah;
                # baris lain hanya mengotori hasil pencarian RAG.
                workbook.close()
                return monitoring_chunks
            chunks = []
            for sheet in workbook.worksheets:
                for row_index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                    raw_values = [value for value in row if value not in (None, "")]
                    values = [_clean_reference_value(value) for value in raw_values]
                    values = [value for value in values if value]
                    if not values:
                        continue

                    numbered_cells = [
                        items
                        for value in raw_values
                        if (items := _split_numbered_items(value))
                    ]
                    if numbered_cells:
                        # Keep identifying metadata (number/title/period) but
                        # never place unrelated reviewer points in one chunk.
                        context_values = [
                            value for value in values if not re.search(r"\b1\s*[.)]\s+", value)
                        ][:5]
                        context = " | ".join(context_values)[:700]
                        point_index = 0
                        for items in numbered_cells:
                            for item in items:
                                point_index += 1
                                content_parts = [
                                    f"Sheet: {sheet.title}",
                                    f"Baris {row_index}",
                                ]
                                if context:
                                    content_parts.append(f"Konteks publikasi: {context}")
                                    content_parts.append(
                                        f"Komentar reviewer: {item[: self.chunk_chars]}"
                                    )
                                chunks.append(
                                    {
                                        "page_label": (
                                            f"Sheet {sheet.title}, baris {row_index}, "
                                            f"poin {point_index}"
                                        ),
                                        "content": "\n".join(content_parts),
                                    }
                                )
                    else:
                        # Ordinary rows remain searchable with exact row
                        # provenance, while staying small enough for retrieval.
                        chunks.append(
                            {
                                "page_label": f"Sheet {sheet.title}, baris {row_index}",
                                "content": (
                                    f"Sheet: {sheet.title}\nBaris {row_index}: "
                                    + " | ".join(values)[: self.chunk_chars]
                                ),
                            }
                        )
            workbook.close()
            return chunks
        text = path.read_text(encoding="utf-8", errors="replace")
        if "\f" in text:
            chunks = []
            for page_number, page_text in enumerate(text.split("\f"), start=1):
                page_text = page_text.strip()
                if not page_text:
                    continue
                overlap = min(120, self.chunk_chars // 5)
                step = max(1, self.chunk_chars - overlap)
                for index, start in enumerate(range(0, len(page_text), step), start=1):
                    chunk = page_text[start : start + self.chunk_chars].strip()
                    if chunk:
                        chunks.append(
                            {
                                "page_label": f"PDF {page_number}, bagian {index}",
                                "content": chunk,
                            }
                        )
            return chunks
        chunks = []
        cursor = 0
        index = 1
        overlap = min(120, self.chunk_chars // 5)
        while cursor < len(text):
            chunk = text[cursor : cursor + self.chunk_chars].strip()
            if chunk:
                chunks.append({"page_label": f"Bagian {index}", "content": chunk})
            cursor += max(1, self.chunk_chars - overlap)
            index += 1
        return chunks
