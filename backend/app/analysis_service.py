from __future__ import annotations

import asyncio
import json
import re
import threading
import time
import tempfile
import unicodedata
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

from pydantic import ValidationError

from .config import Settings
from .database import Database
from .ollama_provider import OllamaCancelled, OllamaError, OllamaProvider
from .pdf_service import (
    BOOK_PAGE_NOT_DETECTED,
    build_batches,
    extract_pdf,
    render_pages_base64,
)
from .bps_rules import BPS_RULE_DIGEST, PEDOMAN_NAME
from .style_rules import StyleContext, build_style_context, detect_style_findings
from .visual_check import (
    VISUAL_SCHEMA,
    build_visual_message,
    grounded_visual_findings,
    render_pages as render_visual_pages,
    select_visual_pages,
)
from .schemas import (
    AIBatchResult,
    AIFindingEdit,
    AIFollowUpEdits,
    finding_to_internal,
)


SYSTEM_PROMPT = """Anda adalah asisten quality control publikasi statistik BPS.
Tugas Anda menemukan kandidat kesalahan standardisasi berdasarkan bukti yang benar-benar terlihat pada dokumen dan referensi yang diberikan.

Prinsip wajib:
1. Bedakan nomor halaman PDF dan nomor halaman buku.
2. Jangan mengarang kutipan, angka, halaman, ID aturan, atau sumber pedoman.
3. Referensi dipakai untuk memutuskan temuan. Isi guide_ref hanya dengan sumber yang benar-benar diberikan melalui RAG; tandai perlu verifikasi bila keputusan tidak pasti.
4. Jangan mengubah angka statistik substantif. Tandai ketidaksesuaian angka sebagai perlu verifikasi.
5. Temukan kesalahan bahasa yang jelas, tanda baca, spasi, typo, konsistensi istilah, metadata, tabel/gambar, sumber, penomoran, dan tata letak yang tampak.
6. Jangan berhenti pada kesalahan besar. Kesalahan minor yang jelas—termasuk ejaan, kapitalisasi, spasi, tanda baca, cetak miring, dan format angka/satuan—tetap wajib dimasukkan.
7. Jangan melaporkan sesuatu hanya karena Anda menduga. Sertakan bukti singkat dari halaman.
8. Tulis Bahasa Indonesia yang ringkas, spesifik, dan dapat ditindaklanjuti reviewer manusia.
9. Hindari temuan duplikat pada halaman yang sama. Pola yang sama di halaman berbeda boleh dicatat per halaman agar lokasi perbaikannya jelas.
10. DILARANG melaporkan ketidakkonsistenan jika dua nilai yang dibandingkan ternyata sama. Contoh nilai '9302020.11' dan '9302020.11' adalah konsisten dan bukan temuan.
11. Saran perbaikan harus menghasilkan perubahan nyata: sebutkan bentuk yang benar atau tindakan spesifik. Jangan hanya menyuruh "pastikan konsisten" bila tidak ada perbedaan yang terbukti.
12. Judul utama dan subjudul boleh sengaja memiliki gaya kapitalisasi berbeda. Jangan menyuruh keduanya diseragamkan kecuali referensi secara eksplisit mengatur elemen dan kondisi yang sama.
13. Bedakan karakter secara presisi: tanda hubung/hyphen (-), en dash (–), em dash (—), dan tanda minus (−) bukan karakter yang sama.
14. Untuk pola yang telah diverifikasi: dua tahun dihubungkan kata "dan"; rentang lebih dari dua tahun/nilai memakai en dash (–) tanpa spasi; kata ulang memakai tanda hubung (-); nomor ISSN memakai tanda hubung (-) tanpa spasi.
15. Sebelum mengembalikan hasil, audit diam-diam setiap temuan: bukti harus ada, halaman harus benar, pernyataan harus sesuai bukti, nilai yang disebut berbeda benar-benar berbeda, dan bentuk hasil perbaikan tidak boleh sudah sama persis dengan teks pada dokumen.
Hasil AI adalah kandidat temuan; reviewer manusia tetap menentukan hasil final."""


class AnalysisCancelled(RuntimeError):
    pass


class AnalysisTimeBudget(RuntimeError):
    """The request is about to hit the hosting time limit (e.g. Vercel)."""


def ndjson(event: dict) -> bytes:
    return (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")


def _normalize_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


_COMPARISON_MARKERS = (
    "namun",
    "sedangkan",
    "berbeda",
    "tidak konsisten",
    "ketidakkonsistenan",
    "tidak sama",
    "tidak sesuai dengan",
    "dibandingkan",
)
_QUOTED_VALUE_RE = re.compile(r"['\"“”‘’`]([^'\"“”‘’`\n]{1,180})['\"“”‘’`]")
_NUMBER_VALUE_RE = re.compile(r"(?<!\w)\d+(?:[./,:-]\d+)+(?!\w)")
_WORD_RE = re.compile(r"[a-z0-9]{3,}")
_STOPWORDS = {
    "ada", "akan", "atau", "bagian", "bahwa", "dalam", "dari", "dan",
    "dengan", "halaman", "ini", "itu", "pada", "pdf", "sebagai", "serta",
    "tidak", "untuk", "yang", "tertulis", "terlihat", "publikasi",
}
_VISUAL_WORDS = {
    "logo", "margin", "warna", "posisi", "jarak", "layout", "tata letak",
    "terpotong", "bertumpuk", "sejajar", "ukuran huruf", "gambar",
}
_UNCERTAINTY_MARKERS = (
    "diduga", "kemungkinan", "mungkin", "perlu diperiksa", "perlu dipastikan",
    "tidak dapat dipastikan", "perlu dicek", "perlu diverifikasi",
)
_ACTION_MARKERS = re.compile(
    r"\b(hapus|hapuskan|buang|hilangkan|keluarkan|gabung|gabungkan|finalisasi|finalkan|"
    r"filter|tampilkan hanya|sisakan|ubah|ubahlah|edit|perbarui|koreksi|ganti|revisi|"
    r"terima temuan|tolak temuan|delete|remove)\b",
    flags=re.IGNORECASE,
)
_CONTINUE_RE = re.compile(
    r"^\s*lanjut(?:kan)?\b|\blanjutkan\s+(?:pemeriksaan|pengecekan|screening)\b",
    flags=re.IGNORECASE,
)
_DOCUMENT_RECHECK_RE = re.compile(
    r"\b(adakah\s+lagi|ada\s+lagi|apakah\s+hanya\s+itu|screening\s+lagi|"
    r"periksa\s+ulang|pemeriksaan\s+ulang|lanjutkan\s+pemeriksaan|cek\s+ulang|cross[ -]?check\s+ulang|"
    r"yang\s+terlewat|cari\s+lagi|telusuri\s+lagi|saya\s+menemukan|"
    r"saya\s+temukan|menurut\s+saya.*(?:salah|keliru)|tambahkan\s+temuan)\b",
    flags=re.IGNORECASE,
)
_SUGGESTION_ACTION_RE = re.compile(
    r"\b(ubah|ganti|hapus|tambahkan|tambah|tuliskan|gunakan|samakan|pisahkan|"
    r"gabungkan|pindahkan|sejajarkan|rata-kanan|rata-tengah|miringkan|"
    r"kapitalkan|perbaiki|koreksi|lengkapi|cantumkan|susun|beri|hilangkan|"
    r"sesuaikan|letakkan|format|tulis|jadikan|"
    r"cek|cocokkan|verifikasi)\b",
    flags=re.IGNORECASE,
)
_GENERIC_GUIDE_REFS = (
    "perlu dicocokkan dengan pedoman",
    "referensi tidak tersedia",
    "tidak ada referensi",
)
_FORMAT_CLAIM_MARKERS = (
    "kapital", "huruf besar", "huruf kecil", "all capital", "cetak miring",
    "italic", "bold", "tebal", "tanda baca", "tanda hubung", "hyphen",
    "en dash", "endash", "em dash", "strip", "spasi", "format penulisan",
)
_JOINED_TEXT_MARKERS = (
    "penggabungan kata", "kata tergabung", "teks tergabung", "tanpa spasi",
    "tidak terbaca", "urutan kata", "urutan teks",
)
_STYLE_SUPPORT_MARKERS = (
    "kapital", "huruf besar", "huruf kecil", "all capital", "cetak miring",
    "italic", "bold",
    "rata kanan", "rata tengah", "layout", "tata letak", "ukuran huruf",
)
_YEAR_DASH_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})(\s*)([-\u2010\u2011\u2012\u2013\u2014\u2212])(\s*)((?:19|20)\d{2})(?!\d)"
)
_ISSN_RE = re.compile(
    r"\bISSN\s*:?[ \t]*(\d{4})([ \t]*)([.\-\u2010\u2011\u2012\u2013\u2014\u2212])([ \t]*)(\d{4})\b",
    flags=re.IGNORECASE,
)
_REPEATED_WORD_LONG_DASH_RE = re.compile(
    r"\b([A-Za-zÀ-ÖØ-öø-ÿ]{3,})([\u2013\u2014\u2212])\1\b",
    flags=re.IGNORECASE,
)
_NON_ACRONYM_RE = re.compile(r"\bnon(?:[ \t]+|(?=[A-Z]))([A-Z]{2,})\b")


def _canonical_value(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value or "").casefold()
    return re.sub(r"[^a-z0-9]+", "", normalized)


def _quoted_values(value: str) -> list[str]:
    return [item.strip() for item in _QUOTED_VALUE_RE.findall(value or "") if item.strip()]


def _comparison_values(value: str) -> list[str]:
    quoted = _quoted_values(value)
    if len(quoted) >= 2:
        return quoted
    return _NUMBER_VALUE_RE.findall(value or "")


def _visible_value(value: str) -> str:
    # NFC preserves the exact distinction between hyphen/en dash and between
    # one/two spaces. Those characters can be the substance of the finding.
    normalized = unicodedata.normalize("NFC", value or "")
    return normalized.replace("\r\n", "\n").replace("\r", "\n").strip()


def _letters(value: str) -> str:
    return "".join(character for character in value if character.isalpha())


def _is_all_upper(value: str) -> bool:
    letters = _letters(value)
    return len(letters) >= 3 and letters == letters.upper() and letters != letters.lower()


def _is_all_lower(value: str) -> bool:
    letters = _letters(value)
    return len(letters) >= 3 and letters == letters.lower() and letters != letters.upper()


def _formatting_change_is_noop(finding: dict) -> bool:
    """Reject a formatting correction whose proposed text is already present."""
    evidence = str(finding.get("evidence") or "")
    issue = str(finding.get("issue") or "")
    suggestion = str(finding.get("suggestion") or "")
    combined = f"{issue} {suggestion}".casefold()
    if not any(marker in combined for marker in _FORMAT_CLAIM_MARKERS):
        return False

    evidence_quotes = [_visible_value(item) for item in _quoted_values(evidence)]
    suggestion_quotes = [_visible_value(item) for item in _quoted_values(suggestion)]
    if not evidence_quotes or not suggestion_quotes:
        return False

    # "Ubah 'lama' menjadi 'baru'" tetap sah selama bentuknya berbeda.
    if len(suggestion_quotes) >= 2 and len(set(suggestion_quotes)) >= 2:
        return False

    target = suggestion_quotes[-1]
    if target not in evidence_quotes:
        return False

    # Bila bukti memuat bentuk salah dan benar dari teks yang sama, penyamaan
    # masih dapat menjadi temuan yang valid. Konten yang sama diabaikan hanya
    # bila memang berbeda pada case/spasi/tanda bacanya.
    target_key = _canonical_value(target)
    has_distinct_same_text = any(
        _canonical_value(item) == target_key and item != target
        for item in evidence_quotes
    )
    return not has_distinct_same_text


def _capitalization_claim_contradicts_evidence(finding: dict) -> bool:
    evidence = str(finding.get("evidence") or "")
    issue = str(finding.get("issue") or "")
    lowered = issue.casefold()
    quotes = [_visible_value(item) for item in _quoted_values(evidence)]
    if not quotes:
        return False

    subtitle_match = re.search(
        r"subjudul\s*:\s*['\"“‘`]([^'\"”’`\n]+)",
        evidence,
        flags=re.IGNORECASE,
    )
    if subtitle_match and "subjudul" in lowered:
        subtitle = _visible_value(subtitle_match.group(1))
        if "huruf kecil" in lowered and _is_all_upper(subtitle):
            return True
        if "huruf kapital" in lowered and _is_all_lower(subtitle):
            return True

    if re.search(r"(?:menggunakan|ditulis(?:kan)?)\s+(?:dengan\s+)?huruf kecil", lowered):
        return all(_is_all_upper(item) for item in quotes)
    if re.search(r"(?:menggunakan|ditulis(?:kan)?)\s+(?:dengan\s+)?huruf kapital", lowered):
        return all(_is_all_lower(item) for item in quotes)
    return False


def _spacing_claim_is_grounded(finding: dict) -> bool:
    evidence = str(finding.get("evidence") or "")
    combined = f"{finding.get('issue') or ''} {finding.get('suggestion') or ''}".casefold()
    if "spasi" not in combined:
        return True

    if any(
        marker in combined
        for marker in ("spasi ganda", "spasi berlebih", "kelebihan spasi", "dua spasi")
    ):
        return bool(re.search(r" {2,}|\u00a0", evidence))

    if "+" in evidence and re.search(r"[ \t]\+|\+[ \t]", evidence):
        return True
    if re.search(r"[ \t]+[,:;.!?]", evidence):
        return True
    if re.search(r"[-\u2013\u2014][ \t]|[ \t][-\u2013\u2014]", evidence):
        return True
    if re.search(r"[.!?][A-Za-zÀ-ÖØ-öø-ÿ]", evidence):
        return True

    # Klaim spasi harus memperlihatkan bentuk salah secara literal. Deskripsi
    # seperti "ada spasi ganda atau tidak jelas" tanpa dua spasi ditolak.
    return False


