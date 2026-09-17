from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.app.analysis_service import AnalysisService
from backend.app.database import Database
from backend.app.ollama_provider import OllamaCancelled
from backend.app.pdf_service import PdfDocument, PdfPage


class BlockingProvider:
    model = "test-model"

    def __init__(self):
        self.started = threading.Event()
        self.cancelled_request = None

    def chat_json(self, _messages, _schema, *, request_id=None, cancel_event=None, **_kwargs):
        self.started.set()
        while cancel_event is not None and not cancel_event.wait(0.01):
            pass
        raise OllamaCancelled("dibatalkan")

    def cancel(self, request_id):
        self.cancelled_request = request_id
        return True


class CancellationFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_active_generation_can_be_cancelled_in_same_chat(self):
        with tempfile.TemporaryDirectory() as temporary:
            database = Database(Path(temporary) / "test.sqlite3")
            database.initialize()
            chat = database.create_chat("Uji pembatalan", model="test-model")
            file_record = database.add_uploaded_file(
                chat["id"], "contoh.pdf", Path(temporary) / "contoh.pdf", 100, "abc"
            )
            provider = BlockingProvider()
            settings = SimpleNamespace(
                max_analysis_pages=0,
                pages_per_batch=6,
                max_chars_per_batch=12000,
                max_chars_per_page=1200,
                first_batch_pages=2,
                max_analysis_minutes=15,
                visual_analysis=False,
                visual_max_pages=0,
                visual_scale=1.0,
                max_findings_per_batch=6,
                progress_interval_seconds=1,
                ollama_followup_num_predict=256,
            )
            service = AnalysisService(database, provider, settings)
            document = PdfDocument(
                path=Path(temporary) / "contoh.pdf",
                pages=[PdfPage(1, "Nomor katalog 9302020.11")],
            )

            async def consume():
                events = []
                async for payload in service.analyze_pdf(
                    chat["id"], "Periksa publikasi", file_record, document.path
                ):
                    events.append(json.loads(payload.decode("utf-8")))
                return events

            with patch("backend.app.analysis_service.extract_pdf", return_value=document):
                task = asyncio.create_task(consume())
                started = await asyncio.to_thread(provider.started.wait, 1)
                self.assertTrue(started)
                self.assertTrue(service.cancel(chat["id"]))
                events = await asyncio.wait_for(task, timeout=2)

            self.assertTrue(provider.cancelled_request.startswith(f"{chat['id']}:"))
            self.assertTrue(any(event["type"] == "cancelled" for event in events))
            saved = database.get_chat(chat["id"])
            self.assertEqual(saved["messages"][-1]["text"], "Pemeriksaan dibatalkan sebelum ada kelompok yang selesai.")


if __name__ == "__main__":
    unittest.main()
