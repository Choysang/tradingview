"""Paid calls must have a durable reservation even across API and CLI processes."""
import json
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pulse.adapters.models import call_ledger
from pulse.application import llm_screener_service as screener
from pulse.domain.intelligence import realtime_adjuster as news


def _reserve(path):
    return news._check_and_reserve_ledger(
        path, day_str="2026-12-16", symbol="600001", model="gpt-6-luna", daily_cap=1, env={},
    )[0]


def test_concurrent_workers_cannot_spend_the_same_slot(tmp_path):
    path = tmp_path / "ledger.jsonl"
    path.write_text('{"day":"2026-12-15"}\n' * 2000, encoding="utf-8")
    with ProcessPoolExecutor(max_workers=3) as workers:
        assert sum(workers.map(_reserve, [path] * 6)) == 1
    assert call_ledger.count(path, "2026-12-16", day_field="day") == 1


def test_corrupt_ledger_never_allows_a_paid_request(tmp_path, monkeypatch):
    lake = SimpleNamespace(root=tmp_path / "lake")
    path = screener.ledger_path(lake.root)
    day = datetime.now(screener.CST).date().isoformat()
    line = json.dumps({"day_cst": day, "attempted": True})
    path.write_text(f"{line}\n{{\n{line}\n", encoding="utf-8")
    before = path.read_bytes()
    client = Mock()
    monkeypatch.setenv("PULSE_LLM_SCREENER_DAILY_CAP", "2")
    with pytest.raises(call_ledger.LedgerError):
        screener.run_llm_stock_screener(None, lake, client=client)
    client.ask.assert_not_called()
    assert path.read_bytes() == before


@pytest.mark.parametrize("ledger", [None, "invalid"])
def test_news_preserves_deterministic_result_without_reliable_budget(tmp_path, monkeypatch, ledger):
    switch = tmp_path / "enabled"
    switch.write_text("on", encoding="utf-8")
    path = None
    if ledger:
        path = tmp_path / "ledger"
        path.write_text("[]\n", encoding="utf-8")
    monkeypatch.setattr(news, "read_key", lambda **_: "test")
    remote = Mock()
    monkeypatch.setattr(news, "ResponsesClient", remote)
    result = news.synthesize_realtime_llm_view(
        symbol="600001", verified_clusters=[{"headline": "测试", "polarity": "positive"}],
        deterministic_adjustment={"action_directive": "hold_watch", "tilt_bps": 0},
        switch_path=switch, ledger_path=path, env={},
    )
    assert result["llm_status"] == "stopped_budget_unavailable"
    assert result["effective_directive"] == "hold_watch" and result["effective_tilt_bps"] == 0
    assert result["llm_model_used"] is None
    remote.assert_not_called()


def test_screener_excludes_completion_rows_and_honors_zero_cap(tmp_path, monkeypatch):
    root = tmp_path / "lake"
    path = screener.ledger_path(root)
    path.write_text('{"day_cst":"2026-12-16","attempted":true}', encoding="utf-8")
    screener._append_ledger(root, {"day_cst": "2026-12-16", "attempted": False})
    assert screener._calls_today(root, "2026-12-16") == 1
    assert screener._calls_today(root, "2026-12-17") == 0
    monkeypatch.setenv("PULSE_LLM_SCREENER_DAILY_CAP", "0")
    client = Mock()
    result = screener.run_llm_stock_screener(None, SimpleNamespace(root=root), client=client)
    assert result["status"] == "daily_cap_reached" and result["daily_cap"] == 0
    client.ask.assert_not_called()



def test_budget_status_surfaces_bad_data_without_exposing_file_contents(tmp_path, monkeypatch):
    from pulse.api import routes_bf_live
    from pulse.api.envelope import ApiError

    monkeypatch.setenv("PULSE_LAKE", str(tmp_path / "lake"))
    screener.ledger_path(tmp_path / "lake").write_text('{"day_cst":"broken","attempted":true}', encoding="utf-8")
    with pytest.raises(ApiError) as exc:
        routes_bf_live.get_llm_screener()
    assert (exc.value.status, exc.value.code) == (503, "LLM_BUDGET_UNAVAILABLE")
    assert "broken" not in exc.value.message


def test_missing_switch_and_malformed_cap_fail_closed(monkeypatch):
    monkeypatch.delenv("PULSE_LLM_SCREENER_SWITCH_FILE", raising=False)
    monkeypatch.delenv("PULSE_OPENAI_KEY_FILE", raising=False)
    assert screener.is_llm_screener_switch_enabled()[0] is False
    monkeypatch.setenv("PULSE_LLM_SCREENER_DAILY_CAP", "invalid")
    with pytest.raises(call_ledger.LedgerError):
        screener._daily_cap()
