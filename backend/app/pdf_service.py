from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from pathlib import Path

import fitz

from .hidden_text import drop_hidden_spans


class InvalidPdfError(ValueError):
    pass


@dataclass
class PdfTextBlock:
    """One visual text block in a PDF page.

    Keeping block and line boundaries prevents text from neighbouring chart
    labels/cards from being flattened into a sentence that never existed.
    Coordinates are expressed in PDF points.
    """

    block_id: int
    bbox: tuple[float, float, float, float]
    lines: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(line for line in self.lines if line).strip()


@dataclass
class PdfPage:
    number: int
    text: str
    book_page_candidate: str = "Tidak tercantum/tidak terdeteksi"
    blocks: list[PdfTextBlock] = field(default_factory=list)
    layout_text: str = ""
    page_type: str = "text"
    needs_vision: bool = False
    reading_order_confidence: float = 1.0

    @property
    def exact_segments(self) -> list[str]:
        """Text segments that genuinely share a visual line/block."""
        segments: list[str] = []
        for block in self.blocks:
            segments.extend(line for line in block.lines if line.strip())
            if block.text:
                segments.append(block.text)
        if not segments:
            segments.extend(line for line in self.text.splitlines() if line.strip())
        return segments


@dataclass
class PdfDocument:
    path: Path
    pages: list[PdfPage]

    @property
    def page_count(self) -> int:
        return len(self.pages)


@dataclass
class PdfBatch:
    start_page: int
    end_page: int
    pages: list[PdfPage]
    text: str
    visual_page_numbers: list[int] = field(default_factory=list)
    # Same per-page sections as ``text``; lets the verifier resend only the
    # pages that actually have candidates.
    page_texts: dict[int, str] = field(default_factory=dict)

    def text_for_pages(self, page_numbers: set[int]) -> str:
        selected = [
            self.page_texts[number]
            for number in sorted(page_numbers)
            if number in self.page_texts
        ]
        return "\n\n".join(selected) if selected else self.text


_HIGH_SIGNAL_LINE_RE = re.compile(
    r"\b(sumber|catatan|katalog|nomor publikasi|isbn|issn|bps|badan pusat statistik|"
    r"tabel|gambar|grafik|lampiran|triwulan|persen|persentase|rupiah|judul)\b",
    flags=re.IGNORECASE,
)


def _compact_page_text(text: str, limit: int) -> str:
    """Keep headers, footers, and risky middle lines within a small AI budget."""
    if len(text) <= limit:
        return text
    head_size = int(limit * 0.45)
    tail_size = int(limit * 0.25)
    signal_budget = max(0, limit - head_size - tail_size)
    middle = text[head_size : len(text) - tail_size]
    selected: list[str] = []
    selected_chars = 0
    for line in (item.strip() for item in middle.splitlines()):
        suspicious_spacing = "  " in line or " ," in line or " ." in line
        if not line or not (_HIGH_SIGNAL_LINE_RE.search(line) or suspicious_spacing):
            continue
        remaining = signal_budget - selected_chars
        if remaining <= 0:
            break
        clipped = line[:remaining]
        selected.append(clipped)
        selected_chars += len(clipped) + 1
    if not selected and signal_budget:
        selected.append(middle[:signal_budget])
    signal_text = "\n".join(selected)
    return (
        text[:head_size]
        + "\n[... isi tengah dipadatkan; baris berisiko dipertahankan ...]\n"
        + signal_text
        + "\n[... bagian akhir halaman ...]\n"
        + text[-tail_size:]
    )


def _span_join(spans: list[dict]) -> str:
    """Join spans within a real PDF line without inventing cross-block text."""
    output = ""
    previous_x1: float | None = None
    previous_size = 10.0
    for span in spans:
        value = str(span.get("text") or "")
        if not value:
            continue
        bbox = span.get("bbox") or (0, 0, 0, 0)
        x0 = float(bbox[0])
        size = max(1.0, float(span.get("size") or previous_size))
        if output and previous_x1 is not None:
            gap = x0 - previous_x1
            if gap > max(1.2, min(size, previous_size) * 0.18):
                output += " "
        output += value
        previous_x1 = float(bbox[2])
        previous_size = size
    return output.rstrip()


def _is_doubled(token: str) -> bool:
    return len(token) >= 4 and len(token) % 2 == 0 and token[0::2] == token[1::2]


def collapse_doubled_glyphs(line: str) -> str:
    """Fix faux-bold text drawn twice ("TToottaall" -> "Total").

    Only applied when the line holds a doubled alphabetic word of six or more
    letters, so real numbers such as "1100" elsewhere stay untouched.
    """
    tokens = line.split(" ")
    if not any(_is_doubled(t) and t.isalpha() and len(t) >= 6 for t in tokens):
        return line
    return " ".join(t[0::2] if _is_doubled(t) else t for t in tokens)


