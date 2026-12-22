"""Google Gemini (``gemini-4-neon`` / ``xhigh``) adapter, router, alert, claim & screener tests (offline via MockTransport)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from pulse.adapters.lake import LakeStore
from pulse.adapters.models import alert_llm as AL
from pulse.adapters.models import gemini_client as GC
from pulse.adapters.models import gemini_compat as GCOMPAT
from pulse.adapters.models import llm_router as LR
from pulse.adapters.models import model_guard as MG
from pulse.adapters.models import responses_client as RC
from types import SimpleNamespace
from pulse.adapters.models.port import ManifestRef, ModelRequest, claim_extraction_policy
from pulse.application import llm_screener_service as LLMS
from pulse.domain.intelligence import realtime_adjuster as RA

FAKE_KEY = "TEST_GEMINI_FAKE_KEY_DO_NOT_LEAK_0123456789"


def _gemini_ok(
    text: str = '{"ok": true}',
    *,
    thought_text: str | None = "internal chain of thought that must NOT pollute text",
    queries: list[str] | None = None,
    finish: str = "STOP",
    pin: int = 1200,
    cand: int = 300,
    thoughts: int = 900,
    cached: int | None = 400,
) -> httpx.Response:
    parts: list[dict] = []
    if thought_text is not None:
        parts.append({"text": thought_text, "thought": True})
    parts.append({"text": text})
    cand_obj: dict = {"content": {"role": "model", "parts": parts}, "finishReason": finish}
    if queries is not None:
        cand_obj["groundingMetadata"] = {"webSearchQueries": queries}
    usage: dict = {
        "promptTokenCount": pin,
        "candidatesTokenCount": cand,
        "thoughtsTokenCount": thoughts,
        "totalTokenCount": pin + cand + thoughts,
    }
    if cached is not None:
        usage["cachedContentTokenCount"] = cached
    body = {
        "responseId": "gem_resp_1",
        "modelVersion": "gemini-4-neon",
        "candidates": [cand_obj],
        "usageMetadata": usage,
    }
    return httpx.Response(200, json=body, headers={"x-request-id": "req-gem-1"})


def test_gemini_key_file_is_plain_utf8_first_line(tmp_path):
    p = tmp_path / "gemini.key"
    p.write_bytes(f"{FAKE_KEY}\nsecond line\n".encode("utf-8"))
    assert GC.read_key(p) == FAKE_KEY
    p.write_bytes(b"\xef\xbb\xbf" + FAKE_KEY.encode("utf-8"))
    with pytest.raises(RC.KeyProblem) as e:
        GC.read_key(p)
    assert e.value.code == "bad_key"
    p.write_text("  \n", encoding="utf-8")
    with pytest.raises(RC.KeyProblem) as e:
        GC.read_key(p)
    assert e.value.code == "no_key"
    with pytest.raises(RC.KeyProblem):
        GC.read_key(tmp_path / "missing.key")
    with pytest.raises(RC.KeyProblem):
        GC.read_key(env={})


def test_gemini_request_uses_xhigh_thinking_header_auth_and_strips_thought_parts():
    seen: list[tuple[str, dict, dict]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((str(req.url), dict(req.headers), json.loads(req.content)))
        return _gemini_ok('{"action":"buy"}', queries=["600519 公告", "白酒 板块"])

    with GC.GeminiClient(FAKE_KEY, transport=httpx.MockTransport(handler)) as c:
        r = c.ask("prompt text", model="gemini-4-neon", effort="extra_high", system="sys text", max_output_tokens=8192)

    assert len(seen) == 1
    url, headers, body = seen[0]
    assert url == "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-neon:generateContent"
    assert FAKE_KEY not in url and headers["x-goog-api-key"] == FAKE_KEY
    assert FAKE_KEY not in repr(c)
    assert body == {
        "contents": [{"role": "user", "parts": [{"text": "prompt text"}]}],
        "systemInstruction": {"parts": [{"text": "sys text"}]},
        "generationConfig": {
            "thinkingConfig": {"thinkingLevel": "xhigh"},
            "maxOutputTokens": 8192,
        },
        "tools": [{"googleSearch": {}}],
    }
    assert r.text == '{"action":"buy"}'
    assert "internal chain of thought" not in r.text
    assert (r.response_id, r.request_id, r.searches, r.status) == ("gem_resp_1", "req-gem-1", 2, "completed")
    assert r.usage == {
        "input_tokens": 1200,
        "output_tokens": 1200,  # 300 answer + 900 thoughts billed as output
        "reasoning_tokens": 900,
        "total_tokens": 2400,
        "input_tokens_details": {"cached_tokens": 400},
    }


@pytest.mark.parametrize("code,kind", [(401, None), (402, "quota"), (403, None), (429, "rate_limit")])
def test_gemini_stop_statuses_including_402_never_leak_key(code, kind):
    msg = (
        f"Your prepayment credits are depleted ({FAKE_KEY})"
        if code == 402
        else f"Too many requests rate limit ({FAKE_KEY})"
    )
    c = GC.GeminiClient(
        FAKE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(code, json={"error": {"status": "RESOURCE_EXHAUSTED", "message": msg}})),
    )
    with pytest.raises(RC.CallStop) as e:
        c.ask("p", model="gemini-4-neon", effort="xhigh", system="s")
    assert e.value.reason == f"http_{code}"
    assert FAKE_KEY not in str(e.value) and FAKE_KEY not in repr(e.value) and FAKE_KEY not in repr(e.value.detail)
    if kind is not None:
        assert e.value.detail.get("kind") == kind


def test_gemini_refusal_max_tokens_and_model_guard():
    seen = []

    def blocked(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}, "usageMetadata": {"promptTokenCount": 10}})

    c = GC.GeminiClient(FAKE_KEY, transport=httpx.MockTransport(blocked))
    with pytest.raises(MG.ModelNotAllowed):
        c.ask("p", model="gemini-2.5-pro", effort="xhigh", system="s")
    assert seen == []

    with pytest.raises(RC.CallStop) as e:
        c.ask("p", model="gemini-4-neon", effort="xhigh", system="s")
    assert e.value.reason == "refusal" and e.value.reply.usage["input_tokens"] == 10

    c_trunc = GC.GeminiClient(FAKE_KEY, transport=httpx.MockTransport(lambda req: _gemini_ok("{", finish="MAX_TOKENS")))
    with pytest.raises(RC.CallFailed) as e2:
        c_trunc.ask("p", model="gemini-4-neon", effort="xhigh", system="s")
    assert e2.value.label == "status_incomplete" and e2.value.reply.usage["output_tokens"] == 1200


def test_llm_router_auto_selects_gemini_when_only_gemini_key_present(tmp_path):
    gkey = tmp_path / "gemini.key"
    gkey.write_text(FAKE_KEY + "\n", encoding="utf-8")
    env = {"PULSE_GEMINI_KEY_FILE": str(gkey)}
    assert LR.resolve_default_model(env=env) == "gemini-4-neon"
    assert LR.configured_models(env=env) == ["gemini-4-neon"]
    assert LR.default_effort_for_model("gemini-4-neon", env=env) == "xhigh"
    assert LR.default_effort_for_model("gpt-6-luna", openai_effort="low", env=env) == "low"

    okey = tmp_path / "openai.key"
    okey.write_text("sk-fake-openai-key\n", encoding="utf-8")
    both = {"PULSE_OPENAI_KEY_FILE": str(okey), "PULSE_GEMINI_KEY_FILE": str(gkey)}
    assert LR.resolve_default_model(env=both) == "gpt-6-luna"
    assert LR.resolve_default_model(explicit="gemini-4-neon", env=both) == "gemini-4-neon"
    assert LR.configured_models(env=both) == ["gpt-6-luna", "gemini-4-neon"]


def test_alert_selection_respects_global_default_lane_override_and_allowlist(tmp_path, monkeypatch):
    key = tmp_path / "provider.key"
    key.write_text(FAKE_KEY, encoding="utf-8")
    both = {"PULSE_OPENAI_KEY_FILE": str(key), "PULSE_GEMINI_KEY_FILE": str(key)}
    global_choice = {**both, "PULSE_LLM_DEFAULT_MODEL": "gemini-4-neon"}
    assert AL.AlertLlmClient.from_env(global_choice).model == "gemini-4-neon"
    assert AL.AlertLlmClient.from_env({**global_choice, "PULSE_ALERT_MODEL": "gpt-6-luna"}).model == "gpt-6-luna"
    restricted = {**both, MG.ENV_ALLOWED: "gemini-4-neon"}
    assert LR.resolve_default_model(env=restricted) == "gemini-4-neon"
    assert AL.AlertLlmClient.from_env(restricted).model == "gemini-4-neon"
    with pytest.raises(MG.ModelNotAllowed):
        AL.AlertLlmClient.from_env({**restricted, "PULSE_ALERT_MODEL": "gpt-6-luna"})
    monkeypatch.setenv(MG.ENV_ALLOWED, "gpt-6-luna")
    with pytest.raises(MG.ModelNotAllowed):
        AL.AlertLlmClient.from_env(global_choice)


def test_provider_repr_does_not_include_private_gateway_parameters():
    with GC.GeminiClient(FAKE_KEY, base_url=f"https://gateway.invalid/v1?private={FAKE_KEY}") as client:
        assert FAKE_KEY not in repr(client)


@pytest.mark.parametrize("base", ["http://example.org", "https://user@example.org", "https://example.org/?token=x"])
def test_unsafe_gemini_endpoint_fails_before_http(base):
    transport = httpx.MockTransport(lambda req: pytest.fail("must not send API key"))
    with GC.GeminiClient(FAKE_KEY, base_url=base, transport=transport) as client:
        with pytest.raises(GC.CallFailed, match="invalid_gemini_endpoint"):
            client.ask("test")


def test_gemini_switch_is_checked_on_each_call(monkeypatch, tmp_path):
    switch = tmp_path / "gemini.off"
    monkeypatch.setenv("PULSE_GEMINI_OFF_FILE", str(switch))
    transport = httpx.MockTransport(lambda req: pytest.fail("must not send while disabled"))
    with GC.GeminiClient(FAKE_KEY, transport=transport) as client:
        switch.touch()
        with pytest.raises(GC.CallStop, match="switch_off"):
            client.ask("test")


def test_alert_llm_client_supports_gemini_4_neon_xhigh(tmp_path):
    gkey = tmp_path / "gemini.key"
    gkey.write_bytes(f"\ufeff{FAKE_KEY}\n".encode("utf-8"))
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((str(req.url), dict(req.headers), json.loads(req.content)))
        return _gemini_ok('{"direction":"negative","magnitude":2,"confidence":0.8,"codes":[],"industries":[],"reason":"test"}')

    c = AL.AlertLlmClient.from_env({"PULSE_GEMINI_KEY_FILE": str(gkey)}, transport=httpx.MockTransport(handler))
    assert c is not None and c.model == "gemini-4-neon" and FAKE_KEY not in repr(c)
    reply = c.ask("sys", "prompt")
    assert reply.status == "ok" and '"negative"' in reply.text and reply.usage["output_tokens"] == 1200
    assert seen[0][2]["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "xhigh"
    assert "tools" not in seen[0][2]

    # HTTP 402 maps cleanly to http_402 (stop status) without leaking key
    c402 = AL.AlertLlmClient(
        key_file=gkey,
        model="gemini-4-neon",
        transport=httpx.MockTransport(lambda req: httpx.Response(402, text=f"depleted {FAKE_KEY}")),
    )
    r402 = c402.ask("sys", "prompt")
    assert r402.status == "http_402" and FAKE_KEY not in repr(r402)


def test_gemini_compat_provider_for_intel_claims(tmp_path):
    gkey = tmp_path / "gemini.key"
    gkey.write_text(FAKE_KEY + "\n", encoding="utf-8")
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return _gemini_ok('{"claims": []}')

    prov = GCOMPAT.GeminiCompatProvider.from_env({"PULSE_GEMINI_KEY_FILE": str(gkey)}, transport=httpx.MockTransport(handler))
    assert prov is not None and prov.provider_id == "gemini" and prov.locator["model"] == "gemini-4-neon"
    policy = claim_extraction_policy("gemini", prov.locator)
    now = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)
    req = ModelRequest(
        policy=policy,
        manifest=(ManifestRef("document_revision", "doc-1", "a" * 64, now),),
        analysis_as_of=now,
        inputs={"doc-1": SimpleNamespace(title="公告标题", body="公告正文", stock_refs=("600519",))},
    )
    res = prov.run(req)
    assert res.output == {"claims": []} and res.usage["model"] == "gemini-4-neon"
    assert seen[0]["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "xhigh"
    assert seen[0]["generationConfig"]["responseMimeType"] == "application/json"


def test_realtime_adjuster_and_llm_screener_route_to_gemini_4_neon_xhigh(tmp_path, monkeypatch):
    gkey = tmp_path / "gemini.key"
    gkey.write_text(FAKE_KEY + "\n", encoding="utf-8")
    sw = tmp_path / "nexus.enabled"
    sw.write_text("on", encoding="utf-8")
    ledger = tmp_path / "nexus_ledger.jsonl"
    seen_bodies = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_bodies.append(json.loads(req.content))
        return _gemini_ok(json.dumps({
            "bull_points": ["业绩预增"],
            "bear_points": ["估值偏高"],
            "cited_headlines": ["公告预增"],
            "catalyst_sustainability": "multi_day",
            "risk_alert": "控制仓位",
            "holding_thesis": "逢低观察",
        }, ensure_ascii=False))

    adj = RA.compute_event_strategy_adjustment(
        symbol="600519",
        verified_clusters=[{"headline": "公告预增", "polarity": "positive", "tier": "tier1_official", "sources": ["cninfo_announcements"], "instrument_ids": ["600519"]}],
        as_of=datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc),
    )
    view = RA.synthesize_realtime_llm_view(
        symbol="600519",
        display_name="贵州茅台",
        verified_clusters=[{"headline": "公告预增", "polarity": "positive", "verification_state": "corroborated", "sources": ["cninfo_announcements"]}],
        deterministic_adjustment=adj,
        model="gemini-4-neon",
        switch_path=sw,
        key_path=gkey,
        ledger_path=ledger,
        env={"PULSE_GEMINI_KEY_FILE": str(gkey)},
        transport=httpx.MockTransport(handler),
    )
    assert view["llm_status"] == "ok" and view["llm_model_used"] == "gemini-4-neon"
    assert "gemini-4-neon" in view["guard_message"]
    assert seen_bodies[0]["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "xhigh"

    # Also test llm_screener_service with gemini-4-neon + switch next to PULSE_GEMINI_KEY_FILE
    lake_root = tmp_path / "var" / "lake"
    lake_root.mkdir(parents=True)
    (tmp_path / "llm_screener.enabled").write_text("on", encoding="utf-8")
    monkeypatch.delenv("PULSE_OPENAI_KEY_FILE", raising=False)
    monkeypatch.delenv("PULSE_LLM_SCREENER_SWITCH_FILE", raising=False)
    monkeypatch.setenv("PULSE_GEMINI_KEY_FILE", str(gkey))
    monkeypatch.setattr(
        "pulse.application.live_screener_service.get_live_screener",
        lambda conn, lk, **kw: {
            "market_regime": {"label": "震荡"},
            "items": [{"instrument_id": "id1", "symbol": "600519", "display_name": "贵州茅台", "sector_name": "白酒", "live_price": "1500.00", "pct_chg": "1.20"}],
            "latest_flashes": [],
        },
    )

    scr_bodies = []

    def scr_handler(req: httpx.Request) -> httpx.Response:
        scr_bodies.append(json.loads(req.content))
        return _gemini_ok(json.dumps({
            "market_view_cn": "震荡分化，精选核心。",
            "evaluations": [{
                "symbol": "600519",
                "verdict": "buy",
                "risk_veto": False,
                "holding_horizon": "波段5~15日",
                "catalyst_thesis": "现金流稳健",
                "crowd_and_quant_risk": "筹码稳定",
                "entry_tactic": "回踩分批低吸",
            }],
        }, ensure_ascii=False))

    monkeypatch.setattr(
        LR,
        "open_client_for_model",
        lambda m, k, **kw: GC.GeminiClient(k, transport=httpx.MockTransport(scr_handler)),
    )
    res = LLMS.run_llm_stock_screener(None, LakeStore(lake_root), top_n=5)
    assert res["ok"] is True and res["model"] == "gemini-4-neon"
    assert len(res["evaluations"]) == 1 and res["evaluations"][0]["symbol"] == "600519"
    assert scr_bodies[0]["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "xhigh"
    assert scr_bodies[0]["generationConfig"]["maxOutputTokens"] == LLMS.GEMINI_MAX_OUTPUT_TOKENS