def _range_claim_is_wrong_or_noop(finding: dict) -> bool:
    evidence = str(finding.get("evidence") or "")
    issue = str(finding.get("issue") or "")
    suggestion = str(finding.get("suggestion") or "")
    combined = f"{issue} {suggestion}".casefold()
    if not any(
        marker in combined
        for marker in ("rentang", "en dash", "endash", "tanda pisah", "tanda hubung", "hyphen", "strip")
    ):
        return False

    recommends_and = bool(
        re.search(r"(?:gunakan|menjadi|dengan)\s+(?:kata\s+)?['\"“‘`]?dan\b", suggestion, flags=re.IGNORECASE)
    )
    recommends_en_dash = any(
        marker in suggestion.casefold()
        for marker in ("en dash", "endash", "tanda pisah", "strip agak panjang")
    ) or "–" in suggestion
    recommends_hyphen = any(
        marker in suggestion.casefold() for marker in ("tanda hubung", "hyphen", "strip pendek")
    )

    if recommends_and and re.search(r"(?:19|20)\d{2}\s+dan\s+(?:19|20)\d{2}", evidence):
        return True

    for match in _YEAR_DASH_RE.finditer(evidence):
        first, before, separator, after, second = match.groups()
        difference = int(second) - int(first)
        correct_en_dash = separator == "–" and not before and not after
        if difference == 1 and recommends_en_dash:
            return True
        if difference > 1 and recommends_hyphen:
            return True
        if difference > 1 and correct_en_dash and recommends_en_dash:
            return True
        if separator == "–" and any(
            marker in issue.casefold() for marker in ("menggunakan tanda hubung", "menggunakan hyphen", "strip pendek")
        ):
            return True
    return False


_CAPITALIZE_SUGGESTION_RE = re.compile(
    r"['\"“‘]([a-z]+)['\"”’]\s+menjadi\s+['\"“‘]([A-Z][a-z]*)['\"”’]"
)


def _capitalizes_function_word(finding: dict) -> bool:
    """Pedoman PDF 105 e: kata tugas pada judul tetap huruf kecil.

    Model sering menyalahkan 'menurut', 'dan', atau 'di' pada judul yang
    sebenarnya sudah benar; saran seperti itu bertentangan dengan Pedoman.
    """
    from .style_rules import _TITLE_LOWER_WORDS

    for lower, upper in _CAPITALIZE_SUGGESTION_RE.findall(finding.get("suggestion") or ""):
        if lower in _TITLE_LOWER_WORDS and upper.casefold() == lower:
            return True
    return False


def _finding_contradicts_evidence(finding: dict) -> bool:
    return (
        _formatting_change_is_noop(finding)
        or _capitalization_claim_contradicts_evidence(finding)
        or not _spacing_claim_is_grounded(finding)
        or _range_claim_is_wrong_or_noop(finding)
        or _capitalizes_function_word(finding)
    )


def _reference_chunk_matches_object(finding_text: str, chunk_text: str) -> bool:
    """Prevent a generic title/table match from being treated as the same rule."""
    finding_lower = finding_text.casefold()
    chunk_lower = chunk_text.casefold()
    requirements = (
        (("subjudul",), ("subjudul",)),
        (("judul tabel",), ("judul tabel",)),
        (("judul gambar",), ("judul gambar",)),
        (("judul publikasi",), ("judul publikasi",)),
        (("judul utama",), ("judul utama",)),
        (("issn",), ("issn",)),
        (("isbn",), ("isbn",)),
        (("en dash", "endash", "tanda pisah"), ("en dash", "endash", "tanda pisah", "strip agak panjang")),
        (("tanda hubung", "hyphen"), ("tanda hubung", "hyphen", "strip pendek")),
        (("spasi",), ("spasi",)),
        (("italic", "cetak miring"), ("italic", "cetak miring")),
        (("huruf kecil", "huruf besar", "kapital", "all capital"), ("huruf kecil", "huruf besar", "kapital", "all capital")),
        (("running title",), ("running title",)),
        (("nomor halaman",), ("nomor halaman",)),
    )
    for triggers, required in requirements:
        if any(trigger in finding_lower for trigger in triggers):
            return any(marker in chunk_lower for marker in required)
    return True


def _requires_reference_support(finding: dict) -> bool:
    text = f"{finding.get('issue') or ''} {finding.get('suggestion') or ''}".casefold()
    return any(marker in text for marker in _STYLE_SUPPORT_MARKERS)


def _high_confidence_text_rules(batch) -> list[dict]:
    """Find a few exact typography violations without another model call."""
    findings: list[dict] = []
    seen: set[tuple[int, str]] = set()

    def append(page, section: str, evidence: str, issue: str, suggestion: str) -> None:
        key = (page.number, evidence)
        if key in seen:
            return
        seen.add(key)
        findings.append(
            {
                "pdf_page": page.number,
                "book_page": page.book_page_candidate,
                "section": section,
                "severity": "minor",
                "evidence": evidence,
                "issue": issue,
                "suggestion": suggestion,
                "guide_ref": "Pola pemantauan reviewer manusia yang telah diverifikasi",
                "needs_verification": False,
                "_verified_rule": True,
            }
        )

    for page in batch.pages:
        # Run exact typography rules only inside genuine lines/blocks. This
        # prevents neighbouring chart labels from becoming fabricated prose.
        for text in page.exact_segments or [page.text or ""]:
            for match in _YEAR_DASH_RE.finditer(text):
                first, before, separator, after, second = match.groups()
                difference = int(second) - int(first)
                original = match.group(0)
                # Rentang tahun dengan tanda hubung/en dash sudah benar
                # (keputusan reviewer); "dan" tidak disarankan otomatis.
                # Khusus judul tabel/gambar ditangani style_rules (title_two_years).
                if difference == 1:
                    continue
                if difference > 1 and (separator != "–" or before or after):
                    corrected = f"{first}–{second}"
                    append(
                        page,
                        "Rentang Tahun",
                        f"Tertulis '{original}'.",
                        "Rentang lebih dari dua tahun belum menggunakan en dash tanpa spasi.",
                        f"Ubah '{original}' menjadi '{corrected}'.",
                    )

            for match in _ISSN_RE.finditer(text):
                first, before, separator, after, second = match.groups()
                if separator == "-" and not before and not after:
                    continue
                original = match.group(0)
                corrected = re.sub(
                    r"(\d{4})[ \t]*[.\-\u2010\u2011\u2012\u2013\u2014\u2212][ \t]*(\d{4})",
                    r"\1-\2",
                    original,
                )
                append(
                    page,
                    "ISSN",
                    f"Tertulis '{original}'.",
                    "Pemisah nomor ISSN belum menggunakan tanda hubung tanpa spasi.",
                    f"Ubah '{original}' menjadi '{corrected}'.",
                )

            for match in _REPEATED_WORD_LONG_DASH_RE.finditer(text):
                original = match.group(0)
                corrected = f"{match.group(1)}-{match.group(1)}"
                append(
                    page,
                    "Kata Ulang",
                    f"Tertulis '{original}'.",
                    "Kata ulang menggunakan tanda pisah panjang, bukan tanda hubung.",
                    f"Ubah '{original}' menjadi '{corrected}'.",
                )

            for match in _NON_ACRONYM_RE.finditer(text):
                original = match.group(0)
                corrected = f"non-{match.group(1)}"
                append(
                    page,
                    "Bentuk Terikat",
                    f"Tertulis '{original}'.",
                    "Bentuk terikat 'non' diikuti singkatan belum memakai tanda hubung.",
                    f"Ubah '{original}' menjadi '{corrected}'.",
                )
    return findings


def _compact_retry_batch(batch, per_page_limit: int = 950) -> str:
    """Keep every page represented in a one-time low-cost retry."""
    parts: list[str] = []
    head_limit = int(per_page_limit * 0.65)
    tail_limit = per_page_limit - head_limit
    for page in batch.pages:
        raw = page.text or "[Tidak ada lapisan teks.]"
        if len(raw) > per_page_limit:
            raw = (
                raw[:head_limit]
                + "\n[... bagian tengah dipadatkan untuk percobaan ulang ...]\n"
                + raw[-tail_limit:]
            )
        parts.append(
            f"=== HALAMAN PDF {page.number} | kandidat halaman buku: "
            f"{page.book_page_candidate} ===\n{raw}"
        )
    return "\n\n".join(parts)


def _is_noop_finding(finding: dict) -> bool:
    """Reject findings that claim a difference while citing identical values."""
    issue = str(finding.get("issue") or "")
    evidence = str(finding.get("evidence") or "")
    suggestion = str(finding.get("suggestion") or "")
    combined = f"{issue}\n{evidence}\n{suggestion}".casefold()

    if _canonical_value(issue) == _canonical_value(suggestion):
        return True

    evidence_quotes = [_visible_value(item) for item in _quoted_values(evidence)]
    suggestion_quotes = [_visible_value(item) for item in _quoted_values(suggestion)]
    if re.search(r"\b(?:ubah|ganti|koreksi|perbaiki).{0,80}\bmenjadi\b", suggestion, re.IGNORECASE):
        if len(suggestion_quotes) >= 2 and suggestion_quotes[-2] == suggestion_quotes[-1]:
            return True
        if suggestion_quotes and evidence_quotes:
            target = suggestion_quotes[-1]
            evidence_keys = {_canonical_value(item) for item in evidence_quotes}
            if target in evidence_quotes and len(evidence_keys) == 1:
                return True
    if not any(marker in combined for marker in _COMPARISON_MARKERS):
        return False

    numeric_values = [
        _canonical_value(item) for item in _NUMBER_VALUE_RE.findall(combined)
    ]
    numeric_values = [item for item in numeric_values if item]
    if len(numeric_values) >= 2 and len(set(numeric_values)) == 1:
        return True

    values = [_canonical_value(item) for item in _comparison_values(combined)]
    values = [item for item in values if item]
    return len(values) >= 2 and len(set(values)) == 1


def _suggestion_is_actionable(suggestion: str) -> bool:
    text = re.sub(r"\s+", " ", suggestion or "").strip()
    if len(text) < 12:
        return False
    return bool(_SUGGESTION_ACTION_RE.search(text))


def _guide_reference_is_grounded(guide_ref: str, reference_names: set[str]) -> bool:
    guide = (guide_ref or "").strip()
    lowered = guide.casefold()
    if not guide or any(marker in lowered for marker in _GENERIC_GUIDE_REFS):
        return True
    guide_tokens = set(_significant_tokens(Path(guide).stem))
    if not guide_tokens:
        return False
    for name in reference_names:
        name_tokens = set(_significant_tokens(Path(name).stem))
        if not name_tokens:
            continue
        overlap = guide_tokens & name_tokens
        required = 1 if len(name_tokens) == 1 else 2
        if len(overlap) >= required:
            return True
    return False


_DIGEST_PAGES = {
    int(value)
    for value in re.findall(r"PDF (\d+)", BPS_RULE_DIGEST)
} | {
    int(value)
    for start, end in re.findall(r"PDF (\d+)–(\d+)", BPS_RULE_DIGEST)
    for value in range(int(start), int(end) + 1)
}


def _digest_pages_cited(guide_ref: str) -> set[int]:
    lowered = (guide_ref or "").casefold()
    if "pedoman" not in lowered:
        return set()
    cited = {int(value) for value in re.findall(r"pdf\s*(\d+)", lowered)}
    return cited & _DIGEST_PAGES


def _crosscheck_finding_with_references(
    finding: dict, reference_chunks: list[dict]
) -> dict:
    """Cross-check a candidate against a granular, same-object reference."""
    verified_rule = bool(finding.get("_verified_rule"))
    normalized = finding_to_internal(finding)
    normalized["_verified_rule"] = verified_rule
    digest_pages = _digest_pages_cited(normalized["guide_ref"])
    if digest_pages:
        # Model mengutip butir ringkasan Pedoman yang memang dikirim
        # kepadanya; RAG kata kunci tidak boleh menimpa rujukan yang tepat.
        normalized["_reference_supported"] = True
        return normalized
    query_tokens = set(
        _significant_tokens(
            " ".join(
                (
                    normalized["section"],
                    normalized["evidence"],
                    normalized["issue"],
                    normalized["suggestion"],
                )
            )
        )
    )
    best: tuple[float, int, dict] | None = None
    finding_text = " ".join(
        (
            normalized["section"],
            normalized["evidence"],
            normalized["issue"],
            normalized["suggestion"],
        )
    )
    for chunk in reference_chunks:
        chunk_content = str(chunk.get("content") or "")
        if not _reference_chunk_matches_object(finding_text, chunk_content):
            continue
        content_tokens = set(_significant_tokens(chunk_content))
        overlap = query_tokens & content_tokens
        if not overlap:
            continue
        coverage = len(overlap) / max(1, min(len(query_tokens), 20))
        candidate = (coverage, len(overlap), chunk)
        if best is None or candidate[:2] > best[:2]:
            best = candidate

    normalized["_reference_supported"] = False
    if best is None or best[1] < 3 or best[0] < 0.15:
        # Pencarian kata kunci yang tidak menemukan cuplikan bukan bukti
        # bahwa temuannya salah; jangan menambah label "perlu verifikasi".
        normalized["guide_ref"] = (
            "Belum ditemukan dukungan eksplisit pada referensi aktif"
        )
        return normalized

    chunk = best[2]
    normalized["_reference_supported"] = True
    source_name = str(chunk.get("name") or "Referensi aktif")
    page_label = str(chunk.get("page_label") or "bagian terkait")
    knowledge_kind = str(chunk.get("knowledge_kind") or "supporting").casefold()
    if knowledge_kind == "reviewer":
        normalized["guide_ref"] = (
            f"Contoh pemantauan terkait: {source_name} ({page_label}); "
            "konfirmasi dengan pedoman"
        )
        # A historical spreadsheet is useful as an example, not a normative
        # rule. Human verification therefore remains mandatory.
        normalized["needs_verification"] = True
    elif knowledge_kind == "official":
        normalized["guide_ref"] = (
            f"Pedoman resmi: {source_name} ({page_label})"
        )
        # Two generic overlapping words are not enough to declare an exact
        # rule match. Stronger overlap can retain the model's verification flag.
        if best[1] < 4 or best[0] < 0.20:
            normalized["needs_verification"] = True
    else:
        normalized["guide_ref"] = f"Referensi pendukung: {source_name} ({page_label})"
        normalized["needs_verification"] = True
    return normalized


