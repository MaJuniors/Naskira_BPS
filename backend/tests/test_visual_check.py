import json
import tempfile
import unittest
from pathlib import Path

import fitz

from backend.app.analysis_service import AnalysisService
from backend.app.database import Database
from backend.app.visual_check import grounded_visual_findings, select_visual_pages
from backend.tests.test_recall_flow import settings


def _flag_pdf(path: Path) -> None:
    document = fitz.open()
    document.new_page(width=480, height=680).insert_text((40, 60), "Halaman teks saja.", fontsize=10)
    page = document.new_page(width=480, height=680)
    pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 12, 8), False)
    pixmap.set_rect(pixmap.irect, (200, 30, 30))
    for index, name in enumerate(["Thailand", "Jerman", "Malaysia"]):
        top = 80 + index * 40
        page.insert_image(fitz.Rect(40, top, 64, top + 16), pixmap=pixmap)
        page.insert_text((72, top + 12), name, fontsize=10)
    document.save(path)
    document.close()


class GroqProvider:
    """Fake named like the real provider so the visual check is enabled."""

    model = "test-model"

    def __init__(self):
        self.vision_calls = []

    def chat_json(self, messages, _schema, **kwargs):
        if kwargs.get("model") == "qwen/qwen3.8-27b":
            self.vision_calls.append(messages)
            return {
                "findings": [
                    {"pdf_page": 2, "label": "Thailand", "issue": "Bendera di samping Thailand bukan bendera Thailand.", "suggestion": "Ganti dengan bendera Thailand yang benar."},
                    {"pdf_page": 2, "label": "Taiwan", "issue": "Bendera Taiwan perlu dihapus.", "suggestion": "Hapus bendera."},
                ]
            }
        return {"summary": "", "findings": []}

    def cancel(self, _request_id):
        return True


class VisualCheckTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.pdf = self.root / "bendera.pdf"
        _flag_pdf(self.pdf)

    def tearDown(self):
        self.temporary.cleanup()

    def test_only_pages_with_small_images_are_selected(self):
        self.assertEqual(select_visual_pages(self.pdf, [1, 2], 3), [2])

    def test_label_not_on_page_is_dropped(self):
        raw = {"findings": [{"pdf_page": 2, "label": "Badang", "issue": "x", "suggestion": "y"}]}
        self.assertEqual(grounded_visual_findings(raw, {2: "Thailand Jerman"}), [])

    async def test_visual_findings_reach_saved_results_grounded(self):
        database = Database(self.root / "test.sqlite3")
        database.initialize()
        chat = database.create_chat("Uji visual", model="test-model")
        record = database.add_uploaded_file(chat["id"], "bendera.pdf", self.pdf, self.pdf.stat().st_size, "abc")
        options = settings()
        options.visual_check_enabled = True
        options.visual_check_max_pages = 3
        options.groq_vision_model = "qwen/qwen3.8-27b"
        provider = GroqProvider()
        service = AnalysisService(database, provider, options)
        async for _payload in service.analyze_pdf(chat["id"], "Periksa", record, self.pdf):
            pass
        self.assertEqual(len(provider.vision_calls), 1)
        self.assertEqual(len(provider.vision_calls[0][0]["images"]), 1)
        saved = database.get_chat(chat["id"])["activeFindings"]
        visual = [item for item in saved if item["section"] == "Grafis/Infografis"]
        self.assertEqual(len(visual), 1)
        self.assertIn("Thailand", visual[0]["evidence"])
        self.assertFalse(any("Taiwan" in item["evidence"] for item in saved))


if __name__ == "__main__":
    unittest.main()