def _extract_text_blocks(page) -> list[PdfTextBlock]:
    try:
        # Tanpa TEXT_PRESERVE_IMAGES: byte gambar tidak ikut disalin ke dict,
        # yang mahal pada halaman infografis/peta di PDF besar.
        raw = page.get_text("dict", sort=True, flags=fitz.TEXTFLAGS_TEXT)
        drop_hidden_spans(page, raw)
    except Exception:
        return []
    blocks: list[PdfTextBlock] = []
    for raw_block in raw.get("blocks", []):
        if raw_block.get("type", 0) != 0:
            continue
        lines: list[str] = []
        for raw_line in raw_block.get("lines", []):
            line = collapse_doubled_glyphs(_span_join(raw_line.get("spans", [])))
            if line.strip():
                lines.append(line)
        if not lines:
            continue
        bbox = raw_block.get("bbox") or (0, 0, 0, 0)
        blocks.append(
            PdfTextBlock(
                block_id=len(blocks) + 1,
                bbox=tuple(round(float(value), 1) for value in bbox[:4]),
                lines=lines,
            )
        )
    return blocks


def _page_layout(blocks: list[PdfTextBlock]) -> str:
    # Compact markers: block coordinates and per-line labels cost many tokens,
    # crowd out real page text in the per-page budget, and were copied by the
    # model into the "Bukti" field. Block boundaries are still checked locally
    # from ``PdfPage.blocks``.
    parts: list[str] = []
    for block in blocks:
        parts.append(f"[BLOK {block.block_id}]")
        parts.extend(block.lines)
    return "\n".join(parts)


def _classify_page(page, blocks: list[PdfTextBlock], text: str) -> tuple[str, bool, float]:
    """Cheap layout triage used to spend vision calls only where useful."""
    try:
        image_count = len(page.get_images(full=True))
    except Exception:
        image_count = 0
    try:
        # get_cdrawings ~10x lebih cepat daripada get_drawings; pada PDF 24 MB
        # berisi peta, get_drawings sendiri memakan >60 detik untuk 11 halaman.
        drawing_count = len(page.get_cdrawings())
    except Exception:
        drawing_count = 0

    line_count = sum(len(block.lines) for block in blocks)
    short_lines = sum(
        1 for block in blocks for line in block.lines if 0 < len(line.strip()) <= 28
    )
    fragmented = line_count >= 8 and short_lines / max(1, line_count) >= 0.55
    sparse = len(text.strip()) < 80
    graphical = image_count > 0 or drawing_count >= 18
    table_signal = bool(re.search(r"\b(?:tabel|table)\b", text, re.IGNORECASE))
    figure_signal = bool(
        re.search(r"\b(?:gambar|grafik|peta|diagram|infografis)\b", text, re.IGNORECASE)
    )

    if sparse and graphical:
        page_type = "scanned_or_visual"
    elif (figure_signal or fragmented) and graphical:
        page_type = "infographic_or_chart"
    elif table_signal or drawing_count >= 40:
        page_type = "table_or_mixed"
    elif graphical:
        page_type = "mixed"
    else:
        page_type = "text"

    confidence = 1.0
    if fragmented:
        confidence -= 0.28
    if drawing_count >= 18:
        confidence -= 0.18
    if image_count:
        confidence -= 0.12
    if sparse:
        confidence -= 0.22
    confidence = max(0.2, min(1.0, confidence))
    needs_vision = page_type in {
        "scanned_or_visual",
        "infographic_or_chart",
        "table_or_mixed",
    } or confidence < 0.68
    return page_type, needs_vision, confidence


def validate_pdf(path: Path) -> None:
    try:
        with path.open("rb") as source:
            header = source.read(5)
    except OSError as exc:
        raise InvalidPdfError("File PDF tidak dapat dibaca.") from exc
    if header != b"%PDF-":
        raise InvalidPdfError("Lampiran bukan file PDF yang valid.")
    try:
        with fitz.open(path) as document:
            if document.needs_pass:
                raise InvalidPdfError(
                    "PDF dilindungi kata sandi. Buka proteksinya lalu unggah ulang."
                )
            if document.page_count < 1:
                raise InvalidPdfError("PDF tidak memiliki halaman yang dapat dibaca.")
    except InvalidPdfError:
        raise
    except Exception as exc:
        raise InvalidPdfError(
            "PDF rusak atau tidak dapat dibuka. Simpan ulang PDF lalu coba lagi."
        ) from exc


BOOK_PAGE_NOT_DETECTED = "Tidak tercantum/tidak terdeteksi"
_ROMAN_RE = re.compile(r"[ivxlcdm]{1,8}", flags=re.IGNORECASE)
_ARABIC_RE = re.compile(r"\d{1,3}")


