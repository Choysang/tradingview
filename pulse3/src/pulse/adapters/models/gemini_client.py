"""Google Gemini REST API client (``gemini-4-neon`` with ``xhigh`` thinking and Google Search grounding).

Why: mirrors ``responses_client.py`` so Google Gemini works as a drop-in peer LLM provider alongside
OpenAI's ``gpt-6-luna`` across all Pulse 3 lanes (stock screener, realtime news adjuster, alert fallback,
claim extraction, and live judgement).

Invariants:
* The model must be in the shared allow-list (``model_guard``, ``PULSE_LLM_ALLOWED_MODELS``) or ``ask`` raises
  ``ModelNotAllowed`` before any network I/O.
* The API key comes exclusively from ``PULSE_GEMINI_KEY_FILE`` (plain UTF-8, no BOM, first line) and lives
  only in a private attribute and the ``x-goog-api-key`` request header; it is NEVER printed, logged, stored,
  placed in a URL query string, repr'd, or echoed in an error.
* ``401``, ``402`` (depleted prepayment credits), ``403``, ``429`` and safety/content refusals raise
  ``CallStop`` (stops the day); any other error raises ``CallFailed``; a timeout is ``CallFailed("timeout")``.
* Reasoning parts marked ``"thought": true`` are stripped from ``Reply.text`` so internal chain-of-thought
  never corrupts JSON outputs, while ``thoughtsTokenCount`` is included in ``usage["output_tokens"]`` because
  Google bills thinking tokens as output tokens.
* Transport is injectable (tests use ``httpx.MockTransport`` and never touch the network).
"""
from __future__ import annotations

import os
import re
import threading
import time
from collections.abc import Mapping
from pathlib import Path

import httpx

from .model_guard import require_allowed
from .responses_client import CALL_TIMEOUT_S, CallFailed, CallStop, KeyProblem, Reply, read_key as _read_key

ENV_KEY_FILE = "PULSE_GEMINI_KEY_FILE"
ENV_BASE_URL = "PULSE_GEMINI_BASE_URL"
ENV_THINKING_LEVEL = "PULSE_GEMINI_THINKING_LEVEL"
DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODEL = "gemini-4-neon"
DEFAULT_EFFORT = "xhigh"
STOP_STATUS = (401, 402, 403, 429)

_REFUSAL_FINISH_REASONS = frozenset({
    "SAFETY",
    "RECITATION",
    "PROHIBITED_CONTENT",
    "BLOCKLIST",
    "SPII",
    "IMAGE_SAFETY",
})

_THINKING_LEVEL_MAP = {
    "minimal": "minimal",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "extra_high": "xhigh",
    "extra-high": "xhigh",
    "extra high": "xhigh",
}

_SAFE = re.compile(r"[A-Za-z0-9_.-]{1,48}")


def normalize_thinking_level(effort: str | None) -> str:
    """Map caller effort/thinking names (including ``extra_high``/``xhigh``) to Gemini API ``thinkingLevel``."""
    raw = (effort or "").strip().lower()
    if not raw:
        return DEFAULT_EFFORT
    return _THINKING_LEVEL_MAP.get(raw, DEFAULT_EFFORT)


