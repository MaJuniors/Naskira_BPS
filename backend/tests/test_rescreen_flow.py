from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.app.analysis_service import AnalysisService
from backend.app.database import Database
from backend.app.pdf_service import PdfDocument, PdfPage, PdfTextBlock


class RoutedProvider:
    model = "gemma4:31b"

    def __init__(self):
        self.models: list[str | None] = []

    def chat_json(self, _messages, _schema, *, model=None, **_kwargs):
        self.models.append(model)
        return {
            "summary": "",
            "findings": [
                {
                    "pdf_page": 1,
                    "book_page": "1",
                    "section": "Kata Pengantar",
                    "severity": "minor",
                    "evidence": "Tertulis 'di susun' pada paragraf pembuka.",
                    "issue": "Kata kerja berimbuhan 'disusun' ditulis terpisah.",
                    "suggestion": "Ubah 'di susun' menjadi 'disusun'.",
                    "needs_verification": False,
                    "evidence_source": "text",
                    "confidence": "high",
                }
            ],
        }

    def cancel(self, _request_id):
        return True


def settings():
    return SimpleNamespace(
        max_analysis_pages=0,
        pages_per_batch=6,
        max_chars_per_batch=12000,
        max_chars_per_page=1800,
        first_batch_pages=3,
        max_analysis_minutes=10,
        visual_analysis=False,
        visual_max_pages=0,
        visual_pages_per_batch=2,
        visual_scale=1.0,
        max_findings_per_batch=20,
        progress_interval_seconds=1,
        ollama_num_predict=2048,
        ollama_followup_num_predict=320,
        ollama_quick_num_predict=96,
        groq_analysis_model="openai/gpt-oss-20b",
        groq_chat_model="openai/gpt-oss-20b",
        groq_verifier_model="openai/gpt-oss-120b",
        rag_max_chunks=8,
        rag_chunk_chars=900,
        crosscheck_enabled=True,
    )


class RescreenFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_page_request_rechecks_pdf_and_only_adds_findings(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = Database(root / "test.sqlite3")
            database.initialize()
            chat = database.create_chat("Publikasi", model="gemma4:31b")
            database.merge_findings(
                chat["id"],
                [
                    {
                        "pdf_page": 1,
                        "book_page": "1",
                        "section": "Judul",
                        "severity": "minor",
                        "evidence": "Judul  Publikasi",
                        "issue": "Terdapat spasi ganda pada judul.",
                        "suggestion": "Ubah dua spasi menjadi satu spasi.",
                    }
                ],
            )
            database.add_uploaded_file(
                chat["id"],
                "contoh.pdf",
                root / "sudah-dihapus.pdf",
                100,
                "abc",
                content=b"%PDF-1.4\nmock",
            )
            page = PdfPage(
                1,
                "Publikasi ini di susun untuk pengguna data.",
                "1",
                blocks=[
                    PdfTextBlock(
                        1,
                        (72, 72, 430, 90),
                        ["Publikasi ini di susun untuk pengguna data."],
                    )
                ],
            )
            document = PdfDocument(root / "sudah-dihapus.pdf", [page])
            provider = RoutedProvider()
            service = AnalysisService(database, provider, settings())
            events = []

            with patch("backend.app.analysis_service.extract_pdf", return_value=document):
                async for payload in service.follow_up(
                    chat["id"], "Saya menemukan typo, cek ulang halaman PDF 1."
                ):
                    events.append(json.loads(payload.decode("utf-8")))

            saved = database.get_chat(chat["id"])
            self.assertEqual(len(saved["activeFindings"]), 2)
            self.assertTrue(any(event["type"] == "complete" for event in events))
            # Analysis and verification are routed to the configured Groq IDs;
            # no Ollama-style ID such as "gpt-oss:20b" may reach the provider.
            self.assertIn("openai/gpt-oss-20b", provider.models)
            self.assertIn("openai/gpt-oss-120b", provider.models)
            self.assertFalse(any(":" in str(model) for model in provider.models))
            self.assertEqual(saved["analysisState"]["runCount"], 1)


if __name__ == "__main__":
    unittest.main()
