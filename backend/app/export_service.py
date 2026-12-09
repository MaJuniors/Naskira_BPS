from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side


HEADER_BLUE = "366092"
TITLE_BLUE = "1F4E78"
WHITE = "FFFFFF"
LIGHT_BLUE = "D9EAF7"
THIN_BLACK = Side(style="thin", color="000000")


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
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).strftime("%d-%m-%Y")
    except ValueError:
        return _plain_text(raw)


def _book_page(value: object) -> str:
    text = str(value or "").strip()
    if not text or text in {"-", "–", "—"}:
        return "Tidak tercantum/tidak terdeteksi"
    return _plain_text(text, "Tidak tercantum/tidak terdeteksi")


def _sentence(value: object) -> str:
    return _plain_text(value).rstrip(". ")


def _build_notes(findings: list[dict]) -> str:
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
        lines = [
            f"{group_number}. Pada halaman buku {book_page} (PDF {pdf_page}), "
            "yang perlu diperbaiki:"
        ]
        for finding in page_findings:
            severity = str(finding.get("severity") or "minor").upper()
            issue = _sentence(finding.get("issue"))
            suggestion = _sentence(finding.get("suggestion"))
            evidence = _sentence(finding.get("evidence"))
            bullet = f"- [{severity}] {issue}. Saran: {suggestion}."
            if evidence:
                bullet += f" Bukti: {evidence}."
            if finding.get("needsVerification"):
                bullet += " [PERLU VERIFIKASI]"
            lines.append(bullet)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def build_xlsx(chat: dict, mode: str, model_name: str) -> bytes:
    """One publication per row, following the BPS monitoring-sheet pattern."""
    del mode  # Kept only for compatibility with older frontend links.
    findings = chat.get("activeFindings") or []
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Hasil Pemantauan"
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "A5"
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True

    sheet.merge_cells("A1:M2")
    title = sheet["A1"]
    title.value = "HASIL PEMANTAUAN STANDARDISASI PUBLIKASI BPS"
    title.fill = PatternFill("solid", fgColor=TITLE_BLUE)
    title.font = Font(name="Arial", size=14, bold=True, color=WHITE)
    title.alignment = Alignment(horizontal="center", vertical="center")
    sheet.row_dimensions[1].height = 24
    sheet.row_dimensions[2].height = 12

    headers = [
        "No.",
        "Judul Publikasi",
        "Periode Terbit",
        "Bahasa",
        "Tanggal Rilis",
        "Rilis Tepat Waktu dan Berkala di Website",
        "Rilis Tepat Waktu",
        "Realisasi Tanggal Rilis",
        "Tidak Rilis",
        "Catatan",
        "Jumlah Halaman Softcopy",
        "Tanggal Pemeriksaan",
        "Model AI",
    ]
    header_row = 4
    border = Border(
        left=THIN_BLACK, right=THIN_BLACK, top=THIN_BLACK, bottom=THIN_BLACK
    )
    for column, value in enumerate(headers, start=1):
        cell = sheet.cell(header_row, column, value)
        cell.fill = PatternFill("solid", fgColor=HEADER_BLUE)
        cell.font = Font(name="Arial", size=10, bold=True, color=WHITE)
        cell.alignment = Alignment(
            horizontal="center", vertical="center", wrap_text=True
        )
        cell.border = border
    sheet.row_dimensions[header_row].height = 56

    values = [
        1,
        _plain_text(chat.get("title"), "Publikasi"),
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        _build_notes(findings),
        "",
        _display_date(chat.get("date")),
        _plain_text(model_name),
    ]
    data_row = 5
    for column, value in enumerate(values, start=1):
        cell = sheet.cell(data_row, column, value)
        cell.font = Font(name="Arial", size=10)
        cell.alignment = Alignment(
            horizontal="center" if column != 10 else "left",
            vertical="top",
            wrap_text=True,
        )
        cell.border = border
        if column != 10:
            cell.fill = PatternFill("solid", fgColor=LIGHT_BLUE)
    note_lines = values[9].count("\n") + 1
    sheet.row_dimensions[data_row].height = min(409, max(80, note_lines * 18))

    widths = [7, 32, 16, 13, 16, 23, 17, 18, 13, 92, 18, 18, 20]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[chr(64 + index)].width = width

    sheet.auto_filter.ref = "A4:M5"
    sheet.print_title_rows = "1:4"
    sheet.print_area = "A1:M5"
    sheet.oddFooter.right.text = "Halaman &P dari &N"
    sheet.oddFooter.right.size = 8

    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


__all__ = ["build_xlsx"]
