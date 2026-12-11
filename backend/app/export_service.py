from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side


# Colours, fonts and column layout follow the per-unit monitoring sheets of
# "Lampiran 6" (e.g. sheet "11"): Arial 10, header 366092 with white bold text,
# a numbered "(1) ... (11)" row in 95B3D7, thin borders, no grid lines.
HEADER_BLUE = "366092"
NUMBER_BLUE = "95B3D7"
WHITE = "FFFFFF"
THIN_BLACK = Side(style="thin", color="000000")
FONT_NAME = "Arial"
EXCEL_CELL_LIMIT = 32000
INDONESIAN_MONTHS = (
    "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
)


def _plain_text(value: object, default: str = "") -> str:
    """Remove chat markup and prevent spreadsheet formula injection."""
    text = str(value or "").replace("\u00a0", " ")
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"\1", text)
    text = re.sub(r"[*`]", "", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    text = re.sub(
        r"^(?:bukti|temuan|kesalahan|saran perbaikan|referensi(?: pedoman)?)\s*:\s*",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()
    if not text:
        return default
    if text[0] in {"=", "+", "-", "@"}:
        return "'" + text
    return text


def _display_date(value: object) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return _plain_text(raw)
    return f"{parsed.day} {INDONESIAN_MONTHS[parsed.month - 1]} {parsed.year}"


_BOOK_PAGE_MISSING = "Tidak tercantum/tidak terdeteksi"


def _book_page(value: object) -> str:
    text = str(value or "").strip()
    if not text or text in {"-", "–", "—"}:
        return _BOOK_PAGE_MISSING
    return _plain_text(text, _BOOK_PAGE_MISSING)


def _sentence(value: object) -> str:
    return _plain_text(value).rstrip(". ")


def _lower_first(text: str) -> str:
    # Keep acronyms such as "BPS" or "ISSN" intact.
    if len(text) > 1 and text[0].isupper() and not text[1].isupper():
        return text[0].lower() + text[1:]
    return text


def _page_location(pdf_page: int, book_page: str) -> str:
    if book_page == _BOOK_PAGE_MISSING:
        return f"halaman PDF {pdf_page}"
    return f"halaman {book_page} (PDF {pdf_page})"


def _note_item(finding: dict) -> str:
    issue = _sentence(finding.get("issue"))
    suggestion = _sentence(finding.get("suggestion"))
    parts = [part for part in (issue, suggestion) if part]
    item = ". ".join(parts) + "." if parts else ""
    if item and finding.get("needsVerification"):
        item += " (perlu verifikasi)"
    return item


def _build_notes(findings: list[dict]) -> str:
    """Write findings the way reviewers fill the "Catatan" column."""
    if not findings:
        return "Tidak ada kandidat kesalahan yang tersimpan."
    grouped: dict[tuple[int, str], list[dict]] = defaultdict(list)
    for finding in findings:
        pdf_page = max(1, int(finding.get("pdfPage") or 1))
        grouped[(pdf_page, _book_page(finding.get("bookPage")))].append(finding)

    blocks: list[str] = []
    for group_number, ((pdf_page, book_page), page_findings) in enumerate(
        sorted(grouped.items(), key=lambda item: (item[0][0], item[0][1])), start=1
    ):
        location = _page_location(pdf_page, book_page)
        items = list(dict.fromkeys(filter(None, map(_note_item, page_findings))))
        if not items:
            continue
        if len(items) == 1:
            blocks.append(f"{group_number}. Pada {location}, {_lower_first(items[0])}")
        else:
            lines = [f"{group_number}. Pada {location}, yang perlu diperbaiki:"]
            lines.extend(f"    - {item}" for item in items)
            blocks.append("\n".join(lines))
    notes = "\n".join(blocks)
    if len(notes) > EXCEL_CELL_LIMIT:
        notes = notes[: EXCEL_CELL_LIMIT - 60].rstrip() + "\n[... catatan dipotong; lihat aplikasi ...]"
    return notes


def _estimated_row_height(text: str, chars_per_line: int = 78) -> float:
    lines = 0
    for line in (text or "").split("\n"):
        lines += max(1, -(-len(line) // chars_per_line))
    return float(min(409, max(30, lines * 12.75 + 4)))


def build_xlsx(chat: dict, mode: str, model_name: str) -> bytes:
    """One publication per row, following the Lampiran 6 monitoring sheet."""
    del mode  # Kept only for compatibility with older frontend links.
    findings = chat.get("activeFindings") or []
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Hasil Pemantauan"
    sheet.sheet_view.showGridLines = False
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True

    regular = Font(name=FONT_NAME, size=10)
    bold = Font(name=FONT_NAME, size=10, bold=True)
    border = Border(left=THIN_BLACK, right=THIN_BLACK, top=THIN_BLACK, bottom=THIN_BLACK)
    checked_on = _display_date(chat.get("date")) or _display_date(
        datetime.now().isoformat()
    )

    # Top-right reference block, like "Lampiran Surat ..." in the template.
    for row, value, font in (
        (1, "Hasil Pemeriksaan Naskira", bold),
        (2, f"Model AI: {_plain_text(model_name)}", regular),
        (3, f"Tanggal: {checked_on}", regular),
    ):
        cell = sheet.cell(row, 10, value)
        cell.font = font
        cell.alignment = Alignment(horizontal="left", vertical="center")

    sheet.merge_cells("A5:K5")
    sheet["A5"] = "Hasil Pemantauan Standardisasi Publikasi BPS"
    sheet.merge_cells("A6:K6")
    sheet["A6"] = "Kandidat Kesalahan Hasil Pemeriksaan AI"
    for address in ("A5", "A6"):
        sheet[address].font = bold
        sheet[address].alignment = Alignment(
            horizontal="center", vertical="center", wrap_text=True
        )
    sheet["A8"] = f"Tanggal Pelaporan: {checked_on}"
    sheet["A8"].font = bold
    file_name = _plain_text(chat.get("fileName"))
    if file_name:
        sheet["A10"] = f"File: {file_name}"
        sheet["A10"].font = bold

    headers = [
        "No",
        "Judul Publikasi",
        "Periode Terbit",
        "Bahasa",
        "Tanggal Rilis",
        "Rilis Tepat Waktu dan Softcopy Tersedia di Website",
        "Rilis Tidak Tepat Waktu",
        "Realisasi Tanggal Rilis",
        "Tidak Rilis",
        "Catatan",
        "Alasan",
    ]
    header_row, number_row, data_row = 11, 12, 13
    for column, value in enumerate(headers, start=1):
        cell = sheet.cell(header_row, column, value)
        cell.fill = PatternFill("solid", fgColor=HEADER_BLUE)
        cell.font = Font(name=FONT_NAME, size=10, bold=True, color=WHITE)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
        number = sheet.cell(number_row, column, f"({column})")
        number.fill = PatternFill("solid", fgColor=NUMBER_BLUE)
        number.font = bold
        number.alignment = Alignment(horizontal="center", vertical="center")
        number.border = border
    sheet.row_dimensions[header_row].height = 66
    sheet.row_dimensions[number_row].height = 12.75

    notes = _build_notes(findings)
    values = [1, _plain_text(chat.get("title"), "Publikasi"), "", "", "", "", "", "", "", notes, ""]
    for column, value in enumerate(values, start=1):
        cell = sheet.cell(data_row, column, value)
        cell.font = regular
        cell.border = border
        if column == 2:
            cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        elif column == 10:
            cell.alignment = Alignment(vertical="center", wrap_text=True)
        else:
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    sheet.row_dimensions[data_row].height = _estimated_row_height(notes)

    footer = sheet.cell(
        data_row + 2,
        1,
        "Catatan: Kolom (3)–(9) dan (11) diisi reviewer. Kolom (10) berisi kandidat "
        "temuan AI; reviewer manusia menentukan hasil final.",
    )
    footer.font = regular

    widths = {
        "A": 4.5, "B": 28.1, "C": 11.3, "D": 14.3, "E": 13.0, "F": 12.1,
        "G": 9.0, "H": 13.0, "I": 7.4, "J": 70.0, "K": 10.0,
    }
    for column, width in widths.items():
        sheet.column_dimensions[column].width = width

    sheet.freeze_panes = "A13"
    sheet.print_title_rows = "11:12"
    sheet.print_area = f"A1:K{data_row + 2}"
    sheet.oddFooter.right.text = "Halaman &P dari &N"
    sheet.oddFooter.right.size = 8

    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


__all__ = ["build_xlsx"]
