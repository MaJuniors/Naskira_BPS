import tempfile
import unittest
from pathlib import Path

import fitz

from backend.app.pdf_service import extract_pdf
from backend.app.style_rules import build_style_context, detect_style_findings


class HiddenTextTests(unittest.TestCase):
    def test_white_text_on_white_page_is_ignored_but_white_on_banner_is_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "hidden.pdf"
            document = fitz.open()
            page = document.new_page(width=480, height=680)
            page.insert_text((40, 60), "Katalog: 5203029", fontsize=11)
            # Leftover copy set in white: present in the text layer, invisible.
            page.insert_text((140, 60), "5203029", fontsize=11, color=(1, 1, 1))
            page.draw_rect(fitz.Rect(30, 100, 300, 130), color=None, fill=(0.1, 0.3, 0.6))
            page.insert_text((40, 120), "Judul di atas pita biru", fontsize=11, color=(1, 1, 1))
            document.save(path)
            document.close()

            text = extract_pdf(path).pages[0].text

        self.assertIn("Katalog: 5203029", text)
        self.assertEqual(text.count("5203029"), 1)
        self.assertIn("Judul di atas pita biru", text)


class InTextFigureReferenceTests(unittest.TestCase):
    def _findings(self, writer):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "caption.pdf"
            document = fitz.open()
            page = document.new_page(width=480, height=680)
            writer(page)
            document.save(path)
            document.close()
            context = build_style_context(path)
            return detect_style_findings(path, [1], context)

    def test_sentence_that_wraps_onto_gambar_is_not_a_title(self):
        def writer(page):
            # One paragraph (one text block) whose second line starts with
            # "Gambar 3.2." because of line wrapping.
            page.insert_textbox(
                fitz.Rect(40, 40, 250, 200),
                "Sebaran produktivitas kedelai dapat terlihat jelas pada\n"
                "Gambar 3.2. Rata-rata produktivitas kedelai tertinggi\n"
                "yaitu di atas 20,00 ku/ha terdapat di 4 provinsi.",
                fontsize=10,
            )

        findings = self._findings(writer)
        self.assertFalse([item for item in findings if item["_rule"] == "title_case"])

    def test_gambar_followed_by_lowercase_verb_is_not_a_title(self):
        def writer(page):
            page.insert_text((40, 60), "Gambar 3.9 menunjukkan tingkat produktivitas", fontsize=10)

        findings = self._findings(writer)
        self.assertFalse([item for item in findings if item["_rule"] == "title_case"])

    def test_real_caption_is_still_checked(self):
        def writer(page):
            page.insert_text((40, 60), "Gambar 3.2 Rata-rata Produktivitas kedelai Menurut Provinsi", fontname="hebo", fontsize=10)

        findings = self._findings(writer)
        flagged = [item["evidence"] for item in findings if item["_rule"] == "title_case"]
        self.assertTrue(any("'kedelai'" in evidence for evidence in flagged))

    def test_caption_word_on_chapter_opener_is_not_a_foreign_term(self):
        def writer(page):
            for y in (60, 90, 120):
                page.insert_text((40, y), "Tabel", fontname="hebi", fontsize=14)
            page.insert_text((40, 200), "Tabel", fontname="hebo", fontsize=12)

        findings = self._findings(writer)
        self.assertFalse(
            [item for item in findings if item["_rule"] == "foreign_italic" and "Tabel" in item["evidence"]]
        )


if __name__ == "__main__":
    unittest.main()
