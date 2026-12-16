"""Ordering, pagination and quote freshness for the live screener."""
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

import pytest

from pulse import contracts
from pulse.adapters.lake import LakeStore
from pulse.application import all_a_market_service as market
from pulse.application import live_screener_service as live

NOW = datetime(2026, 11, 27, 6, 58, tzinfo=timezone.utc)


@pytest.fixture
def screener(tmp_path, monkeypatch):
    quotes, meta = {}, {}
    for n, pct in enumerate([None, 5, 5, -1, 2], 1):
        code = f"60000{n}"
        meta[code] = dict(instrument_id=str(UUID(int=n)), symbol=code, display_name=code,
                          board_code="main", is_risk_warning=False, sector_node="A" if n < 4 else "B")
        quotes[code] = dict(price=10.0, quote_at=NOW, pct_chg=pct)
    breadth = dict(quoted_count=len(quotes), up_count=3, down_count=1, flat_count=0, limit_up_count=0,
                   limit_down_count=0, total_amount_yuan=None, avg_pct_chg=None, quote_session_date=None,
                   latest_quote_at=None, manifest_version=None)
    board = SimpleNamespace(by_code=dict(reversed(quotes.items())), breadth=breadth)
    idx = live.InstrumentMetaIndex(meta, {r["instrument_id"]: r for r in meta.values()})
    monkeypatch.setattr(live, "load_latest_board", lambda *_: board)
    monkeypatch.setattr(live, "_load_instrument_meta", lambda *_: idx)
    monkeypatch.setattr(live, "load_latest_ext_quotes", lambda *_: None)
    monkeypatch.setattr(live, "get_etf_hardware_pulse", lambda *a, **kw: None)
    monkeypatch.setattr(live, "get_quant_contagion_radar", lambda *_: {})
    monkeypatch.setattr(live.N, "get_hub_overview", lambda *a, **kw: {})
    overlay = {}
    monkeypatch.setattr(market, "get_fast_quote_overlay", lambda: (overlay, [], None))
    monkeypatch.setattr(market, "load_full_a_snapshot", lambda *_: None)
    monkeypatch.setattr(market, "load_all_a_quotes_by_code", lambda *_: {})

    def execute(sql, params=None):
        if "ui.watchlist_member" in sql:
            assert params == (UUID(int=99),)
            return SimpleNamespace(fetchall=lambda: [{"instrument_id": UUID(int=3)}])
        return SimpleNamespace(fetchall=lambda: [])

    def run(**params):
        return live.get_live_screener(SimpleNamespace(execute=execute), LakeStore(tmp_path),
                                      track="all_market", now=NOW, **params)

    return run, overlay, quotes


def test_screener_validation_matches_public_contract_and_preserves_diagnostics(screener):
    run, _, _ = screener
    payload = run(limit=1)
    sid, name = contracts.backfill_id("live"), "LiveScreenerResponse"
    canonical = contracts.validator(name, sid)
    fields = contracts.schema(sid)["$defs"]["LiveScreenerItem"]["properties"]
    for value in (None, "0", "-0.000000000001", "9" * 26, "9" * 27, "01", "1e2", "0." + "1" * 13, 1, False, {}):
        payload["items"][0]["live_price"] = value
        errors = list(canonical.iter_errors(payload))
        assert contracts._screener_validator().is_valid(payload) == (not errors)
        if errors:
            with pytest.raises(contracts.ContractViolation) as exc:
                contracts.check(name, payload, sid)
            assert exc.value.errors == [f"/items/0/live_price: {errors[0].message}"]
        else:
            assert contracts.check(name, payload, sid) is payload
    assert "oneOf" in fields["live_price"]


@pytest.mark.parametrize(("direction", "order"), [("asc", "45231"), ("desc", "23541")])
def test_page_is_sorted_prefix_with_full_counts_and_nulls_last(screener, direction, order):
    run, _, _ = screener
    full = run(sort_dir=direction)
    assert "".join(row["symbol"][-1] for row in full["items"]) == order
    page = run(sort_dir=direction, limit=2)
    assert page["items"] == full["items"][:2]
    assert page["total_matched"] == 5 and page["available_sectors"] == ["A", "B"]
    assert run(sector="A", min_pct=0, limit=1)["total_matched"] == 2


def test_screener_never_backdates_quotes_or_changes_shared_board(screener):
    run, overlay, quotes = screener
    for stamp in [None, "2026-11-27T14:57:00+08:00", "invalid"]:
        overlay["600002"] = dict(price=9.5, pct_chg=-5, refreshed_at_utc=stamp)
        assert run(limit=1)["items"][0]["symbol"] == "600002"
    overlay["600002"]["refreshed_at_utc"] = "2026-11-27T06:59:00Z"
    item = run(sort_dir="asc", limit=1)["items"][0]
    assert item["symbol"] == "600002" and float(item["live_price"]) == 9.5
    assert quotes["600002"] == dict(price=10.0, quote_at=NOW, pct_chg=5)


def test_watchlist_is_scoped_even_when_search_is_active(screener):
    run, _, _ = screener
    assert run(preset="watchlist", q="60000")["items"] == []
    result = run(preset="watchlist", q="60000", principal_id=UUID(int=99))
    assert [row["symbol"] for row in result["items"]] == ["600003"]


def test_snapshot_caches_distinguish_lakes_even_with_identical_file_stats(tmp_path, monkeypatch):
    import json
    import os

    monkeypatch.setattr(market, "_FAST_OVERLAY_INDICES", [])
    roots = [tmp_path / name / "lake" for name in ("first", "second")]
    for price, root in enumerate(roots, 1):
        root.mkdir(parents=True)
        for path, doc in [(market.snapshot_file_path(root), {"price": price}),
                          (market.quotes_file_path(root), {"by_code": {"600001": {"price": price}}})]:
            path.write_text(json.dumps(doc))
            os.utime(path, (1700000000, 1700000000))
    for price, root in enumerate(roots, 1):
        assert market.load_all_a_quotes_by_code(root)["600001"]["price"] == price
        assert market.load_full_a_snapshot(root)["price"] == price


def test_radar_cache_respects_query_limits_and_database(tmp_path, monkeypatch):
    from pulse.domain.intelligence import quant_contagion

    scans = []
    lake = LakeStore(tmp_path)
    info = SimpleNamespace(host="local", port=5432, dbname="one")

    def execute(sql, params=None):
        rows = []
        if "SELECT DISTINCT trade_date" in sql:
            rows = [{"trade_date": NOW.date()}] * 15
        if "WITH liq" in sql:
            scans.append((info.dbname, params[-1]))
            rows = [dict(instrument_id=UUID(int=1), nm="sample", sym="600001", sec="A")]
        return SimpleNamespace(fetchall=lambda: rows)

    monkeypatch.setattr(live, "_QUANT_RADAR_CACHE", None)
    monkeypatch.setattr(quant_contagion, "detect_leader_companion_pairs", lambda *a, **kw: {"limit": kw["max_pairs"]})
    conn = SimpleNamespace(execute=execute, info=info)
    for n in [2, 2, 3]:
        assert live.get_quant_contagion_radar(conn, lake, max_pairs=n)["limit"] == n
    info.dbname = "two"
    for n in [120, 60]:
        assert live.get_quant_contagion_radar(conn, lake, max_stocks=n, max_pairs=3)["limit"] == 3
    assert scans == [("one", 120), ("one", 120), ("two", 120), ("two", 60)]
