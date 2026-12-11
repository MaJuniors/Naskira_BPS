from __future__ import annotations

import json
import re
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Iterator

from .ollama_provider import OllamaCancelled, OllamaError, OllamaProvider


class GroqProvider(OllamaProvider):
    """Groq OpenAI-compatible provider for Naskira."""

    # Groq answers 429 with a Retry-After header when the per-minute token or
    # request budget is used up. Waiting briefly is much cheaper than failing
    # the whole page group and re-running it as a compact retry.
    rate_limit_retries = 3
    max_rate_limit_wait_seconds = 30.0

    @staticmethod
    def _retry_after_seconds(exc: urllib.error.HTTPError, attempt: int) -> float:
        header = ""
        try:
            header = (exc.headers or {}).get("retry-after", "") or ""
        except Exception:
            header = ""
        try:
            value = float(header)
        except (TypeError, ValueError):
            value = 2.0 * (2**attempt)
        return max(0.5, value)

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "",
        timeout_seconds: int = 90,
        num_ctx: int = 16384,
        num_predict: int = 4096,
    ):
        super().__init__(
            base_url=base_url,
            model=model,
            api_key=api_key,
            timeout_seconds=timeout_seconds,
            num_ctx=num_ctx,
            num_predict=num_predict,
        )

    @staticmethod
    def _error(exc: urllib.error.HTTPError) -> OllamaError:
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            detail = ""

        if exc.code in {401, 403}:
            return OllamaError(
                 f"Groq authentication error ({exc.code}): {detail[:600]}"
        )

        if exc.code == 429:
            return OllamaError(
                "Batas penggunaan Groq sedang tercapai. "
                "Periksa rate limit atau usage akun Groq."
            )

        if exc.code in {400, 404}:
            return OllamaError(
                f"Groq menolak model atau format permintaan "
                f"({exc.code}): {detail[:600]}"
            )

        return OllamaError(
            f"Groq API gagal ({exc.code}): {detail[:600]}"
        )

    def _request(self, path: str, payload: dict | None = None):
        url = f"{self.base_url}{path}"

        data = None
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "User-Agent": "Naskira-BPS/1.0",
        }

        method = "GET"

        if payload is not None:
            data = json.dumps(
                payload,
                ensure_ascii=False,
            ).encode("utf-8")

            headers["Content-Type"] = "application/json"
            method = "POST"

        return urllib.request.Request(
            url,
            data=data,
            headers=headers,
            method=method,
        )

    def health(
        self,
        models: list[str] | tuple[str, ...] | None = None,
    ) -> dict:
        requested_models = [
            item for item in (models or [self.model])
            if item
        ]

        if not self.api_key:
            return {
                "status": "missing_key",
                "ready": False,
                "model": self.model,
                "models": requested_models,
                "provider": "groq",
                "message": "GROQ_API_KEY belum diatur pada backend.",
            }

        try:
            with urllib.request.urlopen(
                self._request("/models"),
                timeout=min(self.timeout_seconds, 10),
            ) as response:
                payload = json.loads(
                    response.read().decode("utf-8")
                )

        except urllib.error.HTTPError as exc:
            error = self._error(exc)

            return {
                "status": (
                    "authentication_error"
                    if exc.code in {401, 403}
                    else "offline"
                ),
                "ready": False,
                "model": self.model,
                "models": requested_models,
                "provider": "groq",
                "message": str(error),
            }

        except (
            urllib.error.URLError,
            TimeoutError,
            socket.timeout,
            OSError,
        ) as exc:
            return {
                "status": "offline",
                "ready": False,
                "model": self.model,
                "models": requested_models,
                "provider": "groq",
                "message": "Groq API belum dapat dihubungi.",
                "detail": str(exc),
            }

        available_models = [
            str(item.get("id"))
            for item in payload.get("data", [])
            if item.get("id")
        ]

        missing_models = [
            item
            for item in requested_models
            if item not in available_models
        ]

        if missing_models:
            return {
                "status": "missing_model",
                "ready": False,
                "model": self.model,
                "models": requested_models,
                "provider": "groq",
                "message": (
                    "Model Groq tidak tersedia: "
                    + ", ".join(missing_models)
                ),
            }

        return {
            "status": "ready",
            "ready": True,
            "model": self.model,
            "models": requested_models,
            "provider": "groq",
            "message": "Naskira AI siap digunakan melalui Groq.",
        }

    @staticmethod
    def _normalize_messages(messages: list[dict]) -> list[dict]:
        """
        Convert Naskira's Ollama-style:
            {"content": "...", "images": ["base64..."]}

        into Groq/OpenAI multimodal:
            {"content": [
                {"type": "text", ...},
                {"type": "image_url", ...}
            ]}
        """

        normalized: list[dict] = []

        for message in messages:
            images = message.get("images")

            if not images:
                normalized.append(
                    {
                        key: value
                        for key, value in message.items()
                        if key != "images"
                    }
                )
                continue

            content: list[dict] = []

            text = str(message.get("content") or "")

            if text:
                content.append(
                    {
                        "type": "text",
                        "text": text,
                    }
                )

            # Groq vision currently allows up to 3 images/request.
            for image in images[:3]:
                image_value = str(image)

                if image_value.startswith("data:image/"):
                    image_url = image_value
                else:
                    image_url = (
                        "data:image/jpeg;base64,"
                        + image_value
                    )

                content.append(
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": image_url,
                        },
                    }
                )

            normalized.append(
                {
                    "role": message.get("role", "user"),
                    "content": content,
                }
            )

        return normalized

    @staticmethod
    def _reasoning_params(
        model: str,
        think: bool | str,
    ) -> dict:
        model_lower = model.casefold()

        # GPT-OSS supports low/medium/high.
        if model_lower.startswith("openai/gpt-oss"):
            return {
                "include_reasoning": False,
                "reasoning_effort": (
                    "low"
                    if think not in {False, "none"}
                    else "low"
                ),
            }

        # Qwen 3.8 supports none/default/low/medium/high.
        if model_lower.startswith("qwen/"):
            if think is False:
                return {
                    "reasoning_effort": "none",
                }

            if think == "low":
                return {
                    "reasoning_effort": "low",
                }

            return {
                "reasoning_effort": "default",
            }

        return {}

    def _payload(
        self,
        messages: list[dict],
        *,
        num_predict: int | None,
        think: bool | str,
        model: str | None = None,
        stream: bool = False,
        temperature: float = 0.2,
        response_format: dict | None = None,
    ) -> dict:

        selected_model = model or self.model

        payload = {
            "model": selected_model,
            "messages": self._normalize_messages(messages),
            "stream": stream,
            "temperature": temperature,
            "top_p": 0.9,
            "max_completion_tokens": (
                num_predict or self.num_predict
            ),
        }

        payload.update(
            self._reasoning_params(
                selected_model,
                think,
            )
        )

        if response_format is not None:
            payload["response_format"] = response_format

        return payload

    def _open(
        self,
        payload: dict,
        request_id: str | None,
        cancel_event=None,
    ):
        if not self.api_key:
            raise OllamaError("GROQ_API_KEY belum diatur pada backend.")
        attempt = 0
        while True:
            try:
                response = urllib.request.urlopen(
                    self._request(
                        "/chat/completions",
                        payload,
                    ),
                    timeout=self.timeout_seconds,
                )
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt < self.rate_limit_retries:
                    delay = self._retry_after_seconds(exc, attempt)
                    if delay <= self.max_rate_limit_wait_seconds:
                        attempt += 1
                        if cancel_event is not None:
                            if cancel_event.wait(delay):
                                raise OllamaCancelled(
                                    "Proses dibatalkan oleh pengguna."
                                ) from exc
                        else:
                            time.sleep(delay)
                        continue
                raise self._error(exc) from exc
            except (TimeoutError, socket.timeout) as exc:
                raise OllamaError("Groq API melewati batas waktu.") from exc
            except (urllib.error.URLError, OSError) as exc:
                raise OllamaError("Tidak dapat menghubungi Groq API.") from exc
        self._register_response(
            request_id,
            response,
        )

        return response

    def chat_json(
        self,
        messages: list[dict],
        json_schema: dict,
        *,
        num_predict: int | None = None,
        think: bool | str = "low",
        request_id: str | None = None,
        cancel_event=None,
        model: str | None = None,
    ) -> dict:

        selected_model = model or self.model

        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": "naskira_result",
                "strict": False,
                "schema": json_schema,
            },
        }

        payload = self._payload(
            messages,
            num_predict=num_predict,
            think=think,
            model=selected_model,
            stream=False,
            temperature=0.15,
            response_format=response_format,
        )

        response = None

        try:
            response = self._open(
                payload,
                request_id,
                cancel_event,
            )

            raw = response.read().decode(
                "utf-8",
                errors="replace",
            )

            data = json.loads(raw)

            content = (
                data
                .get("choices", [{}])[0]
                .get("message", {})
                .get("content")
                or ""
            ).strip()

        except OllamaCancelled:
            raise

        except (
            TimeoutError,
            socket.timeout,
        ) as exc:

            if cancel_event is not None and cancel_event.is_set():
                raise OllamaCancelled(
                    "Proses dibatalkan oleh pengguna."
                ) from exc

            raise OllamaError(
                "Groq API melewati batas waktu."
            ) from exc

        except (
            urllib.error.URLError,
            OSError,
        ) as exc:

            if cancel_event is not None and cancel_event.is_set():
                raise OllamaCancelled(
                    "Proses dibatalkan oleh pengguna."
                ) from exc

            raise OllamaError(
                "Koneksi Groq API terputus."
            ) from exc

        finally:
            if response is not None:
                self._release_response(
                    request_id,
                    response,
                )
                response.close()

        if not content:
            raise OllamaError(
                "Groq tidak mengembalikan isi jawaban."
            )

        try:
            return json.loads(content)

        except json.JSONDecodeError:
            match = re.search(
                r"\{.*\}",
                content,
                flags=re.DOTALL,
            )

            if match:
                try:
                    return json.loads(match.group(0))
                except json.JSONDecodeError:
                    pass

            raise OllamaError(
                "Jawaban Groq bukan JSON terstruktur yang valid."
            )

    def chat_stream(
        self,
        messages: list[dict],
        *,
        num_predict: int | None = None,
        request_id: str | None = None,
        cancel_event=None,
        model: str | None = None,
    ) -> Iterator[str]:

        payload = self._payload(
            messages,
            num_predict=num_predict,
            think=False,
            model=model,
            stream=True,
            temperature=0.2,
        )

        response = self._open(
            payload,
            request_id,
            cancel_event,
        )

        try:
            for raw_line in response:

                if cancel_event is not None and cancel_event.is_set():
                    raise OllamaCancelled(
                        "Proses dibatalkan oleh pengguna."
                    )

                line = raw_line.decode(
                    "utf-8",
                    errors="replace",
                ).strip()

                if not line:
                    continue

                if not line.startswith("data:"):
                    continue

                data = line[5:].strip()

                if data == "[DONE]":
                    break

                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue

                choices = chunk.get("choices") or []

                if not choices:
                    continue

                delta = (
                    choices[0].get("delta")
                    or {}
                )

                content = delta.get("content") or ""

                if content:
                    yield content

        except (
            TimeoutError,
            socket.timeout,
        ) as exc:

            if cancel_event is not None and cancel_event.is_set():
                raise OllamaCancelled(
                    "Proses dibatalkan oleh pengguna."
                ) from exc

            raise OllamaError(
                "Groq API melewati batas waktu."
            ) from exc

        finally:
            self._release_response(
                request_id,
                response,
            )
            response.close()