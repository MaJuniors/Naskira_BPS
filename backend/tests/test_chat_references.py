"""Chat answers use the Referensi AI index and show which passages they used."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from backend.app.analysis_service import (
    AnalysisService,
    reference_excerpt,
    select_relevant_references,
)
from backend.app.database import Database
from backend.app.knowledge_service import KnowledgeService
from backend.tests.test_follow_up_edits import ScriptedProvider
from backend.tests.test_rescreen_flow import settings


class ChatReferenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.database = Database(root / "naskira.db")
        self.database.initialize()
        source = root / "pedoman.txt"
        source.write_text(
            "Satuan mata uang ditulis Rp tanpa spasi sebelum angka, misalnya Rp13.261. "
            "Angka ribuan dipisahkan dengan titik.\f"
            "Judul tabel ditulis rata kiri dengan huruf kapital pada setiap kata.",
            encoding="utf-8",
        )
        KnowledgeService(self.database, root / "knowledge").import_file(
            source, "Pedoman Publikasi.txt", knowledge_kind="official"
        )
        self.chat = self.database.create_chat("Uji")

    def tearDown(self):
        self.tmp.cleanup()

    async def ask(self, message):
        provider = ScriptedProvider(text="Rupiah ditulis tanpa spasi [1].")
        service = AnalysisService(self.database, provider, settings())
        events = []
        async for payload in service.follow_up(self.chat["id"], message):
            events.append(json.loads(payload.decode("utf-8")))
        return provider, events

    async def test_rule_question_gets_reference_passages_and_sources(self):
        provider, events = await self.ask(
            "Bagaimana aturan penulisan mata uang rupiah dan angka ribuan?"
        )
        self.assertIn("CUPLIKAN REFERENSI AI", provider.prompts[-1])
        self.assertIn("tanpa spasi sebelum angka", provider.prompts[-1])
        message = events[-1]["message"]
        self.assertEqual(message["kind"], "text")
        self.assertEqual(message["references"][0]["name"], "Pedoman Publikasi.txt")
        self.assertEqual(message["references"][0]["kindLabel"], "Pedoman resmi")
        stored = self.database.get_chat(self.chat["id"])["messages"][-1]
        self.assertEqual(stored["references"][0]["name"], "Pedoman Publikasi.txt")

    async def test_unrelated_question_shows_no_sources(self):
        provider, events = await self.ask("Berapa jumlah temuan yang masih tersisa sekarang?")
        self.assertNotIn("references", events[-1]["message"])
        self.assertIn("Tidak ada cuplikan referensi", provider.prompts[-1])


class ReferenceHelperTests(unittest.TestCase):
    def test_single_shared_word_is_not_enough_for_chat(self):
        chunks = [{"content": "Tabel disajikan rata kiri."}, {"content": "Mata uang rupiah ditulis Rp."}]
        selected = select_relevant_references("penulisan mata uang rupiah", chunks)
        self.assertEqual(selected, [chunks[1]])

    def test_excerpt_centres_on_query_word(self):
        content = "awal " * 200 + "rupiah ditulis tanpa spasi " + "akhir " * 200
        excerpt = reference_excerpt(content, "rupiah", max_chars=120)
        self.assertIn("rupiah", excerpt)
        self.assertTrue(excerpt.startswith("…") and excerpt.endswith("…"))


if __name__ == "__main__":
    unittest.main()