def default_thinking_level(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    given = (env.get(ENV_THINKING_LEVEL) or "").strip()
    return normalize_thinking_level(given) if given else DEFAULT_EFFORT


def read_key(path: str | Path | None = None, env: Mapping[str, str] | None = None) -> str:
    """Read Gemini API key from ``PULSE_GEMINI_KEY_FILE`` (first line, plain UTF-8 no BOM, ASCII, no whitespace)."""
    env = os.environ if env is None else env
    p = path or env.get(ENV_KEY_FILE)
    if not p:
        raise KeyProblem("no_key")
    return _read_key(path=p)


def _extract_usage(meta: object) -> dict:
    """Normalize Gemini ``usageMetadata`` into the standard token-accounting dict used across Pulse 3."""
    if not isinstance(meta, dict):
        return {}
    out: dict = {}
    pin = meta.get("promptTokenCount")
    cand = meta.get("candidatesTokenCount")
    thoughts = meta.get("thoughtsTokenCount")
    total = meta.get("totalTokenCount")
    cached = meta.get("cachedContentTokenCount")

    if isinstance(pin, int) and not isinstance(pin, bool):
        out["input_tokens"] = pin
    out_parts = [v for v in (cand, thoughts) if isinstance(v, int) and not isinstance(v, bool)]
    if out_parts:
        out["output_tokens"] = sum(out_parts)
    if isinstance(thoughts, int) and not isinstance(thoughts, bool):
        out["reasoning_tokens"] = thoughts
    if isinstance(total, int) and not isinstance(total, bool):
        out["total_tokens"] = total
    if isinstance(cached, int) and not isinstance(cached, bool) and cached >= 0:
        out["input_tokens_details"] = {"cached_tokens": cached}
    return out


def _extract_searches(candidate: dict) -> int:
    gm = candidate.get("groundingMetadata")
    if not isinstance(gm, dict):
        return 0
    queries = gm.get("webSearchQueries")
    if isinstance(queries, list):
        return sum(1 for q in queries if isinstance(q, str) and q.strip())
    return 0


def _parse_gemini(data: dict, seconds: float, request_id: str | None) -> Reply:
    """Parse a 200 Gemini ``generateContent`` response into a standard :class:`Reply`."""
    usage = _extract_usage(data.get("usageMetadata"))
    rid = data.get("responseId") if isinstance(data.get("responseId"), str) else None

    pf = data.get("promptFeedback")
    if isinstance(pf, dict) and pf.get("blockReason"):
        raise CallStop("refusal", Reply("", rid, request_id, usage, 0, "blocked", round(seconds, 1)))

    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
        raise CallFailed("malformed_reply", Reply("", rid, request_id, usage, 0, None, round(seconds, 1)))

    cand = candidates[0]
    finish = cand.get("finishReason") if isinstance(cand.get("finishReason"), str) else None
    searches = _extract_searches(cand)

    content = cand.get("content")
    texts: list[str] = []
    malformed = False
    if content is not None and not isinstance(content, dict):
        malformed = True
    elif isinstance(content, dict):
        parts = content.get("parts")
        if parts is not None and not isinstance(parts, list):
            malformed = True
        for part in parts if isinstance(parts, list) else []:
            if not isinstance(part, dict):
                malformed = True
                continue
            if part.get("thought") is True:
                continue  # never mix internal reasoning tokens into the structured answer text
            txt = part.get("text")
            if isinstance(txt, str):
                texts.append(txt)

    text = "".join(texts)
    status = "completed" if finish in (None, "STOP") else (finish.lower() if finish else None)
    reply = Reply(text, rid, request_id, usage, searches, status, round(seconds, 1))

    if finish in _REFUSAL_FINISH_REASONS:
        raise CallStop("refusal", reply)
    if malformed:
        raise CallFailed("malformed_reply", reply)
    if finish == "MAX_TOKENS":
        raise CallFailed("status_incomplete", reply)
    if finish not in (None, "STOP"):
        raise CallFailed(f"status_{finish.lower()}"[:40], reply)
    return reply


def gemini_error_detail(response: httpx.Response) -> dict:
    """Summarize a 402/429 Gemini error without retaining any body text that might quote secrets."""
    detail: dict = {}
    retry_after = response.headers.get("retry-after")
    if retry_after is not None:
        try:
            detail["retry_after"] = float(retry_after)
        except ValueError:
            pass
    estatus = emsg = ""
    try:
        err = response.json().get("error")
        if isinstance(err, dict):
            estatus = str(err.get("status") or "")
            emsg = str(err.get("message") or "")
    except (ValueError, AttributeError):
        pass
    if estatus and _SAFE.fullmatch(estatus) and not any(tok in estatus for tok in ("AQ.", "AIza", "sk-")):
        detail["error_code"] = estatus
    blob = f"{estatus} {emsg}".lower()
    if response.status_code == 402 or any(w in blob for w in ("prepayment", "credit", "billing", "quota", "depleted")):
        detail["kind"] = "quota"
    elif any(w in blob for w in ("rate", "resource_exhausted", "too many")) or "retry_after" in detail:
        detail["kind"] = "rate_limit"
    else:
        detail["kind"] = "unknown"
    return detail


class GeminiClient:
    """Drop-in peer of :class:`ResponsesClient` talking to Google Gemini ``generateContent``."""

    def __init__(
        self,
        key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        transport: httpx.BaseTransport | None = None,
        timeout: float = CALL_TIMEOUT_S,
    ):
        self.__key = key
        self._base_url = base_url.rstrip("/")
        self._transport = transport
        self._timeout = timeout
        self._lock = threading.Lock()
        self._client: httpx.Client | None = None

    def __repr__(self) -> str:
        return "GeminiClient()"

    def __enter__(self) -> GeminiClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _get_client(self) -> httpx.Client:
        with self._lock:
            if self._client is None or self._client.is_closed:
                self._client = httpx.Client(transport=self._transport, timeout=self._timeout)
            return self._client

    def close(self) -> None:
        with self._lock:
            c = self._client
            self._client = None
        if c is not None and not c.is_closed:
            c.close()

    def ask(
        self,
        prompt: str,
        *,
        model: str = DEFAULT_MODEL,
        effort: str = DEFAULT_EFFORT,
        system: str = "",
        max_output_tokens: int | None = None,
        service_tier: str | None = None,  # accepted for API parity with ResponsesClient (not sent to Gemini)
        enable_web_search: bool = True,
        response_mime_type: str | None = None,
        response_schema: dict | None = None,
    ) -> Reply:
        del service_tier
        require_allowed(model)
        try:
            endpoint = httpx.URL(self._base_url)
        except httpx.InvalidURL:
            raise CallFailed("invalid_gemini_endpoint") from None
        if endpoint.scheme != "https" or not endpoint.host or endpoint.userinfo or endpoint.query or endpoint.fragment:
            raise CallFailed("invalid_gemini_endpoint")
        switch = os.environ.get("PULSE_GEMINI_OFF_FILE")
        if switch and Path(switch).exists():
            raise CallStop("switch_off")
        gen_cfg: dict = {
            "thinkingConfig": {"thinkingLevel": normalize_thinking_level(effort)},
        }
        if max_output_tokens is not None:
            gen_cfg["maxOutputTokens"] = max_output_tokens
        if response_mime_type is not None:
            gen_cfg["responseMimeType"] = response_mime_type
        if response_schema is not None:
            gen_cfg["responseSchema"] = response_schema

        body: dict = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": gen_cfg,
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if enable_web_search:
            body["tools"] = [{"googleSearch": {}}]

        url = f"{self._base_url}/models/{model}:generateContent"
        t0 = time.monotonic()
        try:
            c = self._get_client()
            r = c.post(url, json=body, headers={"x-goog-api-key": self.__key})
        except httpx.TimeoutException:
            raise CallFailed("timeout") from None
        except httpx.HTTPError as exc:
            raise CallFailed(type(exc).__name__) from None

        if r.status_code in STOP_STATUS:
            detail = gemini_error_detail(r) if r.status_code in (402, 429) else None
            raise CallStop(f"http_{r.status_code}", detail=detail)
        if r.status_code != 200:
            raise CallFailed(f"http_{r.status_code}")
        try:
            data = r.json()
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            raise CallFailed("malformed_reply") from None
        return _parse_gemini(data, time.monotonic() - t0, r.headers.get("x-request-id"))
