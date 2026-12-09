from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import fitz

from backend.app.pdf_service import BOOK_PAGE_NOT_DETECTED, extract_pdf


class PdfServiceTests(unittest.TestCase):
    def test_detects_footer_numbers_and_fills_only_proven_gap(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "pages.pdf"
            document = fitz.open()
            for footer in ("10", None, "12", None):
                page = document.new_page(width=595, height=842)
                page.insert_text((72, 90), "Isi publikasi BPS", fontsize=11)
                if footer:
                    page.insert_text((290, 820), footer, fontsize=10)
            document.save(path)
            document.close()

            parsed = extract_pdf(path)

        self.assertEqual(parsed.pages[0].book_page_candidate, "10")
        self.assertEqual(parsed.pages[1].book_page_candidate, "11")
        self.assertEqual(parsed.pages[2].book_page_candidate, "12")
        self.assertEqual(parsed.pages[3].book_page_candidate, BOOK_PAGE_NOT_DETECTED)

    def test_layout_blocks_keep_separate_visual_labels_separate(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "chart.pdf"
            document = fitz.open()
            page = document.new_page(width=595, height=842)
            page.insert_text((72, 120), "Idul Fitri:", fontsize=11)
            page.insert_text((320, 400), "31 Maret - 1 April", fontsize=11)
            page.draw_rect((60, 90, 540, 500))
            for offset in range(18):
                x = 80 + offset * 20
                page.draw_line((x, 180), (x, 460))
            document.save(path)
            document.close()

            parsed = extract_pdf(path)

        extracted = parsed.pages[0]
        self.assertGreaterEqual(len(extracted.blocks), 2)
        self.assertIn("[BLOK 1", extracted.layout_text)
        self.assertFalse(
            any(
                "Idul Fitri: 31 Maret" in segment
                for segment in extracted.exact_segments
            )
        )
        self.assertTrue(extracted.needs_vision)


if __name__ == "__main__":
    unittest.main()
