"""Follow-up chat: numbered edits, ambiguous requests, malformed AI output."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from backend.app.analysis_service import (
    AnalysisService,
    _apply_follow_up_edits,
    _follow_up_context,
    _parse_follow_up_edits,
)
from backend.app.database import Database
from backend.tests.test_rescreen_flow import settings


def make_finding(number: int) -> dict:
    return {
        "pdf_page": number,
        "book_page": str(number),
        "section": f"Bagian {number}",
        "severity": "minor",
        "evidence": f"Bukti {number}",
        "issue": f"Kesalahan ejaan nomor {number} pada paragraf.",
        "suggestion": f"Ubah kata salah{number} menjadi benar{number}.",
        "needs_verification": False,
        "evidence_source": "text",
        "confidence": "high",
    }


class ScriptedProvider:
    model = "openai/gpt-oss-20b"

    def __init__(self, json_result=None, text="Baik."):
        self.json_result = json_result
        self.text = text
        self.prompts: list[str] = []

    def chat_json(self, messages, _schema, **_kwargs):
        self.prompts.append(messages[-1]["content"])
        return self.json_result

    def chat_stream(self, messages, **_kwargs):
        self.prompts.append(messages[-1]["content"])
        yield self.text

    def cancel(self, _request_id):
        return True


class FollowUpEditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.tmp.name) / "naskira.db")
        self.database.initialize()
        self.chat = self.database.create_chat("Uji")
        self.database.replace_findings(
            self.chat["id"], [make_finding(n) for n in range(1, 13)]
        )

    def tearDown(self):
        self.tmp.cleanup()

    async def run_follow_up(self, provider, message):
        service = AnalysisService(self.database, provider, settings())
        events = []
        async for payload in service.follow_up(self.chat["id"], message):
            events.append(json.loads(payload.decode("utf-8")))
        return events, self.database.get_chat(self.chat["id"])

    async def test_delete_by_number_keeps_other_findings(self):
        provider = ScriptedProvider(
            {"reply": "Temuan nomor 2 sudah saya hapus.", "edits": [{"nomor": 2, "aksi": "hapus"}]}
        )
        events, chat = await self.run_follow_up(provider, "hapus temuan nomor 2")
        issues = [item["issue"] for item in chat["activeFindings"]]
        self.assertEqual(len(issues), 11)
        self.assertNotIn("Kesalahan ejaan nomor 2 pada paragraf.", issues)
        self.assertEqual(events[-1]["type"], "complete")
        self.assertIn("Total temuan aktif sekarang 11", events[-1]["message"]["summary"])

    async def test_update_changes_only_requested_fields(self):
        provider = ScriptedProvider(
            {"reply": "Sudah diubah.", "edits": [{"nomor": 5, "aksi": "ubah", "saran": "Saran baru."}]}
        )
        _events, chat = await self.run_follow_up(provider, "ubah saran temuan nomor 5")
        finding = chat["activeFindings"][4]
        self.assertEqual(finding["suggestion"], "Saran baru.")
        self.assertEqual(finding["issue"], "Kesalahan ejaan nomor 5 pada paragraf.")
        self.assertEqual(finding["evidence"], "Bukti 5")
        self.assertEqual(len(chat["activeFindings"]), 12)

    async def test_ambiguous_request_changes_nothing_and_asks(self):
        provider = ScriptedProvider(
            {"reply": "Temuan nomor berapa yang ingin dihapus?", "edits": []}
        )
        events, chat = await self.run_follow_up(
            provider, "bisakah kamu hapus salah satu yang saya minta?"
        )
        self.assertEqual(len(chat["activeFindings"]), 12)
        self.assertEqual(events[-1]["type"], "complete")
        self.assertEqual(events[-1]["message"]["kind"], "text")
        self.assertIn("nomor berapa", events[-1]["message"]["text"])
        # The model saw every finding, not only a relevant subset.
        self.assertIn('"nomor": 12', provider.prompts[-1])

    async def test_malformed_output_from_screenshot_does_not_crash(self):
        # Old-style output: no reply, findings echoed without pdf_page.
        provider = ScriptedProvider(
            {
                "finalize": False,
                "replace_findings": True,
                "findings": [{"id": "finding_x", "confidence": "high"}],
            }
        )
        events, chat = await self.run_follow_up(provider, "hapus salah satu")
        self.assertEqual(events[-1]["type"], "complete")
        self.assertEqual(len(chat["activeFindings"]), 12)
        self.assertIn("nomor temuan", events[-1]["message"]["text"])

    async def test_plain_question_sees_all_findings(self):
        provider = ScriptedProvider(text="Ada 12 temuan.")
        events, _chat = await self.run_follow_up(provider, "ada beberapa kesalahan")
        self.assertEqual(events[-1]["type"], "complete")
        self.assertIn('"nomor": 12', provider.prompts[-1])
        self.assertIn("SELURUH 12 temuan", provider.prompts[-1])


    async def test_user_correction_removes_finding_instead_of_insisting(self):
        # Screenshot: "Rp13.261 tidak menggunakan spasi temuan yang benar".
        provider = ScriptedProvider(
            {
                "reply": "Baik, Rp13.261 tanpa spasi sudah benar; temuan nomor 4 saya hapus.",
                "edits": [{"nomor": 4, "aksi": "hapus"}],
            }
        )
        events, chat = await self.run_follow_up(
            provider, "Rp13.261 tidak menggunakan spasi temuan yang benar"
        )
        self.assertEqual(len(chat["activeFindings"]), 11)
        self.assertEqual(events[-1]["message"]["kind"], "findings")
        self.assertIn("keputusannya final", provider.prompts[-1])
        self.assertIn('"bukti"', provider.prompts[-1])


class FollowUpHelperTests(unittest.TestCase):
    def test_parse_accepts_english_keys_and_skips_invalid(self):
        result = _parse_follow_up_edits(
            {
                "reply": "ok",
                "edits": [
                    {"number": 1, "action": "delete"},
                    {"nomor": "x"},
                    "bukan objek",
                ],
            }
        )
        self.assertEqual(len(result.edits), 1)
        self.assertEqual(result.edits[0].aksi, "hapus")

    def test_out_of_range_numbers_are_reported(self):
        findings = [{"issue": "a"}, {"issue": "b"}]
        result = _parse_follow_up_edits({"edits": [{"nomor": 9, "aksi": "hapus"}]})
        output, report = _apply_follow_up_edits(findings, result)
        self.assertEqual(output, findings)
        self.assertEqual(report["ignored"], [9])

    def test_keep_only_filters(self):
        findings = [{"issue": str(n)} for n in range(5)]
        result = _parse_follow_up_edits({"keep_only": [2, 4]})
        output, report = _apply_follow_up_edits(findings, result)
        self.assertEqual([item["issue"] for item in output], ["1", "3"])
        self.assertEqual(report["deleted"], [1, 3, 5])

    def test_large_lists_use_relevant_subset(self):
        findings = [{"section": f"S{n}", "issue": f"isu {n}"} for n in range(60)]
        compact, note = _follow_up_context("cek temuan nomor 7", findings)
        self.assertEqual([item["nomor"] for item in compact], [7])
        self.assertIn("Total temuan aktif 60", note)


class CorrectionRoutingTests(unittest.TestCase):
    def test_corrections_without_command_words_use_structured_path(self):
        from backend.app.analysis_service import _requires_structured_follow_up

        for message in (
            "Rp13.261 tidak menggunakan spasi temuan yang benar",
            "temuan 4 saran perbaikan Rp13.261 Rp dan nilai digabung",
            "temuan nomor 2 salah, itu sudah benar",
            "seharusnya pakai en dash",
        ):
            self.assertTrue(_requires_structured_follow_up(message), message)
        for message in ("ada beberapa kesalahan", "apa dasar pedoman temuan 3?", "jelaskan temuan urgent"):
            self.assertFalse(_requires_structured_follow_up(message), message)


if __name__ == "__main__":
    unittest.main()
