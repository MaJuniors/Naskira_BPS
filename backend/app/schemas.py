from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, Field


class ChatCreate(BaseModel):
    title: str = Field(default="Percakapan Baru", min_length=1, max_length=140)


class AIFinding(BaseModel):
    pdf_page: int = Field(ge=1)
    book_page: str = Field(default="Tidak tercantum/tidak terdeteksi", max_length=40)
    section: str = Field(min_length=1, max_length=120)
    severity: Literal["urgent", "major", "minor"] = "minor"
    evidence: str = Field(default="", max_length=1200)
    issue: str = Field(min_length=1, max_length=2400)
    suggestion: str = Field(min_length=1, max_length=2400)
    guide_ref: str = Field(default="", max_length=1200)
    needs_verification: bool = False
    evidence_source: Literal["text", "visual", "text_and_visual"] = "text"
    evidence_region: str = Field(default="", max_length=200)
    confidence: Literal["high", "medium", "low"] = "medium"


class AIBatchResult(BaseModel):
    summary: str = Field(default="", max_length=1200)
    findings: list[AIFinding] = Field(default_factory=list, max_length=30)


class AIFindingEdit(BaseModel):
    """One change to an existing finding, addressed by its 1-based number."""

    nomor: int = Field(ge=1)
    aksi: Literal["hapus", "ubah"] = "ubah"
    bagian: str | None = Field(default=None, max_length=120)
    temuan: str | None = Field(default=None, max_length=2400)
    saran: str | None = Field(default=None, max_length=2400)
    tingkat: Literal["urgent", "major", "minor"] | None = None
    halaman_buku: str | None = Field(default=None, max_length=40)
    perlu_verifikasi: bool | None = None


class AIFollowUpEdits(BaseModel):
    """Follow-up answer that edits findings by number instead of echoing them."""

    reply: str = Field(default="", max_length=5000)
    edits: list[AIFindingEdit] = Field(default_factory=list, max_length=200)
    keep_only: list[int] = Field(default_factory=list, max_length=200)
    finalize: bool = False


def _clean_ai_field(value: object, redundant_label: str | None = None) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if redundant_label:
        text = re.sub(
            rf"^\**\s*{re.escape(redundant_label)}\s*:\s*\**\s*",
            "",
            text,
            flags=re.IGNORECASE,
        ).strip()
    return text


_LAYOUT_MARKER_RE = re.compile(r"\[\s*(?:BLOK|BARIS)\b[^\]]*\]\s*", re.IGNORECASE)


def strip_layout_markers(value: object) -> str:
    """Remove internal extractor markers such as ``[BLOK 1 | x=.. | y=..]``."""
    return _LAYOUT_MARKER_RE.sub("", str(value or ""))


def _clean_evidence_field(value: object) -> str:
    """Preserve spaces and Unicode punctuation that may be the evidence."""
    text = strip_layout_markers(value).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\n\t]+", " ", text).strip()
    return re.sub(
        r"^\**\s*Bukti\s*:\s*\**\s*",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()


def _clean_book_page(value: object) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text or text in {"-", "–", "—"} or text.casefold() in {"null", "none", "n/a"}:
        return "Tidak tercantum/tidak terdeteksi"
    return text[:40]


def _clean_section(value: object) -> str:
    """Section names such as "BLOK 4" are extractor markers, not document parts."""
    text = strip_layout_markers(value)
    text = re.sub(r"\b(?:BLOK|BARIS)\s*\d+\b", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" -|:·")
    return text[:120] or "Teks halaman"


def clean_anchor_boxes(value: object) -> list[list[float]]:
    """Normalise stored PDF rectangles ``[x0, y0, x1, y1]`` for a finding.

    Accepts a JSON string, one rectangle, or a list of rectangles. Invalid
    entries are dropped so a malformed value never breaks the chat view.
    """
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else []
        except ValueError:
            return []
    if not value or not isinstance(value, (list, tuple)):
        return []
    items = [value] if value and isinstance(value[0], (int, float)) else list(value)
    boxes: list[list[float]] = []
    for item in items:
        if not isinstance(item, (list, tuple)) or len(item) != 4:
            continue
        try:
            x0, y0, x1, y1 = (round(float(number), 2) for number in item)
        except (TypeError, ValueError):
            continue
        if x1 <= x0 or y1 <= y0:
            continue
        boxes.append([x0, y0, x1, y1])
        if len(boxes) >= 40:
            break
    return boxes


def finding_to_frontend(finding: AIFinding | dict, *, finding_id: str | None = None) -> dict:
    data = finding.model_dump() if isinstance(finding, AIFinding) else dict(finding)
    return {
        "id": finding_id or data.get("id"),
        "pdfPage": int(data.get("pdf_page") or data.get("pdfPage") or 1),
        "bookPage": _clean_book_page(data.get("book_page") or data.get("bookPage")),
        "section": _clean_section(data.get("section")),
        "severity": str(data.get("severity") or "minor"),
        "evidence": _clean_evidence_field(data.get("evidence")),
        "issue": _clean_ai_field(strip_layout_markers(data.get("issue")), "Temuan"),
        "suggestion": _clean_ai_field(
            strip_layout_markers(data.get("suggestion")), "Saran perbaikan"
        ),
        "guideRef": _clean_ai_field(
            data.get("guide_ref") or data.get("guideRef"), "Referensi"
        ),
        "needsVerification": bool(
            data.get("needs_verification")
            if "needs_verification" in data
            else data.get("needsVerification", False)
        ),
        "evidenceSource": str(
            data.get("evidence_source") or data.get("evidenceSource") or "text"
        ),
        "evidenceRegion": _clean_ai_field(
            strip_layout_markers(data.get("evidence_region") or data.get("evidenceRegion"))
        ),
        "confidence": str(data.get("confidence") or "medium"),
        "anchorBoxes": clean_anchor_boxes(
            data.get("anchor_boxes") or data.get("anchorBoxes")
        ),
    }


def finding_to_internal(finding: dict) -> dict:
    return {
        "pdf_page": int(finding.get("pdf_page") or finding.get("pdfPage") or 1),
        "book_page": _clean_book_page(
            finding.get("book_page") or finding.get("bookPage")
        ),
        "section": _clean_section(finding.get("section")),
        "severity": str(finding.get("severity") or "minor"),
        "evidence": _clean_evidence_field(finding.get("evidence")),
        "issue": _clean_ai_field(strip_layout_markers(finding.get("issue")), "Temuan"),
        "suggestion": _clean_ai_field(
            strip_layout_markers(finding.get("suggestion")), "Saran perbaikan"
        ),
        "guide_ref": str(
            _clean_ai_field(
                finding.get("guide_ref")
                or finding.get("guideRef")
                or "Belum ditemukan dasar referensi yang spesifik",
                "Referensi",
            )
        ),
        "needs_verification": bool(
            finding.get("needs_verification")
            if "needs_verification" in finding
            else finding.get("needsVerification", False)
        ),
        "evidence_source": str(
            finding.get("evidence_source") or finding.get("evidenceSource") or "text"
        ),
        "evidence_region": _clean_ai_field(
            strip_layout_markers(
                finding.get("evidence_region") or finding.get("evidenceRegion")
            )
        ),
        "confidence": str(finding.get("confidence") or "medium"),
        "anchor_boxes": clean_anchor_boxes(
            finding.get("anchor_boxes")
            or finding.get("anchorBoxes")
            or finding.get("_bboxes")
            or finding.get("_bbox")
        ),
    }
