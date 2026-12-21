"""Ollama client: no API keys, no proxy, no redirects, no cloud endpoints."""
from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request
from .config import LocalConfig


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OllamaBrain:
    def __init__(self, config: LocalConfig):
        self.cfg = config.validated()
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def _request(self, route: str, payload: dict | None = None) -> dict:
        if route not in ("/api/tags", "/api/chat", "/api/show", "/api/ps"):
            raise ValueError("Unrecognized Ollama endpoint.")
        req = Request(self.cfg.endpoint.rstrip("/") + route,
                      data=None if payload is None else json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
        try:
            # A missing local server should fail quickly; a cold model may need longer.
            with self.opener.open(req, timeout=120 if route == "/api/chat" else 10) as response:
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

    def reply(self, messages: list[dict[str, str]]) -> str:
        self.ensure_local_model()
        # System SAPI is CPU-only. Retain the LLM briefly for natural follow-ups,
        # but always release it before CUDA Qwen voice cloning.
        keep_alive = 0 if self.cfg.voice_provider == "qwen" else self.cfg.keep_alive
        result = self._request("/api/chat", {"model": self.cfg.model, "messages": messages,
            "stream": False, "think": False, "keep_alive": keep_alive,
            "options": {"num_ctx": self.cfg.context_tokens, "num_predict": self.cfg.max_reply_tokens}})
        message = result.get("message", {})
        answer = message.get("content", "") if isinstance(message, dict) else ""
        if not isinstance(answer, str) or not answer.strip():
            raise RuntimeError("The local model returned no answer.")
        return answer.strip()[:800]
