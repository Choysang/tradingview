"""Optional Google Gemini claim-extraction provider, enabled only by ``PULSE_GEMINI_KEY_FILE``.

Mirrors ``openai_compat.py`` under the exact same ``ModelProvider`` protocol and zero-leak key invariants,
defaulting to ``gemini-4-neon`` with ``xhigh`` thinking.
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from pathlib import Path

import httpx

from . import gemini_client as GC
from .model_guard import require_allowed
from .port import CLAIM_EXTRACTION_PROMPT, ModelRequest, ProviderError, ProviderResult

ENV_KEY_FILE = GC.ENV_KEY_FILE
ENV_BASE_URL = GC.ENV_BASE_URL
ENV_MODEL = "PULSE_GEMINI_MODEL"
DEFAULT_BASE_URL = GC.DEFAULT_BASE_URL
DEFAULT_MODEL = GC.DEFAULT_MODEL


class GeminiCompatProvider:
    provider_id = "gemini"

    def __init__(
        self,
        *,
        key_file: Path,
        base_url: str = DEFAULT_BASE_URL,
        model: str = DEFAULT_MODEL,
        effort: str = GC.DEFAULT_EFFORT,
        transport: httpx.BaseTransport | None = None,
    ):
        require_allowed(model)
        self._key_file = Path(key_file)
        self._base = base_url.rstrip("/")
        self._model = model
        self._effort = GC.normalize_thinking_level(effort)
        self._transport = transport

    def __repr__(self) -> str:
        return f"GeminiCompatProvider(base_url={self._base!r}, model={self._model!r})"

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> "GeminiCompatProvider | None":
        env = os.environ if env is None else env
        path = (env.get(ENV_KEY_FILE) or "").strip()
        if not path:
            return None
        p = Path(path)
        try:
            if not p.is_file() or not p.read_text(encoding="utf-8").strip():
                return None
        except OSError:
            return None
        model = (env.get(ENV_MODEL) or "").strip() or DEFAULT_MODEL
        base_url = (env.get(ENV_BASE_URL) or "").strip() or DEFAULT_BASE_URL
        effort = GC.default_thinking_level(env)
        return cls(key_file=p, base_url=base_url, model=model, effort=effort, transport=transport)

    @property
    def locator(self) -> dict:
        return {"provider": self.provider_id, "base_url": self._base, "model": self._model, "effort": self._effort}

    def _key(self) -> str:
        try:
            return GC.read_key(self._key_file)
        except GC.KeyProblem as exc:
            raise ProviderError(exc.code) from exc

    @staticmethod
    def _documents(request: ModelRequest) -> list[dict]:
        docs = []
        for m in request.manifest:
            rec = request.inputs[m.ref]
            docs.append({"ref": m.ref, "title": rec.title, "body": rec.body, "stock_refs": list(rec.stock_refs)})
        return docs

    def run(self, request: ModelRequest) -> ProviderResult:
        require_allowed(self._model)
        prompt = json.dumps({"documents": self._documents(request)}, ensure_ascii=False)
        t0 = time.monotonic()
        try:
            with GC.GeminiClient(
                self._key(),
                base_url=self._base,
                transport=self._transport,
                timeout=request.policy.timeout_seconds,
            ) as client:
                reply = client.ask(
                    prompt,
                    model=self._model,
                    effort=self._effort,
                    system=CLAIM_EXTRACTION_PROMPT,
                    max_output_tokens=min(max(request.policy.token_budget, 4000), 16384),
                    enable_web_search=False,
                    response_mime_type="application/json",
                )
        except GC.CallStop as exc:
            raise ProviderError(exc.reason) from exc
        except GC.CallFailed as exc:
            raise ProviderError(exc.label) from exc

        try:
            raw = reply.text.strip()
            if raw.startswith("```"):
                raw = raw.strip("`").lstrip("json").strip()
            output = json.loads(raw)
        except (ValueError, TypeError) as exc:
            raise ProviderError("malformed_reply") from exc
        return ProviderResult(
            output,
            {
                "latency_ms": int((time.monotonic() - t0) * 1000),
                "tokens": reply.usage if reply.usage else "unknown",
                "cost": None,
                "model": self._model,
            },
        )
