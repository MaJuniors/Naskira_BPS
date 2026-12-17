"""Deterministic layout and typography checks for BPS publications.

These checks read the PDF glyphs, fonts, and coordinates directly (PyMuPDF),
so they can see what the language model cannot: a bare hyphen in a table
cell, a revision mark separated from its number, a foreign term set in an
upright font, or numbers that are not top-aligned with a multi-line stub.

Every rule here comes from either the Pedoman Pembuatan Publikasi BPS 2023
(cited by PDF page of the Pedoman) or from a correction pattern that human
reviewers repeatedly marked on real publications. Each finding quotes text
that exists on the page so it survives the normal grounding checks.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path

import fitz

from .hidden_text import drop_hidden_spans


PEDOMAN = "Pedoman_Pembuatan_Publikasi_BPS_2023.txt"
REVIEWER_PATTERN = "Pola koreksi reviewer BPS (tata letak)"

_ITALIC_FLAG = 2
_SUPERSCRIPT_FLAG = 1

_DASH_ONLY_RE = re.compile(r"^(?:[-‐‑]|-{2,4})$")
_NUMBER_RE = re.compile(r"^[-−–]?\d{1,3}(?:\.\d{3})*(?:,\d+)?$|^[-−]?\d+(?:,\d+)?$")
_CELL_VALUE_RE = re.compile(
    r"^(?:[-−]?\d[\d.,]*[*r]?|[-‐‑–]|~0|\.\.\.|…|NA)$"
)
_MARK_RE = re.compile(r"^(?:r|e|x|\*{1,3})$")
_TITLE_START_RE = re.compile(r"^(?:Lanjutan\s+)?(?:Tabel|Gambar|Grafik)\s+\d+(?:\.\d+)*\b")
_STANDARD_SYMBOL_NOTE_RE = re.compile(
    r"(?:^|\s|:)(~0|\.\.\.|…|\*{1,3}|NA)\s*:?\s*"
    r"(data\s+sangat\s+kecil|mendekati\s+nol|data\s+dapat\s+diabaikan|"
    r"data\s+tidak\s+tersedia|data\s+tidak\s+dapat\s+ditampilkan|"
    r"angka\s+(?:sangat\s+)*sementara|angka\s+diperbaiki|angka\s+estimasi)",
    flags=re.IGNORECASE,
)
_TILDE_PERCENT_RE = re.compile(r"~\s?0\s?%")

# Kata tugas yang tetap huruf kecil pada judul (Pedoman PDF 105 butir e).
_TITLE_LOWER_WORDS = {
    "di", "ke", "dari", "dan", "atau", "yang", "untuk", "pada", "dengan",
    "oleh", "dalam", "terhadap", "antara", "menurut", "sebagai", "serta",
    "tentang", "bagi", "kepada", "hingga", "sampai", "sejak", "tanpa",
    "akan", "adalah", "ialah", "karena", "bahwa", "namun", "tetapi",
    "sedangkan", "yaitu", "dibanding", "dibandingkan", "per", "si", "sang", "pun", "lah", "kah",
    "of", "and", "the", "by", "in", "to", "for", "on", "at",
}

# Istilah asing yang sering muncul tanpa padanan di publikasi BPS.
_FOREIGN_TERMS = {
    "persistent", "headline", "core", "volatile", "administered",
    "year-on-year", "month-to-month", "year-to-date", "y-on-y", "m-to-m",
    "y-to-d", "q-to-q", "c-to-c", "standing", "crop", "online", "offline",
    "e-commerce", "outlier", "smartphone", "website", "update", "dashboard",
    "upload", "download", "feedback", "framework", "stakeholder", "supply",
    "demand", "shutdown", "subround", "sampling", "frame", "goods", "prices",
    "inflation", "trend", "real-time", "big", "nowcasting", "spillover",
    "pass-through", "share", "ratio", "gap", "output", "input", "income",
}
# Kata yang juga lazim/baku dalam bahasa Indonesia tidak ditandai hanya
# karena tercetak miring di tempat lain.
_INDONESIAN_HOMOGRAPHS = {
    # Label keterangan baku sering dicetak miring di halaman pembuka bab
    # (dekoratif), sehingga sempat dianggap istilah asing.
    "tabel", "gambar", "grafik", "lampiran", "halaman", "catatan", "sumber",
    "keterangan", "bab", "daftar", "pustaka",
    "data", "total", "standar", "indeks", "inflasi", "persen", "rasio",
    "tren", "status", "area", "model", "media", "sektor", "kota", "provinsi",
    "metode", "nasional", "internasional", "global", "volume", "nilai",
    "harga", "umum", "barang", "jasa", "makanan", "minuman", "input",
    "output", "share", "gap", "ratio",
}


@dataclass
class Span:
    text: str
    bbox: tuple[float, float, float, float]
    size: float
    flags: int
    font: str
    color: int = 0

    @property
    def italic(self) -> bool:
        lowered = self.font.casefold()
        return bool(self.flags & _ITALIC_FLAG) or "italic" in lowered or "oblique" in lowered

    @property
    def superscript(self) -> bool:
        return bool(self.flags & _SUPERSCRIPT_FLAG)


@dataclass
class Line:
    spans: list[Span]
    bbox: tuple[float, float, float, float]
    block: int

    @property
    def text(self) -> str:
        return "".join(span.text for span in self.spans).strip()

    @property
    def size(self) -> float:
        sizes = [span.size for span in self.spans if span.text.strip()]
        return max(sizes) if sizes else 0.0

    @property
    def bold(self) -> bool:
        return any("bold" in span.font.casefold() for span in self.spans if span.text.strip())

    @property
    def cy(self) -> float:
        return (self.bbox[1] + self.bbox[3]) / 2

    @property
    def height(self) -> float:
        return max(1.0, self.bbox[3] - self.bbox[1])


@dataclass
class StyleContext:
    italic_terms: set[str] = field(default_factory=set)
    has_general_notes: bool = False
    title_pitch_ratios: list[float] = field(default_factory=list)
    # (page, label, bbox, fill rgb, text color) of Total/Jumlah rows.
    total_rows: list[tuple] = field(default_factory=list)
    # (page, label, bbox, ink ratio vs. ordinary stub labels) of month-range summary rows.
    summary_rows: list[tuple] = field(default_factory=list)
    # Character counts per font family in table zones / body text.
    body_fonts: dict[str, int] = field(default_factory=dict)
    table_fonts: dict[int, dict[str, int]] = field(default_factory=dict)
    # Nomor halaman tercetak per halaman PDF (None bila tidak terbaca).
    printed_numbers: dict[int, str | None] = field(default_factory=dict)
    page_count: int = 0
    page_texts: dict[int, str] = field(default_factory=dict, repr=False)
    page_lines: dict[int, list["Line"]] = field(default_factory=dict, repr=False)

    @property
    def typical_title_pitch(self) -> float | None:
        if len(self.title_pitch_ratios) < 3:
            return None
        return statistics.median(self.title_pitch_ratios)


def _page_lines(page) -> list[Line]:
    try:
        # TEXTFLAGS_TEXT leaves image bytes out of the dict, which is the
        # dominant cost on infographic/map pages.
        raw = page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT)
        drop_hidden_spans(page, raw)
    except Exception:
        return []
    lines: list[Line] = []
    for block_index, block in enumerate(raw.get("blocks", [])):
        if block.get("type", 0) != 0:
            continue
        for raw_line in block.get("lines", []):
            spans = [
                Span(
                    text=str(span.get("text") or ""),
                    bbox=tuple(float(value) for value in span.get("bbox", (0, 0, 0, 0))),
                    size=float(span.get("size") or 0),
                    flags=int(span.get("flags") or 0),
                    font=str(span.get("font") or ""),
                    color=int(span.get("color") or 0),
                )
                for span in raw_line.get("spans", [])
            ]
            spans = [span for span in spans if span.text]
            if not spans or not "".join(span.text for span in spans).strip():
                continue
            lines.append(
                Line(
                    spans=spans,
                    bbox=tuple(float(value) for value in raw_line.get("bbox", (0, 0, 0, 0))),
                    block=block_index,
                )
            )
    return lines


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-zÀ-ÿ]+(?:-[A-Za-zÀ-ÿ]+)*", text)


_SENTENCE_END_RE = re.compile(r"[.:;!?)\]]\s*$")


def _is_caption_start(lines: list[Line], line: Line) -> bool:
    """True for a real table/figure caption, false for an in-text reference.

    Body text often wraps so that a line begins with "Gambar 3.2. Rata-rata
    ..." or "Gambar 3.9 menunjukkan ...". Those are sentences that mention a
    figure, and checking them as titles produced dozens of false
    "Capitalize Each Word" findings.
    """
    match = _TITLE_START_RE.match(line.text)
    if not match:
        return False
    rest = line.text[match.end():].lstrip(" .:\t")
    first = _words(rest[:40])
    if first and first[0][0].islower():
        return False
    for other in lines:
        if other is line or other.block != line.block:
            continue
        gap = line.bbox[1] - other.bbox[3]
        overlaps = other.bbox[0] < line.bbox[2] and line.bbox[0] < other.bbox[2]
        if (
            overlaps
            and -0.5 <= gap <= line.height
            and abs(other.size - line.size) < 0.6
            and not _SENTENCE_END_RE.search(other.text)
        ):
            # The line above continues into this one: mid-sentence.
            return False
    return True


def _title_lines(lines: list[Line], start: Line) -> list[Line]:
    """The caption line plus the wrapped lines that belong to it."""
    group = [start]
    current = start
    candidates = sorted(
        (line for line in lines if line is not start and line.bbox[1] > start.bbox[1] - 1),
        key=lambda line: line.bbox[1],
    )
    for line in candidates:
        if line in group:
            continue
        pitch = line.bbox[1] - current.bbox[1]
        if pitch <= 0.3:
            # Same baseline (e.g. number and title set as separate lines).
            # When the caption line already carries title text, a line on the
            # same baseline is the other column of a bilingual layout.
            label_only = not _TITLE_START_RE.sub("", start.text, count=1).strip(" .:\t")
            near = line.bbox[0] - max(item.bbox[2] for item in group) <= 6.0
            if (label_only or near) and abs(line.size - start.size) < 0.6 and line.bold == start.bold:
                group.append(line)
            continue
        if (
            pitch <= current.height * 1.9
            and abs(line.size - start.size) < 0.6
            and line.bold == start.bold
            and line.bbox[0] >= start.bbox[0] - 2
            and line.bbox[0] <= max(item.bbox[2] for item in group)
        ):
            group.append(line)
            current = line
        elif pitch > current.height * 1.9:
            break
    return group


def build_style_context(path: Path, max_pages: int = 400) -> StyleContext:
    context = StyleContext()
    word_counts: dict[str, list[int]] = {}
    try:
        document = fitz.open(path)
    except Exception:
        return context
    try:
        for index in range(min(len(document), max_pages)):
            lines = _page_lines(document[index])
            context.page_lines[index + 1] = lines
            for line in lines:
                if re.search(r"\bpenjelasan\s+umum\b", line.text, re.IGNORECASE):
                    context.has_general_notes = True
                for span in line.spans:
                    for word in _words(span.text):
                        lowered = word.casefold()
                        if len(lowered) < 4 or lowered in _INDONESIAN_HOMOGRAPHS:
                            continue
                        counts = word_counts.setdefault(lowered, [0, 0])
                        counts[0 if span.italic else 1] += 1
            _count_body_fonts(document[index], lines, context.body_fonts)
            context.printed_numbers[index + 1] = _printed_number(document[index], lines)
            if index < 3:
                context.page_texts[index + 1] = " ".join(line.text for line in lines)
            context.page_count = index + 1
            if any(re.match(r"^Tabel\s+\d", line.text) for line in lines):
                context.total_rows.extend(_total_rows(document[index], index + 1, lines))
                context.summary_rows.extend(_summary_rows(document[index], index + 1, lines))
                context.table_fonts[index + 1] = _table_zone_fonts(document[index], lines)
            for line in lines:
                if line.text.startswith("Lanjutan") or not _is_caption_start(lines, line):
                    continue
                group = sorted(_title_lines(lines, line), key=lambda item: item.bbox[1])
                tops = sorted({round(item.bbox[1], 1) for item in group})
                if len(tops) >= 2:
                    context.title_pitch_ratios.append((tops[1] - tops[0]) / max(1.0, line.size))
    finally:
        document.close()
    # Hanya istilah yang secara dominan dicetak miring di dokumen ini yang
    # dianggap istilah asing; kata Indonesia yang kebetulan miring pada
    # infografis/judul tidak ikut terbawa.
    context.italic_terms = {
        word
        for word, (italic, upright) in word_counts.items()
        if italic >= 2 and italic >= 3 * upright
    }
    return context


def _finding(
    page_number: int,
    section: str,
    evidence: str,
    issue: str,
    suggestion: str,
    guide_ref: str,
    *,
    severity: str = "minor",
    needs_verification: bool = False,
    rule: str,
    bbox: tuple[float, float, float, float] | None = None,
) -> dict:
    return {
        "pdf_page": page_number,
        "section": section,
        "severity": severity,
        "evidence": evidence,
        "issue": issue,
        "suggestion": suggestion,
        "guide_ref": guide_ref,
        "needs_verification": needs_verification,
        "evidence_source": "text",
        "evidence_region": "",
        "confidence": "high" if not needs_verification else "medium",
        "_verified_rule": True,
        "_rule": rule,
        "_bbox": bbox,
    }


def _row_neighbours(lines: list[Line], line: Line, tolerance: float = 2.0) -> list[Line]:
    return [
        other
        for other in lines
        if other is not line and abs(other.cy - line.cy) <= tolerance
    ]


def _is_numeric_cell(text: str) -> bool:
    compact = text.replace(" ", "")
    return bool(_CELL_VALUE_RE.match(compact))


def _rule_table_dash(page_number: int, lines: list[Line]) -> list[dict]:
    findings = []
    for line in lines:
        if not _DASH_ONLY_RE.match(line.text):
            continue
        row = _row_neighbours(lines, line)
        numeric = [
            other
            for other in row
            if _is_numeric_cell(other.text) or _DASH_ONLY_RE.match(other.text)
        ]
        if len(numeric) < 2:
            continue
        cells = [other for other in row if not _DASH_ONLY_RE.match(other.text)]
        leftmost = min(cells, key=lambda other: other.bbox[0]) if cells else None
        label = leftmost.text if leftmost and leftmost.bbox[0] < line.bbox[0] else ""
        dash = line.text
        multi = len(dash) > 1
        findings.append(
            _finding(
                page_number,
                "Isi Tabel",
                f"Sel tabel pada baris '{label}' berisi '{dash}'.",
                (
                    f"Sel bernilai nol/tidak ada ditulis '{dash}' (beberapa tanda hubung); simbol baku BPS hanya satu en dash (–)."
                    if multi
                    else "Sel bernilai nol/tidak ada memakai tanda hubung (-), padahal simbol baku BPS adalah tanda pisah en dash (–)."
                ),
                f"Ganti '{dash}' pada sel tersebut dengan satu en dash '–'.",
                f"{PEDOMAN} (PDF 109, Isi Tabel butir g: Tidak ada atau nol: –)",
                rule="table_dash",
                bbox=line.bbox,
            )
        )
    return findings


def _rule_mark_spacing(page_number: int, lines: list[Line]) -> list[dict]:
    findings = []
    for line in lines:
        spans = line.spans
        for index, span in enumerate(spans):
            mark = span.text.strip()
            if not _MARK_RE.match(mark) or index == 0:
                continue
            base_index = index - 1
            spacer = False
            while base_index >= 0 and not spans[base_index].text.strip():
                spacer = True
                base_index -= 1
            if base_index < 0:
                continue
            base = spans[base_index]
            if not re.search(r"\d$", base.text.strip()):
                continue
            small = span.size < base.size * 0.8 or span.superscript
            if not small:
                continue
            gap = span.bbox[0] - base.bbox[2]
            if not spacer and gap <= max(0.8, base.size * 0.12):
                continue
            number = base.text.strip().split()[-1]
            findings.append(
                _finding(
                    page_number,
                    "Isi Tabel",
                    f"Tertulis '{number} {mark}'.",
                    f"Tanda '{mark}' (superscript) terpisah spasi dari angkanya.",
                    f"Tempelkan tanda '{mark}' pada angka tanpa spasi: '{number}{mark}'.",
                    f"{PEDOMAN} (PDF 110, simbol angka diperbaiki/sementara)",
                    rule="mark_spacing",
                    bbox=line.bbox,
                )
            )
    # The mark may also be extracted as its own tiny line next to the number.
    for line in lines:
        mark = line.text.strip()
        if not _MARK_RE.match(mark) or len(line.spans) != 1:
            continue
        for base in lines:
            if base is line or not re.search(r"\d$", base.text):
                continue
            overlap = min(base.bbox[3], line.bbox[3]) - max(base.bbox[1], line.bbox[1])
            gap = line.bbox[0] - base.bbox[2]
            if overlap <= 0 or not 0 <= gap <= 8 or line.size >= base.size * 0.8:
                continue
            if gap <= max(0.8, base.size * 0.12):
                break
            number = base.text.split()[-1]
            findings.append(
                _finding(
                    page_number,
                    "Isi Tabel",
                    f"Tertulis '{number} {mark}'.",
                    f"Tanda '{mark}' (superscript) terpisah spasi dari angkanya.",
                    f"Tempelkan tanda '{mark}' pada angka tanpa spasi: '{number}{mark}'.",
                    f"{PEDOMAN} (PDF 110, simbol angka diperbaiki/sementara)",
                    rule="mark_spacing",
                    bbox=base.bbox,
                )
            )
            break
    return findings


def _rule_standard_symbol_notes(
    page_number: int, lines: list[Line], context: StyleContext
) -> list[dict]:
    findings = []
    for line in lines:
        text = re.sub(r"\s+", " ", line.text)
        match = _STANDARD_SYMBOL_NOTE_RE.search(text)
        if not match or len(text) > 90:
            continue
        verified = context.has_general_notes
        findings.append(
            _finding(
                page_number,
                "Catatan",
                f"Tertulis '{text}'.",
                (
                    f"Catatan menjelaskan simbol baku BPS '{match.group(1)}' yang sudah "
                    "dijelaskan pada halaman Penjelasan Umum."
                ),
                (
                    "Hapus catatan ini; simbol baku cukup dijelaskan sekali di Penjelasan Umum"
                    + ("." if verified else " (pastikan Penjelasan Umum publikasi memuatnya).")
                ),
                f"{PEDOMAN} (PDF 109 butir b dan PDF 111 butir c, catatan yang sama dinyatakan di penjelasan umum)",
                needs_verification=not verified,
                rule="standard_symbol_note",
                bbox=line.bbox,
            )
        )
    return findings


def _rule_tilde_percent(page_number: int, lines: list[Line]) -> list[dict]:
    findings = []
    for line in lines:
        for match in _TILDE_PERCENT_RE.finditer(line.text):
            findings.append(
                _finding(
                    page_number,
                    "Angka di Luar Tabel",
                    f"Tertulis '{match.group(0)}'.",
                    "Simbol '~0' hanya untuk sel tabel; di luar tabel angka ditulis lengkap.",
                    "Ganti menjadi '0,00%' (tanpa tanda minus bila arah sudah ditunjukkan panah).",
                    f"{PEDOMAN} (PDF 109, simbol ~0 untuk isi sel tabel)",
                    rule="tilde_percent",
                    bbox=line.bbox,
                )
            )
    return findings


def _rule_foreign_italic(
    page_number: int, lines: list[Line], context: StyleContext
) -> list[dict]:
    findings = []
    seen: set[str] = set()
    for line in lines:
        for span in line.spans:
            if span.italic or span.size < 6:
                continue
            for word in _words(span.text):
                lowered = word.casefold()
                if lowered in _INDONESIAN_HOMOGRAPHS or lowered in seen:
                    continue
                known = lowered in _FOREIGN_TERMS or lowered in context.italic_terms
                if not known or len(lowered) < 4:
                    continue
                # Skip words embedded in a longer foreign phrase that is
                # entirely upright on purpose (e.g. proper names in caps).
                if word.isupper() and len(word) > 3:
                    continue
                # Kode periode baku di kepala tabel (M-to-M, Y-on-Y, C-to-C)
                # tidak pernah ditandai reviewer.
                if re.fullmatch(r"[A-Za-z]-(?:to|on)-[A-Za-z]", word):
                    continue
                seen.add(lowered)
                findings.append(
                    _finding(
                        page_number,
                        "Istilah Asing",
                        f"Tertulis '{word}' dengan huruf tegak.",
                        f"Istilah asing '{word}' belum dicetak miring.",
                        f"Cetak miring (italic) kata '{word}'.",
                        f"{PEDOMAN} (PDF 116, narasi mengikuti aturan huruf miring)",
                        rule="foreign_italic",
                        bbox=span.bbox,
                    )
                )
    return findings


def _rule_title_case(page_number: int, lines: list[Line]) -> list[dict]:
    findings = []
    used: set[int] = set()
    for line in lines:
        if id(line) in used or not _is_caption_start(lines, line):
            continue
        if line.text.startswith("Lanjutan"):
            continue
        group = _title_lines(lines, line)
        used.update(id(item) for item in group)
        title = " ".join(item.text for item in sorted(group, key=lambda item: (item.bbox[1], item.bbox[0])))
        body = _TITLE_START_RE.sub("", title, count=1)
        body_no_paren = re.sub(r"\([^)]*(?:\)|$)", " ", body)
        italic_words = {
            word.casefold()
            for item in group
            for span in item.spans
            if span.italic
            for word in _words(span.text)
        }
        for word in _words(body_no_paren):
            lowered = word.casefold()
            if (
                not word[0].islower()
                or lowered in _TITLE_LOWER_WORDS
                or lowered in italic_words
                or "-" in word
                or len(word) < 3
            ):
                continue
            corrected = word[0].upper() + word[1:]
            findings.append(
                _finding(
                    page_number,
                    "Judul Tabel/Gambar",
                    f"Tertulis '{word}' pada judul '{title[:120]}'.",
                    f"Kata '{word}' pada judul belum diawali huruf kapital (Capitalize Each Word).",
                    f"Ubah '{word}' menjadi '{corrected}'.",
                    f"{PEDOMAN} (PDF 105, Judul Tabel butir e)",
                    rule="title_case",
                    bbox=line.bbox,
                )
            )
    return findings


def _rule_caps_heading(page_number: int, lines: list[Line]) -> list[dict]:
    """A heading written in capitals with one line/word left in mixed case."""
    findings = []
    by_block: dict[int, list[Line]] = {}
    for line in lines:
        by_block.setdefault(line.block, []).append(line)
    for block_lines in by_block.values():
        block_lines.sort(key=lambda line: line.bbox[1])
        if len(block_lines) < 2:
            continue
        size = block_lines[0].size
        if any(abs(line.size - size) > 0.6 for line in block_lines) or size < 11:
            continue
        words = [word for line in block_lines for word in _words(line.text) if len(word) > 1]
        if len(words) < 4:
            continue
        upper = [word for word in words if word.isupper()]
        mixed = [word for word in words if not word.isupper() and word[0].isupper()]
        if len(upper) < 3 or len(upper) / len(words) < 0.7 or not mixed:
            continue
        for word in mixed:
            findings.append(
                _finding(
                    page_number,
                    "Judul",
                    f"Tertulis '{word}' pada judul berhuruf kapital semua.",
                    "Judul ditulis dengan huruf kapital semua, tetapi satu kata tidak.",
                    f"Ubah '{word}' menjadi '{word.upper()}' agar seragam.",
                    f"{PEDOMAN} (PDF 73, judul UPPERCASE atau Capitalize Each Word secara konsisten)",
                    rule="caps_heading",
                    bbox=block_lines[0].bbox,
                )
            )
    return findings


def _numeric_lines(lines: list[Line]) -> list[Line]:
    return [line for line in lines if _is_numeric_cell(line.text)]


def _rule_top_align(page_number: int, lines: list[Line]) -> list[dict]:
    findings = []
    numeric = [line for line in _numeric_lines(lines) if not re.fullmatch(r"(?:19|20)\d{2}\*{0,3}", line.text)]
    if len(numeric) < 6:
        return findings
    textual = [
        line
        for line in lines
        if re.search(r"[A-Za-z]{2,}", line.text) and not _TITLE_START_RE.match(line.text)
    ]
    # (a) Multi-line stub label whose values are not aligned to its first line.
    labels: list[list[Line]] = []
    for line in sorted(textual, key=lambda line: (round(line.bbox[0]), line.bbox[1])):
        if (
            labels
            and abs(labels[-1][-1].bbox[0] - line.bbox[0]) <= 3
            and 0 < line.bbox[1] - labels[-1][-1].bbox[1] <= labels[-1][-1].height * 1.35
            and abs(line.size - labels[-1][-1].size) < 0.6
        ):
            labels[-1].append(line)
        else:
            labels.append([line])
    for label in labels:
        if len(label) < 2:
            continue
        top, bottom = label[0], label[-1]
        right_edge = max(item.bbox[2] for item in label)
        values = [
            line
            for line in numeric
            if line.bbox[0] > right_edge
            and top.bbox[1] - 1 <= line.cy <= bottom.bbox[3] + 1
        ]
        if len(values) < 2:
            continue
        centres = sorted({round(line.cy) for line in values})
        if centres[-1] - centres[0] > 2:
            continue
        offset = values[0].cy - top.cy
        if offset <= top.height * 0.3:
            continue
        label_text = " ".join(item.text for item in label)
        findings.append(
            _finding(
                page_number,
                "Tata Letak Tabel",
                f"Baris '{label_text[:80]}' dengan angka '{values[0].text}'.",
                "Angka pada baris ini tidak sejajar (top align) dengan baris pertama label stub yang terdiri atas beberapa baris.",
                "Atur perataan vertikal sel menjadi rata atas (top align) agar angka sejajar dengan baris pertama label.",
                REVIEWER_PATTERN,
                rule="top_align_values",
                bbox=values[0].bbox,
            )
        )
    # (b) Merged stub cell (e.g. a year) centred against several rows.
    for line in lines:
        if not re.fullmatch(r"(?:19|20)\d{2}\*{0,3}", line.text.strip()):
            continue
        neighbours = [
            other
            for other in textual
            if other.bbox[0] > line.bbox[2]
            and other.bbox[0] - line.bbox[2] < 120
            and abs(other.cy - line.cy) < 120
        ]
        # The neighbouring labels must form one left-aligned column.
        if len(neighbours) < 4:
            continue
        column_x = statistics.median(other.bbox[0] for other in neighbours)
        column = [other for other in neighbours if abs(other.bbox[0] - column_x) <= 3]
        above = [other for other in column if other.cy < line.cy - 3]
        below = [other for other in column if other.cy > line.cy + 3]
        same = [other for other in column if abs(other.cy - line.cy) <= 3]
        if not above or not below:
            continue
        if same:
            # Label sejajar dengan sebuah baris: masih salah bila baris itu
            # bukan baris pertama kelompoknya (mis. '2026*' di tengah
            # Januari–Mei). Baris tepat di atasnya harus berjarak normal.
            nearest_above = max(above, key=lambda other: other.cy)
            row_pitch = statistics.median(
                sorted(b.cy - a.cy for a, b in zip(sorted(column, key=lambda o: o.cy), sorted(column, key=lambda o: o.cy)[1:]))
            ) if len(column) > 1 else line.height
            if same[0].cy - nearest_above.cy > row_pitch * 1.5:
                continue
        # Walk upward through the evenly spaced column to the group's first row.
        above.sort(key=lambda other: other.cy, reverse=True)
        pitches = sorted(
            b.cy - a.cy for a, b in zip(sorted(column, key=lambda o: o.cy), sorted(column, key=lambda o: o.cy)[1:])
        )
        pitch = statistics.median(pitches) if pitches else line.height
        first = above[0]
        for other in above[1:]:
            if first.cy - other.cy > pitch * 1.5:
                break
            first = other
        group_below = [other for other in below if other.cy - line.cy <= (line.cy - first.cy) + pitch * 1.5]
        if not group_below:
            continue
        # Only data rows: a year label beside header rows (Jan'26, thd ...)
        # is a column heading, not a merged stub cell.
        first_row_values = [
            other for other in _row_neighbours(lines, first) if _is_numeric_cell(other.text)
        ]
        if len(first_row_values) < 2:
            continue
        findings.append(
            _finding(
                page_number,
                "Tata Letak Tabel",
                f"Label '{line.text.strip()}' berada di tengah rentang baris '{first.text}' dan seterusnya.",
                f"Label sel gabungan '{line.text.strip()}' diletakkan di tengah secara vertikal, tidak sejajar dengan baris pertamanya.",
                f"Atur sel '{line.text.strip()}' menjadi rata atas (top align) agar sejajar dengan baris '{first.text}'.",
                REVIEWER_PATTERN,
                rule="top_align_merged",
                bbox=line.bbox,
            )
        )
    return findings


def _rule_title_spacing(
    page_number: int, page, lines: list[Line], context: StyleContext
) -> list[dict]:
    findings = []
    if not any(_TITLE_START_RE.match(line.text) for line in lines):
        return findings
    fills: list[fitz.Rect] = []
    if any(re.match(r"^(?:Lanjutan\s+)?Tabel\s+\d", line.text) for line in lines):
        try:
            # get_cdrawings is ~10x faster than get_drawings on map pages.
            drawings = page.get_cdrawings()
        except Exception:
            drawings = []
        for drawing in drawings:
            if drawing.get("fill") is None:
                continue
            rect = fitz.Rect(drawing.get("rect"))
            if rect.width > 100:
                fills.append(rect)
    used: set[int] = set()
    typical_pitch = context.typical_title_pitch
    for line in lines:
        if id(line) in used or not _is_caption_start(lines, line):
            continue
        group = sorted(_title_lines(lines, line), key=lambda item: item.bbox[1])
        used.update(id(item) for item in group)
        bottom = max(item.bbox[3] for item in group)
        title_text = " ".join(item.text for item in group)
        below = [
            rect
            for rect in fills
            if rect.y0 >= bottom - 3 and rect.x0 < line.bbox[2] and rect.x1 > line.bbox[0]
        ]
        if below:
            gap = min(rect.y0 for rect in below) - bottom
            if gap < 3.0:
                findings.append(
                    _finding(
                        page_number,
                        "Tata Letak Tabel",
                        f"Judul '{title_text[:90]}' menempel pada tabel di bawahnya.",
                        f"Tidak ada jarak antara judul {_TITLE_START_RE.match(title_text).group(0)} dan badan tabelnya.",
                        "Beri jarak (spasi) antara judul tabel dan tabelnya, seragam dengan tabel lain.",
                        REVIEWER_PATTERN,
                        rule="title_table_gap",
                        bbox=line.bbox,
                    )
                )
        tops = sorted({round(item.bbox[1], 1) for item in group})
        if typical_pitch and len(tops) >= 2 and not line.text.startswith("Lanjutan"):
            ratio = (tops[1] - tops[0]) / max(1.0, line.size)
            if ratio > typical_pitch * 1.25 and ratio - typical_pitch > 0.25:
                findings.append(
                    _finding(
                        page_number,
                        "Judul Tabel/Gambar",
                        f"Judul '{title_text[:90]}' memiliki jarak antarbaris lebih renggang.",
                        f"Jarak antara baris pertama dan kedua judul {_TITLE_START_RE.match(title_text).group(0)} lebih besar daripada judul lain di publikasi ini.",
                        "Perkecil jarak antarbaris judul agar sama dengan judul tabel/gambar lainnya.",
                        REVIEWER_PATTERN,
                        rule="title_line_pitch",
                        bbox=line.bbox,
                    )
                )
    return findings


def _rule_header_repeats_title(page_number: int, lines: list[Line]) -> list[dict]:
    findings = []
    for line in lines:
        if not re.match(r"^Tabel\s+\d", line.text):
            continue
        group = _title_lines(lines, line)
        title = " ".join(item.text for item in group)
        title_key = re.sub(r"[^a-z0-9]+", " ", _TITLE_START_RE.sub("", title).casefold()).strip()
        bottom = max(item.bbox[3] for item in group)
        below = [o for o in lines if o not in group and 0 < o.bbox[1] - bottom <= 45]
        left_edge = min((o.bbox[0] for o in below), default=0.0)
        for other in below:
            # The stub (first) column header names the row dimension
            # (Negara/Wilayah, Provinsi): that is expected, not a repeat.
            if other.bbox[0] - left_edge < 15:
                continue
            key = re.sub(r"[^a-z0-9]+", " ", other.text.casefold()).strip()
            if len(key) >= 15 and len(key.split()) >= 3 and key in title_key:
                # Contrasting sibling columns ("Provinsi Asal Barang" vs
                # "Provinsi Lain") are informative even if one echoes the title.
                siblings = [
                    o for o in _row_neighbours(below, other)
                    if not _is_numeric_cell(o.text) and len(o.text) > 2
                ]
                if any(
                    re.sub(r"[^a-z0-9]+", " ", o.text.casefold()).strip() not in title_key
                    for o in siblings
                ):
                    continue
                findings.append(
                    _finding(
                        page_number,
                        "Judul Kolom",
                        f"Judul kolom '{other.text}' mengulang judul tabel.",
                        f"Judul kolom '{other.text}' hanya mengulang judul tabel sehingga tidak menambah informasi.",
                        f"Hapus judul kolom '{other.text}' (beserta garis di bawahnya bila ada).",
                        REVIEWER_PATTERN,
                        rule="header_repeats_title",
                        bbox=other.bbox,
                    )
                )
    return findings


_MONTH_ABBR = r"(?:Jan|Feb|Mar|Apr|Mei|Jun|Jul|Agu|Agt|Ags|Sep|Okt|Nov|Des)[a-z]*"
_MONTH_RANGE_HYPHEN_RE = re.compile(
    rf"\b({_MONTH_ABBR})(\s?[-‐‑]\s?)({_MONTH_ABBR})\b(?:\s?[’']?\d{{2,4}})?"
)
_ACRONYMS = {
    "Fob": "FOB",
    "Cif": "CIF",
    "Ihk": "IHK",
    "Ihp": "IHP",
    "Pdb": "PDB",
    "Pdrb": "PDRB",
    "Ntp": "NTP",
    "Brs": "BRS",
    "Bbm": "BBM",
    "Lbdse": "LBDSE",
    "Ksa": "KSA",
    "Hs": "HS",
}
_ACRONYM_RE = re.compile(r"\b(" + "|".join(_ACRONYMS) + r")\b")
_CURRENCY_TYPO_RE = re.compile(r"(?<![A-Za-z])U\$\s?\d")


def _rule_month_range(page_number: int, lines: list[Line]) -> list[dict]:
    findings = []
    for line in lines:
        for match in _MONTH_RANGE_HYPHEN_RE.finditer(line.text):
            first, _sep, second = match.group(1), match.group(2), match.group(3)
            if first.casefold() == second.casefold():
                continue
            findings.append(
                _finding(
                    page_number,
                    "Rentang Waktu",
                    f"Tertulis '{match.group(0).strip()}'.",
                    "Rentang bulan ditulis dengan tanda hubung (-); rentang waktu memakai en dash (–).",
                    f"Ubah '{first}{_sep}{second}' menjadi '{first}–{second}'.",
                    f"{PEDOMAN} (PDF 74 dan 105 f, rentang memakai en dash)",
                    rule="month_range",
                    bbox=line.bbox,
                )
            )
    return findings


def _rule_acronym_case(page_number: int, lines: list[Line]) -> list[dict]:
    findings = []
    seen: set[str] = set()
    for line in lines:
        for match in _ACRONYM_RE.finditer(line.text):
            word = match.group(1)
            if word in seen:
                continue
            seen.add(word)
            findings.append(
                _finding(
                    page_number,
                    "Singkatan",
                    f"Tertulis '{line.text.strip()[:80]}'.",
                    f"Singkatan '{word}' ditulis huruf kecil sebagian; singkatan resmi ditulis kapital semua.",
                    f"Ubah '{word}' menjadi '{_ACRONYMS[word]}'.",
                    f"{REVIEWER_PATTERN}; EYD: singkatan resmi ditulis kapital",
                    rule="acronym_case",
                    bbox=line.bbox,
                )
            )
    return findings


def _rule_currency_typo(page_number: int, lines: list[Line]) -> list[dict]:
    findings = []
    for line in lines:
        match = _CURRENCY_TYPO_RE.search(line.text)
        if not match:
            continue
        start = match.start()
        snippet = line.text[start : start + 20].split(" ")
        quote = " ".join(snippet[:2]).strip()
        findings.append(
            _finding(
                page_number,
                "Satuan",
                f"Tertulis '{quote}'.",
                "Simbol mata uang dolar Amerika salah tulis 'U$'.",
                f"Ubah '{quote}' menjadi '{quote.replace('U$', 'US$', 1)}'.",
                f"{REVIEWER_PATTERN}; simbol mata uang US$",
                rule="currency_typo",
                bbox=line.bbox,
            )
        )
    return findings


def _rule_stray_dot(page_number: int, lines: list[Line]) -> list[dict]:
    findings = []
    for line in lines:
        if line.text not in {".", ","}:
            continue
        row = _row_neighbours(lines, line, tolerance=1.0)
        if row:
            continue
        findings.append(
            _finding(
                page_number,
                "Tata Letak",
                f"Ada tanda '{line.text}' berdiri sendiri di luar teks/tabel.",
                "Tanda baca tunggal tanpa kalimat terlihat sebagai sisa ketikan.",
                f"Hapus tanda '{line.text}' tersebut.",
                f"{REVIEWER_PATTERN}; kerapian tata letak",
                rule="stray_dot",
                bbox=line.bbox,
            )
        )
    return findings


_TOTAL_LABEL_RE = re.compile(r"^(?:Total|Jumlah)\b|^Indonesia$")


def _luminance(rgb: tuple[float, ...]) -> float:
    r, g, b = (list(rgb) + [0, 0, 0])[:3]
    return 0.299 * r + 0.587 * g + 0.114 * b


def _total_rows(page, page_number: int, lines: list[Line]) -> list[tuple]:
    labels = [line for line in lines if _TOTAL_LABEL_RE.match(line.text)]
    if not labels:
        return []
    try:
        fills = [
            (fitz.Rect(item["rect"]), tuple(round(v, 2) for v in item["fill"]))
            for item in page.get_cdrawings()
            if item.get("fill") and item.get("rect") and len(item["fill"]) >= 3
        ]
    except Exception:
        return []
    rows = []
    width = page.rect.width
    for line in labels:
        centre = fitz.Point((line.bbox[0] + line.bbox[2]) / 2, line.cy)
        under = [fill for rect, fill in fills if rect.contains(centre) and rect.width < width * 0.98]
        if not under:
            continue
        rows.append((page_number, line.text, line.bbox, under[-1], line.spans[0].color))
    return rows


def _rule_total_row_style(page_number: int, context: StyleContext) -> list[dict]:
    """Baris total yang warnanya berbeda dari baris total lain di dokumen."""
    strong = [row for row in context.total_rows if _luminance(row[3]) < 0.85]
    if len(strong) < 3:
        return []
    # Konvensi publikasi: latar gelap dengan huruf putih. Bila gaya itu ada
    # (>= 2 baris), dialah acuan walau bukan mayoritas di bab ini.
    white_rows = [row for row in strong if row[4] == 0xFFFFFF]
    pool = white_rows if len(white_rows) >= 2 else strong
    counts: dict[tuple, int] = {}
    for row in pool:
        counts[(row[3], row[4])] = counts.get((row[3], row[4]), 0) + 1
    (ref_fill, ref_color), ref_count = max(counts.items(), key=lambda item: item[1])
    if ref_count < 2:
        return []
    white = ref_color == 0xFFFFFF
    findings = []
    for row in strong:
        page, label, bbox, fill, color = row
        if page != page_number or (fill, color) == (ref_fill, ref_color):
            continue
        parts = []
        if fill != ref_fill:
            parts.append("warna latar")
        if color != ref_color:
            parts.append("warna huruf")
        target = "putih" if white else "seperti baris total lain"
        findings.append(
            _finding(
                page_number,
                "Tata Letak Tabel",
                f"Baris '{label[:60]}' memakai {' dan '.join(parts)} yang berbeda dari baris total lain.",
                f"{' dan '.join(parts).capitalize()} baris total ini tidak sama dengan baris total lain di dokumen.",
                f"Samakan dengan baris total lain (latar seragam, huruf {target}).",
                REVIEWER_PATTERN,
                rule="total_row_style",
                bbox=bbox,
            )
        )
    return findings


_SUPERSCRIPT_CHARS = "¹²³⁴⁵⁶⁷⁸⁹⁰"


def _rule_footnote_mark(page_number: int, lines: list[Line]) -> list[dict]:
    """Catatan memakai karakter '¹' padahal tanda di tabel berformat superscript."""
    formatted = any(
        span.superscript and span.text.strip().isdigit()
        for line in lines
        for span in line.spans
    )
    if not formatted:
        return []
    findings = []
    for line in lines:
        if not re.match(r"^(?:Catatan|Keterangan)", line.text):
            continue
        match = re.search(f"[{_SUPERSCRIPT_CHARS}]", line.text)
        if not match:
            continue
        findings.append(
            _finding(
                page_number,
                "Catatan Tabel",
                f"Tertulis '{line.text[:60].strip()}'.",
                f"Tanda catatan '{match.group(0)}' memakai karakter khusus, berbeda dengan tanda superscript pada isi tabel.",
                f"Ganti '{match.group(0)}' dengan angka berformat superscript seperti di tabel.",
                REVIEWER_PATTERN,
                rule="footnote_mark",
                bbox=line.bbox,
            )
        )
    return findings


def _rule_note_font_small(page_number: int, lines: list[Line]) -> list[dict]:
    findings = []
    for line in lines:
        if not re.match(r"^(?:Catatan|Sumber)\s*:", line.text):
            continue
        if 0 < line.size < 5:
            findings.append(
                _finding(
                    page_number,
                    "Catatan Tabel",
                    f"Tertulis '{line.text[:60].strip()}' dengan ukuran huruf {line.size:.0f} pt.",
                    "Huruf catatan/sumber terlalu kecil sehingga sulit dibaca.",
                    "Perbesar ukuran huruf catatan/sumber agar mudah dibaca (sekitar 6–7 pt seperti halaman lain).",
                    f"{PEDOMAN} (PDF 111, catatan dan sumber harus terbaca)",
                    rule="note_font_small",
                    bbox=line.bbox,
                )
            )
    return findings


def _rule_decimal_consistency(page_number: int, lines: list[Line]) -> list[dict]:
    """Angka dalam satu kolom tabel dengan jumlah desimal berbeda."""
    if not any(re.match(r"^Tabel\s+\d", line.text) for line in lines):
        return []
    columns: dict[int, list[tuple[int, str, Line]]] = {}
    for line in lines:
        text = "".join(span.text for span in line.spans if not span.superscript).replace(" ", "")
        if not re.fullmatch(r"[-−–]?\d{1,3}(?:\.\d{3})*,\d+", text):
            continue
        key = round(line.bbox[2] / 4)
        columns.setdefault(key, []).append((len(text.split(",")[1]), text, line))
    findings = []
    for cells in columns.values():
        if len(cells) < 5:
            continue
        counts: dict[int, int] = {}
        for places, _text, _line in cells:
            counts[places] = counts.get(places, 0) + 1
        majority, count = max(counts.items(), key=lambda item: item[1])
        if count < 0.8 * len(cells):
            continue
        for places, text, line in cells:
            if places == majority:
                continue
            findings.append(
                _finding(
                    page_number,
                    "Isi Tabel",
                    f"Tertulis '{text}'.",
                    f"Angka '{text}' memakai {places} desimal, sedangkan angka lain di kolom yang sama memakai {majority} desimal.",
                    f"Samakan jumlah desimal menjadi {majority} angka di belakang koma.",
                    REVIEWER_PATTERN,
                    rule="decimal_consistency",
                    bbox=line.bbox,
                )
            )
    return findings


def _rule_taiwan_flag(page_number: int, page, lines: list[Line]) -> list[dict]:
    """Reviewer: bendera Taiwan tidak ditampilkan (cukup nama wilayahnya)."""
    labels = [line for line in lines if re.match(r"^Taiwan\b", line.text)]
    if not labels:
        return []
    try:
        images = [fitz.Rect(item["bbox"]) for item in page.get_image_info()]
    except Exception:
        return []
    findings = []
    for line in labels:
        x0, y0, _x1, y1 = line.bbox
        near = [
            rect for rect in images
            if rect.x0 < x0 - 5 and rect.x1 <= x0 + 6 and x0 - rect.x1 < 25
            and rect.y0 - 4 <= y0 <= rect.y1 + 4
            and rect.width < 80 and rect.height < 50
        ]
        if near:
            findings.append(
                _finding(
                    page_number,
                    "Grafis/Infografis",
                    f"Ada gambar bendera di samping tulisan '{line.text[:40]}'.",
                    "Bendera Taiwan tidak ditampilkan pada publikasi; reviewer meminta bendera ini dihapus.",
                    "Hapus bendera Taiwan dan biarkan nama wilayahnya saja.",
                    REVIEWER_PATTERN,
                    rule="taiwan_flag",
                    bbox=line.bbox,
                )
            )
    return findings


def _font_family(font: str) -> str:
    name = font.lstrip("*")
    name = re.sub(r"^[A-Z]{6}\+", "", name)  # subset prefix
    return re.split(r"[-,]", name)[0] or name


def _in_margin(page, line: "Line") -> bool:
    height = page.rect.height
    return line.bbox[1] < height * 0.07 or line.bbox[3] > height * 0.93


def _count_body_fonts(page, lines: list["Line"], counts: dict[str, int]) -> None:
    for line in lines:
        if _in_margin(page, line):
            continue
        for span in line.spans:
            size = len(span.text.strip())
            if size:
                family = _font_family(span.font)
                counts[family] = counts.get(family, 0) + size


def _table_zones(lines: list["Line"]) -> list[tuple[float, float]]:
    """Vertical ranges from each 'Tabel n' title to its Catatan/Sumber or next title."""
    titles = sorted(
        (line for line in lines if re.match(r"^(?:Lanjutan\s+)?Tabel\s+\d", line.text)),
        key=lambda line: line.bbox[1],
    )
    stops = sorted(
        line.bbox[1]
        for line in lines
        if re.match(r"^(?:Catatan|Sumber|Gambar\s+\d|Tabel\s+\d)", line.text)
    )
    zones = []
    for title in titles:
        end = next((y for y in stops if y > title.bbox[3] + 2), 10_000.0)
        zones.append((title.bbox[1], end))
    return zones


def _table_zone_fonts(page, lines: list["Line"]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for top, bottom in _table_zones(lines):
        for line in lines:
            if top <= line.bbox[1] < bottom and not _in_margin(page, line):
                for span in line.spans:
                    size = len(span.text.strip())
                    if size:
                        family = _font_family(span.font)
                        counts[family] = counts.get(family, 0) + size
    return counts


_MONTH_RANGE_LABEL_RE = re.compile(
    r"^(?:Jan|Januari)\s?[-‐‑–]\s?(?:Des|Desember|Feb|Februari|Mar|Maret|Apr|April|Mei|Jun|Juni|Jul|Juli|Agu|Agustus|Sep|September|Okt|Oktober|Nov|November)\w*$"
)
_STUB_LABEL_RE = re.compile(
    r"^(?:Januari|Februari|Maret|April|Mei|Juni|Juli|Agustus|September|Oktober|November|Desember|Triwulan\s+[IV]+)$"
)


def _ink(page, bbox) -> float:
    try:
        pixmap = page.get_pixmap(
            matrix=fitz.Matrix(4, 4), clip=fitz.Rect(bbox), alpha=False,
            annots=False, colorspace=fitz.csGRAY,
        )
    except Exception:
        return 0.0
    samples = pixmap.samples
    if not samples:
        return 0.0
    return sum(1 for value in samples if value < 110) / len(samples)


def _summary_rows(page, page_number: int, lines: list["Line"]) -> list[tuple]:
    """Ketebalan huruf diukur dari kepadatan tinta karena font variabel
    (mis. Acumin Variable Concept) tidak menyimpan informasi tebal."""
    summaries = [line for line in lines if _MONTH_RANGE_LABEL_RE.match(line.text)]
    if not summaries:
        return []
    rows = []
    for line in summaries:
        values = [o for o in _row_neighbours(lines, line) if _is_numeric_cell(o.text)]
        if len(values) < 2:
            continue  # header cell, not a data row
        stubs = [
            other for other in lines
            if _STUB_LABEL_RE.match(other.text) and abs(other.bbox[0] - line.bbox[0]) < 6
        ]
        if not stubs:
            continue
        reference = statistics.median(_ink(page, other.bbox) for other in stubs[:6])
        own = _ink(page, line.bbox)
        if reference <= 0.02 or own <= 0.02:
            continue  # light text on a dark fill: ink is not comparable
        rows.append((page_number, line.text, line.bbox, own / reference))
    return rows


def _rule_summary_row_bold(page_number: int, context: "StyleContext") -> list[dict]:
    rows = context.summary_rows
    if not any(ratio >= 1.3 for *_rest, ratio in rows):
        return []  # document never bolds these rows: no convention to enforce
    findings = []
    for page, label, bbox, ratio in rows:
        if page != page_number or ratio >= 1.3:
            continue
        findings.append(
            _finding(
                page_number,
                "Tata Letak Tabel",
                f"Baris '{label}' tidak dicetak tebal.",
                f"Baris ringkasan '{label}' dicetak biasa, padahal baris ringkasan sejenis di dokumen ini dicetak tebal.",
                f"Cetak tebal (bold) baris '{label}' seperti baris ringkasan lainnya.",
                REVIEWER_PATTERN,
                rule="summary_row_bold",
                bbox=bbox,
            )
        )
    return findings


def _dominant_fonts(counts: dict[str, int]) -> set[str]:
    total = sum(counts.values()) or 1
    return {name for name, value in counts.items() if value >= 0.1 * total}


def _rule_table_font(page_number: int, context: "StyleContext") -> list[dict]:
    counts = context.table_fonts.get(page_number)
    if not counts:
        return []
    dominant = _dominant_fonts(context.body_fonts)
    odd = {name: value for name, value in counts.items() if name not in dominant and value >= 40}
    if not odd or not dominant:
        return []
    main = ", ".join(sorted(dominant))
    findings = []
    for name in odd:
        findings.append(
            _finding(
                page_number,
                "Font",
                f"Sebagian isi tabel memakai font '{name}'.",
                f"Font '{name}' berbeda dengan font utama dokumen ({main}).",
                f"Samakan font isi tabel dengan font utama ({main}).",
                REVIEWER_PATTERN,
                rule="table_font",
            )
        )
    return findings


def _rule_house_font(page_number: int, context: "StyleContext", house_fonts: set[str]) -> list[dict]:
    if page_number != 1 or not house_fonts or sum(context.body_fonts.values()) < 2000:
        return []
    main = max(context.body_fonts.items(), key=lambda item: item[1])[0]
    if any(main.casefold().startswith(font.casefold()) for font in house_fonts):
        return []
    expected = ", ".join(sorted(house_fonts))
    return [
        _finding(
            1,
            "Font",
            f"Font utama dokumen ini '{main}'.",
            f"Font utama bab ini berbeda dengan font bab lain ({expected}).",
            f"Samakan font dengan bab lain ({expected}).",
            REVIEWER_PATTERN,
            rule="house_font",
        )
    ]


# ---------- Aturan dari Lampiran 6 Juli (hasil pemantauan manual) ----------
LAMPIRAN = "Lampiran_6_juli.xlsx (pola temuan pemantauan)"

_COLON_SPACE_RE = re.compile(r"^(Katalog|Catalogue|Sumber|Source|Catatan|Note|ISSN|ISBN|Penerbit)\s+:")
_KATALOG_BPS_RE = re.compile(r"\b(?:No\.?\s*|Nomor\s+)?KATALOG\s+BPS\b|\bKatalog\s+BPS\b|\bNo\.?\s*Katalog\b|\bNO\s+KATALOG\b", re.IGNORECASE)
_ISSN_COLON_RE = re.compile(r"\bISSN\s*:\s*\d{4}")
_DECIMAL_POINT_PCT_RE = re.compile(r"(?<![\d.,])(\d{1,3})\.(\d{1,2})\s?%")
_SUBSECTION_DOT_RE = re.compile(r"^(\d+\.\d+(?:\.\d+)*)\.\s+[A-Z]")
_YONY_RE = re.compile(r"\b([yYmMcC])\s+(on|to)\s+([yYmMcCdD])\b")


def _rule_lampiran_text(page_number: int, lines: list["Line"]) -> list[dict]:
    findings = []
    for line in lines:
        text = line.text
        match = _COLON_SPACE_RE.match(text)
        if match:
            findings.append(_finding(
                page_number, "Tanda Baca", f"Tertulis '{text[:50]}'.",
                f"Ada spasi sebelum titik dua setelah '{match.group(1)}'.",
                f"Hapus spasi sebelum titik dua: '{match.group(1)}:'.",
                LAMPIRAN, rule="colon_space", bbox=line.bbox))
        match = _KATALOG_BPS_RE.search(text)
        if match:
            findings.append(_finding(
                page_number, "Katalog", f"Tertulis '{match.group(0)}'.",
                "Penulisan katalog tidak memakai kata 'BPS' atau 'No.'.",
                "Tulis 'Katalog: <nomor>' (tanpa 'BPS'/'No.').",
                LAMPIRAN, rule="katalog_format", bbox=line.bbox))
        match = _ISSN_COLON_RE.search(text)
        if match:
            findings.append(_finding(
                page_number, "ISSN", f"Tertulis '{match.group(0)}'.",
                "Penulisan ISSN tidak memakai titik dua.",
                "Ubah menjadi '{}'.".format(re.sub(r"\s*:\s*", " ", match.group(0))),
                LAMPIRAN, rule="issn_colon", bbox=line.bbox))
        for match in _DECIMAL_POINT_PCT_RE.finditer(text):
            findings.append(_finding(
                page_number, "Angka", f"Tertulis '{match.group(0)}'.",
                "Desimal ditulis dengan titik; publikasi berbahasa Indonesia memakai koma sebagai pemisah desimal.",
                f"Ubah '{match.group(0)}' menjadi '{match.group(1)},{match.group(2)}%'.",
                LAMPIRAN, rule="decimal_point", bbox=line.bbox))
        match = _SUBSECTION_DOT_RE.match(text)
        if match and line.bold:
            findings.append(_finding(
                page_number, "Judul Subbab", f"Tertulis '{text[:60]}'.",
                "Nomor subbab diakhiri tanda titik.",
                f"Hapus titik di akhir nomor subbab: '{match.group(1)} ...'.",
                LAMPIRAN, rule="subsection_dot", bbox=line.bbox))
        for match in _YONY_RE.finditer(text):
            fixed = f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
            findings.append(_finding(
                page_number, "Istilah", f"Tertulis '{match.group(0)}'.",
                "Istilah periode perbandingan ditulis tanpa tanda hubung.",
                f"Ubah '{match.group(0)}' menjadi '{fixed}'.",
                LAMPIRAN, rule="yony_hyphen", bbox=line.bbox))
    return findings


def _rule_empty_note(page_number: int, lines: list["Line"]) -> list[dict]:
    """'Catatan:' tanpa isi catatan di bawah tabel."""
    findings = []
    for line in lines:
        if not re.fullmatch(r"Catatan\s*:?", line.text):
            continue
        same_row = [o for o in _row_neighbours(lines, line) if o.bbox[0] > line.bbox[2]]
        below = [
            o for o in lines
            if o is not line
            and -line.height * 0.6 < o.bbox[1] - line.bbox[3] < line.height * 1.5
            and abs(o.bbox[0] - line.bbox[0]) < 40
            and o.text.strip()
        ]
        if same_row or below:
            continue
        findings.append(_finding(
            page_number, "Catatan Tabel", "Ada tulisan 'Catatan:' tanpa isi.",
            "Komponen Catatan dicantumkan padahal tidak ada catatan.",
            "Hapus tulisan 'Catatan:' bila tabel tidak memiliki catatan.",
            LAMPIRAN, rule="empty_note", bbox=line.bbox))
    return findings


def _rule_blank_page_number(page_number: int, lines: list["Line"]) -> list[dict]:
    texts = [line.text for line in lines]
    if len(texts) != 1 or not re.fullmatch(r"(?:\d{1,4}|[ivxlcdm]{1,6})", texts[0], re.IGNORECASE):
        return []
    return [_finding(
        page_number, "Nomor Halaman", f"Halaman kosong hanya berisi nomor '{texts[0]}'.",
        "Halaman kosong tidak perlu diberi nomor halaman.",
        "Hapus nomor halaman pada halaman kosong ini.",
        LAMPIRAN, rule="blank_page_number", bbox=lines[0].bbox)]


_TITLE_YEAR_PAIR_RE = re.compile(r"\b((?:19|20)\d{2})\s?[-‐‑–—]\s?((?:19|20)\d{2})\b")
_TITLE_UNIT_RE = re.compile(r"\(([^()]*)\)")
_UNIT_WORDS = {
    "persen", "ribu", "juta", "miliar", "triliun", "ton", "hektare", "ha", "kg",
    "orang", "unit", "rupiah", "jiwa", "rumah", "tangga", "km", "liter", "kuintal",
    "buah", "ekor", "meter", "km2", "jam", "hari", "poin", "kali",
}


def _rule_title_lampiran(page_number: int, lines: list["Line"]) -> list[dict]:
    findings = []
    for line in lines:
        if not re.match(r"^(?:Tabel|Gambar|Grafik|Lampiran)\s+\d", line.text):
            continue
        group = sorted(_title_lines(lines, line), key=lambda item: (item.bbox[1], item.bbox[0]))
        title = " ".join(item.text for item in group)
        for match in _TITLE_YEAR_PAIR_RE.finditer(title):
            first, second = int(match.group(1)), int(match.group(2))
            if second - first == 1:
                findings.append(_finding(
                    page_number, "Judul Tabel/Gambar", f"Tertulis '{match.group(0)}' pada judul.",
                    "Pada judul, rentang yang hanya dua tahun dihubungkan dengan 'dan', bukan tanda pisah.",
                    f"Ubah '{match.group(0)}' menjadi '{first} dan {second}'.",
                    f"{LAMPIRAN}; {PEDOMAN} (PDF 74)", rule="title_two_years", bbox=line.bbox))
        for unit in _TITLE_UNIT_RE.findall(title):
            words = re.findall(r"[A-Za-z]+", unit)
            capital = [w for w in words if w[:1].isupper() and not w.isupper() and w.casefold() in _UNIT_WORDS]
            if capital:
                findings.append(_finding(
                    page_number, "Judul Tabel/Gambar", f"Tertulis '({unit})' pada judul.",
                    "Satuan ditulis dengan huruf kapital; satuan ditulis huruf kecil kecuali nama wilayah, singkatan, atau simbol.",
                    f"Ubah menjadi '({unit.lower()})'.",
                    f"{LAMPIRAN}; {PEDOMAN} (PDF 106 g)", rule="title_unit_case", bbox=line.bbox))
        match = re.search(r",\s*((?:19|20)\d{2}(?:\s?(?:–|-|dan)\s?(?:19|20)\d{2})?)\s*\(([^()]*)\)\s*$", title)
        if match and any(w.casefold() in _UNIT_WORDS for w in re.findall(r"[A-Za-z]+", match.group(2))):
            findings.append(_finding(
                page_number, "Judul Tabel/Gambar", f"Tertulis '{match.group(0).strip(', ')}' pada judul.",
                "Satuan diletakkan setelah tahun; satuan seharusnya sebelum tanda koma dan tahun data.",
                f"Pindahkan '({match.group(2)})' sebelum ', {match.group(1)}'.",
                LAMPIRAN, rule="title_unit_position", bbox=line.bbox))
    return findings


def _rule_cover_bps_position(page_number: int, page, lines: list["Line"]) -> list[dict]:
    if page_number != 1 or len(lines) > 40:
        return []
    height = page.rect.height
    for line in lines:
        if re.search(r"BADAN\s+PUSAT\s+STATISTIK", line.text, re.IGNORECASE) and line.bbox[3] < height * 0.3:
            return [_finding(
                1, "Kover", f"Tulisan '{line.text[:50]}' berada di bagian atas kover.",
                "Logo dan nama BPS penerbit seharusnya berada di bagian bawah kover depan.",
                "Pindahkan logo dan nama BPS ke bagian bawah kover depan.",
                LAMPIRAN, rule="cover_bps_position", bbox=line.bbox)]
    return []


def _printed_number(page, lines: list["Line"]) -> str | None:
    height = page.rect.height
    for line in lines:
        if (line.bbox[1] > height * 0.9 or line.bbox[3] < height * 0.08) and re.fullmatch(
            r"\d{1,4}|[ivxlcdm]{1,7}", line.text, re.IGNORECASE
        ):
            return line.text
    return None


def _rule_page_sequence(page_number: int, context: "StyleContext") -> list[dict]:
    current = context.printed_numbers.get(page_number)
    previous = context.printed_numbers.get(page_number - 1)
    if not (current and previous and current.isdigit() and previous.isdigit()):
        return []
    if int(current) == int(previous) + 1:
        return []
    return [_finding(
        page_number, "Nomor Halaman",
        f"Nomor halaman tercetak '{current}' setelah halaman '{previous}'.",
        "Nomor halaman tidak berurutan.",
        f"Perbaiki nomor halaman menjadi '{int(previous) + 1}' atau periksa halaman yang hilang/berlebih.",
        LAMPIRAN, rule="page_sequence")]


def _rule_blank_after_cover(page_number: int, context: "StyleContext") -> list[dict]:
    if page_number != 2 or context.page_count < 20:
        return []
    cover = context.page_texts.get(1, "")
    second = context.page_texts.get(2, "")
    is_cover = re.search(r"BADAN\s+PUSAT\s+STATISTIK", cover, re.IGNORECASE) and re.search(
        r"Katalog|ISSN|ISBN", cover, re.IGNORECASE
    )
    if not is_cover or len(second.strip()) < 3:
        return []
    return [_finding(
        2, "Halaman Kosong", "Halaman 2 langsung berisi teks setelah kover depan.",
        "Setelah kover depan seharusnya ada satu halaman kosong.",
        "Tambahkan 1 halaman kosong setelah kover depan.",
        LAMPIRAN, rule="blank_after_cover")]


_WORDING_FIXES = [
    (re.compile(r"^Keterangan\s*:"), "Keterangan:", "Catatan:", "Penjelasan di bawah tabel/gambar diawali kata 'Catatan:', bukan 'Keterangan:'."),
    (re.compile(r"\bNo\.\s?Publikasi\b"), "No. Publikasi", "Nomor Publikasi", "Penulisan baku adalah 'Nomor Publikasi'."),
    (re.compile(r"\bDiterbitkan\s+[Oo]leh\b"), "Diterbitkan oleh", "Penerbit", "Penulisan baku pada halaman katalog adalah 'Penerbit'."),
    (re.compile(r"\bDilarang\s+memproduksi\b"), "Dilarang memproduksi", "Dilarang mereproduksi", "Kata yang tepat adalah 'mereproduksi'."),
    (re.compile(r"\bGambar\s+Kulit\b"), "Gambar Kulit", "Pembuat Kover", "Istilah baku pada tim penyusun adalah 'Pembuat Kover'."),
]


def _rule_wording(page_number: int, lines: list["Line"]) -> list[dict]:
    findings = []
    for line in lines:
        for pattern, wrong, right, issue in _WORDING_FIXES:
            if pattern.search(line.text):
                findings.append(_finding(
                    page_number, "Istilah Baku", f"Tertulis '{line.text[:60]}'.", issue,
                    f"Ubah '{wrong}' menjadi '{right}'.", LAMPIRAN, rule="wording", bbox=line.bbox))
    return findings


def detect_style_findings(
    path: Path,
    page_numbers: list[int],
    context: StyleContext | None = None,
    house_fonts: set[str] | None = None,
) -> list[dict]:
    """Run every layout/typography rule on the requested PDF pages."""
    context = context or StyleContext()
    findings: list[dict] = []
    try:
        document = fitz.open(path)
    except Exception:
        return findings
    try:
        for page_number in page_numbers:
            if not 1 <= page_number <= len(document):
                continue
            page = document[page_number - 1]
            # Each page is used by exactly one batch, so release the cache.
            lines = context.page_lines.pop(page_number, None)
            if lines is None:
                lines = _page_lines(page)
            if not lines:
                continue
            for rule_findings in (
                _rule_table_dash(page_number, lines),
                _rule_mark_spacing(page_number, lines),
                _rule_standard_symbol_notes(page_number, lines, context),
                _rule_tilde_percent(page_number, lines),
                _rule_foreign_italic(page_number, lines, context),
                _rule_title_case(page_number, lines),
                _rule_caps_heading(page_number, lines),
                _rule_top_align(page_number, lines),
                _rule_title_spacing(page_number, page, lines, context),
                _rule_header_repeats_title(page_number, lines),
                _rule_month_range(page_number, lines),
                _rule_acronym_case(page_number, lines),
                _rule_currency_typo(page_number, lines),
                _rule_stray_dot(page_number, lines),
                _rule_total_row_style(page_number, context),
                _rule_footnote_mark(page_number, lines),
                _rule_note_font_small(page_number, lines),
                _rule_decimal_consistency(page_number, lines),
                _rule_taiwan_flag(page_number, page, lines),
                _rule_summary_row_bold(page_number, context),
                _rule_table_font(page_number, context),
                _rule_house_font(page_number, context, house_fonts or set()),
                _rule_lampiran_text(page_number, lines),
                _rule_empty_note(page_number, lines),
                _rule_blank_page_number(page_number, lines),
                _rule_title_lampiran(page_number, lines),
                _rule_cover_bps_position(page_number, page, lines),
                _rule_page_sequence(page_number, context),
                _rule_blank_after_cover(page_number, context),
                _rule_wording(page_number, lines),
            ):
                findings.extend(rule_findings)
    finally:
        document.close()
    return _merge_repeated(findings)


def _merge_repeated(findings: list[dict]) -> list[dict]:
    """One finding per rule per page for repetitive cell-level issues."""
    merged: list[dict] = []
    grouped: dict[tuple[int, str], list[dict]] = {}
    for finding in findings:
        if finding["_rule"] in {"table_dash", "mark_spacing", "top_align_values", "month_range", "total_row_style", "decimal_consistency", "summary_row_bold", "decimal_point"}:
            grouped.setdefault((finding["pdf_page"], finding["_rule"]), []).append(finding)
        else:
            merged.append(finding)
    for items in grouped.values():
        first = dict(items[0])
        if len(items) > 1:
            first["issue"] = f"{first['issue']} Terjadi pada {len(items)} sel/baris di halaman ini."
            labels = []
            for item in items:
                match = re.search(r"baris '([^']+)'", item["evidence"], re.IGNORECASE)
                if match and match.group(1) not in labels:
                    labels.append(match.group(1))
            if len(labels) > 1:
                shown = ", ".join(f"'{label[:40]}'" for label in labels[:8])
                more = f" dan {len(labels) - 8} lainnya" if len(labels) > 8 else ""
                first["evidence"] = f"Baris {shown}{more}."
            first["_bboxes"] = [item["_bbox"] for item in items]
        merged.append(first)
    merged.sort(key=lambda item: item["pdf_page"])
    return merged
