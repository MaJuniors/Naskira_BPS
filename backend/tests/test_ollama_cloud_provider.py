from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import PropertyMock, patch

from backend.app.ollama_provider import OllamaProvider


class _CloudHandler(BaseHTTPRequestHandler):
    requests: list[dict] = []

    def log_message(self, _format, *_args):
        return

    def _headers(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()

    def do_GET(self):
        self.__class__.requests.append(
            {"path": self.path, "authorization": self.headers.get("Authorization")}
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(
            json.dumps(
                {"models": [{"name": "gemma4:31b"}, {"name": "gpt-oss:20b"}]}
            ).encode()
        )

    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(size).decode())
        self.__class__.requests.append(
            {
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
                "payload": payload,
            }
        )
        self._headers()
        last_content = str((payload.get("messages") or [{}])[-1].get("content") or "")
        if "format" in payload or "KONTRAK_JSON_WAJIB" in last_content:
            content = json.dumps({"summary": "ok", "findings": []})
            parts = (content[:12], content[12:])
        else:
            parts = ("Halo", " dari Cloud")
        for index, part in enumerate(parts):
            chunk = {"message": {"content": part}, "done": index == len(parts) - 1}
            self.wfile.write((json.dumps(chunk) + "\n").encode())
            self.wfile.flush()


class OllamaCloudProviderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _CloudHandler.requests = []
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _CloudHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join(timeout=2)

    def setUp(self):
        _CloudHandler.requests.clear()
        self.provider = OllamaProvider(
            self.base_url,
            "gemma4:31b",
            api_key="test-secret",
            timeout_seconds=5,
        )

    def test_bearer_auth_health_and_official_model_identifier(self):
        result = self.provider.health(["gemma4:31b", "gpt-oss:20b"])
        self.assertTrue(result["ready"])
        self.assertEqual(result["provider"], "ollama-cloud")
        self.assertEqual(_CloudHandler.requests[0]["path"], "/api/tags")
        self.assertEqual(
            _CloudHandler.requests[0]["authorization"], "Bearer test-secret"
        )

    def test_cloud_json_uses_prompt_contract_without_unsupported_format(self):
        with patch.object(
            OllamaProvider, "is_cloud", new_callable=PropertyMock, return_value=True
        ):
            result = self.provider.chat_json(
                [{"role": "user", "content": "uji"}],
                {"type": "object"},
                think="low",
                request_id="json-1",
            )
        self.assertEqual(result["summary"], "ok")
        json_request = _CloudHandler.requests[-1]
        self.assertEqual(json_request["path"], "/api/chat")
        self.assertEqual(json_request["payload"]["model"], "gemma4:31b")
        self.assertEqual(json_request["payload"]["think"], "low")
        self.assertTrue(json_request["payload"]["stream"])
        self.assertNotIn("format", json_request["payload"])
        self.assertIn(
            "KONTRAK_JSON_WAJIB",
            json_request["payload"]["messages"][-1]["content"],
        )

    def test_local_json_keeps_native_schema_format(self):
        result = self.provider.chat_json(
            [{"role": "user", "content": "uji"}],
            {"type": "object"},
            request_id="local-json",
        )
        self.assertEqual(result["summary"], "ok")
        self.assertEqual(
            _CloudHandler.requests[-1]["payload"]["format"], {"type": "object"}
        )

    def test_text_stream_uses_native_chat_endpoint(self):

        text = "".join(
            self.provider.chat_stream(
                [{"role": "user", "content": "halo"}], request_id="text-1"
            )
        )
        self.assertEqual(text, "Halo dari Cloud")

    def test_each_request_can_route_to_a_purpose_specific_model(self):
        text = "".join(
            self.provider.chat_stream(
                [{"role": "user", "content": "halo"}],
                model="gpt-oss:20b",
                request_id="routed-chat",
            )
        )
        self.assertEqual(text, "Halo dari Cloud")
        self.assertEqual(
            _CloudHandler.requests[-1]["payload"]["model"], "gpt-oss:20b"
        )

    def test_cancel_closes_registered_cloud_stream(self):
        class Response:
            closed = False

            def close(self):
                self.closed = True

        response = Response()
        self.provider._register_response("cancel-me", response)
        self.assertTrue(self.provider.cancel("cancel-me"))
        self.assertTrue(response.closed)


if __name__ == "__main__":
    unittest.main()
