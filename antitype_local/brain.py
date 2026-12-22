"""Ollama client: no API keys, no proxy, no redirects, no cloud endpoints."""
from __future__ import annotations

from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
import json
import socket
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request
from .config import LocalConfig


MAX_REPLY_CHARS = 800
MODEL_CHECK_SECONDS = 300


class Cancellation:
    """Stops a running reply from another thread, even while it waits on Ollama."""

    def __init__(self):
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._callback = None

    def is_set(self) -> bool:
        return self._event.is_set()

    def set(self) -> None:
        with self._lock:
            self._event.set()
            if self._callback is not None:
                self._callback()

    @contextmanager
    def calling(self, callback):
        with self._lock:
            self._callback = callback
            if self._event.is_set():
                callback()
        try:
            yield
        finally:
            with self._lock:
                self._callback = None


def thinks_first(model: str) -> bool:
    """Whether this Qwen3 tag writes reasoning before its answer.

    qwen3:4b is the Thinking-2507 build, which always does. The -instruct tags
    never do, so they answer sooner.
    """
    name, _, tag = model.rsplit("/", 1)[-1].lower().partition(":")
    return name == "qwen3" and "instruct" not in tag


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OllamaBrain:
    def __init__(self, config: LocalConfig):
        self.cfg = config.validated()
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self._verified_at = None

    def _request(self, route: str, payload: dict | None = None, *, timeout: float | None = None) -> dict:
        if route not in ("/api/tags", "/api/chat", "/api/show", "/api/ps"):
            raise ValueError("Unrecognized Ollama endpoint.")
        req = Request(self.cfg.endpoint.rstrip("/") + route,
                      data=None if payload is None else json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
        try:
            # A missing local server should fail quickly; a cold model may need longer.
            with self.opener.open(req, timeout=timeout if timeout is not None else (120 if route == "/api/chat" else 10)) as response:
                body = response.read(2_000_001)
                if len(body) > 2_000_000:
                    raise RuntimeError("Ollama returned an oversized response.")
                result = json.loads(body)
        except HTTPError as exc:
            if exc.code == 404:
                raise RuntimeError(f"Ollama model or endpoint not found. Run: ollama pull {self.cfg.model}") from exc
            raise RuntimeError(f"Local Ollama returned HTTP {exc.code}.") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise RuntimeError("Local Ollama is not reachable. Start Ollama on this PC.") from exc
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise RuntimeError("Local Ollama returned malformed JSON.") from exc
        if not isinstance(result, dict) or result.get("error"):
            raise RuntimeError("Ollama returned an invalid response.")
        return result

    def ensure_local_model(self) -> None:
        models = self._request("/api/tags").get("models", [])
        match = next((m for m in models if isinstance(m, dict) and (m.get("name") == self.cfg.model or m.get("model") == self.cfg.model)), None)
        # Cloud models can show up in a local Ollama model list. Reject those.
        if not match or match.get("remote_model") or match.get("remote_host") or not match.get("size", 0):
            raise RuntimeError(f"Install a real local model first: ollama pull {self.cfg.model}")
        details = self._request("/api/show", {"model": self.cfg.model})
        if details.get("remote_model") or details.get("remote_host") or "cloud" in str(details.get("model_info", {}).get("general.basename", "")).lower():
            raise RuntimeError("Remote/cloud model metadata detected; local-only mode refuses it.")

    def preload(self) -> int | None:
        """Load verified local weights without sending a prompt or chat history.

        Ollama supports an empty chat request for loading weights; match normal
        context/retention settings to avoid reloading on first use. Return the
        reported load duration in milliseconds when Ollama provides it.
        """
        if self.cfg.voice_provider == "qwen" or self.cfg.keep_alive == 0:
            raise ValueError("Preload requires model retention and no CUDA voice cloning.")
        self.ensure_local_model()
        result = self._request("/api/chat", {"model": self.cfg.model, "messages": [],
            "stream": False, "keep_alive": self.cfg.keep_alive,
            "options": {"num_ctx": self.cfg.context_tokens}})
        if result.get("done") is not True:
            raise RuntimeError("Ollama did not confirm model preload completion.")
        duration = result.get("load_duration")
        return round(duration / 1_000_000) if type(duration) is int and duration >= 0 else None

    def _chat_payload(self, messages: list[dict[str, str]], *, stream: bool) -> dict:
        # SAPI and Flite are CPU-only. Retain the LLM briefly for natural follow-ups,
        # but always release it before CUDA Qwen voice cloning.
        keep_alive = 0 if self.cfg.voice_provider == "qwen" else self.cfg.keep_alive
        # The tested original Qwen3 template starts a thinking block even when
        # think=False, which can expose raw reasoning in message.content. Request
        # separated thinking instead and allow a bounded additional token budget.
        # The soft switch encourages direct replies, but isn't relied on as a guarantee.
        outgoing = [dict(message) for message in messages]
        thinking = thinks_first(self.cfg.model)
        if thinking and outgoing and outgoing[-1].get("role") == "user":
            outgoing[-1]["content"] += "\n/no_think"
        generation_limit = self.cfg.max_reply_tokens + min(640, self.cfg.context_tokens // 3) if thinking else self.cfg.max_reply_tokens
        options = {"num_ctx": self.cfg.context_tokens, "num_predict": generation_limit}
        if not thinking:
            options["temperature"] = 0.3  # Keeps answers closer to the given facts.
        return {"model": self.cfg.model, "messages": outgoing,
            "stream": stream, "think": thinking, "keep_alive": keep_alive, "options": options}

    def reply(self, messages: list[dict[str, str]]) -> str:
        self.ensure_local_model()
        result = self._request("/api/chat", self._chat_payload(messages, stream=False))
        message = result.get("message", {})
        answer = message.get("content", "") if isinstance(message, dict) else ""
        if thinks_first(self.cfg.model) and result.get("done_reason") == "length":
            raise RuntimeError("Qwen3 reached its bounded generation limit before completing the final answer. Try a shorter request.")
        if not isinstance(answer, str) or not answer.strip():
            raise RuntimeError("The local model returned no answer.")
        return answer.strip()[:MAX_REPLY_CHARS]

    def stream(self, messages: list[dict[str, str]], cancel: Cancellation):
        """Yield the answer as it is written; reasoning is dropped.

        Cancelling closes the connection, which makes Ollama stop generating.
        A cancelled stream ends quietly, without an error.
        """
        if self._verified_at is None or time.monotonic() - self._verified_at > MODEL_CHECK_SECONDS:
            self.ensure_local_model()
            self._verified_at = time.monotonic()
        # http.client neither follows redirects nor reads proxy settings.
        connection = HTTPConnection("127.0.0.1", urlsplit(self.cfg.endpoint).port, timeout=120)
        try:
            connection.connect()
            sock = connection.sock

            def abort():
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            with cancel.calling(abort):
                connection.request("POST", "/api/chat", json.dumps(self._chat_payload(messages, stream=True)).encode(),
                                   {"Content-Type": "application/json"})
                response = connection.getresponse()
                if response.status != 200:
                    self._verified_at = None
                    if response.status == 404:
                        raise RuntimeError(f"Ollama model or endpoint not found. Run: ollama pull {self.cfg.model}")
                    raise RuntimeError(f"Local Ollama returned HTTP {response.status}.")
                yield from self._read_answer(response, cancel)
        except (HTTPException, OSError) as exc:
            if not cancel.is_set():
                raise RuntimeError("Local Ollama is not reachable, or it stopped during the answer.") from exc
        finally:
            connection.close()

    def _read_answer(self, response, cancel: Cancellation):
        length = 0
        while not cancel.is_set():
            line = response.readline(1_000_001)
            if cancel.is_set():
                return
            if not line:
                raise RuntimeError("Local Ollama stopped before finishing its answer.")
            if len(line) > 1_000_000:
                raise RuntimeError("Ollama returned an oversized response.")
            try:
                part = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise RuntimeError("Local Ollama returned malformed JSON.") from exc
            if not isinstance(part, dict) or part.get("error"):
                raise RuntimeError("Ollama returned an invalid response.")
            message = part.get("message")
            text = message.get("content") if isinstance(message, dict) else None
            if isinstance(text, str) and text:
                if not length:
                    text = text.lstrip()
                text = text[:MAX_REPLY_CHARS - length]
                length += len(text)
                if text:
                    yield text
                if length >= MAX_REPLY_CHARS:
                    return
            if part.get("done"):
                if not length:
                    raise RuntimeError("Qwen3 used its whole generation limit on reasoning. Try a shorter request."
                                       if part.get("done_reason") == "length" else "The local model returned no answer.")
                return
