"""End-to-end API tests through FastAPI (no network, fake Groq provider)."""

from __future__ import annotations

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fitz
from fastapi.testclient import TestClient

from backend.app import main
from backend.app.analysis_service import AnalysisService
from backend.app.blob_upload import BlobUploadError, generate_client_token
from backend.app.database import Database
from backend.app.knowledge_service import KnowledgeService


FINDING = {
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


class FakeGroqProvider:
    model = "openai/gpt-oss-20b"

    def __init__(self):
        self.models: list[str | None] = []

    def chat_stream(self, _messages, *, model=None, **_kwargs):
        self.models.append(model)
        yield "Halo, "
        yield "saya Naskira."

    def chat_json(self, _messages, schema, *, model=None, **_kwargs):
        self.models.append(model)
        if "reply" in schema.get("properties", {}):
            return {"reply": "Tidak ada perubahan temuan.", "replace_findings": False}
        return {"summary": "", "findings": [FINDING]}

    def cancel(self, _request_id):
        return True

    def health(self, models=None):
        return {"status": "ready", "ready": True, "models": list(models or [])}


def make_pdf(text: str = "Publikasi ini di susun untuk pengguna data.") -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    content = document.tobytes()
    document.close()
    return content


class FakeBlobStorage:
    def __init__(self, content: bytes):
        self.content = content
        self.downloaded: list[str] = []
        self.deleted: list[str] = []

    def download(self, pathname, destination, max_bytes):
        self.downloaded.append(pathname)
        if len(self.content) > max_bytes:
            raise BlobUploadError("Ukuran file melebihi batas.", status_code=413)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(self.content)
        return len(self.content), "sha"

    def delete(self, pathname):
        self.deleted.append(pathname)

    def delete_stale(self, *_args, **_kwargs):
        return 0


def read_events(response) -> list[dict]:
    return [json.loads(line) for line in response.text.splitlines() if line.strip()]


class ApiFlowTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.settings = dataclasses.replace(
            main.settings,
            data_dir=root,
            database_url="",
            auto_index_knowledge=False,
            persist_uploads_in_database=True,
            visual_analysis=False,
            crosscheck_enabled=False,
            progress_interval_seconds=1,
            max_file_mb=50,
            direct_upload_max_mb=4,
            blob_read_write_token="",
            groq_analysis_model="openai/gpt-oss-20b",
            groq_chat_model="openai/gpt-oss-20b",
            groq_verifier_model="openai/gpt-oss-20b",
        )
        self.settings.ensure_directories()
        self.database = Database(self.settings.database_path)
        self.provider = FakeGroqProvider()
        self.blob = FakeBlobStorage(make_pdf())
        patches = [
            patch.object(main, "settings", self.settings),
            patch.object(main, "database", self.database),
            patch.object(main, "provider", self.provider),
            patch.object(
                main,
                "analysis_service",
                AnalysisService(self.database, self.provider, self.settings),
            ),
            patch.object(
                main,
                "knowledge_service",
                KnowledgeService(self.database, root / "knowledge", 900),
            ),
            patch.object(main, "blob_storage", self.blob),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.client = TestClient(main.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.addCleanup(self.temporary.cleanup)

    def enable_blob(self):
        self.settings = dataclasses.replace(
            self.settings, blob_read_write_token="vercel_blob_rw_Store123_secret"
        )
        item = patch.object(main, "settings", self.settings)
        item.start()
        self.addCleanup(item.stop)

    def create_chat(self) -> str:
        response = self.client.post("/api/chats", json={"title": "Percakapan Baru"})
        self.assertEqual(response.status_code, 201)
        chat_id = response.json()["id"]
        self.assertTrue(chat_id.startswith("chat_"))
        return chat_id

    # --- routing / 404 sources -------------------------------------------

    def test_api_routes_and_three_kinds_of_404(self):
        self.assertEqual(self.client.get("/api/live").json()["status"], "ready")
        config = self.client.get("/api/config").json()
        self.assertEqual(config["provider"], "groq")
        self.assertEqual(config["chatModel"], "openai/gpt-oss-20b")
        # Unknown API path: explicit FastAPI 404 that names the path.
        unknown = self.client.post("/api/nope")
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(unknown.json()["detail"], "Endpoint API tidak ditemukan: /api/nope")
        # What production received because of the old rewrite: path "/app.py".
        self.assertNotEqual(self.client.get("/app.py").status_code, 200)
        # Valid route, unknown chat: _get_chat_or_404 has its own message.
        missing = self.client.post(
            "/api/chats/chat_missing/messages/stream", data={"message": "halo"}
        )
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["detail"], "Riwayat percakapan tidak ditemukan.")

    # --- chat flow ---------------------------------------------------------

    def test_create_list_open_send_stream_followup_cancel_export_delete(self):
        chat_id = self.create_chat()
        self.assertIn(chat_id, [chat["id"] for chat in self.client.get("/api/chats").json()])
        self.assertEqual(self.client.get(f"/api/chats/{chat_id}").json()["id"], chat_id)

        response = self.client.post(
            f"/api/chats/{chat_id}/messages/stream", data={"message": "halo"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("application/x-ndjson"))
        events = read_events(response)
        deltas = "".join(e["delta"] for e in events if e["type"] == "text_delta")
        self.assertEqual(deltas, "Halo, saya Naskira.")
        self.assertEqual(events[-1]["type"], "complete")

        follow = self.client.post(
            f"/api/chats/{chat_id}/messages/stream",
            data={"message": "Jelaskan temuan nomor 1 dengan lebih rinci ya"},
        )
        self.assertEqual(read_events(follow)[-1]["type"], "complete")
        self.assertTrue(self.provider.models)
        self.assertTrue(all(model == "openai/gpt-oss-20b" for model in self.provider.models))

        saved = self.client.get(f"/api/chats/{chat_id}").json()
        self.assertGreaterEqual(len(saved["messages"]), 4)

        cancel = self.client.post(f"/api/chats/{chat_id}/cancel").json()
        self.assertFalse(cancel["cancelled"])

        export = self.client.get(f"/api/chats/{chat_id}/export")
        self.assertEqual(export.status_code, 200)
        self.assertEqual(export.content[:2], b"PK")

        self.assertEqual(self.client.delete(f"/api/chats/{chat_id}").status_code, 204)
        self.assertEqual(self.client.get(f"/api/chats/{chat_id}").status_code, 404)

    def test_direct_pdf_upload_analysis_and_cleanup(self):
        chat_id = self.create_chat()
        response = self.client.post(
            f"/api/chats/{chat_id}/messages/stream",
            data={"message": ""},
            files={"file": ("publikasi.pdf", make_pdf(), "application/pdf")},
        )
        self.assertEqual(response.status_code, 200)
        events = read_events(response)
        self.assertEqual(events[-1]["type"], "complete", events[-1])
        self.assertEqual(len(self.client.get(f"/api/chats/{chat_id}").json()["activeFindings"]), 1)
        # Temporary local copy is removed after streaming (content kept in DB).
        self.assertEqual(list((self.settings.uploads_dir / chat_id).glob("*.pdf")), [])

    # --- PDF validation and size limits -----------------------------------

    def test_rejects_non_pdf_fake_pdf_and_corrupt_pdf(self):
        chat_id = self.create_chat()
        url = f"/api/chats/{chat_id}/messages/stream"
        cases = [
            ("catatan.txt", b"%PDF-1.4 bukan", "harus berupa PDF"),
            ("palsu.pdf", b"ini bukan pdf", "bukan file PDF"),
            ("rusak.pdf", b"%PDF-1.7\n" + b"\x00" * 2048, "rusak"),
        ]
        for name, content, message in cases:
            response = self.client.post(url, files={"file": (name, content, "application/pdf")})
            self.assertEqual(response.status_code, 400, name)
            self.assertIn(message, response.json()["detail"], name)
        # Rejected uploads leave no temporary files and no new messages.
        self.assertEqual(list((self.settings.uploads_dir / chat_id).glob("*.pdf")), [])
        self.assertEqual(self.client.get(f"/api/chats/{chat_id}").json()["messages"], [])

    def test_direct_upload_over_direct_limit_is_413(self):
        chat_id = self.create_chat()
        big = make_pdf() + b"0" * (4 * 1024 * 1024 + 1)
        response = self.client.post(
            f"/api/chats/{chat_id}/messages/stream",
            files={"file": ("besar.pdf", big, "application/pdf")},
        )
        self.assertEqual(response.status_code, 413)
        self.assertIn("4 MB", response.json()["detail"])

    def test_config_reports_upload_mode(self):
        config = self.client.get("/api/config").json()
        self.assertEqual((config["uploadMode"], config["maxFileMb"]), ("direct", 4))
        self.enable_blob()
        config = self.client.get("/api/config").json()
        self.assertEqual((config["uploadMode"], config["maxFileMb"]), ("blob", 50))
        self.assertEqual(config["referenceMaxFileMb"], 4)

    # --- Vercel Blob upload path ------------------------------------------

    def test_blob_token_disabled_without_token(self):
        chat_id = self.create_chat()
        response = self.client.post(
            "/api/uploads/blob-token",
            json={
                "type": "blob.generate-client-token",
                "payload": {
                    "pathname": f"naskira-uploads/{chat_id}/a.pdf",
                    "clientPayload": json.dumps({"chatId": chat_id}),
                    "multipart": True,
                },
            },
        )
        self.assertEqual(response.status_code, 503)

    def test_blob_token_contract_and_path_rules(self):
        self.enable_blob()
        chat_id = self.create_chat()

        def token_request(pathname, payload_chat=chat_id):
            return self.client.post(
                "/api/uploads/blob-token",
                json={
                    "type": "blob.generate-client-token",
                    "payload": {
                        "pathname": pathname,
                        "clientPayload": json.dumps({"chatId": payload_chat}),
                        "multipart": True,
                    },
                },
            )

        ok = token_request(f"naskira-uploads/{chat_id}/publikasi.pdf")
        self.assertEqual(ok.status_code, 200)
        body = ok.json()
        self.assertEqual(body["type"], "blob.generate-client-token")
        self.assertTrue(body["clientToken"].startswith("vercel_blob_client_Store123_"))

        self.assertEqual(token_request(f"naskira-uploads/{chat_id}/x.exe").status_code, 400)
        self.assertEqual(token_request(f"naskira-uploads/other/x.pdf").status_code, 400)
        self.assertEqual(token_request("../x.pdf").status_code, 400)
        self.assertEqual(
            token_request("naskira-uploads/chat_missing/x.pdf", "chat_missing").status_code,
            404,
        )

    def test_blob_upload_is_downloaded_validated_and_deleted(self):
        self.enable_blob()
        chat_id = self.create_chat()
        pathname = f"naskira-uploads/{chat_id}/publikasi-AbC123.pdf"
        response = self.client.post(
            f"/api/chats/{chat_id}/messages/stream",
            data={"message": "", "blob_pathname": pathname, "file_name": "Publikasi.pdf"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(read_events(response)[-1]["type"], "complete")
        self.assertEqual(self.blob.downloaded, [pathname])
        self.assertEqual(self.blob.deleted, [pathname])
        chat = self.client.get(f"/api/chats/{chat_id}").json()
        self.assertEqual(chat["messages"][0]["file"]["name"], "Publikasi.pdf")

    def test_blob_upload_rejects_foreign_path_and_corrupt_or_large_pdf(self):
        self.enable_blob()
        chat_id = self.create_chat()
        url = f"/api/chats/{chat_id}/messages/stream"
        foreign = self.client.post(
            url, data={"blob_pathname": "naskira-uploads/chat_other/a.pdf", "file_name": "a.pdf"}
        )
        self.assertEqual(foreign.status_code, 400)
        self.assertEqual(self.blob.deleted, [])

        self.blob.content = b"%PDF-1.7\n" + b"\x00" * 100
        corrupt = self.client.post(
            url, data={"blob_pathname": f"naskira-uploads/{chat_id}/a.pdf", "file_name": "a.pdf"}
        )
        self.assertEqual(corrupt.status_code, 400)
        self.assertIn(f"naskira-uploads/{chat_id}/a.pdf", self.blob.deleted)

        self.blob.content = b"%PDF-" + b"0" * (50 * 1024 * 1024 + 1)
        large = self.client.post(
            url, data={"blob_pathname": f"naskira-uploads/{chat_id}/b.pdf", "file_name": "b.pdf"}
        )
        self.assertEqual(large.status_code, 413)
        self.assertIn(f"naskira-uploads/{chat_id}/b.pdf", self.blob.deleted)
        self.assertEqual(list((self.settings.uploads_dir / chat_id).glob("*.pdf")), [])

    def test_knowledge_list_and_reindex(self):
        self.assertEqual(self.client.get("/api/knowledge").status_code, 200)
        self.assertEqual(self.client.post("/api/knowledge/reindex").status_code, 200)

    def test_knowledge_search_returns_excerpts(self):
        reference = self.settings.uploads_dir.parent / "aturan.txt"
        reference.write_text(
            "Satuan rupiah ditulis Rp tanpa spasi sebelum angka.", encoding="utf-8"
        )
        with reference.open("rb") as handle:
            uploaded = self.client.post(
                "/api/knowledge",
                files={"file": ("Pedoman Rupiah.txt", handle, "text/plain")},
                data={"knowledge_kind": "official"},
            )
        self.assertEqual(uploaded.status_code, 201)
        response = self.client.get("/api/knowledge/search", params={"q": "penulisan rupiah"})
        self.assertEqual(response.status_code, 200)
        results = response.json()
        self.assertEqual(results[0]["name"], "Pedoman Rupiah.txt")
        self.assertEqual(results[0]["kindLabel"], "Pedoman resmi")
        self.assertIn("tanpa spasi", results[0]["excerpt"])
        self.assertEqual(self.client.get("/api/knowledge/search").json(), [])


class ClientTokenFormatTests(unittest.TestCase):
    def test_matches_vercel_blob_js_sdk_output(self):
        # Reference value produced by @vercel/blob 2.9.0
        # generateClientTokenFromReadWriteToken with the same inputs.
        expected = (
            "vercel_blob_client_AbCdEf123_NDc1MWY4M2JiNzM0OGNlNWIwZjc0ZmM4NWIxZTdmMTQwYWIy"
            "NmU1NzE4ZmJhOTk5ODc1N2I2N2ZlYjZkZWQ1NC5leUpoYkd4dmQyVmtRMjl1ZEdWdWRGUjVjR1Z6"
            "SWpwYkltRndjR3hwWTJGMGFXOXVMM0JrWmlKZExDSnRZWGhwYlhWdFUybDZaVWx1UW5sMFpYTWlP"
            "alV5TkRJNE9EQXdMQ0poWkdSU1lXNWtiMjFUZFdabWFYZ2lPblJ5ZFdVc0luQmhkR2h1WVcxbElq"
            "b2libUZ6YTJseVlTMTFjR3h2WVdSekwyTm9ZWFJmWVdKakwzQjFZbXhwYTJGemFTNXdaR1lpTENK"
            "MllXeHBaRlZ1ZEdsc0lqb3hOekF3TURBd05qQXdNREF3ZlE9PQ=="
        )
        token = generate_client_token(
            "vercel_blob_rw_AbCdEf123_secretXYZ",
            pathname="naskira-uploads/chat_abc/publikasi.pdf",
            maximum_size_in_bytes=52428800,
            allowed_content_types=["application/pdf"],
            valid_seconds=600,
            now_ms=1700000000000,
        )
        self.assertEqual(token, expected)


if __name__ == "__main__":
    unittest.main()


class EvidenceMarkerTests(unittest.TestCase):
    def test_layout_markers_are_removed_from_evidence(self):
        from backend.app.schemas import finding_to_frontend, finding_to_internal

        raw = {
            "pdf_page": 1,
            "issue": "x",
            "suggestion": "y",
            "evidence": "[BLOK 1 | x=56.7-429.4 | y=429.7-672.4]   [BARIS 5] Triwulan II-2026",
            "evidence_region": "[BLOK 2] kanan atas",
        }
        self.assertEqual(finding_to_internal(raw)["evidence"], "Triwulan II-2026")
        self.assertEqual(finding_to_frontend(raw)["evidence"], "Triwulan II-2026")
        self.assertEqual(finding_to_frontend(raw)["evidenceRegion"], "kanan atas")


class GroqRateLimitTests(unittest.TestCase):
    def test_429_waits_for_retry_after_then_succeeds(self):
        import io
        import threading
        import urllib.error
        from email.message import Message

        from backend.app.groq_provider import GroqProvider

        provider = GroqProvider("https://api.groq.com/openai/v1", "openai/gpt-oss-20b", api_key="k")
        headers = Message()
        headers["retry-after"] = "0.01"
        calls = []

        def fake_urlopen(request, timeout):
            calls.append(request)
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    request.full_url, 429, "Too Many Requests", headers, io.BytesIO(b"{}")
                )
            return io.BytesIO(
                json.dumps(
                    {"choices": [{"message": {"content": '{"summary": "", "findings": []}'}}]}
                ).encode()
            )

        with patch("backend.app.groq_provider.urllib.request.urlopen", fake_urlopen):
            result = provider.chat_json(
                [{"role": "user", "content": "x"}], {}, cancel_event=threading.Event()
            )
        self.assertEqual(result, {"summary": "", "findings": []})
        self.assertEqual(len(calls), 2)


class VerifierSourceTests(unittest.TestCase):
    def test_batch_text_for_pages_returns_only_requested_pages(self):
        from backend.app.pdf_service import PdfBatch

        batch = PdfBatch(1, 3, [], "A\n\nB\n\nC", page_texts={1: "A", 2: "B", 3: "C"})
        self.assertEqual(batch.text_for_pages({3, 1}), "A\n\nC")
        self.assertEqual(batch.text_for_pages({9}), "A\n\nB\n\nC")
