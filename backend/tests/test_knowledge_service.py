from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from backend.app.database import Database
from backend.app.knowledge_service import INDEX_FORMAT_VERSION, KnowledgeService


class KnowledgeServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.database = Database(root / "data.sqlite3")
        self.database.initialize()
        self.service = KnowledgeService(self.database, root / "knowledge")
        self.root = root

    def tearDown(self):
        self.temporary.cleanup()

    def test_same_filename_replaces_outdated_reference(self):
        first = self.root / "first.txt"
        second = self.root / "second.txt"
        first.write_text("Aturan versi lama tentang katalog.", encoding="utf-8")
        second.write_text("Aturan versi baru tentang nomor katalog.", encoding="utf-8")

        original = self.service.import_file(first, "Pedoman.txt", copy=True)
        updated = self.service.import_file(second, "Pedoman.txt", copy=True)

        sources = self.database.list_knowledge_sources()
        self.assertEqual(len(sources), 1)
        self.assertNotEqual(original["id"], updated["id"])
        self.assertEqual(updated["replacedCount"], 1)
        results = self.database.search_knowledge("nomor katalog", limit=4)
        self.assertTrue(any("versi baru" in row["content"] for row in results))
        self.assertFalse(any("versi lama" in row["content"] for row in results))

    def test_xlsx_reference_removes_markdown_noise_and_keeps_row_context(self):
        path = self.root / "contoh.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Pemantauan"
        sheet.append(["Poin Catatan", "Saran Perbaikan"])
        sheet.append(["**Rata kanan angka**", "**Sejajarkan isi kolom angka.**"])
        workbook.save(path)

        source = self.service.import_file(path, "Contoh Pemantauan.xlsx", copy=True)
        self.assertGreater(source["chunkCount"], 0)
        results = self.database.search_knowledge("sejajarkan kolom angka", limit=4)
        combined = "\n".join(item["content"] for item in results)
        self.assertIn("Baris 2:", combined)
        self.assertIn("Sejajarkan isi kolom angka.", combined)
        self.assertNotIn("**", combined)

    def test_numbered_reviewer_comments_are_indexed_as_separate_chunks(self):
        path = self.root / "komentar.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Pemantauan"
        sheet.append(["Judul Publikasi", "Catatan"])
        sheet.append(
            [
                "Publikasi Contoh 2026",
                (
                    "1. Rentang 2021-2025 seharusnya memakai en dash.\n"
                    "2. Judul tabel menggunakan Capitalize Each Word."
                ),
            ]
        )
        workbook.save(path)

        source = self.service.import_file(path, "Komentar.xlsx", copy=True)
        self.assertIn(INDEX_FORMAT_VERSION, source["sha256"])
        self.assertEqual(source["kind"], "reviewer")
        rows = self.database.search_knowledge("rentang en dash", limit=10)
        matching = [row["content"] for row in rows if "Rentang 2021-2025" in row["content"]]
        self.assertTrue(matching)
        self.assertTrue(all("Judul tabel" not in content for content in matching))

    def test_uploaded_reference_remains_searchable_after_temporary_file_is_removed(self):
        path = self.root / "Pedoman Publikasi BPS.txt"
        path.write_text("Judul tabel wajib konsisten dengan isi tabel.", encoding="utf-8")
        source = self.service.import_file(path, knowledge_kind="official")
        path.unlink()

        rows = self.database.search_knowledge("judul tabel konsisten", limit=4)
        self.assertTrue(rows)
        self.assertEqual(rows[0]["knowledge_kind"], "official")
        self.assertEqual(source["kind"], "official")

    def test_form_feed_text_preserves_pdf_page_provenance(self):
        path = self.root / "Pedoman BPS.txt"
        path.write_text(
            "Kover publikasi wajib memuat judul.\f\n\n"
            "Sumber tabel dicantumkan di bawah tabel.",
            encoding="utf-8",
        )

        self.service.import_file(path, knowledge_kind="official")
        rows = self.database.search_knowledge("sumber tabel dicantumkan", limit=4)

        self.assertTrue(rows)
        self.assertEqual(rows[0]["page_label"], "PDF 2, bagian 1")
        self.assertEqual(rows[0]["knowledge_kind"], "official")


if __name__ == "__main__":
    unittest.main()
