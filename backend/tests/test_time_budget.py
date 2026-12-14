"""Large PDFs: stop before the hosting time limit, save, and continue later."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.analysis_service import AnalysisService
from backend.app.database import Database
from backend.app.pdf_service import PdfDocument, PdfPage, PdfTextBlock
from backend.tests.test_rescreen_flow import settings


def make_document(path: Path, pages: int) -> PdfDocument:
    items = []
    for number in range(1, pages + 1):
        text = f"Halaman {number}: publikasi ini di susun untuk pengguna data."
        items.append(
            PdfPage(
                number,
                text,
                str(number),
                blocks=[PdfTextBlock(1, (72, 72, 430, 90), [text])],
            )
        )
    return PdfDocument(path, items)


class PageEchoProvider:
    """Returns one finding on the first page of each analysed group."""

    model = "openai/gpt-oss-20b"

    def __init__(self, delay: float = 0.0):
        self.delay = delay
        self.pages_seen: list[str] = []

    def chat_json(self, messages, _schema, **_kwargs):
        if self.delay:
            time.sleep(self.delay)
        content = messages[-1]["content"]
        self.pages_seen.append(content)
        page = 1
        for number in range(1, 50):
            if f"Halaman {number}:" in content:
                page = number
                break
        return {
            "summary": "",
            "findings": [
                {
                    "pdf_page": page,
                    "book_page": str(page),
                    "section": "Kata Pengantar",
                    "severity": "minor",
                    "evidence": f"Halaman {page}: publikasi ini di susun",
                    "issue": "Kata 'di susun' seharusnya ditulis serangkai.",
                    "suggestion": "Ubah 'di susun' menjadi 'disusun'.",
                    "needs_verification": False,
                    "evidence_source": "text",
                    "confidence": "high",
                }
            ],
        }

    def cancel(self, _request_id):
        return True


class TimeBudgetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.database = Database(root / "test.sqlite3")
        self.database.initialize()
        self.chat = self.database.create_chat("Publikasi besar")
        self.pdf_path = root / "besar.pdf"
        self.pdf_path.write_bytes(b"%PDF-1.4\nmock")
        self.file_record = self.database.add_uploaded_file(
            self.chat["id"], "besar.pdf", self.pdf_path, 100, "abc",
            content=b"%PDF-1.4\nmock",
        )
        self.document = make_document(self.pdf_path, 9)

    def tearDown(self):
        self.tmp.cleanup()

    async def collect(self, generator):
        events = []
        async for payload in generator:
            events.append(json.loads(payload.decode("utf-8")))
        return events

    async def test_stops_before_limit_and_continues_from_next_page(self):
        config = settings()
        config.batch_reserve_seconds = 10_000  # never enough time for group 2
        service = AnalysisService(self.database, PageEchoProvider(), config)
        with patch("backend.app.analysis_service.extract_pdf", return_value=self.document):
            events = await self.collect(
                service.analyze_pdf(
                    self.chat["id"], "Periksa", self.file_record, self.pdf_path,
                    deadline=time.monotonic() + 60,
                )
            )
        self.assertEqual(events[-1]["type"], "complete")
        summary = events[-1]["message"]["summary"]
        self.assertIn("batas waktu server", summary)
        self.assertIn("lanjutkan pemeriksaan", summary)
        state = self.database.get_chat(self.chat["id"])["analysisState"]
        self.assertEqual(state["status"], "partial")
        self.assertEqual(state["resumeFromPage"], 4)

        # "lanjutkan pemeriksaan" checks only the pages that were left.
        provider = PageEchoProvider()
        service = AnalysisService(self.database, provider, settings())
        with patch("backend.app.analysis_service.extract_pdf", return_value=self.document):
            events = await self.collect(
                service.follow_up(self.chat["id"], "lanjutkan pemeriksaan")
            )
        self.assertEqual(events[-1]["type"], "complete")
        first_prompt = provider.pages_seen[0]
        self.assertIn("Halaman 4:", first_prompt)
        self.assertNotIn("Halaman 1:", first_prompt)
        chat = self.database.get_chat(self.chat["id"])
        self.assertEqual(chat["analysisState"]["resumeFromPage"], 0)
        pages = sorted({item["pdfPage"] for item in chat["activeFindings"]})
        self.assertIn(1, pages)
        self.assertIn(4, pages)

    async def test_slow_ai_call_is_cut_at_deadline_with_clear_message(self):
        service = AnalysisService(self.database, PageEchoProvider(delay=4), settings())
        started = time.monotonic()
        with patch("backend.app.analysis_service.extract_pdf", return_value=self.document):
            events = await self.collect(
                service.analyze_pdf(
                    self.chat["id"], "Periksa", self.file_record, self.pdf_path,
                    deadline=time.monotonic() + 1.5,
                )
            )
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual(events[-1]["type"], "complete")
        self.assertIn("lanjutkan pemeriksaan", events[-1]["message"]["summary"])
        state = self.database.get_chat(self.chat["id"])["analysisState"]
        self.assertEqual(state["resumeFromPage"], 1)

    async def test_plain_lanjut_without_pending_pages_is_normal_chat(self):
        class TextProvider(PageEchoProvider):
            def chat_stream(self, _messages, **_kwargs):
                yield "Baik."

        provider = TextProvider()
        service = AnalysisService(self.database, provider, settings())
        events = await self.collect(service.follow_up(self.chat["id"], "lanjut"))
        self.assertEqual(events[-1]["type"], "complete")
        self.assertEqual(provider.pages_seen, [])


if __name__ == "__main__":
    unittest.main()
