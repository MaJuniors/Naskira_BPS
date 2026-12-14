import json
import tempfile
import unittest
from pathlib import Path

from backend.app.analysis_service import AnalysisService
from backend.app.database import Database
from backend.tests.test_recall_flow import settings
from backend.tests.test_style_rules import _make_pdf


class DropEverythingVerifier:
    """First pass proposes nothing; the verifier would reject everything."""

    model = "test-model"

    def __init__(self):
        self.calls = 0
        self.prompts = []

    def chat_json(self, messages, _schema, **_kwargs):
        self.calls += 1
        self.prompts.append(messages[-1]["content"])
        return {"summary": "", "findings": []}

    def cancel(self, _request_id):
        return True


class StyleRuleFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_rule_findings_are_saved_with_pedoman_reference(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        database = Database(root / "test.sqlite3")
        database.initialize()
        chat = database.create_chat("Uji aturan", model="test-model")
        pdf_path = root / "contoh.pdf"
        _make_pdf(pdf_path)
        file_record = database.add_uploaded_file(
            chat["id"], "contoh.pdf", pdf_path, pdf_path.stat().st_size, "abc"
        )
        provider = DropEverythingVerifier()
        service = AnalysisService(database, provider, settings())
        events = []
        async for payload in service.analyze_pdf(
            chat["id"], "Periksa semua kesalahan", file_record, pdf_path
        ):
            events.append(json.loads(payload.decode("utf-8")))
        saved = database.get_chat(chat["id"])["activeFindings"]
        self.assertTrue(any(event["type"] == "complete" for event in events))
        sections = {item["section"] for item in saved}
        self.assertIn("Isi Tabel", sections)
        dash = [item for item in saved if "en dash" in item["issue"]]
        self.assertTrue(dash)
        self.assertIn("PDF 109", dash[0]["guideRef"])
        self.assertFalse(dash[0]["needsVerification"])
        # The discovery prompt now carries the Pedoman checklist.
        self.assertIn("DAFTAR PERIKSA BPS", provider.prompts[0])


class AlwaysFailingProvider:
    """Simulates Groq rate limits/timeouts on every call."""

    model = "test-model"

    def chat_json(self, *_args, **_kwargs):
        from backend.app.ollama_provider import OllamaError

        raise OllamaError("429 Too Many Requests")

    def cancel(self, _request_id):
        return True


class RuleFindingsSurviveAIFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_rule_findings_saved_even_when_every_ai_call_fails(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        database = Database(root / "test.sqlite3")
        database.initialize()
        chat = database.create_chat("Uji gagal AI", model="test-model")
        pdf_path = root / "contoh.pdf"
        _make_pdf(pdf_path)
        record = database.add_uploaded_file(
            chat["id"], "contoh.pdf", pdf_path, pdf_path.stat().st_size, "abc"
        )
        service = AnalysisService(database, AlwaysFailingProvider(), settings())
        events = []
        async for payload in service.analyze_pdf(chat["id"], "Periksa", record, pdf_path):
            events.append(json.loads(payload.decode("utf-8")))
        saved = database.get_chat(chat["id"])["activeFindings"]
        self.assertTrue(any("en dash" in item["issue"] for item in saved))
        self.assertFalse(any(event["type"] == "error" for event in events), events[-1])


if __name__ == "__main__":
    unittest.main()
