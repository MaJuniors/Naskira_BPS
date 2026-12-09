from __future__ import annotations

import json
import re
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator


class OllamaError(RuntimeError):
    pass


class OllamaCancelled(RuntimeError):
    pass


class OllamaProvider:
    """Small native-API client for direct Ollama Cloud access."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "",
        timeout_seconds: int = 90,
        num_ctx: int = 16384,
        num_predict: int = 4096,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key.strip()
        self.timeout_seconds = timeout_seconds
        self.num_ctx = num_ctx
        self.num_predict = num_predict
        self._active_responses: dict[str, object] = {}
        self._active_lock = threading.Lock()

    @property
    def is_cloud(self) -> bool:
        hostname = (urllib.parse.urlparse(self.base_url).hostname or "").casefold()
        return hostname not in {"localhost", "127.0.0.1", "::1"}

    def _register_response(self, request_id: str | None, response: object) -> None:
        if not request_id:
            return
        with self._active_lock:
            self._active_responses[request_id] = response

    def _release_response(self, request_id: str | None, response: object) -> None:
        if not request_id:
            return
        with self._active_lock:
            if self._active_responses.get(request_id) is response:
                self._active_responses.pop(request_id, None)

    def cancel(self, request_id: str) -> bool:
        """Close the active HTTP stream so cloud generation stops promptly."""
        with self._active_lock:
            response = self._active_responses.get(request_id)
        if response is None:
            return False
        try:
            response.close()
        except Exception:
            pass
        return True

    def _request(self, path: str, payload: dict | None = None):
        url = f"{self.base_url}{path}"
        data = None
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        method = "GET"
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
            method = "POST"
        return urllib.request.Request(url, data=data, headers=headers, method=method)

    @staticmethod
    def _http_error(exc: urllib.error.HTTPError) -> OllamaError:
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            detail = ""
        if exc.code in {401, 403}:
            return OllamaError(
                "OLLAMA_API_KEY ditolak. Periksa Environment Variable di Vercel lalu deploy ulang."
            )
        if exc.code == 429:
            return OllamaError(
                "Batas penggunaan Ollama Cloud sedang tercapai. Tunggu sebentar lalu coba lagi."
            )
        if exc.code in {400, 404}:
            return OllamaError(
                f"Ollama Cloud menolak model atau format permintaan ({exc.code}): {detail[:400]}"
            )
        return OllamaError(f"Ollama Cloud gagal ({exc.code}): {detail[:400]}")

    def health(self, models: list[str] | tuple[str, ...] | None = None) -> dict:
        requested_models = [item for item in (models or [self.model]) if item]
        if self.is_cloud and not self.api_key:
            return {
                "status": "missing_key",
                "ready": False,
                "model": self.model,
                "models": requested_models,
                "provider": "ollama-cloud",
                "message": "OLLAMA_API_KEY belum diatur pada backend.",
            }
        try:
            with urllib.request.urlopen(
                self._request("/api/tags"), timeout=min(self.timeout_seconds, 10)
            ) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            error = self._http_error(exc)
            return {
                "status": "authentication_error" if exc.code in {401, 403} else "offline",
                "ready": False,
                "model": self.model,
                "models": requested_models,
                "provider": "ollama-cloud",
                "message": str(error),
            }
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            return {
                "status": "offline",
                "ready": False,
                "model": self.model,
                "models": requested_models,
                "provider": "ollama-cloud",
                "message": "Ollama Cloud belum dapat dihubungi.",
                "detail": str(exc),
            }

        models = [
            name
            for item in payload.get("models", [])
            if (name := item.get("name") or item.get("model"))
        ]
        def available(wanted_model: str) -> bool:
            wanted = wanted_model.casefold()
            ready = any(name.casefold() == wanted for name in models)
            if ":" not in wanted:
                ready = ready or any(
                    name.casefold() in {wanted, f"{wanted}:latest"} for name in models
                )
            return ready

        missing_models = [item for item in requested_models if not available(item)]
        if missing_models:
            return {
                "status": "missing_model",
                "ready": False,
                "model": self.model,
                "models": requested_models,
                "provider": "ollama-cloud",
                "message": (
                    "Model Ollama Cloud tidak tersedia: " + ", ".join(missing_models)
                ),
            }
        return {
            "status": "ready",
            "ready": True,
            "model": self.model,
            "models": requested_models,
            "provider": "ollama-cloud",
            "message": "Naskira AI siap digunakan.",
        }

    def _chat_payload(
        self,
        messages: list[dict],
        *,
        num_predict: int | None,
        think: bool | str,
        json_schema: dict | None = None,
        temperature: float = 0.2,
        model: str | None = None,
    ) -> dict:
        payload: dict = {
            "model": model or self.model,
            "messages": messages,
            "stream": True,
            "think": think,
            "options": {
                "temperature": temperature,
                "num_ctx": self.num_ctx,
                "num_predict": num_predict or self.num_predict,
                "top_p": 0.9,
            },
        }
        if json_schema is not None:
            payload["format"] = json_schema
        return payload

    @staticmethod
    def _with_json_contract(messages: list[dict], json_schema: dict) -> list[dict]:
        """Ask Cloud for JSON without its unsupported schema-format field."""
        contracted = [dict(message) for message in messages]
        instruction = (
            "\n\nKONTRAK_JSON_WAJIB:\n"
            "Kembalikan tepat satu objek JSON valid tanpa markdown, code fence, "
            "komentar, atau teks di luar JSON. Ikuti nama field dan tipe pada "
            "schema berikut:\n"
            + json.dumps(json_schema, ensure_ascii=False, separators=(",", ":"))
        )
        for index in range(len(contracted) - 1, -1, -1):
            if contracted[index].get("role") == "user":
                contracted[index]["content"] = (
                    str(contracted[index].get("content") or "") + instruction
                )
                break
        else:
            contracted.append({"role": "user", "content": instruction.strip()})
        return contracted

    def _open_chat(self, payload: dict, request_id: str | None):
        try:
            response = urllib.request.urlopen(
                self._request("/api/chat", payload), timeout=self.timeout_seconds
            )
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise OllamaError(
                "Ollama Cloud melewati batas waktu sebelum mulai menjawab."
            ) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise OllamaError(
                "Tidak dapat menghubungi Ollama Cloud. Periksa koneksi internet backend."
            ) from exc
        self._register_response(request_id, response)
        return response

    @staticmethod
    def _decode_chunk(raw_line: bytes) -> dict:
        try:
            chunk = json.loads(raw_line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OllamaError("Ollama Cloud mengirim potongan respons yang tidak valid.") from exc
        if chunk.get("error"):
            raise OllamaError(f"Ollama Cloud: {str(chunk['error'])[:500]}")
        return chunk

    def chat_json(
        self,
        messages: list[dict],
        json_schema: dict,
        *,
        num_predict: int | None = None,
        think: bool | str = "low",
        request_id: str | None = None,
        cancel_event: threading.Event | None = None,
        model: str | None = None,
    ) -> dict:
        # Direct Ollama Cloud currently rejects JSON Schema in `format`.
        # Preserve the same contract in the prompt and validate locally.
        request_messages = messages
        request_schema = json_schema
        if self.is_cloud:
            request_messages = self._with_json_contract(messages, json_schema)
            request_schema = None
        payload = self._chat_payload(
            request_messages,
            num_predict=num_predict,
            think=think,
            json_schema=request_schema,
            temperature=0.15,
            model=model,
        )
        response = None
        try:
            response = self._open_chat(payload, request_id)
            content_parts: list[str] = []
            for raw_line in response:
                if cancel_event is not None and cancel_event.is_set():
                    raise OllamaCancelled("Proses dibatalkan oleh pengguna.")
                if not raw_line.strip():
                    continue
                chunk = self._decode_chunk(raw_line)
                content = (chunk.get("message") or {}).get("content") or ""
                if content:
                    content_parts.append(content)
                if chunk.get("done"):
                    break
            if cancel_event is not None and cancel_event.is_set():
                raise OllamaCancelled("Proses dibatalkan oleh pengguna.")
            content = "".join(content_parts).strip()
        except OllamaCancelled:
            raise
        except (TimeoutError, socket.timeout) as exc:
            if cancel_event is not None and cancel_event.is_set():
                raise OllamaCancelled("Proses dibatalkan oleh pengguna.") from exc
            raise OllamaError(
                "Ollama Cloud melewati batas waktu untuk kelompok ini."
            ) from exc
        except (urllib.error.URLError, OSError) as exc:
            if cancel_event is not None and cancel_event.is_set():
                raise OllamaCancelled("Proses dibatalkan oleh pengguna.") from exc
            raise OllamaError("Koneksi streaming Ollama Cloud terputus.") from exc
        finally:
            if response is not None:
                self._release_response(request_id, response)
                response.close()

        if not content:
            raise OllamaError("Ollama Cloud tidak mengembalikan isi jawaban.")
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", content, flags=re.DOTALL)
            if match:
                try:
                    return json.loads(match.group(0))
                except json.JSONDecodeError:
                    pass
            raise OllamaError("Jawaban Ollama Cloud bukan JSON terstruktur yang valid.")

    def chat_stream(
        self,
        messages: list[dict],
        *,
        num_predict: int | None = None,
        request_id: str | None = None,
        cancel_event: threading.Event | None = None,
        model: str | None = None,
    ) -> Iterator[str]:
        payload = self._chat_payload(
            messages,
            num_predict=num_predict,
            think=False,
            temperature=0.2,
            model=model,
        )
        response = self._open_chat(payload, request_id)
        try:
            for raw_line in response:
                if cancel_event is not None and cancel_event.is_set():
                    raise OllamaCancelled("Proses dibatalkan oleh pengguna.")
                if not raw_line.strip():
                    continue
                chunk = self._decode_chunk(raw_line)
                content = (chunk.get("message") or {}).get("content") or ""
                if content:
                    yield content
                if chunk.get("done"):
                    break
            if cancel_event is not None and cancel_event.is_set():
                raise OllamaCancelled("Proses dibatalkan oleh pengguna.")
        except (TimeoutError, socket.timeout) as exc:
            if cancel_event is not None and cancel_event.is_set():
                raise OllamaCancelled("Proses dibatalkan oleh pengguna.") from exc
            raise OllamaError("Ollama Cloud melewati batas waktu saat menjawab.") from exc
        finally:
            self._release_response(request_id, response)
            response.close()
