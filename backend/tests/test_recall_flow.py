from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.app.analysis_service import AnalysisService
from backend.app.database import Database
from backend.app.ollama_provider import OllamaError
from backend.app.pdf_service import PdfDocument, PdfPage


class CandidateProvider:
    model = "test-model"

    def __init__(self, fail_first: bool = False):
        self.fail_first = fail_first
        self.calls = 0

    def chat_json(self, _messages, _schema, **_kwargs):
        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise OllamaError("uji timeout kelompok")
        return {
            "summary": "",
            "findings": [
                {
                    "pdf_page": 1,
                    "book_page": "1",
                    "section": "Judul Tabel",
                    "severity": "minor",
                    "evidence": (
                        "Judul tabel memuat kata kelompok pada frasa "
                        "Penduduk Menurut kelompok Umur."
                    ),
                    "issue": (
                        "Kata kelompok pada judul tabel menggunakan huruf kecil."
                    ),
                    "suggestion": "Ubah 'kelompok' menjadi 'Kelompok'.",
                    "needs_verification": False,
                }
            ],
        }

    def cancel(self, _request_id):
        return True


def settings():
    return SimpleNamespace(
        max_analysis_pages=0,
        pages_per_batch=8,
        max_chars_per_batch=12000,
        max_chars_per_page=1500,
        first_batch_pages=3,
        max_analysis_minutes=25,
        visual_analysis=False,
        visual_max_pages=0,
        visual_scale=1.0,
        max_findings_per_batch=16,
        progress_interval_seconds=1,
        ollama_num_predict=2816,
        ollama_followup_num_predict=256,
        rag_max_chunks=8,
        rag_chunk_chars=900,
        crosscheck_enabled=True,
    )


class RecallFlowTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, fail_first: bool):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        database = Database(root / "test.sqlite3")
        database.initialize()
        chat = database.create_chat("Uji recall", model="test-model")
        pdf_path = root / "contoh.pdf"
        file_record = database.add_uploaded_file(
            chat["id"], "contoh.pdf", pdf_path, 100, "abc"
        )
        document = PdfDocument(
            path=pdf_path,
            pages=[PdfPage(1, "Tabel 1 Penduduk Menurut kelompok Umur", "1")],
        )
        provider = CandidateProvider(fail_first=fail_first)
        service = AnalysisService(database, provider, settings())
        events = []
        with patch("backend.app.analysis_service.extract_pdf", return_value=document):
            async for payload in service.analyze_pdf(
                chat["id"], "Periksa semua kesalahan", file_record, pdf_path
            ):
                events.append(json.loads(payload.decode("utf-8")))
        return database, chat, provider, events

    async def test_unsupported_style_candidate_is_kept_for_verification(self):
        database, chat, provider, events = await self._run(False)
        saved = database.get_chat(chat["id"])["activeFindings"]
        self.assertEqual(provider.calls, 2)
        self.assertEqual(len(saved), 1)
        self.assertTrue(saved[0]["needsVerification"])
        self.assertTrue(any(event["type"] == "complete" for event in events))

    async def test_failed_group_gets_one_compact_retry(self):
        database, chat, provider, events = await self._run(True)
        saved = database.get_chat(chat["id"])["activeFindings"]
        self.assertEqual(provider.calls, 3)
        self.assertEqual(len(saved), 1)
        self.assertTrue(
            any(
                event.get("label") == "Mengulang kelompok secara ringkas"
                for event in events
            )
        )
        final_message = database.get_chat(chat["id"])["messages"][-1]
        self.assertNotIn("kelompok gagal", final_message.get("summary") or "")


if __name__ == "__main__":
    unittest.main()
