"""Unified LLM provider router for OpenAI (``gpt-6-luna``) and Google Gemini (``gemini-4-neon`` / ``xhigh``).

Why: every paid lane (stock screener, realtime adjuster, alert fallback, live judgement, claim extraction)
should treat Google Gemini and OpenAI uniformly through one guarded interface without duplicating provider
dispatch, key-file resolution, or default-effort rules.
"""
from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path

import httpx

from . import gemini_client as GC
from . import model_guard as MG
from . import responses_client as RC

ENV_DEFAULT_MODEL = "PULSE_LLM_DEFAULT_MODEL"


def is_gemini_model(model: str) -> bool:
    return MG.provider_for_model(model) == "gemini"


def default_effort_for_model(model: str, *, openai_effort: str = "low", env: Mapping[str, str] | None = None) -> str:
    """Use ``xhigh`` (extra high) for Gemini 4 Neon unless overridden by ``PULSE_GEMINI_THINKING_LEVEL``."""
    if is_gemini_model(model):
        return GC.default_thinking_level(env)
    return openai_effort


def read_key_for_model(model: str, *, path: str | Path | None = None, env: Mapping[str, str] | None = None) -> str:
    if is_gemini_model(model):
        return GC.read_key(path=path, env=env)
    return RC.read_key(path=path, env=env)


def key_file_env_for_model(model: str) -> str:
    return GC.ENV_KEY_FILE if is_gemini_model(model) else RC.ENV_KEY_FILE


def open_client_for_model(
    model: str,
    api_key: str,
    *,
    transport: httpx.BaseTransport | None = None,
    env: Mapping[str, str] | None = None,
) -> RC.ResponsesClient | GC.GeminiClient:
    env_map = os.environ if env is None else env
    if is_gemini_model(model):
        base_url = (env_map.get(GC.ENV_BASE_URL) or "").strip() or GC.DEFAULT_BASE_URL
        return GC.GeminiClient(api_key, base_url=base_url, transport=transport)
    return RC.ResponsesClient(api_key, transport=transport)


def has_readable_key_for_model(model: str, env: Mapping[str, str] | None = None) -> bool:
    try:
        read_key_for_model(model, env=env)
        return True
    except RC.KeyProblem:
        return False


def configured_models(env: Mapping[str, str] | None = None) -> list[str]:
    """Allowed models whose provider key file is currently readable (never returns key content)."""
    return [m for m in MG.allowed_models(env) if has_readable_key_for_model(m, env)]


def resolve_default_model(
    *,
    explicit: str | None = None,
    env_var: str | None = None,
    fallback: str = "gpt-6-luna",
    env: Mapping[str, str] | None = None,
    key_available: Callable[[str], bool] | None = None,
) -> str:
    """Resolve the effective model id cleanly across explicit arg -> lane env -> global default -> available key."""
    env_map = os.environ if env is None else env
    if explicit and explicit.strip():
        return explicit.strip()
    if env_var:
        lane_val = (env_map.get(env_var) or "").strip()
        if lane_val:
            return lane_val
    global_val = (env_map.get(ENV_DEFAULT_MODEL) or "").strip()
    if global_val:
        return global_val
    # Auto-selection must not pick a disabled provider just because its key exists.
    allowed = MG.allowed_models(env_map)
    for model in dict.fromkeys((fallback, GC.DEFAULT_MODEL)):
        if model in allowed and (key_available(model) if key_available else has_readable_key_for_model(model, env_map)):
            return model
    return fallback
