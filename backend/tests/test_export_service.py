from __future__ import annotations

import unittest
from io import BytesIO

from openpyxl import load_workbook

from backend.app.export_service import build_xlsx


class ExportServiceTests(unittest.TestCase):
    def test_export_is_clean_structured_and_reviewable(self):
        chat = {
            "title": "PDRB Provinsi Contoh",
            "fileName": "pdrb-contoh.pdf",
            "date": "2026-08-28T10:30:00+00:00",
            "activeFindings": [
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
        }
        content = build_xlsx(chat, "result", "gemma4:31b")
        workbook = load_workbook(BytesIO(content), data_only=False)

        self.assertEqual(workbook.sheetnames, ["Hasil Pemantauan"])
        sheet = workbook["Hasil Pemantauan"]
        self.assertEqual(sheet["A4"].value, "No.")
        self.assertEqual(sheet["J4"].value, "Catatan")
        self.assertEqual(sheet["M4"].value, "Model AI")
        self.assertEqual(sheet["A5"].value, 1)
        self.assertEqual(sheet["B5"].value, "PDRB Provinsi Contoh")
        self.assertEqual(sheet["M5"].value, "gemma4:31b")
        self.assertIn("1. Pada halaman buku i (PDF 2)", sheet["J5"].value)
        self.assertIn("- [MAJOR] Nomor katalog berbeda dari sampul", sheet["J5"].value)
        # Dasar referensi tetap dipakai internal oleh RAG/cross-check, tetapi
        # tidak ditampilkan pada hasil sesuai kebutuhan reviewer.
        self.assertNotIn("Dasar:", sheet["J5"].value)
        self.assertNotIn("**", sheet["J5"].value)
        self.assertTrue(sheet["J5"].alignment.wrap_text)
        self.assertEqual(sheet.freeze_panes, "A5")
        self.assertEqual(sheet.max_row, 5)
        self.assertEqual(sheet.max_column, 13)
        self.assertEqual(len(sheet.data_validations.dataValidation), 0)
        self.assertEqual(len(sheet.tables), 0)

    def test_missing_book_page_is_written_as_clear_text(self):
        chat = {
            "title": "Publikasi Contoh",
            "activeFindings": [
                {
                    "pdfPage": 1,
                    "bookPage": "-",
                    "section": "Sampul",
                    "severity": "minor",
                    "evidence": "Judul menggunakan dua spasi.",
                    "issue": "Terdapat spasi ganda pada judul.",
                    "suggestion": "Gunakan satu spasi.",
                    "guideRef": "Pedoman tata tulis",
                }
            ],
        }
        workbook = load_workbook(BytesIO(build_xlsx(chat, "result", "gemma4:31b")))
        notes = workbook["Hasil Pemantauan"]["J5"].value
        self.assertIn("halaman buku Tidak tercantum/tidak terdeteksi (PDF 1)", notes)


if __name__ == "__main__":
    unittest.main()
