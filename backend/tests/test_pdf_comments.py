"""Findings written into the uploaded PDF as comments, without changing it."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fitz

from backend.app import main
from backend.app.database import Database
from backend.app.pdf_annotation_service import build_commented_pdf, comment_text
from backend.tests import test_api_flow as api_flow
from backend.tests.test_api_flow import make_pdf, read_events


def _annotations(pdf_bytes: bytes) -> list[tuple[int, str, dict]]:
    with fitz.open(stream=pdf_bytes, filetype="pdf") as document:
        return [
            (page.number + 1, annot.type[1], dict(annot.info))
            for page in document
            for annot in page.annots()
        ]


class CommentLayerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.source = Path(self.folder.name) / "publikasi.pdf"
        document = fitz.open()
        first = document.new_page()
        first.insert_text((72, 72), "Publikasi ini di susun untuk pengguna data.")
        second = document.new_page()
        second.insert_text((72, 100), "Tabel 1.1 Jumlah Penduduk")
        document.save(self.source)
        document.close()
        self.original = self.source.read_bytes()

    def build(self, findings):
        result = build_commented_pdf(self.source, findings)
        self.assertEqual(result.mode, "incremental")
        return result, self.original + result.data

    def test_original_bytes_and_text_stay_unchanged(self):
        findings = [
            {
                "pdfPage": 1,
                "section": "Kata Pengantar",
                "severity": "minor",
                "evidence": "Tertulis 'di susun' pada paragraf pembuka.",
                "issue": "Kata 'disusun' ditulis terpisah.",
                "suggestion": "Ubah 'di susun' menjadi 'disusun'.",
            }
        ]
        result, combined = self.build(findings)
        # The source file on disk is never written.
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertTrue(combined.startswith(self.original))
        with fitz.open(self.source) as before, fitz.open(stream=combined, filetype="pdf") as after:
            self.assertEqual(before.page_count, after.page_count)
            for index in range(before.page_count):
                self.assertEqual(before[index].get_text(), after[index].get_text())
        annotations = _annotations(combined)
        self.assertEqual(len(annotations), 1)
        page, kind, info = annotations[0]
        self.assertEqual((page, kind, info["title"]), (1, "Highlight", "Naskira"))
        self.assertIn("Temuan #1", info["content"])
        self.assertIn("Saran: Ubah 'di susun' menjadi 'disusun'.", info["content"])
        self.assertEqual((result.placed, result.notes), (1, 0))

    def test_stored_boxes_win_and_unlocated_findings_become_margin_notes(self):
        findings = [
            {
                "pdfPage": 2,
                "section": "Judul Tabel",
                "severity": "major",
                "evidence": "Judul tanpa kutipan.",
                "issue": "Jarak judul ke tabel terlalu rapat.",
                "suggestion": "Beri jarak.",
                "anchorBoxes": [[70, 88, 220, 104]],
            },
            {
                "pdfPage": 2,
                "section": "Grafis",
                "severity": "minor",
                "evidence": "Bendera tampak buram.",
                "issue": "Bendera buram.",
                "suggestion": "Ganti gambar bendera.",
                "needsVerification": True,
            },
        ]
        result, combined = self.build(findings)
        annotations = _annotations(combined)
        self.assertEqual([kind for _page, kind, _info in annotations], ["Highlight", "Text"])
        self.assertTrue(all(page == 2 for page, _kind, _info in annotations))
        self.assertIn("perlu dicek ulang", annotations[1][2]["content"])
        self.assertEqual((result.placed, result.notes), (1, 1))

    def test_comment_text_numbers_and_labels(self):
        text = comment_text(3, {"severity": "urgent", "section": "ISSN", "issue": "Salah.", "suggestion": "Perbaiki."})
        self.assertEqual(text, "Temuan #3 (Mendesak): ISSN\nSalah.\nSaran: Perbaiki.")


class AnchorBoxStorageTests(unittest.TestCase):
    def test_rule_boxes_are_saved_with_findings(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Database(Path(folder) / "db.sqlite3")
            database.initialize()
            chat = database.create_chat("Uji")
            database.replace_findings(
                chat["id"],
                [
                    {
                        "pdf_page": 1,
                        "section": "Isi Tabel",
                        "severity": "minor",
                        "evidence": "Sel berisi '-'.",
                        "issue": "Tanda hubung.",
                        "suggestion": "Ganti dengan en dash.",
                        "_bboxes": [(10, 20, 30, 40), None, (50, 60, 70, 80)],
                    }
                ],
            )
            finding = database.get_chat(chat["id"])["activeFindings"][0]
            self.assertEqual(finding["anchorBoxes"], [[10, 20, 30, 40], [50, 60, 70, 80]])


class CommentedPdfApiTests(unittest.TestCase):
    def setUp(self):
        api_flow.ApiFlowTests.setUp(self)

    create_chat = api_flow.ApiFlowTests.create_chat

    def upload(self, chat_id: str, content: bytes) -> None:
        response = self.client.post(
            f"/api/chats/{chat_id}/messages/stream",
            data={"message": ""},
            files={"file": ("Bab 1 Inflasi.pdf", content, "application/pdf")},
        )
        self.assertEqual(read_events(response)[-1]["type"], "complete")

    def download(self, chat_id: str) -> tuple[dict, bytes, object]:
        manifest = self.client.get(f"/api/chats/{chat_id}/annotated-pdf")
        self.assertEqual(manifest.status_code, 200, manifest.text)
        info = manifest.json()
        comments = self.client.get(
            f"/api/chats/{chat_id}/annotated-pdf/comments", params={"file": info["fileId"]}
        )
        self.assertEqual(comments.status_code, 200, comments.text)
        parts = []
        for index in range(info["chunkCount"]):
            chunk = self.client.get(
                f"/api/chats/{chat_id}/annotated-pdf/source/{index}",
                params={"file": info["fileId"]},
            )
            self.assertEqual(chunk.status_code, 200)
            parts.append(chunk.content)
        return info, b"".join(parts) + comments.content, comments

    def test_download_rebuilds_original_plus_comments_from_database(self):
        chat_id = self.create_chat()
        original = make_pdf()
        self.upload(chat_id, original)
        info, combined, comments = self.download(chat_id)
        self.assertEqual(info["fileName"], "Bab 1 Inflasi - komentar Naskira.pdf")
        self.assertEqual(info["sourceSize"], len(original))
        self.assertEqual(comments.headers["X-Naskira-Mode"], "incremental")
        self.assertTrue(combined.startswith(original))
        annotations = _annotations(combined)
        self.assertEqual(len(annotations), 1)
        self.assertEqual(annotations[0][1], "Highlight")
        self.assertIn("di susun", annotations[0][2]["content"])

    def test_chunks_split_large_sources(self):
        chat_id = self.create_chat()
        original = make_pdf()
        self.upload(chat_id, original)
        with patch.object(main, "ANNOTATED_PDF_CHUNK_BYTES", 256):
            info, combined, _comments = self.download(chat_id)
        self.assertGreater(info["chunkCount"], 1)
        self.assertTrue(combined.startswith(original))
        self.assertEqual(len(_annotations(combined)), 1)

    def test_errors_without_findings_or_source(self):
        chat_id = self.create_chat()
        response = self.client.get(f"/api/chats/{chat_id}/annotated-pdf")
        self.assertEqual(response.status_code, 409)
        self.upload(chat_id, make_pdf())
        with self.database.connect() as db:
            db.execute("UPDATE uploaded_files SET content_blob=NULL")
        response = self.client.get(f"/api/chats/{chat_id}/annotated-pdf")
        self.assertEqual(response.status_code, 410)
        self.assertIn("Unggah ulang", response.json()["detail"])

    def test_stale_file_id_is_rejected(self):
        chat_id = self.create_chat()
        self.upload(chat_id, make_pdf())
        response = self.client.get(
            f"/api/chats/{chat_id}/annotated-pdf/source/0", params={"file": "file_lama"}
        )
        self.assertEqual(response.status_code, 409)


if __name__ == "__main__":
    unittest.main()