def _valid_book_page_token(value: str) -> str | None:
    """Return a conservative printed-page token, never a year or long ID."""
    token = value.strip().strip("|–—-·•.:()[]{}").strip()
    if _ARABIC_RE.fullmatch(token):
        number = int(token)
        if 0 < number <= 999:
            return str(number)
        return None
    if _ROMAN_RE.fullmatch(token):
        return token.lower()
    return None


def _candidate_from_margin_line(line: str) -> tuple[str, int] | None:
    """Parse common footer/header patterns and return token plus confidence."""
    cleaned = re.sub(r"\s+", " ", line or "").strip()
    if not cleaned:
        return None

    direct = _valid_book_page_token(cleaned)
    if direct:
        return direct, 4

    labelled = re.fullmatch(
        r"(?:halaman|hlm\.?|page)\s*[:.-]?\s*([ivxlcdm]{1,8}|\d{1,3})",
        cleaned,
        flags=re.IGNORECASE,
    )
    if labelled:
        token = _valid_book_page_token(labelled.group(1))
        if token:
            return token, 3

    # Many BPS publications place the page number beside a short running
    # header/footer, separated by a bar, dash, or wide whitespace.
    tokens = cleaned.split()
    if len(tokens) <= 8:
        for position in (0, -1):
            token = _valid_book_page_token(tokens[position])
            if not token:
                continue
            boundary_pattern = (
                rf"^\s*{re.escape(tokens[position])}\s*(?:[|–—·•]|\s{{2,}})"
                if position == 0
                else rf"(?:[|–—·•]|\s{{2,}})\s*{re.escape(tokens[position])}\s*$"
            )
            if re.search(boundary_pattern, line):
                return token, 2
    return None


def _book_page_candidate_from_page(page, text: str) -> str:
    """Detect printed page numbers only in page margins, using coordinates."""
    page_height = float(page.rect.height or 1)
    candidates: list[tuple[int, float, str]] = []
    try:
        words = page.get_text("words", sort=True)
    except Exception:
        words = []

    lines: dict[tuple[int, int], list[tuple]] = {}
    for word in words:
        if len(word) < 8:
            continue
        lines.setdefault((int(word[5]), int(word[6])), []).append(word)

    for line_words in lines.values():
        line_words.sort(key=lambda item: float(item[0]))
        y0 = min(float(item[1]) for item in line_words)
        y1 = max(float(item[3]) for item in line_words)
        in_top_margin = y1 <= page_height * 0.13
        in_bottom_margin = y0 >= page_height * 0.87
        if not (in_top_margin or in_bottom_margin):
            continue
        line = " ".join(str(item[4]) for item in line_words)
        parsed = _candidate_from_margin_line(line)
        if parsed:
            token, confidence = parsed
            position_score = 3 if in_bottom_margin else 1
            candidates.append((confidence + position_score, y0, token))

    if candidates:
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return candidates[0][2]

    # Fallback for PDFs whose extractor drops text coordinates. This remains
    # conservative: only a complete margin line may be treated as a page no.
    lines_text = [line.strip() for line in text.splitlines() if line.strip()]
    for line in reversed([*lines_text[:3], *lines_text[-4:]]):
        parsed = _candidate_from_margin_line(line)
        if parsed and parsed[1] >= 3:
            return parsed[0]
    return BOOK_PAGE_NOT_DETECTED


def _roman_to_int(value: str) -> int | None:
    if not _ROMAN_RE.fullmatch(value or ""):
        return None
    values = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    total = 0
    previous = 0
    for character in reversed(value.casefold()):
        current = values[character]
        total += -current if current < previous else current
        previous = max(previous, current)
    return total if 0 < total <= 999 else None


