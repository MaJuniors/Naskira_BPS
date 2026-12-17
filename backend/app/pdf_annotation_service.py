"""Write Naskira findings into the uploaded PDF as reviewer-style comments.

The publication itself is never changed: the comments are appended as a PDF
*incremental update*, so the original file bytes stay byte-for-byte at the
start of the result and the pages, text, fonts and images are untouched. Every
finding becomes a highlight on the offending text (when it can be located) or a
sticky note in the page margin, both authored "Naskira", exactly like the
reviewer comments in the ``edit ... .pdf`` examples.

Vercel Functions cannot return more than 4.5 MB, so the API serves the original
PDF in chunks plus this small "comment layer"; the browser joins them.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

import fitz

AUTHOR = "Naskira"
SEVERITY_LABELS = {"urgent": "Mendesak", "major": "Penting", "minor": "Ringan"}
# Highlight colours by severity (RGB 0..1); notes use the same colour.
SEVERITY_COLORS = {
    "urgent": (0.96, 0.36, 0.36),
    "major": (1.0, 0.66, 0.22),
    "minor": (1.0, 0.89, 0.25),
}
_QUOTE_RE = re.compile(r"['‘’\"“”]([^'‘’\"“”\n]{2,200})['‘’\"“”]")
_MAX_HITS_PER_FINDING = 12
_NOTE_SIZE = 20
_NOTE_GAP = 6


class AnnotationError(ValueError):
    """User-facing problem while building the commented PDF."""


@dataclass
class AnnotationResult:
    mode: str  # "incremental" (append to original) or "full" (complete file)
    data: bytes
    source_size: int
    placed: int  # findings marked on the text itself
    notes: int  # findings shown as a margin note


def comment_text(number: int, finding: dict) -> str:
    severity = SEVERITY_LABELS.get(str(finding.get("severity") or "minor"), "Ringan")
    section = str(finding.get("section") or "").strip()
    lines = [f"Temuan #{number} ({severity}){': ' + section if section else ''}"]
    issue = str(finding.get("issue") or "").strip()
    if issue:
        lines.append(issue)
    suggestion = str(finding.get("suggestion") or "").strip()
    if suggestion:
        lines.append(f"Saran: {suggestion}")
    if finding.get("needsVerification") or finding.get("needs_verification"):
        lines.append("Catatan: temuan ini perlu dicek ulang.")
    return "\n".join(lines)


def _quotes(finding: dict) -> list[str]:
    texts = [str(finding.get("evidence") or ""), str(finding.get("evidenceRegion") or finding.get("evidence_region") or "")]
    found: list[str] = []
    for text in texts:
        for match in _QUOTE_RE.finditer(text):
            quote = re.sub(r"\s+", " ", match.group(1)).strip()
            if len(quote) >= 2 and quote not in found:
                found.append(quote)
    # Longer quotes are more specific; try them first.
    return sorted(found, key=len, reverse=True)


def _search(page: fitz.Page, needle: str) -> list[fitz.Rect]:
    hits = page.search_for(needle)
    if not hits and len(needle) > 40:
        # Titles and lines are quoted truncated; a prefix still finds the spot.
        hits = page.search_for(needle[:40].rstrip())
    return hits[:_MAX_HITS_PER_FINDING]


def locate_finding(page: fitz.Page, finding: dict) -> list[fitz.Rect]:
    """Rectangles on ``page`` that show where the finding is."""
    page_rect = page.rect
    boxes = []
    for raw in finding.get("anchorBoxes") or finding.get("anchor_boxes") or []:
        try:
            rect = fitz.Rect(raw) & page_rect
        except Exception:
            continue
        if not rect.is_empty and rect.width > 0.5 and rect.height > 0.5:
            boxes.append(rect)
    if boxes:
        return boxes[:_MAX_HITS_PER_FINDING]
    for quote in _quotes(finding):
        # A one- or two-character quote ("-", "r") matches all over a table;
        # only trust it when it is rare on the page.
        hits = _search(page, quote)
        if hits and (len(quote) > 3 or len(hits) <= 3):
            return hits
    return []


def _set_comment(annot: fitz.Annot, number: int, finding: dict, color) -> None:
    annot.set_info(
        title=AUTHOR,
        subject=f"Temuan #{number}",
        content=comment_text(number, finding),
    )
    annot.set_colors(stroke=color)
    annot.update()


def annotate_document(document: fitz.Document, findings: list[dict]) -> tuple[int, int]:
    """Add one comment per finding. Returns (placed on text, margin notes)."""
    placed = notes = 0
    margin_slots: dict[int, int] = {}
    for number, finding in enumerate(findings, start=1):
        try:
            page_index = int(finding.get("pdfPage") or finding.get("pdf_page") or 1) - 1
        except (TypeError, ValueError):
            page_index = 0
        page_index = min(max(page_index, 0), document.page_count - 1)
        page = document[page_index]
        color = SEVERITY_COLORS.get(str(finding.get("severity") or "minor"), SEVERITY_COLORS["minor"])
        rects = locate_finding(page, finding)
        if rects:
            text_like = [rect for rect in rects if rect.height <= 40]
            if text_like:
                _set_comment(page.add_highlight_annot(text_like), number, finding, color)
            for rect in rects:
                if rect.height > 40:  # images, flags, whole table areas
                    square = page.add_rect_annot(rect)
                    square.set_border(width=1.5)
                    _set_comment(square, number, finding, color)
            placed += 1
            continue
        slot = margin_slots.get(page_index, 0)
        margin_slots[page_index] = slot + 1
        rect = page.rect
        x = rect.x1 - _NOTE_SIZE - 8
        y = rect.y0 + 8 + slot * (_NOTE_SIZE + _NOTE_GAP)
        if y + _NOTE_SIZE > rect.y1:
            y = rect.y1 - _NOTE_SIZE - 8
        note = page.add_text_annot(fitz.Point(x, y), "", icon="Comment")
        _set_comment(note, number, finding, color)
        notes += 1
    return placed, notes


def build_commented_pdf(
    source: Path, findings: list[dict], *, max_full_bytes: int | None = None
) -> AnnotationResult:
    """Annotate a copy of ``source``; the source file itself is never written."""
    source_size = source.stat().st_size
    with tempfile.TemporaryDirectory(prefix="naskira-comment-") as folder:
        work = Path(folder) / "publikasi.pdf"
        shutil.copyfile(source, work)
        try:
            document = fitz.open(work)
        except Exception as exc:
            raise AnnotationError("PDF asli tidak bisa dibuka untuk diberi komentar.") from exc
        try:
            if document.needs_pass:
                raise AnnotationError("PDF terkunci kata sandi sehingga tidak bisa diberi komentar.")
            placed, notes = annotate_document(document, findings)
            if document.can_save_incrementally():
                document.save(
                    str(work), incremental=True, encryption=fitz.PDF_ENCRYPT_KEEP
                )
                mode = "incremental"
            else:
                full = Path(folder) / "lengkap.pdf"
                document.save(str(full), garbage=0, deflate=False)
                mode = "full"
        finally:
            document.close()
        if mode == "incremental":
            output = work.read_bytes()
            original = source.read_bytes()
            if output[:source_size] != original:
                raise AnnotationError("Gagal menjaga isi PDF asli tetap utuh.")
            data = output[source_size:]
        else:
            data = full.read_bytes()
            if max_full_bytes is not None and len(data) > max_full_bytes:
                raise AnnotationError(
                    "Struktur PDF ini tidak mendukung penambahan komentar tanpa "
                    "menyalin ulang seluruh file, dan hasilnya terlalu besar untuk "
                    "diunduh dari server ini."
                )
    return AnnotationResult(mode=mode, data=data, source_size=source_size, placed=placed, notes=notes)