_KNOWLEDGE_KIND_LABELS = {
    "official": "Pedoman resmi",
    "reviewer": "Contoh reviewer",
    "supporting": "Referensi pendukung",
}


def reference_excerpt(content: str, query: str, max_chars: int = 320) -> str:
    """Return the part of a chunk around the first query word it contains."""
    text = re.sub(r"\s+", " ", str(content or "")).strip()
    if len(text) <= max_chars:
        return text
    lowered = text.casefold()
    positions = [
        lowered.find(token)
        for token in _significant_tokens(query)
        if lowered.find(token) >= 0
    ]
    start = max(0, min(positions) - max_chars // 3) if positions else 0
    start = min(start, len(text) - max_chars)
    excerpt = text[start : start + max_chars].strip()
    return f"{'…' if start > 0 else ''}{excerpt}{'…' if start + max_chars < len(text) else ''}"


def select_relevant_references(
    query: str, chunks: list[dict], *, limit: int = 4, min_overlap: int = 2
) -> list[dict]:
    """Keep only chunks that share enough meaningful words with the query.

    Keyword retrieval returns something for almost any question. Requiring a
    real overlap keeps unrelated Pedoman pages out of chat answers and out of
    the source list shown to the user.
    """
    query_tokens = set(_significant_tokens(query))
    if not query_tokens:
        return []
    needed = min(min_overlap, len(query_tokens))
    scored: list[tuple[int, int, dict]] = []
    for position, chunk in enumerate(chunks):
        overlap = query_tokens & set(_significant_tokens(str(chunk.get("content") or "")))
        if len(overlap) >= needed:
            authority = 1 if chunk.get("knowledge_kind") == "official" else 0
            scored.append((len(overlap), authority, -position, chunk))
    # Most shared words first; on a tie the official Pedoman outranks examples.
    scored.sort(key=lambda item: item[:3], reverse=True)
    return [item[3] for item in scored[:limit]]


def reference_to_frontend(chunk: dict, query: str) -> dict:
    kind = str(chunk.get("knowledge_kind") or "supporting")
    return {
        "sourceId": chunk.get("source_id"),
        "name": str(chunk.get("name") or "Referensi"),
        "kind": kind,
        "kindLabel": _KNOWLEDGE_KIND_LABELS.get(kind, "Referensi pendukung"),
        "pageLabel": str(chunk.get("page_label") or ""),
        "excerpt": reference_excerpt(str(chunk.get("content") or ""), query),
    }


def _significant_tokens(value: str) -> list[str]:
    return [token for token in _WORD_RE.findall((value or "").casefold()) if token not in _STOPWORDS]


def _looks_visual(value: str) -> bool:
    lowered = (value or "").casefold()
    return any(marker in lowered for marker in _VISUAL_WORDS)


_EVIDENCE_PREFIX_RE = re.compile(
    r"^\s*(?:tertulis|teks|kutipan|bukti|pada\s+teks|dalam\s+teks)\s*[:\-]?\s*",
    flags=re.IGNORECASE,
)
_SUGGESTION_SOURCE_RE = re.compile(
    r"(?:ubah|ganti|perbaiki|koreksi|tulis\s+ulang)\s+['\"“‘]([^'\"”’]{2,120})['\"”’]\s+"
    r"(?:menjadi|dengan|jadi)",
    flags=re.IGNORECASE,
)


_DESCRIPTIVE_WORDS = {
    "judul", "subjudul", "tabel", "gambar", "grafik", "kata", "frasa", "kalimat",
    "paragraf", "baris", "kolom", "sel", "halaman", "bagian", "teks", "tertulis",
    "ditulis", "memuat", "terdapat", "menggunakan", "memakai", "pada", "dalam",
    "dengan", "yang", "dan", "atau", "di", "ke", "dari", "untuk", "sebagai", "tanpa",
    "spasi", "tanda", "hubung", "pisah", "titik", "koma", "huruf", "kapital", "kecil",
    "miring", "tebal", "catatan", "sumber", "angka", "nilai", "satuan", "istilah",
    "nomor", "bab", "subbab", "narasi", "stub", "isi", "awal", "akhir", "atas",
    "bawah", "kiri", "kanan", "tengah", "pertama", "kedua", "ketiga", "setelah",
    "sebelum", "antara", "kutipan", "bukti", "lalu", "serta", "juga", "masih",
    "belum", "sudah", "tidak", "ada", "ini", "itu", "tersebut", "berbeda", "sama",
}


def _evidence_is_verbatim(finding: dict, page_text: str, batch_text: str = "") -> bool:
    """Kolom "Tertulis" harus benar-benar berasal dari halaman PDF.

    Model kecil kadang menulis bukti yang tidak ada di dokumen (mis.
    "Badang Pusat Statistik" padahal PDF menulis "Badan Pusat Statistik").
    Kutipan dibandingkan tanpa spasi/tanda baca; bukti tanpa tanda kutip
    hanya boleh berisi kata dari halaman atau kata deskriptif umum.
    """
    page_source = _canonical_value(page_text)
    if not page_source:
        return False
    batch_source = _canonical_value(batch_text) or page_source
    evidence = str(finding.get("evidence") or "")
    quoted = [item for item in _quoted_values(evidence) if len(_canonical_value(item)) >= 2]
    if quoted:
        canon = [_canonical_value(item) for item in quoted]
        if not all(item in batch_source for item in canon):
            return False
        if not any(item in page_source for item in canon):
            return False
    else:
        body = _EVIDENCE_PREFIX_RE.sub("", evidence).strip().rstrip(".")
        if not body:
            return False
        if _canonical_value(body) not in page_source:
            page_words = set(re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKC", page_text).casefold()))
            for word in re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKC", body).casefold()):
                if len(word) < 3 or word in _DESCRIPTIVE_WORDS or word in page_words:
                    continue
                return False
    # Bentuk "salah" pada saran ("Ubah 'X' menjadi 'Y'") juga harus ada.
    for wrong in _SUGGESTION_SOURCE_RE.findall(str(finding.get("suggestion") or "")):
        canonical = _canonical_value(wrong)
        if canonical and canonical not in batch_source:
            return False
    return True


def _evidence_is_grounded(evidence: str, page_text: str, batch_text: str) -> bool:
    """Verify quoted and paraphrased evidence against the claimed source page."""
    evidence = (evidence or "").strip()
    if not evidence:
        return False
    quoted = [_canonical_value(item) for item in _quoted_values(evidence)]
    quoted = [item for item in quoted if len(item) >= 4]
    batch_source = _canonical_value(batch_text)
    page_source = _canonical_value(page_text)
    if quoted:
        # Semua kutipan harus ada dalam kelompok, dan minimal satu harus ada
        # pada halaman yang diklaim sebagai lokasi temuan.
        return all(item in batch_source for item in quoted) and any(
            item in page_source for item in quoted
        )

    evidence_tokens = _significant_tokens(evidence)
    if not evidence_tokens:
        return False
    page_tokens = set(_significant_tokens(page_text))
    overlap = {token for token in evidence_tokens if token in page_tokens}
    required = 1 if len(set(evidence_tokens)) <= 3 else 2
    return len(overlap) >= required


def _format_evidence_is_exact(
    finding: dict,
    page_text: str,
    batch_text: str,
    exact_segments: list[str] | None = None,
) -> bool:
    """Quoted formatting evidence must match case, spacing, and dash code points."""
    combined = f"{finding.get('issue') or ''} {finding.get('suggestion') or ''}".casefold()
    if not any(marker in combined for marker in _FORMAT_CLAIM_MARKERS):
        return True
    quotes = [_visible_value(item) for item in _quoted_values(str(finding.get("evidence") or ""))]
    quotes = [item for item in quotes if len(item) >= 2]
    # Descriptive evidence is allowed as a candidate, but it will be marked for
    # verification below. Quoted evidence remains subject to exact matching.
    if not quotes:
        return True
    exact_page = unicodedata.normalize("NFC", page_text or "")
    exact_batch = unicodedata.normalize("NFC", batch_text or "")
    page_variants = tuple(
        unicodedata.normalize("NFC", item)
        for item in (exact_segments or [exact_page])
        if item
    ) or (exact_page,)
    batch_variants = (
        exact_batch,
        re.sub(r"[ \t]*\n[ \t]*", " ", exact_batch),
    )
    return all(any(item in source for source in batch_variants) for item in quotes) and any(
        item in source for item in quotes for source in page_variants
    )


def _evidence_crosses_layout_boundary(finding: dict, page) -> bool:
    """Detect evidence that exists only after deleting block/line boundaries."""
    text = f"{finding.get('issue') or ''} {finding.get('suggestion') or ''}".casefold()
    joined_claim = any(marker in text for marker in _JOINED_TEXT_MARKERS)
    if not joined_claim and not any(marker in text for marker in _FORMAT_CLAIM_MARKERS):
        return False
    quotes = [_canonical_value(item) for item in _quoted_values(finding.get("evidence") or "")]
    quotes = [item for item in quotes if len(item) >= 4]
    page_joined = _canonical_value(page.text or "")
    segment_values = [_canonical_value(item) for item in page.exact_segments]
    if quotes:
        return any(
            quote in page_joined and not any(quote in segment for segment in segment_values)
            for quote in quotes
        )

    if not joined_claim:
        return False

    # Some model responses omit quotation marks and repeat the extractor's
    # scrambled chart text as prose. A real "words were joined" finding must
    # be demonstrable inside one visual line/block, not assembled from labels
    # scattered around an infographic.
    evidence = re.sub(
        r"^(?:bukti|tertulis|teks|pada\s+halaman(?:\s+ini)?)\s*[:.-]?\s*",
        "",
        str(finding.get("evidence") or "").strip(),
        flags=re.IGNORECASE,
    )
    evidence_key = _canonical_value(evidence)
    if len(evidence_key) < 8:
        return True
    if any(
        evidence_key in segment or (len(segment) >= 8 and segment in evidence_key)
        for segment in segment_values
    ):
        return False
    evidence_tokens = set(_significant_tokens(evidence))
    if not evidence_tokens:
        return True
    best_coverage = max(
        (
            len(evidence_tokens & set(_significant_tokens(segment)))
            / max(1, len(evidence_tokens))
            for segment in page.exact_segments
        ),
        default=0.0,
    )
    return best_coverage < 0.8


def _filter_batch_findings(
    findings: list[dict],
    batch,
    *,
    used_images: bool | set[int],
    has_references: bool = True,
    reference_names: set[str] | None = None,
) -> tuple[list[dict], int]:
    accepted: list[dict] = []
    rejected = 0
    page_numbers = {page.number for page in batch.pages}
    page_by_number = {page.number: page for page in batch.pages}

    for finding in findings:
        verified_rule = bool(finding.get("_verified_rule"))
        normalized = finding_to_internal(finding)
        normalized["_verified_rule"] = verified_rule
        pdf_page = normalized["pdf_page"]
        if verified_rule and pdf_page in page_numbers:
            # Temuan aturan deterministik dibaca langsung dari glyph, font,
            # dan koordinat PDF. Filter yang dirancang untuk menahan halusinasi
            # model (butuh gambar, kutipan persis, dsb.) justru membuang
            # temuan nyata di halaman tabel, jadi cukup cek rentang halaman.
            normalized["book_page"] = page_by_number[pdf_page].book_page_candidate or BOOK_PAGE_NOT_DETECTED
            for key in ("_rule", "_bbox", "_bboxes"):
                if finding.get(key) is not None:
                    normalized[key] = finding[key]
            accepted.append(normalized)
            continue
        if (
            pdf_page not in page_numbers
            or _is_noop_finding(normalized)
            or _finding_contradicts_evidence(normalized)
            or not _suggestion_is_actionable(normalized["suggestion"])
        ):
            rejected += 1
            continue
        page = page_by_number[pdf_page]
        page_has_image = (
            pdf_page in used_images if isinstance(used_images, set) else bool(used_images)
        )
        format_claim = any(
            marker
            in f"{normalized['issue']} {normalized['suggestion']}".casefold()
            for marker in _FORMAT_CLAIM_MARKERS
        )
        if (
            normalized.get("evidence_source") in {"visual", "text_and_visual"}
            and not page_has_image
        ):
            rejected += 1
            continue
        if _evidence_crosses_layout_boundary(normalized, page):
            rejected += 1
            continue
        if format_claim and page.needs_vision and not page_has_image:
            rejected += 1
            continue
        if not _format_evidence_is_exact(
            normalized, page.text, batch.text, page.exact_segments
        ):
            visual_claim = f"{normalized['evidence']} {normalized['issue']}"
            if page_has_image and _looks_visual(visual_claim):
                normalized["needs_verification"] = True
            else:
                rejected += 1
                continue
        elif format_claim and not _quoted_values(normalized["evidence"]):
            # Do not throw away a potentially useful minor finding solely
            # because the model paraphrased the visible evidence. Keep it clearly
            # labelled for a human reviewer instead.
            normalized["needs_verification"] = True
        if not _evidence_is_grounded(
            normalized["evidence"], page.text, batch.text
        ) or not _evidence_is_verbatim(normalized, page.text, batch.text):
            # Deskripsi visual hanya boleh lolos bila gambar memang dikirim ke
            # model dan harus tetap ditinjau manusia.
            visual_claim = f"{normalized['evidence']} {normalized['issue']}"
            if page_has_image and _looks_visual(visual_claim):
                normalized["needs_verification"] = True
            else:
                rejected += 1
                continue

        # Nomor halaman buku berasal dari parser halaman, bukan tebakan model.
        if page.book_page_candidate != BOOK_PAGE_NOT_DETECTED:
            normalized["book_page"] = page.book_page_candidate
        else:
            # Never display a bare dash or an AI guess. If the printed number
            # cannot be proven from the PDF parser, say that explicitly.
            normalized["book_page"] = BOOK_PAGE_NOT_DETECTED

        if not has_references:
            normalized["guide_ref"] = "Perlu dicocokkan dengan pedoman"
        elif not _guide_reference_is_grounded(
            normalized["guide_ref"], reference_names or set()
        ):
            # Temuannya dapat tetap benar, tetapi referensi yang tidak dapat
            # ditautkan ke file aktif tidak boleh ditampilkan sebagai fakta.
            normalized["guide_ref"] = "Perlu dicocokkan dengan pedoman"
            normalized["needs_verification"] = True
        combined = f"{normalized['evidence']} {normalized['issue']} {normalized['suggestion']}".casefold()
        if any(marker in combined for marker in _UNCERTAINTY_MARKERS):
            normalized["needs_verification"] = True
        accepted.append(normalized)
    return accepted, rejected


def _dedupe_findings(findings: list[dict]) -> list[dict]:
    output: list[dict] = []
    seen: set[tuple] = set()
    for finding in findings:
        normalized = finding_to_internal(finding)
        key = (
            normalized["pdf_page"],
            _normalize_key(normalized["section"]),
            _normalize_key(normalized["issue"])[:180],
        )
        if key in seen:
            continue
        seen.add(key)
        output.append(normalized)
    severity_order = {"urgent": 0, "major": 1, "minor": 2}
    output.sort(
        key=lambda item: (
            item["pdf_page"],
            severity_order.get(str(item.get("severity") or "minor").casefold(), 3),
            item["section"],
            item["issue"],
        )
    )
    return output


# Koreksi dari reviewer sering tidak memakai kata perintah: "Rp13.261 tidak
# menggunakan spasi, temuan yang benar", "temuan 4 saran perbaikan ... digabung".
# Kalimat seperti itu harus bisa mengubah/menghapus temuan, bukan dijawab
# dengan teks yang tetap membela temuan lama.
_CORRECTION_MARKERS = re.compile(
    r"\b(salah|keliru|tidak tepat|kurang tepat|seharusnya|harusnya|mestinya|"
    r"yang benar|sudah benar|sudah tepat|tidak perlu|bukan kesalahan|bukan temuan|"
    r"tidak salah|tidak menggunakan|tidak memakai|tanpa spasi|"
    r"di(?:hapus|buang|ubah|ganti|gabung|perbaiki|revisi|koreksi|hilangkan)|"
    r"perbaiki|betulkan|benarkan)\b",
    flags=re.IGNORECASE,
)
_FINDING_REFERENCE_RE = re.compile(
    r"\b(?:temuan|nomor|no\.?|saran)\s*(?:nomor\s*)?\d+\b", flags=re.IGNORECASE
)


def _requires_structured_follow_up(message: str) -> bool:
    """Finding-changing commands and corrections need the structured response."""
    text = message or ""
    if _ACTION_MARKERS.search(text):
        return True
    is_question = "?" in text or bool(_QUESTION_START_RE.match(text))
    if is_question:
        return False
    # Koreksi dan "temuan 4 saran perbaikan ..." adalah instruksi, bukan pertanyaan.
    return bool(_CORRECTION_MARKERS.search(text) or _FINDING_REFERENCE_RE.search(text))


_QUESTION_START_RE = re.compile(
    r"^\s*(?:kenapa|mengapa|apa|apakah|bagaimana|gimana|jelaskan|berapa|di ?mana|kapan|siapa)\b",
    flags=re.IGNORECASE,
)


_QUICK_CHAT_RE = re.compile(
    r"^\s*(?:tes|test|ping|halo+|hai+|hi+|hello+|selamat\s+(?:pagi|siang|sore|malam)|"
    r"makasih|terima\s+kasih|siapa\s+kamu|kamu\s+siapa)[.!?\s]*$",
    flags=re.IGNORECASE,
)


def _is_quick_chat(message: str) -> bool:
    return len((message or "").strip()) <= 80 and bool(_QUICK_CHAT_RE.match(message or ""))


def _requires_document_recheck(message: str) -> bool:
    value = message or ""
    if _DOCUMENT_RECHECK_RE.search(value):
        return True
    return bool(
        re.search(r"\b(?:halaman|pdf)\s*\d+\b", value, re.IGNORECASE)
        and re.search(
            r"\b(?:cek|periksa|salah|keliru|temuan|terlewat|tambahkan)\b",
            value,
            re.IGNORECASE,
        )
    )


def _requested_pdf_pages(message: str, findings: list[dict]) -> set[int]:
    pages = {
        int(value)
        for value in re.findall(
            r"(?:halaman(?:\s+pdf)?|pdf)\s*(?:nomor|no\.?|ke-)?\s*(\d{1,4})",
            message or "",
            flags=re.IGNORECASE,
        )
    }
    finding_numbers = {
        int(value)
        for value in re.findall(
            r"(?:temuan|nomor|no\.?)\s*(\d{1,3})",
            message or "",
            flags=re.IGNORECASE,
        )
    }
    for number in finding_numbers:
        if 1 <= number <= len(findings):
            page = int(findings[number - 1].get("pdfPage") or 0)
            if page > 0:
                pages.add(page)
    return pages


def _select_relevant_findings(
    message: str, findings: list[dict], limit: int = 8
) -> list[dict]:
    """Send only mentioned or lexically relevant findings to follow-up chat."""
    if not findings:
        return []
    requested_numbers = {
        int(value)
        for value in re.findall(r"(?:nomor|no\.?|temuan)\s*(\d{1,3})", message, re.IGNORECASE)
    }
    if requested_numbers:
        return [
            item
            for index, item in enumerate(findings, start=1)
            if index in requested_numbers
        ][:limit]
    query_tokens = set(_significant_tokens(message))
    if not query_tokens:
        return findings[: min(3, limit)]
    ranked = []
    for index, item in enumerate(findings, start=1):
        text = " ".join(
            str(item.get(key) or "")
            for key in ("section", "evidence", "issue", "suggestion")
        )
        overlap = len(query_tokens & set(_significant_tokens(text)))
        if overlap:
            ranked.append((overlap, -index, item))
    ranked.sort(reverse=True, key=lambda value: (value[0], value[1]))
    return [item for _score, _index, item in ranked[:limit]] or findings[: min(3, limit)]


FOLLOW_UP_FULL_CONTEXT_LIMIT = 40


def _compact_findings_for_chat(findings: list[dict], numbers: list[int] | None = None) -> list[dict]:
    """Short, numbered view of findings that the model can address by number."""
    indexed = list(enumerate(findings, start=1))
    if numbers is not None:
        wanted = set(numbers)
        indexed = [(index, item) for index, item in indexed if index in wanted]
    return [
        {
            "nomor": index,
            "halaman_pdf": item.get("pdfPage") or item.get("pdf_page"),
            "halaman_buku": item.get("bookPage") or item.get("book_page"),
            "bagian": item.get("section"),
            "tingkat": item.get("severity"),
            "bukti": str(item.get("evidence") or "")[:200],
            "temuan": str(item.get("issue") or "")[:260],
            "saran": str(item.get("suggestion") or "")[:260],
        }
        for index, item in indexed
    ]


def _follow_up_context(message: str, findings: list[dict]) -> tuple[list[dict], str]:
    """All findings when the list is small, otherwise the relevant subset."""
    if len(findings) <= FOLLOW_UP_FULL_CONTEXT_LIMIT:
        return (
            _compact_findings_for_chat(findings),
            f"Daftar di atas berisi SELURUH {len(findings)} temuan aktif.",
        )
    selected = _select_relevant_findings(message, findings, limit=25)
    numbers = [
        index for index, item in enumerate(findings, start=1)
        if any(item is chosen for chosen in selected)
    ]
    return (
        _compact_findings_for_chat(findings, numbers),
        (
            f"Total temuan aktif {len(findings)}; daftar di atas hanya {len(numbers)} "
            "temuan yang paling relevan. Bila pengguna butuh temuan lain, minta nomornya."
        ),
    )


def _parse_follow_up_edits(raw: object) -> AIFollowUpEdits:
    """Lenient parsing: skip malformed edits instead of failing the whole reply."""
    data = raw if isinstance(raw, dict) else {}
    reply = data.get("reply") or data.get("balasan") or data.get("jawaban") or ""
    edits: list[AIFindingEdit] = []
    for item in data.get("edits") or data.get("perubahan") or []:
        if not isinstance(item, dict):
            continue
        candidate = {
            "nomor": item.get("nomor", item.get("number")),
            "aksi": str(item.get("aksi", item.get("action")) or "ubah").casefold(),
            "bagian": item.get("bagian", item.get("section")),
            "temuan": item.get("temuan", item.get("issue")),
            "saran": item.get("saran", item.get("suggestion")),
            "tingkat": item.get("tingkat", item.get("severity")),
            "halaman_buku": item.get("halaman_buku", item.get("book_page")),
            "perlu_verifikasi": item.get(
                "perlu_verifikasi", item.get("needs_verification")
            ),
        }
        if candidate["aksi"] in {"delete", "remove", "hapuskan", "buang"}:
            candidate["aksi"] = "hapus"
        if candidate["aksi"] not in {"hapus", "ubah"}:
            candidate["aksi"] = "ubah"
        candidate = {key: value for key, value in candidate.items() if value is not None}
        try:
            edits.append(AIFindingEdit.model_validate(candidate))
        except ValidationError:
            continue
    keep_only: list[int] = []
    for value in data.get("keep_only") or []:
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number >= 1:
            keep_only.append(number)
    return AIFollowUpEdits(
        reply=str(reply)[:5000],
        edits=edits,
        keep_only=keep_only,
        finalize=bool(data.get("finalize")),
    )


def _apply_follow_up_edits(
    findings: list[dict], result: AIFollowUpEdits
) -> tuple[list[dict], dict[str, list[int]]]:
    """Apply numbered edits on the server so untouched findings stay intact."""
    total = len(findings)
    report: dict[str, list[int]] = {"deleted": [], "updated": [], "ignored": []}
    deleted: set[int] = set()
    updated: dict[int, dict] = {}
    if result.keep_only:
        keep = {number for number in result.keep_only if 1 <= number <= total}
        if keep:
            deleted.update(number for number in range(1, total + 1) if number not in keep)
    for edit in result.edits:
        if not 1 <= edit.nomor <= total:
            report["ignored"].append(edit.nomor)
            continue
        if edit.aksi == "hapus":
            deleted.add(edit.nomor)
            continue
        item = dict(updated.get(edit.nomor) or findings[edit.nomor - 1])
        before = dict(item)
        if edit.bagian:
            item["section"] = edit.bagian
        if edit.temuan:
            item["issue"] = edit.temuan
        if edit.saran:
            item["suggestion"] = edit.saran
        if edit.tingkat:
            item["severity"] = edit.tingkat
        if edit.halaman_buku:
            item["bookPage"] = edit.halaman_buku
            item.pop("book_page", None)
        if edit.perlu_verifikasi is not None:
            item["needsVerification"] = edit.perlu_verifikasi
            item.pop("needs_verification", None)
        if item != before:
            updated[edit.nomor] = item
    output: list[dict] = []
    for number, item in enumerate(findings, start=1):
        if number in deleted:
            report["deleted"].append(number)
            continue
        if number in updated:
            report["updated"].append(number)
            output.append(updated[number])
        else:
            output.append(item)
    return output, report


def _describe_follow_up_changes(report: dict[str, list[int]], remaining: int) -> str:
    def numbers(values: list[int]) -> str:
        return ", ".join(str(value) for value in sorted(set(values)))

    parts = []
    if report["deleted"]:
        parts.append(f"temuan nomor {numbers(report['deleted'])} dihapus")
    if report["updated"]:
        parts.append(f"temuan nomor {numbers(report['updated'])} diubah")
    text = ""
    if parts:
        text = "Perubahan: " + "; ".join(parts) + f". Total temuan aktif sekarang {remaining}."
    if report["ignored"]:
        text += (
            (" " if text else "")
            + f"Nomor {numbers(report['ignored'])} tidak ada dalam daftar sehingga diabaikan."
        )
    return text


class AnalysisService:
    def __init__(self, database: Database, provider: OllamaProvider, settings: Settings):
        self.database = database
        self.provider = provider
        self.settings = settings
        self._cancel_events: dict[str, tuple[threading.Event, str]] = {}
        self._cancel_lock = threading.Lock()
        # request_id -> time.monotonic() deadline for the whole HTTP request.
        self._deadlines: dict[str, float] = {}

    def _remaining_seconds(self, request_id: str | None) -> float | None:
        deadline = self._deadlines.get(request_id or "")
        if deadline is None:
            return None
        return deadline - time.monotonic()

    def _begin_operation(self, chat_id: str) -> tuple[threading.Event, str]:
        event = threading.Event()
        request_id = f"{chat_id}:{uuid.uuid4().hex}"
        with self._cancel_lock:
            previous = self._cancel_events.get(chat_id)
            self._cancel_events[chat_id] = (event, request_id)
        if previous is not None:
            previous_event, previous_request_id = previous
            previous_event.set()
            self.provider.cancel(previous_request_id)
        return event, request_id

    def _finish_operation(self, chat_id: str, event: threading.Event) -> None:
        with self._cancel_lock:
            current = self._cancel_events.get(chat_id)
            if current is not None and current[0] is event:
                self._cancel_events.pop(chat_id, None)

    def cancel(self, chat_id: str) -> bool:
        with self._cancel_lock:
            operation = self._cancel_events.get(chat_id)
        if operation is None:
            return False
        event, request_id = operation
        event.set()
        self.provider.cancel(request_id)
        return True

    @staticmethod
    def _raise_if_cancelled(event: threading.Event) -> None:
        if event.is_set():
            raise AnalysisCancelled("Proses dibatalkan oleh pengguna.")

    def _reference_context(self, query: str) -> tuple[str, set[str]]:
        chunks = self.database.search_knowledge(
            query, limit=getattr(self.settings, "rag_max_chunks", 8)
        )
        parts: list[str] = []
        source_names: set[str] = set()
        if chunks:
            parts.append("CUPLIKAN RAG YANG RELEVAN:")
            for item in chunks:
                source_names.add(str(item["name"]))
                label = item.get("page_label") or "bagian tidak diketahui"
                knowledge_kind = str(item.get("knowledge_kind") or "supporting")
                kind = {
                    "official": "PEDOMAN RESMI (normatif)",
                    "reviewer": "CONTOH REVIEWER (pola, bukan aturan)",
                    "supporting": "REFERENSI PENDUKUNG",
                }.get(knowledge_kind, "REFERENSI PENDUKUNG")
                parts.append(
                    f"- [{kind}] {item['name']} ({label}):\n"
                    f"{item['content'][: getattr(self.settings, 'rag_chunk_chars', 900)]}"
                )
        if not parts:
            return (
                "Belum ada cuplikan referensi yang relevan. Jangan mengarang aturan.",
                set(),
            )
        return "\n\n".join(parts)[:8000], source_names

    def _candidate_reference_context(
        self, findings: list[dict], batch_text: str
    ) -> tuple[str, set[str]]:
        """Retrieve after candidate discovery, not before it."""
        queries = [
            " ".join(
                str(finding.get(key) or "")
                for key in ("section", "evidence", "issue", "suggestion")
            )
            for finding in findings[:12]
        ]
        query = "\n".join(queries) or batch_text[:2500]
        return self._reference_context(query)

    def _materialize_latest_pdf(self, chat_id: str) -> tuple[Path, dict, bool]:
        file_record = self.database.get_latest_file(chat_id)
        if not file_record:
            raise ValueError(
                "Belum ada PDF pada percakapan ini. Unggah publikasi terlebih dahulu."
            )
        stored_path = Path(str(file_record.get("stored_path") or ""))
        if stored_path.is_file():
            return stored_path, {
                "id": file_record["id"],
                "name": file_record["original_name"],
                "path": str(stored_path),
                "size": file_record["size_bytes"],
            }, False
        content = file_record.get("content_blob")
        if isinstance(content, memoryview):
            content = content.tobytes()
        if not content:
            raise ValueError(
                "PDF sumber tidak lagi tersedia. Unggah ulang PDF untuk pemeriksaan lanjutan."
            )
        descriptor, temporary_name = tempfile.mkstemp(prefix="naskira-recheck-", suffix=".pdf")
        path = Path(temporary_name)
        try:
            with open(descriptor, "wb", closefd=True) as target:
                target.write(bytes(content))
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return path, {
            "id": file_record["id"],
            "name": file_record["original_name"],
            "path": str(path),
            "size": file_record["size_bytes"],
        }, True

    async def recheck_pdf(
        self,
        chat_id: str,
        message_text: str,
        chat: dict | None = None,
        *,
        deadline: float | None = None,
    ) -> AsyncIterator[bytes]:
        chat = chat or self.database.get_chat(chat_id)
        if not chat:
            raise ValueError("Riwayat percakapan tidak ditemukan.")
        path, file_record, temporary = self._materialize_latest_pdf(chat_id)
        target_pages = _requested_pdf_pages(
            message_text, chat.get("activeFindings") or []
        )
        state = chat.get("analysisState") or {}
        resume_from = int(state.get("resumeFromPage") or 0)
        continuing = bool(
            not target_pages and resume_from > 0 and _CONTINUE_RE.search(message_text or "")
        )
        if continuing:
            total_pages = int(state.get("totalPages") or 0) or resume_from
            target_pages = set(range(resume_from, total_pages + 1))
        try:
            async for payload in self.analyze_pdf(
                chat_id,
                message_text,
                file_record,
                path,
                append_existing=True,
                target_pages=target_pages or None,
                rescreen=True,
                deadline=deadline,
                continuing=continuing,
            ):
                yield payload
        finally:
            if temporary:
                path.unlink(missing_ok=True)

    def _deterministic_findings(
        self, path: Path, batches: list, style_context: StyleContext | None
    ) -> list[dict]:
        findings: list[dict] = []
        house_fonts = set(getattr(self.settings, "house_fonts", set()) or set())
        for batch in batches:
            proposed = list(_high_confidence_text_rules(batch))
            if style_context is not None:
                try:
                    proposed.extend(
                        detect_style_findings(
                            path,
                            [page.number for page in batch.pages],
                            style_context,
                            house_fonts,
                        )
                    )
                except Exception as exc:
                    print(f"[naskira] aturan tata letak gagal: {type(exc).__name__}: {exc}"[:300])
            kept, _rejected = _filter_batch_findings(
                proposed, batch, used_images=set(), has_references=False
            )
            for finding in kept:
                if not finding.get("_verified_rule"):
                    continue
                cleaned = dict(finding)
                for key in ("_verified_rule", "_rule", "_bbox", "_bboxes"):
                    cleaned.pop(key, None)
                findings.append(cleaned)
        return _dedupe_findings(findings)

    def _visual_check_available(self) -> bool:
        return (
            bool(getattr(self.settings, "visual_check_enabled", False))
            and int(getattr(self.settings, "visual_check_max_pages", 0)) > 0
            and type(self.provider).__name__ == "GroqProvider"
        )

    def _run_visual_check(
        self, path: Path, page_numbers: list[int], page_texts: dict[int, str]
    ) -> list[dict]:
        """Satu permintaan vision untuk halaman bergrafis; gagal = tanpa temuan."""
        try:
            images = render_visual_pages(path, page_numbers)
            if not images:
                return []
            used = page_numbers[: len(images)]
            raw = self.provider.chat_json(
                [build_visual_message(used, page_texts, images)],
                VISUAL_SCHEMA,
                num_predict=1200,
                think=False,
                model=getattr(self.settings, "groq_vision_model", None),
            )
            return grounded_visual_findings(raw, {n: page_texts.get(n, "") for n in used})
        except Exception as exc:  # pemeriksaan visual opsional; jangan gagalkan analisis
            print(f"[naskira] visual check dilewati: {type(exc).__name__}: {exc}"[:400])
            return []

    async def _chat_json_events(
        self,
        messages: list[dict],
        schema: dict,
        *,
        step: int,
        label: str,
        detail: str,
        batch: int | None = None,
        batch_total: int | None = None,
        num_predict: int | None = None,
        think: bool | str = "low",
        request_id: str | None = None,
        cancel_event: threading.Event | None = None,
        model: str | None = None,
    ) -> AsyncIterator[dict]:
        """Run one Ollama call while emitting a heartbeat for a responsive UI."""
        task = asyncio.create_task(
            asyncio.to_thread(
                self.provider.chat_json,
                messages,
                schema,
                num_predict=num_predict,
                think=think,
                request_id=request_id,
                cancel_event=cancel_event,
                model=model,
            )
        )
        started = time.monotonic()
        try:
            while not task.done():
                done, _pending = await asyncio.wait(
                    {task}, timeout=self.settings.progress_interval_seconds
                )
                if done:
                    break
                if cancel_event is not None and cancel_event.is_set():
                    self.provider.cancel(request_id or "")
                remaining = self._remaining_seconds(request_id)
                if remaining is not None and remaining <= 0:
                    self.provider.cancel(request_id or "")
                    raise AnalysisTimeBudget(
                        "Batas waktu server hampir habis; panggilan AI dihentikan."
                    )
                elapsed = int(time.monotonic() - started)
                event = {
                    "type": "progress",
                    "step": step,
                    "label": label,
                    "detail": f"{detail} · {elapsed} detik",
                }
                if batch is not None:
                    event["batch"] = batch
                if batch_total is not None:
                    event["batchTotal"] = batch_total
                yield event
            yield {"type": "result", "value": await task}
        finally:
            if not task.done():
                task.cancel()

    async def _chat_text_events(
        self,
        messages: list[dict],
        *,
        step: int,
        label: str,
        detail: str,
        request_id: str,
        cancel_event: threading.Event,
        num_predict: int | None = None,
        model: str | None = None,
    ) -> AsyncIterator[dict]:
        """Bridge Ollama's blocking token stream into responsive async events."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()

        def produce() -> None:
            try:
                for chunk in self.provider.chat_stream(
                    messages,
                    num_predict=num_predict or self.settings.ollama_followup_num_predict,
                    request_id=request_id,
                    cancel_event=cancel_event,
                    model=model,
                ):
                    loop.call_soon_threadsafe(queue.put_nowait, ("delta", chunk))
            except Exception as exc:  # passed back to the async consumer
                loop.call_soon_threadsafe(queue.put_nowait, ("error", exc))
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, ("done", None))

        worker = asyncio.create_task(asyncio.to_thread(produce))
        started = time.monotonic()
        try:
            while True:
                try:
                    kind, value = await asyncio.wait_for(
                        queue.get(), timeout=self.settings.progress_interval_seconds
                    )
                except asyncio.TimeoutError:
                    elapsed = int(time.monotonic() - started)
                    yield {
                        "type": "progress",
                        "step": step,
                        "label": label,
                        "detail": f"{detail} · {elapsed} detik",
                    }
                    continue
                if kind == "delta":
                    yield {"type": "text_delta", "delta": str(value)}
                elif kind == "error":
                    if cancel_event.is_set():
                        raise AnalysisCancelled("Proses dibatalkan oleh pengguna.")
                    if isinstance(value, Exception):
                        raise value
                    raise OllamaError(str(value))
                elif kind == "done":
                    break
            await worker
        finally:
            if not worker.done():
                worker.cancel()

    async def analyze_pdf(
        self,
        chat_id: str,
        message_text: str,
        file_record: dict,
        path: Path,
        *,
        append_existing: bool = False,
        target_pages: set[int] | None = None,
        rescreen: bool = False,
        deadline: float | None = None,
        continuing: bool = False,
    ) -> AsyncIterator[bytes]:
        cancel_event, request_id = self._begin_operation(chat_id)
        if deadline is not None:
            self._deadlines[request_id] = deadline
        current_chat = self.database.get_chat(chat_id) or {}
        existing_frontend = (
            list(current_chat.get("activeFindings") or []) if append_existing else []
        )
        existing_count = len(existing_frontend)
        all_findings: list[dict] = [
            finding_to_internal(item) for item in existing_frontend
        ]
        try:
            analysis_started = time.monotonic()
            self.database.update_analysis_state(
                chat_id,
                status="running",
                checked_pages=0,
                failed_pages=0,
                increment_run=True,
            )
            yield ndjson(
                {
                    "type": "progress",
                    "mode": "analysis",
                    "rescreen": rescreen,
                    "step": 0,
                    "label": "Membaca dokumen",
                    "detail": "Mengekstrak teks dan struktur halaman PDF",
                }
            )
            extraction = asyncio.create_task(
                asyncio.to_thread(extract_pdf, path, self.settings.max_analysis_pages)
            )
            extraction_started = time.monotonic()
            while not extraction.done():
                await asyncio.wait(
                    {extraction}, timeout=self.settings.progress_interval_seconds
                )
                if extraction.done():
                    break
                yield ndjson(
                    {
                        "type": "progress",
                        "step": 0,
                        "label": "Membaca dokumen",
                        "detail": (
                            "Mengekstrak teks dan struktur halaman PDF · "
                            f"{int(time.monotonic() - extraction_started)} detik"
                        ),
                    }
                )
            document = extraction.result()
            self._raise_if_cancelled(cancel_event)
            style_context: StyleContext | None = None
            if getattr(self.settings, "style_rules_enabled", True):
                try:
                    style_context = await asyncio.to_thread(build_style_context, path)
                except Exception:
                    style_context = None
            total_document_pages = document.page_count
            self.database.update_uploaded_file_page_count(
                file_record["id"], total_document_pages
            )
            if target_pages:
                valid_targets = {
                    value for value in target_pages if 1 <= value <= total_document_pages
                }
                if not valid_targets:
                    raise ValueError(
                        "Nomor halaman yang diminta tidak ada di dalam PDF ini."
                    )
                document.pages = [
                    page for page in document.pages if page.number in valid_targets
                ]
            self.database.update_analysis_state(
                chat_id,
                status="running",
                total_pages=total_document_pages,
                checked_pages=0,
            )

            yield ndjson(
                {
                    "type": "progress",
                    "step": 1,
                    "label": "Memetakan halaman",
                    "detail": (
                        f"{len(document.pages)} halaman siap diperiksa ulang"
                        if rescreen
                        else f"{total_document_pages} halaman siap diperiksa"
                    ),
                }
            )
            batches = build_batches(
                document,
                self.settings.pages_per_batch,
                self.settings.max_chars_per_batch,
                self.settings.max_chars_per_page,
                self.settings.first_batch_pages,
            )
            total_rejected = 0
            vision_disabled_after_error = False
            failed_batches: list[str] = []
            visual_task: asyncio.Task | None = None
            visual_pages: list[int] = []
            if self._visual_check_available():
                visual_pages = await asyncio.to_thread(
                    select_visual_pages,
                    path,
                    [page.number for page in document.pages],
                    int(getattr(self.settings, "visual_check_max_pages", 3)),
                )
                if visual_pages:
                    page_texts = {
                        page.number: page.text for page in document.pages if page.number in visual_pages
                    }
                    visual_task = asyncio.create_task(
                        asyncio.to_thread(self._run_visual_check, path, visual_pages, page_texts)
                    )
            # Aturan pasti (tata letak, simbol, judul, top align, dll.) tidak
            # bergantung pada AI. Hitung dan simpan untuk SEMUA halaman lebih
            # dulu, supaya tetap muncul walau panggilan Groq gagal, kena batas
            # kuota, atau waktu server habis di tengah dokumen.
            rule_only = await asyncio.to_thread(
                self._deterministic_findings, path, batches, style_context
            )
            if rule_only:
                saved_before = len(
                    (self.database.get_chat(chat_id) or {}).get("activeFindings") or []
                )
                current_frontend = self.database.merge_findings(chat_id, rule_only)
                all_findings = [finding_to_internal(item) for item in current_frontend]
                yield ndjson(
                    {
                        "type": "finding_batch",
                        "count": len(current_frontend),
                        "newCount": max(0, len(current_frontend) - saved_before),
                        "rejectedCount": 0,
                        "totalRejected": 0,
                        "findings": current_frontend,
                        "batch": 0,
                        "batchTotal": len(batches),
                    }
                )
            failed_page_numbers: set[int] = set()
            completed_batches = 0
            stopped_by_time_limit = False
            stop_batch_index = 0
            visual_pages_used = 0
            checked_page_numbers: set[int] = set()

            for batch_index, batch in enumerate(batches, start=1):
                try:
                    self._raise_if_cancelled(cancel_event)
                    elapsed_minutes = (time.monotonic() - analysis_started) / 60
                    remaining = self._remaining_seconds(request_id)
                    out_of_request_time = (
                        remaining is not None
                        and batch_index > 1
                        and remaining < getattr(self.settings, "batch_reserve_seconds", 90)
                    )
                    if out_of_request_time or (
                        self.settings.max_analysis_minutes > 0
                        and completed_batches > 0
                        and elapsed_minutes >= self.settings.max_analysis_minutes
                    ):
                        stopped_by_time_limit = True
                        stop_batch_index = batch_index
                        yield ndjson(
                            {
                                "type": "progress",
                                "step": 4,
                                "label": "Menyimpan hasil parsial",
                                "detail": (
                                    "Batas waktu server hampir tercapai; "
                                    "temuan yang sudah selesai tetap disimpan"
                                ),
                                "batch": batch_index - 1,
                                "batchTotal": len(batches),
                            }
                        )
                        break
                    yield ndjson(
                        {
                            "type": "progress",
                            "step": 2 if batch_index == 1 else 3,
                            "label": "Membandingkan dengan pedoman"
                            if batch_index == 1
                            else "Memeriksa bahasa dan tata letak",
                            "detail": (
                                f"Batch {batch_index}/{len(batches)} · halaman PDF "
                                f"{batch.start_page}-{batch.end_page}"
                            ),
                            "batch": batch_index,
                            "batchTotal": len(batches),
                        }
                    )

                    # Pass 1 deliberately searches broadly before RAG. References
                    # are retrieved from the actual candidates in pass 2.
                    prompt = f"""Cari kandidat kesalahan pada cuplikan publikasi berikut.

    INSTRUKSI PENGGUNA:
    {message_text}

    DOKUMEN YANG DIPERIKSA:
    {batch.text}

    {BPS_RULE_DIGEST}
    Catatan: simbol tabel (-, r, *, ~0), catatan simbol baku, top align, jarak judul tabel, kapitalisasi judul, dan cetak miring istilah asing juga diperiksa otomatis dari struktur PDF. Fokuskan tenaga pada typo/ejaan, tanda baca, konsistensi angka narasi-tabel, kelengkapan catatan/sumber, dan masalah visual pada gambar yang dilampirkan.

    KONTROL KUALITAS WAJIB:
    - pdf_page hanya boleh berada pada rentang {batch.start_page}-{batch.end_page}.
    - Periksa halaman {batch.start_page} sampai {batch.end_page} secara berurutan. Selesaikan pemeriksaan satu halaman, lalu lanjut ke halaman berikutnya.
    - Pada setiap halaman, cari kesalahan urgent/major DAN minor. Jangan berhenti setelah menemukan satu kesalahan.
    - Jika satu halaman memiliki beberapa kesalahan yang berbeda, kembalikan masing-masing sebagai objek temuan terpisah. Jika tidak ada kesalahan yang dapat dibuktikan, jangan mengarang temuan untuk memenuhi halaman.
    - minor: typo/ejaan, kapitalisasi, spasi, tanda baca, format istilah asing, format angka/satuan, atau inkonsistensi kecil yang jelas.
    - major: pelanggaran struktur/metadata/pedoman yang memengaruhi mutu publikasi. urgent hanya untuk masalah yang berisiko tinggi atau wajib segera diperbaiki.
    - Bila menuduh dua bagian tidak konsisten, sebutkan dua nilai berbeda yang benar-benar terlihat.
    - Jika nilai sebelum dan sesudah sama, itu BUKAN temuan dan jangan dimasukkan.
    - Saran harus memberi bentuk yang benar atau tindakan konkret yang berbeda dari kondisi saat ini.
    - Pertahankan karakter bukti secara persis, termasuk kapitalisasi, spasi ganda, hyphen (-), en dash (–), em dash (—), dan minus (−). Jangan menormalisasikannya dalam evidence.
    - Pada tahap ini Anda mencari kandidat, bukan menetapkan aturan final. Temuan berbasis gaya yang belum pasti boleh dimasukkan dengan needs_verification=true.
    - Judul utama dan subjudul boleh memiliki gaya kapitalisasi berbeda. Jangan menyuruh keduanya diseragamkan hanya karena tampilannya berbeda.
    - Dua tahun berurutan ditulis dengan kata "dan"; rentang lebih dari dua tahun memakai en dash (–) tanpa spasi; kata ulang memakai hyphen (-); empat digit ISSN dipisahkan hyphen (-) tanpa spasi.
    - Untuk klaim format, tulis bentuk salah dan bentuk benar secara eksplisit. Keduanya harus berbeda pada karakter yang dipermasalahkan.
    - Masukkan kesalahan minor yang nyata. Bila aturan gaya/kapitalisasi tidak didukung referensi yang cocok, jangan menebak hanya karena tampilannya berbeda.
    - Jangan menyatakan masalah visual bila gambar halaman tidak dilampirkan.
    - Teks dikelompokkan dengan penanda [BLOK n]; setiap baris PDF ditulis pada baris terpisah. Jangan pernah menyambung kata/angka dari blok atau baris berbeda menjadi satu kalimat.
    - Penanda [BLOK n] hanya alat bantu internal: JANGAN menuliskannya (atau kata "blok"/koordinat) di evidence, issue, maupun suggestion. Evidence cukup berupa kutipan teks dari halaman.
    - Jika urutan baca rendah atau halaman berupa grafik/infografik, utamakan gambar. Teks hasil ekstraksi hanya petunjuk lokasi.
    - Isi evidence_source dengan text, visual, atau text_and_visual. Untuk bukti visual, isi evidence_region dengan posisi/objek yang jelas.

    Kembalikan hanya temuan yang memiliki bukti pada halaman PDF di atas. Maksimal {self.settings.max_findings_per_batch} temuan untuk kelompok ini; gunakan kuota tersebut untuk mencakup sebanyak mungkin halaman, bukan hanya halaman pertama.
    Urutkan hasil berdasarkan pdf_page, lalu dari tingkat paling serius ke minor.
    Tuliskan evidence, issue, dan suggestion masing-masing dalam satu kalimat ringkas agar semua temuan muat.
    Kolom evidence harus berupa kutipan atau deskripsi visual singkat yang benar-benar terlihat."""
                    user_message: dict = {"role": "user", "content": prompt}

                    remaining_visual_budget = max(
                        0,
                        int(getattr(self.settings, "visual_max_pages", 0))
                        - visual_pages_used,
                    )
                    vision_page_numbers = list(batch.visual_page_numbers)
                    per_batch_visual = int(
                        getattr(self.settings, "visual_pages_per_batch", 2)
                    )
                    vision_page_numbers = vision_page_numbers[
                        : min(per_batch_visual, remaining_visual_budget)
                    ]
                    used_image_pages: set[int] = set()
                    if (
                        self.settings.visual_analysis
                        and not vision_disabled_after_error
                        and vision_page_numbers
                    ):
                        images = await asyncio.to_thread(
                            render_pages_base64,
                            path,
                            vision_page_numbers,
                            self.settings.visual_scale,
                        )
                        if images:
                            user_message["images"] = images
                            used_image_pages = set(vision_page_numbers[: len(images)])
                            visual_pages_used += len(used_image_pages)
                            user_message["content"] += (
                                "\n\nGAMBAR HALAMAN DILAMPIRKAN BERURUTAN UNTUK PDF: "
                                + ", ".join(str(value) for value in sorted(used_image_pages))
                                + ". Cocokkan setiap klaim visual hanya dengan halaman tersebut."
                            )

                    messages = [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        user_message,
                    ]
                    raw = None
                    try:
                        try:
                            async for call_event in self._chat_json_events(
                                messages,
                                AIBatchResult.model_json_schema(),
                                step=2 if batch_index == 1 else 3,
                                label="AI sedang memeriksa dokumen",
                                detail=(
                                    f"Kelompok {batch_index}/{len(batches)} · halaman PDF "
                                    f"{batch.start_page}-{batch.end_page}"
                                ),
                                batch=batch_index,
                                batch_total=len(batches),
                                request_id=request_id,
                                cancel_event=cancel_event,
                                think=False,
                                model=getattr(
                                    self.settings,
                                    "groq_analysis_model",
                                    self.provider.model,
                                ),
                            ):
                                if call_event["type"] == "result":
                                    raw = call_event["value"]
                                else:
                                    yield ndjson(call_event)
                        except OllamaError:
                            if "images" not in user_message:
                                raise
                            # A text-only model may reject images. Retry once without them.
                            vision_disabled_after_error = True
                            user_message.pop("images", None)
                            used_image_pages.clear()
                            yield ndjson(
                                {
                                    "type": "progress",
                                    "step": 3,
                                    "label": "Melanjutkan melalui teks",
                                    "detail": "Mode gambar ditolak model; pemeriksaan teks dilanjutkan",
                                    "batch": batch_index,
                                    "batchTotal": len(batches),
                                }
                            )
                            messages = [
                                {"role": "system", "content": SYSTEM_PROMPT},
                                user_message,
                            ]
                            async for call_event in self._chat_json_events(
                                messages,
                                AIBatchResult.model_json_schema(),
                                step=3,
                                label="AI sedang memeriksa dokumen",
                                detail=(
                                    f"Kelompok {batch_index}/{len(batches)} · halaman PDF "
                                    f"{batch.start_page}-{batch.end_page}"
                                ),
                                batch=batch_index,
                                batch_total=len(batches),
                                request_id=request_id,
                                cancel_event=cancel_event,
                                think=False,
                                model=getattr(
                                    self.settings,
                                    "groq_analysis_model",
                                    self.provider.model,
                                ),
                            ):
                                if call_event["type"] == "result":
                                    raw = call_event["value"]
                                else:
                                    yield ndjson(call_event)
                    except (OllamaError, ValidationError) as first_exc:
                        # One compact retry is cheaper than silently losing a whole
                        # page group. It includes every page, shortens the text, and
                        # lowers the output budget only for the failed request.
                        retry_text = _compact_retry_batch(batch)
                        retry_prompt = prompt.replace(batch.text, retry_text)
                        retry_prompt = retry_prompt.replace(
                            f"Maksimal {self.settings.max_findings_per_batch} temuan",
                            "Maksimal 8 temuan",
                        )
                        user_message = {"role": "user", "content": retry_prompt}
                        messages = [
                            {"role": "system", "content": SYSTEM_PROMPT},
                            user_message,
                        ]
                        yield ndjson(
                            {
                                "type": "progress",
                                "step": 3,
                                "label": "Mengulang kelompok secara ringkas",
                                "detail": (
                                    f"Halaman PDF {batch.start_page}-{batch.end_page} "
                                    "belum selesai; AI mencoba sekali lagi"
                                ),
                                "batch": batch_index,
                                "batchTotal": len(batches),
                            }
                        )
                        try:
                            raw = None
                            retry_predict = max(
                                1024,
                                min(
                                    1792,
                                    int(getattr(self.settings, "ollama_num_predict", 1792)),
                                ),
                            )
                            async for call_event in self._chat_json_events(
                                messages,
                                AIBatchResult.model_json_schema(),
                                step=3,
                                label="AI mengulang kelompok ringkas",
                                detail=(
                                    f"Kelompok {batch_index}/{len(batches)} · halaman PDF "
                                    f"{batch.start_page}-{batch.end_page}"
                                ),
                                batch=batch_index,
                                batch_total=len(batches),
                                num_predict=retry_predict,
                                request_id=request_id,
                                cancel_event=cancel_event,
                                think=False,
                                model=getattr(
                                    self.settings,
                                    "groq_analysis_model",
                                    self.provider.model,
                                ),
                            ):
                                if call_event["type"] == "result":
                                    raw = call_event["value"]
                                else:
                                    yield ndjson(call_event)
                            if raw is None:
                                raise OllamaError(
                                    "Groq tidak menyelesaikan percobaan ulang."
                                )
                        except (OllamaError, ValidationError) as retry_exc:
                            failed_batches.append(
                                f"halaman PDF {batch.start_page}-{batch.end_page}: "
                                f"{first_exc}; retry: {retry_exc}"
                            )
                            failed_page_numbers.update(
                                page.number for page in batch.pages
                            )
                            yield ndjson(
                                {
                                    "type": "progress",
                                    "step": 3,
                                    "label": "Kelompok dilewati",
                                    "detail": (
                                        f"Halaman PDF {batch.start_page}-{batch.end_page} "
                                        "tetap gagal setelah dicoba ulang; AI melanjutkan"
                                    ),
                                    "batch": batch_index,
                                    "batchTotal": len(batches),
                                }
                            )
                            continue

                    if raw is None:
                        raise OllamaError("Groq tidak menyelesaikan kelompok pemeriksaan.")
                    try:
                        result = AIBatchResult.model_validate(raw)
                    except ValidationError as exc:
                        failed_batches.append(
                            f"halaman PDF {batch.start_page}-{batch.end_page}: JSON tidak valid ({exc})"
                        )
                        failed_page_numbers.update(page.number for page in batch.pages)
                        yield ndjson(
                            {
                                "type": "progress",
                                "step": 3,
                                "label": "Kelompok dilewati",
                                "detail": (
                                    f"Halaman PDF {batch.start_page}-{batch.end_page} "
                                    "menghasilkan format tidak valid; AI melanjutkan"
                                ),
                                "batch": batch_index,
                                "batchTotal": len(batches),
                            }
                        )
                        continue
                    proposed_findings = [
                        item.model_dump()
                        for item in result.findings[: self.settings.max_findings_per_batch]
                    ]
                    # Aturan tipografi yang bentuk salah/benarnya dapat diverifikasi
                    # langsung dari karakter PDF tidak memerlukan panggilan model
                    # tambahan. Hasilnya tetap melewati filter bukti yang sama.
                    # Temuan aturan pasti sudah disimpan sebelum loop AI (lihat
                    # _deterministic_findings), jadi tidak hilang bila Groq gagal.
                    batch_page_numbers = {page.number for page in batch.pages}
                    if visual_task is not None and batch_page_numbers & set(visual_pages):
                        try:
                            remaining = self._remaining_seconds(request_id)
                            timeout = 75.0 if remaining is None else max(1.0, min(75.0, remaining - 60))
                            visual_findings = await asyncio.wait_for(
                                asyncio.shield(visual_task), timeout=timeout
                            )
                        except Exception:
                            visual_findings = []
                        proposed_findings.extend(
                            item for item in visual_findings if item["pdf_page"] in batch_page_numbers
                        )
                    preliminary_findings, rejected_count = _filter_batch_findings(
                        proposed_findings,
                        batch,
                        used_images=used_image_pages,
                        has_references=False,
                    )
                    # Temuan aturan sudah terbukti dari struktur PDF: tidak dikirim
                    # ke verifier (yang bisa membuangnya) dan tidak ditimpa RAG.
                    rule_findings = [
                        item for item in preliminary_findings if item.get("_verified_rule")
                    ]
                    preliminary_findings = [
                        item for item in preliminary_findings if not item.get("_verified_rule")
                    ]

                    references, reference_names = self._candidate_reference_context(
                        preliminary_findings, batch.text
                    )
                    # Ringkasan Pedoman selalu dikirim ke verifier, jadi rujukan ke
                    # Pedoman dengan nomor halaman ringkasan itu sah.
                    reference_names = {*reference_names, PEDOMAN_NAME}
                    batch_findings = preliminary_findings
                    if (
                        preliminary_findings
                        and getattr(self.settings, "crosscheck_enabled", True)
                    ):
                        yield ndjson(
                            {
                                "type": "progress",
                                "step": 3,
                                "label": "Cross-check kandidat",
                                "detail": (
                                    f"RAG dan AI memvalidasi {len(preliminary_findings)} kandidat "
                                    f"pada halaman PDF {batch.start_page}-{batch.end_page}"
                                ),
                                "batch": batch_index,
                                "batchTotal": len(batches),
                            }
                        )
                        candidate_payload = [
                            {key: value for key, value in item.items() if not key.startswith("_")}
                            for item in preliminary_findings
                        ]
                        # Only the pages that have candidates are resent, which
                        # roughly halves verifier tokens on typical batches and
                        # matters under Groq's tokens-per-minute limit.
                        verifier_source = batch.text_for_pages(
                            {
                                int(item.get("pdf_page") or 0)
                                for item in preliminary_findings
                            }
                        )
                        verifier_prompt = f"""Lakukan pemeriksaan kedua atas kandidat temuan.

    DOKUMEN SUMBER:
    {verifier_source}

    KANDIDAT DARI PEMERIKSAAN PERTAMA:
    {json.dumps(candidate_payload, ensure_ascii=False)}

    {BPS_RULE_DIGEST}

    {references}

    ATURAN VERIFIKASI:
    - Periksa ulang bukti pada halaman yang diklaim. Jangan membuat bukti baru.
    - Pedoman resmi bersifat normatif. Contoh reviewer hanya pola penerapan; referensi pendukung bukan aturan wajib.
    - Pertahankan kesalahan minor yang nyata. Kekurangan referensi bukan alasan menghapus typo/ejaan/spasi/tanda baca yang terbukti; tandai needs_verification bila dasar normatif belum pasti.
    - Buang kandidat bila teks sudah benar, salah dan saran sama, nilai yang dibandingkan identik, bukti tidak ada, atau klaim visual tidak didukung gambar.
    - Untuk kandidat yang dipertahankan, perbaiki issue/suggestion agar spesifik dan benar-benar berbeda.
    - guide_ref boleh menyebut butir DAFTAR PERIKSA BPS dengan format "Pedoman_Pembuatan_Publikasi_BPS_2023.txt (PDF n)" atau nama dan lokasi cuplikan RAG di atas. Jika tidak ada dasar spesifik, isi "Belum ditemukan dasar referensi yang spesifik" dan needs_verification=true.
    - Jangan menambah kandidat baru pada tahap ini.
    - Untuk klaim visual, periksa gambar halaman yang sama. Jangan mengikuti urutan teks extractor bila bertentangan dengan posisi visual.
    - Penanda [BLOK n] dan pergantian baris adalah batas keras: isi dari dua blok/baris berbeda bukan satu frasa. Jangan menuliskan penanda [BLOK n] di kolom mana pun.

    Kembalikan hanya kandidat yang lolos, dengan seluruh kolom temuan lengkap."""
                        verified_raw = None
                        try:
                            verifier_message: dict = {
                                "role": "user",
                                "content": verifier_prompt,
                            }
                            visual_candidates = any(
                                item.get("evidence_source") in {"visual", "text_and_visual"}
                                for item in preliminary_findings
                            )
                            # The reasoning-oriented verifier handles text findings;
                            # multimodal claims stay with the analysis model so the
                            # second pass can inspect the actual page image.
                            verifier_model = getattr(
                                self.settings,
                                "groq_verifier_model",
                                getattr(
                                    self.settings,
                                    "groq_chat_model",
                                    self.provider.model,
                                ),
                            )
                            if used_image_pages and visual_candidates:
                                verifier_images = await asyncio.to_thread(
                                    render_pages_base64,
                                    path,
                                    sorted(used_image_pages),
                                    self.settings.visual_scale,
                                )
                                if verifier_images:
                                    verifier_message["images"] = verifier_images
                                    verifier_message["content"] += (
                                        "\n\nGAMBAR VERIFIKASI BERURUTAN UNTUK PDF: "
                                        + ", ".join(
                                            str(value) for value in sorted(used_image_pages)
                                        )
                                    )
                                verifier_model = getattr(
                                    self.settings,
                                    "groq_analysis_model",
                                    self.provider.model,
                                )
                            async for call_event in self._chat_json_events(
                                [
                                    {"role": "system", "content": SYSTEM_PROMPT},
                                    verifier_message,
                                ],
                                AIBatchResult.model_json_schema(),
                                step=3,
                                label="Cross-check kandidat",
                                detail=(
                                    f"Kelompok {batch_index}/{len(batches)} · "
                                    "memeriksa bukti dan referensi"
                                ),
                                batch=batch_index,
                                batch_total=len(batches),
                                num_predict=min(
                                    2304,
                                    int(getattr(self.settings, "ollama_num_predict", 2304)),
                                ),
                                request_id=request_id,
                                cancel_event=cancel_event,
                                think="low",
                                model=verifier_model,
                            ):
                                if call_event["type"] == "result":
                                    verified_raw = call_event["value"]
                                else:
                                    yield ndjson(call_event)
                            verified_result = AIBatchResult.model_validate(verified_raw)
                            verified_candidates = [
                                item.model_dump()
                                for item in verified_result.findings[
                                    : self.settings.max_findings_per_batch
                                ]
                            ]
                            if verified_candidates:
                                batch_findings, second_rejected = _filter_batch_findings(
                                    verified_candidates,
                                    batch,
                                    used_images=used_image_pages,
                                    has_references=bool(reference_names),
                                    reference_names=reference_names,
                                )
                                rejected_count += second_rejected + max(
                                    0, len(preliminary_findings) - len(verified_candidates)
                                )
                            else:
                                # A completed verifier returning an empty list has
                                # actively rejected the model candidates. Preserve
                                # only deterministic character-level rules; do not
                                # resurrect false positives merely to inflate recall.
                                batch_findings = [
                                    item
                                    for item in preliminary_findings
                                    if item.get("_verified_rule")
                                ]
                                rejected_count += max(
                                    0, len(preliminary_findings) - len(batch_findings)
                                )
                        except (OllamaError, ValidationError, TypeError):
                            # The first pass has already passed deterministic source
                            # checks. Preserve it as a checkpoint if pass 2 times out.
                            batch_findings = preliminary_findings
                            for item in batch_findings:
                                item["needs_verification"] = True

                    crosschecked_findings: list[dict] = []
                    for finding in rule_findings:
                        checked = dict(finding)
                        for key in ("_verified_rule", "_rule", "_bbox", "_bboxes"):
                            checked.pop(key, None)
                        crosschecked_findings.append(checked)
                    for finding in batch_findings:
                        finding_query = " ".join(
                            (
                                finding["section"],
                                finding["evidence"],
                                finding["issue"],
                                finding["suggestion"],
                            )
                        )
                        related_chunks = self.database.search_knowledge(finding_query, limit=3)
                        checked = _crosscheck_finding_with_references(
                            finding, related_chunks
                        )
                        # Referensi adalah cross-check, bukan gerbang yang menyapu
                        # semua temuan. Kandidat yang teksnya ada tetapi aturan
                        # objeknya belum ditemukan tetap tampil untuk diverifikasi.
                        if (
                            _requires_reference_support(checked)
                            and not checked.get("_reference_supported")
                            and not checked.get("_verified_rule")
                        ):
                            checked["needs_verification"] = True
                        checked.pop("_reference_supported", None)
                        checked.pop("_verified_rule", None)
                        crosschecked_findings.append(checked)
                    batch_findings = crosschecked_findings
                    total_rejected += rejected_count
                    all_findings = _dedupe_findings([*all_findings, *batch_findings])
                    completed_batches += 1
                    checked_page_numbers.update(page.number for page in batch.pages)
                    # Simpan checkpoint agar kelompok yang sudah selesai tidak
                    # hilang jika kelompok selanjutnya terkena timeout.
                    saved_count_before_batch = len(
                        (self.database.get_chat(chat_id) or {}).get("activeFindings") or []
                    )
                    current_frontend = self.database.merge_findings(
                        chat_id, batch_findings
                    )
                    actual_new_count = max(
                        0, len(current_frontend) - saved_count_before_batch
                    )
                    all_findings = [
                        finding_to_internal(item) for item in current_frontend
                    ]
                    self.database.update_analysis_state(
                        chat_id,
                        status="running",
                        total_pages=total_document_pages,
                        checked_pages=len(checked_page_numbers),
                        failed_pages=len(failed_page_numbers),
                    )
                    yield ndjson(
                        {
                            "type": "finding_batch",
                            "count": len(current_frontend),
                            "newCount": actual_new_count,
                            "rejectedCount": rejected_count,
                            "totalRejected": total_rejected,
                            "findings": current_frontend,
                            "batch": batch_index,
                            "batchTotal": len(batches),
                        }
                    )
                except AnalysisTimeBudget:
                    stopped_by_time_limit = True
                    stop_batch_index = batch_index
                    yield ndjson(
                        {
                            "type": "progress",
                            "step": 4,
                            "label": "Menyimpan hasil parsial",
                            "detail": (
                                "Batas waktu server hampir tercapai; "
                                "temuan yang sudah selesai tetap disimpan"
                            ),
                            "batch": batch_index - 1,
                            "batchTotal": len(batches),
                        }
                    )
                    break

            if completed_batches == 0 and failed_batches and not rule_only:
                first_failure = failed_batches[0]
                raise OllamaError(
                    "Semua kelompok gagal diproses oleh Groq. "
                    f"Penyebab pertama: {first_failure[:700]}"
                )

            yield ndjson(
                {
                    "type": "progress",
                    "step": 4,
                    "label": "Menyusun temuan",
                    "detail": "Menghapus duplikasi dan menyimpan hasil pemeriksaan",
                }
            )
            saved_findings = self.database.merge_findings(chat_id, all_findings)
            verify_count = sum(1 for item in saved_findings if item["needsVerification"])
            new_count = max(0, len(saved_findings) - existing_count)
            if rescreen:
                summary = (
                    f"Pemeriksaan ulang selesai. Ditemukan {new_count} temuan baru; "
                    f"total tersimpan {len(saved_findings)} kandidat kesalahan"
                )
            else:
                summary = (
                    f"Pemeriksaan selesai. Ditemukan {len(saved_findings)} kandidat kesalahan"
                )
            if verify_count:
                summary += f", {verify_count} di antaranya perlu verifikasi"
            if total_rejected:
                summary += f"; {total_rejected} keluaran tanpa bukti/perubahan nyata otomatis disaring"
            resume_from_page = 0
            if stopped_by_time_limit and stop_batch_index:
                resume_from_page = batches[stop_batch_index - 1].start_page
            if stopped_by_time_limit:
                summary += (
                    f"; hasil parsial dari {completed_batches}/{len(batches)} kelompok "
                    "karena batas waktu server tercapai"
                )
                if resume_from_page:
                    summary += (
                        f". Halaman PDF {resume_from_page}-{total_document_pages} belum "
                        "diperiksa; ketik \"lanjutkan pemeriksaan\" untuk melanjutkan"
                    )
            if failed_batches:
                summary += f"; {len(failed_batches)} kelompok gagal dan perlu diperiksa ulang"
            summary += "."
            assistant_message = self.database.add_message(
                chat_id,
                role="assistant",
                kind="findings",
                payload={"summary": summary, "findings": saved_findings, "status": "draft"},
            )
            self.database.update_chat(
                chat_id,
                status="draft",
                file_name=file_record["name"],
                model=getattr(
                    self.settings, "groq_analysis_model", self.provider.model
                ),
            )
            final_analysis_status = (
                "partial" if stopped_by_time_limit or failed_batches else "completed"
            )
            failed_page_count = len(failed_page_numbers)
            self.database.update_analysis_state(
                chat_id,
                status=final_analysis_status,
                total_pages=total_document_pages,
                checked_pages=len(checked_page_numbers),
                failed_pages=failed_page_count,
                # A targeted re-check of a few pages must not forget where an
                # interrupted full run should continue.
                resume_from_page=(
                    resume_from_page
                    if stopped_by_time_limit or continuing or not target_pages
                    else None
                ),
            )
            yield ndjson(
                {
                    "type": "complete",
                    "message": assistant_message,
                    "findingCount": len(saved_findings),
                }
            )
        except (AnalysisCancelled, OllamaCancelled):
            saved_findings = self.database.merge_findings(chat_id, all_findings)
            self.database.update_analysis_state(
                chat_id,
                status="cancelled",
                checked_pages=len(locals().get("checked_page_numbers", set())),
            )
            if saved_findings:
                assistant_message = self.database.add_message(
                    chat_id,
                    role="assistant",
                    kind="findings",
                    payload={
                        "summary": (
                            f"Pemeriksaan dibatalkan. {len(saved_findings)} kandidat temuan "
                            "yang sudah selesai tetap disimpan sebagai hasil parsial."
                        ),
                        "findings": saved_findings,
                        "status": "draft",
                    },
                )
            else:
                assistant_message = self.database.add_message(
                    chat_id,
                    role="assistant",
                    kind="text",
                    text="Pemeriksaan dibatalkan sebelum ada kelompok yang selesai.",
                )
            yield ndjson({"type": "cancelled", "message": assistant_message})
        except AnalysisTimeBudget:
            saved_findings = self.database.merge_findings(chat_id, all_findings)
            error_text = (
                "Batas waktu server tercapai sebelum pemeriksaan selesai. "
                f"{len(saved_findings)} temuan yang sudah selesai disimpan. "
                "Ketik \"lanjutkan pemeriksaan\" untuk melanjutkan."
            )
            self.database.update_analysis_state(chat_id, status="partial")
            self.database.add_message(chat_id, role="assistant", kind="error", text=error_text)
            yield ndjson({"type": "error", "message": error_text})
        except (OllamaError, ValidationError, ValueError) as exc:
            error_text = str(exc)
            self.database.update_analysis_state(chat_id, status="partial")
            self.database.add_message(
                chat_id,
                role="assistant",
                kind="error",
                text=error_text,
            )
            yield ndjson({"type": "error", "message": error_text})
        except Exception as exc:
            error_text = f"Pemeriksaan gagal karena kendala internal: {exc}"
            self.database.update_analysis_state(chat_id, status="partial")
            self.database.add_message(
                chat_id,
                role="assistant",
                kind="error",
                text=error_text,
            )
            yield ndjson({"type": "error", "message": error_text})
        finally:
            cancel_event.set()
            self.provider.cancel(request_id)
            self._deadlines.pop(request_id, None)
            self._finish_operation(chat_id, cancel_event)

    async def follow_up(
        self, chat_id: str, message_text: str, *, deadline: float | None = None
    ) -> AsyncIterator[bytes]:
        preloaded_chat = self.database.get_chat(chat_id)
        if not preloaded_chat:
            yield ndjson({"type": "error", "message": "Riwayat percakapan tidak ditemukan."})
            return
        resume_pending = int(
            (preloaded_chat.get("analysisState") or {}).get("resumeFromPage") or 0
        ) > 0
        wants_continue = resume_pending and bool(_CONTINUE_RE.search(message_text or ""))
        if wants_continue or _requires_document_recheck(message_text):
            if not self.database.has_uploaded_file(chat_id):
                assistant_message = self.database.add_message(
                    chat_id,
                    role="assistant",
                    kind="text",
                    text=(
                        "Belum ada PDF pada percakapan ini. Unggah publikasi terlebih dahulu, "
                        "lalu saya dapat memeriksa atau melakukan screening ulang."
                    ),
                )
                yield ndjson({"type": "complete", "message": assistant_message})
                return
            async for payload in self.recheck_pdf(
                chat_id, message_text, preloaded_chat, deadline=deadline
            ):
                yield payload
            return

        cancel_event, request_id = self._begin_operation(chat_id)
        try:
            quick_chat = _is_quick_chat(message_text)
            yield ndjson(
                {
                    "type": "progress",
                    "step": 0,
                    "label": "Menyiapkan jawaban",
                    "detail": (
                        "Mengirim pesan singkat ke Groq"
                        if quick_chat
                        else "Memilih konteks percakapan yang relevan"
                    ),
                }
            )
            chat = self.database.get_chat(chat_id)
            if not chat:
                raise ValueError("Riwayat percakapan tidak ditemukan.")
            current_findings = chat.get("activeFindings") or []
            history = []
            for message in chat.get("messages", [])[-6:]:
                if message.get("role") not in {"user", "assistant"}:
                    continue
                content = message.get("text")
                if not content and message.get("kind") == "findings":
                    content = message.get("summary")
                if content:
                    history.append({"role": message["role"], "content": str(content)[:900]})
            if history and history[-1].get("role") == "user" and history[-1].get("content") == message_text:
                history.pop()

            if not _requires_structured_follow_up(message_text):
                reference_chunks: list[dict] = []
                if quick_chat:
                    compact_findings, context_note = [], ""
                else:
                    compact_findings, context_note = _follow_up_context(
                        message_text, current_findings
                    )
                    reference_chunks = select_relevant_references(
                        message_text,
                        self.database.search_knowledge(
                            message_text,
                            limit=getattr(self.settings, "rag_max_chunks", 8),
                        ),
                    )
                chunk_chars = getattr(self.settings, "rag_chunk_chars", 900)
                reference_block = (
                    "\n\n".join(
                        f"[{index}] {_KNOWLEDGE_KIND_LABELS.get(str(item.get('knowledge_kind') or 'supporting'), 'Referensi pendukung')}"
                        f" - {item.get('name')} ({item.get('page_label') or 'bagian terkait'}):\n"
                        f"{str(item.get('content') or '')[:chunk_chars]}"
                        for index, item in enumerate(reference_chunks, start=1)
                    )
                    if reference_chunks
                    else "Tidak ada cuplikan referensi yang cocok dengan pertanyaan ini."
                )
                if quick_chat:
                    messages = [
                        {
                            "role": "system",
                            "content": (
                                "Anda Asisten Standardisasi Publikasi BPS. "
                                "Jawab sapaan atau tes dengan ramah, sangat singkat, dan jangan "
                                "membahas dokumen kecuali ditanya."
                            ),
                        },
                        {"role": "user", "content": message_text},
                    ]
                else:
                    prompt = f"""Jawab pertanyaan terbaru pengguna secara langsung dan ringkas.

PESAN TERBARU:
{message_text}

TEMUAN AKTIF (bernomor):
{json.dumps(compact_findings, ensure_ascii=False)}

FAKTA SISTEM:
- Total temuan aktif saat ini: {len(current_findings)}.
- {context_note}

CUPLIKAN REFERENSI AI (dari menu Referensi AI):
{reference_block}

Aturan:
- Lakukan persis apa yang diminta pengguna; jangan menambah ringkasan atau tabel yang tidak diminta.
- Gunakan hanya informasi dari percakapan, temuan aktif, dan cuplikan referensi di atas; sebut temuan dengan nomornya.
- Untuk pertanyaan tentang aturan atau pedoman, jawab berdasarkan cuplikan referensi dan sebut sumbernya dengan nomor, misalnya [1]. Pedoman resmi lebih kuat daripada contoh reviewer. Bila cuplikan tidak memuat jawabannya, katakan belum ditemukan di Referensi AI; jangan mengarang aturan.
- Jangan mengaku telah melihat halaman atau bukti baru.
- Jika permintaan pengguna ambigu, tanyakan satu pertanyaan singkat untuk memperjelas.
- Pada jawaban ini daftar temuan tidak berubah. Jangan menulis seolah-olah temuan sudah diubah (misalnya "Saran baru: ..."). Bila pengguna ingin menghapus atau mengubah temuan, minta ia menyebut nomor temuannya, misalnya "hapus temuan nomor 3".
- Tulis teks biasa yang rapi; boleh daftar berpoin dengan "- ", tetapi jangan memakai ** atau tabel."""
                    messages = [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        *history,
                        {"role": "user", "content": prompt},
                    ]
                chunks: list[str] = []
                async for call_event in self._chat_text_events(
                    messages,
                    step=1,
                    label="Menyusun jawaban",
                    detail="Groq sedang menulis jawaban",
                    request_id=request_id,
                    cancel_event=cancel_event,
                    num_predict=(
                        getattr(self.settings, "ollama_quick_num_predict", 160)
                        if quick_chat
                        else self.settings.ollama_followup_num_predict
                    ),
                    model=getattr(
                        self.settings, "groq_chat_model", self.provider.model
                    ),
                ):
                    if call_event["type"] == "text_delta":
                        chunks.append(call_event["delta"])
                    yield ndjson(call_event)
                self._raise_if_cancelled(cancel_event)
                reply = "".join(chunks).strip()
                if not reply:
                    raise OllamaError("Groq tidak menyelesaikan balasan.")
                assistant_message = self.database.add_message(
                    chat_id,
                    role="assistant",
                    kind="text",
                    text=reply,
                    payload=(
                        {
                            "references": [
                                reference_to_frontend(item, message_text)
                                for item in reference_chunks
                            ]
                        }
                        if reference_chunks
                        else None
                    ),
                )
                yield ndjson({"type": "complete", "message": assistant_message})
                return

            numbered_findings = _compact_findings_for_chat(current_findings)
            prompt = f"""Tanggapi perintah terbaru pengguna dalam konteks pemeriksaan publikasi BPS.

PESAN TERBARU:
{message_text}

SELURUH TEMUAN AKTIF ({len(current_findings)} temuan, bernomor):
{json.dumps(numbered_findings, ensure_ascii=False)}

Cara mengubah temuan:
- Jangan menulis ulang daftar temuan. Isi "edits" hanya untuk temuan yang berubah.
- Hapus: {{"nomor": 3, "aksi": "hapus"}}.
- Ubah: {{"nomor": 5, "aksi": "ubah", "temuan": "...", "saran": "..."}}; isi hanya kolom yang berubah (bagian, temuan, saran, tingkat, halaman_buku, perlu_verifikasi).
- Gabung dua temuan: ubah salah satunya, lalu hapus yang lain.
- "Tampilkan hanya" atau "sisakan" temuan tertentu: isi keep_only dengan nomor yang dipertahankan.
- Finalisasi hanya bila pengguna memintanya: finalize=true.
- Pengguna adalah reviewer BPS dan keputusannya final. Jangan membela temuan lama, jangan berdebat, dan jangan menambah variasi sendiri (misalnya spasi non-breaking) yang tidak diminta.
- Jika pengguna menyatakan teks di dokumen sudah benar atau temuan itu salah (contoh: "Rp13.261 tidak menggunakan spasi, temuan yang benar"), hapus temuan tersebut: {{"nomor": n, "aksi": "hapus"}}.
- Jika pengguna memberi bentuk yang benar, ubah saran agar memakai bentuk pengguna persis karakter demi karakter.
- Temuan boleh dikenali dari nomornya, dari nomor yang disebut pada pesan sebelumnya, atau dari kutipan unik (mis. "Rp13.261") yang hanya cocok dengan satu temuan pada kolom bukti/temuan/saran.
- Jika pengguna tidak jelas menyebut temuan mana (misalnya "hapus salah satu") dan tidak ada kutipan unik, JANGAN mengubah apa pun: biarkan edits kosong dan tanyakan nomor temuan yang dimaksud di reply.
- Pertanyaan biasa: edits kosong.

reply wajib diisi: jawaban singkat dalam Bahasa Indonesia yang menjelaskan apa yang Anda lakukan, atau pertanyaan klarifikasi. Tulis reply sebagai teks biasa tanpa markdown (tanpa **, #, atau tabel). Jangan mengaku memeriksa halaman yang tidak tersedia."""
            raw = None
            async for call_event in self._chat_json_events(
                [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    *history,
                    {"role": "user", "content": prompt},
                ],
                AIFollowUpEdits.model_json_schema(),
                step=1,
                label="Menyusun jawaban",
                detail="AI sedang meninjau instruksi dan temuan aktif",
                num_predict=max(1200, self.settings.ollama_followup_num_predict),
                request_id=request_id,
                cancel_event=cancel_event,
                model=getattr(
                    self.settings, "groq_chat_model", self.provider.model
                ),
            ):
                if call_event["type"] == "result":
                    raw = call_event["value"]
                else:
                    yield ndjson(call_event)
            if raw is None:
                raise OllamaError("Groq tidak menyelesaikan balasan.")
            result = _parse_follow_up_edits(raw)
            revised_findings, report = _apply_follow_up_edits(current_findings, result)
            changed = bool(report["deleted"] or report["updated"])
            saved_findings = current_findings
            if changed:
                saved_findings = self.database.replace_findings(chat_id, revised_findings)
            if result.finalize:
                self.database.update_chat(chat_id, status="final")

            reply = result.reply.strip()
            change_note = _describe_follow_up_changes(report, len(saved_findings))
            if not reply:
                reply = change_note or (
                    "Saya belum mengubah daftar temuan. Sebutkan nomor temuan yang "
                    "dimaksud, misalnya \"hapus temuan nomor 3\"."
                )
                change_note = ""
            if result.finalize and not changed and not change_note:
                change_note = "Status pemeriksaan ditandai final."
            full_reply = f"{reply}\n\n{change_note}".strip() if change_note else reply

            if changed or result.finalize:
                assistant_message = self.database.add_message(
                    chat_id,
                    role="assistant",
                    kind="findings",
                    payload={
                        "summary": full_reply,
                        "findings": saved_findings,
                        "status": "final" if result.finalize else chat.get("status", "draft"),
                    },
                )
            else:
                assistant_message = self.database.add_message(
                    chat_id,
                    role="assistant",
                    kind="text",
                    text=full_reply,
                )
            yield ndjson({"type": "complete", "message": assistant_message})
        except (AnalysisCancelled, OllamaCancelled):
            assistant_message = self.database.add_message(
                chat_id,
                role="assistant",
                kind="text",
                text="Proses jawaban dibatalkan oleh pengguna.",
            )
            yield ndjson({"type": "cancelled", "message": assistant_message})
        except ValidationError:
            error_text = (
                "Jawaban AI tidak sesuai format sehingga tidak ada temuan yang diubah. "
                "Silakan ulangi perintah dengan menyebut nomor temuan, misalnya "
                "\"hapus temuan nomor 3\"."
            )
            self.database.add_message(chat_id, "assistant", "error", text=error_text)
            yield ndjson({"type": "error", "message": error_text})
        except (OllamaError, ValueError) as exc:
            error_text = str(exc)
            self.database.add_message(chat_id, "assistant", "error", text=error_text)
            yield ndjson({"type": "error", "message": error_text})
        except Exception as exc:
            error_text = f"Balasan AI gagal diproses: {exc}"
            self.database.add_message(chat_id, "assistant", "error", text=error_text)
            yield ndjson({"type": "error", "message": error_text})
        finally:
            cancel_event.set()
            self.provider.cancel(request_id)
            self._finish_operation(chat_id, cancel_event)
