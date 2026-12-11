from __future__ import annotations

import unittest
from io import BytesIO

from openpyxl import load_workbook

from backend.app.export_service import build_xlsx


class ExportServiceTests(unittest.TestCase):
    def _sheet(self, findings, **chat_fields):
        chat = {"title": "PDRB Provinsi Contoh", "activeFindings": findings, **chat_fields}
        workbook = load_workbook(BytesIO(build_xlsx(chat, "result", "openai/gpt-oss-20b")))
        self.assertEqual(workbook.sheetnames, ["Hasil Pemantauan"])
        return workbook["Hasil Pemantauan"]

    def test_layout_follows_lampiran_6_monitoring_sheet(self):
        sheet = self._sheet(
            [
                {
                    "pdfPage": 2,
                    "bookPage": "i",
                    "section": "Katalog",
                    "severity": "major",
                    "evidence": "Nomor katalog '9302020.12' tercantum.",
                    "issue": "**Temuan:** Nomor katalog berbeda dari sampul.",
                    "suggestion": "**Saran perbaikan:** Ubah menjadi '9302020.11'.",
                    "guideRef": "Pedoman Pembuatan Publikasi 2023, bagian katalog",
                    "needsVerification": True,
                }
            ],
            fileName="pdrb-contoh.pdf",
            date="2026-08-28T10:30:00+00:00",
        )
        headers = [sheet.cell(11, column).value for column in range(1, 12)]
        self.assertEqual(
            headers,
            [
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
            ],
        )
        self.assertEqual([sheet.cell(12, c).value for c in (1, 10, 11)], ["(1)", "(10)", "(11)"])
        self.assertEqual(sheet["A11"].fill.fgColor.rgb, "00366092")
        self.assertEqual(sheet["A12"].fill.fgColor.rgb, "0095B3D7")
        self.assertEqual(sheet["A11"].font.name, "Arial")
        self.assertEqual(sheet["A5"].value, "Hasil Pemantauan Standardisasi Publikasi BPS")
        self.assertEqual(sheet["A8"].value, "Tanggal Pelaporan: 28 Agustus 2026")
        self.assertEqual(sheet["A13"].value, 1)
        self.assertEqual(sheet["B13"].value, "PDRB Provinsi Contoh")
        notes = sheet["J13"].value
        self.assertEqual(
            notes,
            "1. Pada halaman i (PDF 2), nomor katalog berbeda dari sampul. "
            "Ubah menjadi '9302020.11'. (perlu verifikasi)",
        )
        self.assertNotIn("**", notes)
        self.assertNotIn("Bukti", notes)
        self.assertNotIn("[MAJOR]", notes)
        self.assertTrue(sheet["J13"].alignment.wrap_text)
        self.assertEqual(sheet.freeze_panes, "A13")
        self.assertEqual(sheet.max_column, 11)
        self.assertEqual(len(sheet.tables), 0)

    def test_several_findings_on_one_page_use_dash_list(self):
        sheet = self._sheet(
            [
                {"pdfPage": 1, "bookPage": "-", "issue": "Spasi ganda pada judul", "suggestion": "Gunakan satu spasi"},
                {"pdfPage": 1, "bookPage": "-", "issue": "Katalog tanpa titik dua", "suggestion": "Tulis Katalog: 9302020.11"},
                {"pdfPage": 3, "bookPage": "2", "issue": "BPS ditulis kecil", "suggestion": "Tulis BPS"},
            ]
        )
        self.assertEqual(
            sheet["J13"].value,
            "1. Pada halaman PDF 1, yang perlu diperbaiki:\n"
            "    - Spasi ganda pada judul. Gunakan satu spasi.\n"
            "    - Katalog tanpa titik dua. Tulis Katalog: 9302020.11.\n"
            "2. Pada halaman 2 (PDF 3), BPS ditulis kecil. Tulis BPS.",
        )


if __name__ == "__main__":
    unittest.main()