def _int_to_roman(number: int) -> str:
    pairs = (
        (1000, "m"), (900, "cm"), (500, "d"), (400, "cd"),
        (100, "c"), (90, "xc"), (50, "l"), (40, "xl"),
        (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i"),
    )
    output: list[str] = []
    remaining = number
    for value, symbol in pairs:
        while remaining >= value:
            output.append(symbol)
            remaining -= value
    return "".join(output)


def _fill_book_page_gaps(pages: list[PdfPage]) -> None:
    """Fill only gaps proven by two matching printed-page anchors."""
    anchors: list[tuple[int, int, str]] = []
    for index, page in enumerate(pages):
        candidate = page.book_page_candidate
        if _ARABIC_RE.fullmatch(candidate):
            anchors.append((index, int(candidate), "arabic"))
        else:
            roman_value = _roman_to_int(candidate)
            if roman_value is not None:
                anchors.append((index, roman_value, "roman"))

    for left, right in zip(anchors, anchors[1:]):
        left_index, left_value, left_style = left
        right_index, right_value, right_style = right
        pdf_delta = right_index - left_index
        if (
            left_style != right_style
            or pdf_delta <= 1
            or pdf_delta > 20
            or right_value - left_value != pdf_delta
        ):
            continue
        for offset in range(1, pdf_delta):
            page = pages[left_index + offset]
            if page.book_page_candidate != BOOK_PAGE_NOT_DETECTED:
                continue
            value = left_value + offset
            page.book_page_candidate = (
                str(value) if left_style == "arabic" else _int_to_roman(value)
            )


def extract_pdf(path: Path, max_pages: int = 0) -> PdfDocument:
    validate_pdf(path)
    try:
        document = fitz.open(path)
    except Exception as exc:
        raise InvalidPdfError(f"PDF gagal dibuka: {exc}") from exc

    pages: list[PdfPage] = []
    page_limit = min(len(document), max_pages) if max_pages > 0 else len(document)
    for index in range(page_limit):
        page = document[index]
        blocks = _extract_text_blocks(page)
        # Plain text remains useful for search and exact-token checks, while
        # layout_text is the source sent to the model.
        text = "\n".join(block.text for block in blocks if block.text).strip()
        if not text:
            text = page.get_text("text", sort=True).strip()
        page_type, needs_vision, confidence = _classify_page(page, blocks, text)
        pages.append(
            PdfPage(
                number=index + 1,
                text=text,
                book_page_candidate=_book_page_candidate_from_page(page, text),
                blocks=blocks,
                layout_text=_page_layout(blocks) or text,
                page_type=page_type,
                needs_vision=needs_vision,
                reading_order_confidence=confidence,
            )
        )
    document.close()
    if not pages:
        raise InvalidPdfError("PDF tidak memiliki halaman yang dapat diperiksa.")
    _fill_book_page_gaps(pages)
    return PdfDocument(path=Path(path), pages=pages)


def build_batches(
    document: PdfDocument,
    pages_per_batch: int,
    max_chars_per_batch: int,
    max_chars_per_page: int = 4500,
    first_batch_pages: int | None = None,
) -> list[PdfBatch]:
    batches: list[PdfBatch] = []
    current_pages: list[PdfPage] = []
    current_parts: list[str] = []
    current_chars = 0

    def flush() -> None:
        nonlocal current_pages, current_parts, current_chars
        if not current_pages:
            return
        batches.append(
            PdfBatch(
                start_page=current_pages[0].number,
                end_page=current_pages[-1].number,
                pages=current_pages,
                text="\n\n".join(current_parts),
                visual_page_numbers=[
                    page.number for page in current_pages if page.needs_vision
                ],
                page_texts={
                    page.number: part
                    for page, part in zip(current_pages, current_parts)
                },
            )
        )
        current_pages = []
        current_parts = []
        current_chars = 0

    for page in document.pages:
        page_text = page.layout_text or page.text or (
            "[Tidak ada lapisan teks; periksa gambar halaman jika tersedia.]"
        )
        # Halaman awal mendapat anggaran lebih besar karena memuat kover,
        # katalog, kata pengantar, dan daftar isi. Halaman isi dipadatkan secara
        # selektif agar publikasi panjang cukup diproses dalam beberapa call.
        page_char_limit = max_chars_per_page
        if first_batch_pages is not None and page.number <= first_batch_pages:
            page_char_limit = min(max_chars_per_page * 2, 3000)
        page_text = _compact_page_text(page_text, page_char_limit)
        part = (
            f"=== HALAMAN PDF {page.number} | kandidat halaman buku: "
            f"{page.book_page_candidate} | tipe: {page.page_type} | "
            f"kepercayaan urutan baca: {page.reading_order_confidence:.2f} ===\n"
            f"{page_text}"
        )
        page_limit = (
            first_batch_pages
            if not batches and first_batch_pages is not None
            else pages_per_batch
        )
        if current_pages and (
            len(current_pages) >= page_limit
            or current_chars + len(page_text) > max_chars_per_batch
        ):
            flush()
        current_pages.append(page)
        current_parts.append(part)
        # The character budget controls document content. Compact structural
        # labels are intentionally excluded so adding layout metadata does not
        # create extra model calls.
        current_chars += len(page_text)
    flush()
    return batches


def render_pages_base64(path: Path, page_numbers: list[int], scale: float = 1.15) -> list[str]:
    images: list[str] = []
    with fitz.open(path) as document:
        for page_number in page_numbers:
            if page_number < 1 or page_number > len(document):
                continue
            page = document[page_number - 1]
            pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False, annots=False)
            images.append(base64.b64encode(pixmap.tobytes("jpeg", jpg_quality=72)).decode("ascii"))
    return images
