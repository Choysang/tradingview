"""Unit & contract tests for live_screener_service, canonical source health dedup, and refdata fallback."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal

import polars as pl

from pulse import contracts
from pulse.adapters.lake import LakeStore
from pulse.application import live_screener_service as LS
from pulse.application import nexus_service as NS
from pulse.domain.intelligence.etf_hardware_pulse import evaluate_etf_hardware_pulse, is_tech_hardware_sector
from pulse.domain.intelligence.source_normalizer import evaluate_polling_health

UTC = timezone.utc


class _FakeResult:
    def __init__(self, rows):
        self._rows = list(rows)

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeConn:
    """Minimal psycopg-like stub for pure unit tests without a running PG server."""

    def __init__(self, responder):
        self._responder = responder
        self.info = type("Info", (), {"host": "unit", "port": 0, "dbname": f"mem_{uuid.uuid4().hex[:8]}"})()

    def execute(self, sql: str, params=None):
        return _FakeResult(self._responder(sql, params))


def test_market_session_clock_phases():
    # Saturday 2026-11-28 16:00 CST (08:00 UTC)
    sat = LS.market_session_clock(datetime(2026, 11, 28, 8, 0, tzinfo=UTC))
    assert sat["phase"] == "weekend_closed" and sat["is_trading"] is False

    # Friday 2026-11-27 10:15 CST (02:15 UTC)
    am = LS.market_session_clock(datetime(2026, 11, 27, 2, 15, tzinfo=UTC))
    assert am["phase"] == "morning_continuous" and am["is_trading"] is True

    # Friday 2026-11-27 12:15 CST (04:15 UTC)
    mid = LS.market_session_clock(datetime(2026, 11, 27, 4, 15, tzinfo=UTC))
    assert mid["phase"] == "midday_break" and mid["is_trading"] is False

    # Friday 2026-11-27 14:30 CST (06:30 UTC)
    pm = LS.market_session_clock(datetime(2026, 11, 27, 6, 30, tzinfo=UTC))
    assert pm["phase"] == "afternoon_continuous" and pm["is_trading"] is True


def test_entry_zone_and_limit_classification():
    assert LS._entry_zone_eval(10.0, 9.9, 10.1, 9.2, 11.5)[0] == "in_zone"
    assert LS._entry_zone_eval(9.1, 9.9, 10.1, 9.2, 11.5)[0] == "below_stop"
    assert LS._entry_zone_eval(11.6, 9.9, 10.1, 9.2, 11.5)[0] == "above_target"
    assert LS._entry_zone_eval(10.25, 9.9, 10.1, 9.2, 11.5)[0] == "near_zone"
    assert LS._entry_zone_eval(None, 9.9, 10.1, 9.2, 11.5) == ("none", None)

    assert LS._classify_limit_status(11.00, 10.00, 11.00, 9.00) == "limit_up"
    assert LS._classify_limit_status(10.88, 10.00, 11.00, 9.00) == "near_limit_up"
    assert LS._classify_limit_status(9.00, 10.00, 11.00, 9.00) == "limit_down"
    assert LS._classify_limit_status(10.25, 10.00, 11.00, 9.00) == "normal"


def test_live_quote_fallback_from_lake_matches_v3_contract(tmp_path):
    lake = LakeStore(tmp_path)
    iid = uuid.uuid4()
    now = datetime(2026, 11, 27, 6, 58, 0, tzinfo=UTC)
    df = pl.DataFrame({
        "source_stream": ["quotes"],
        "source_part": ["quotes/native-1458.parquet"],
        "session_date": ["2026-11-27"],
        "code": ["600519"],
        "name": ["贵州茅台"],
        "price": [Decimal("1520.50")],
        "prev_close": [Decimal("1500.00")],
        "open": [Decimal("1505.00")],
        "high": [Decimal("1530.00")],
        "low": [Decimal("1501.00")],
        "limit_up": [Decimal("1650.00")],
        "limit_down": [Decimal("1350.00")],
        "bid1_px": [Decimal("1520.00")],
        "ask1_px": [Decimal("1520.50")],
        "bid1_lots": [12.0],
        "ask1_lots": [8.0],
        "amount_yuan": [3_200_000_000.0],
        "float_cap": [1_900_000_000_000.0],
        "turnover": [0.17],
        "volume_ratio": [1.35],
        "poll_at": [now],
        "quote_at": [now],
    })
    obj = lake.put_parquet(df, owner="test")
    man = lake.commit_manifest("quote_snapshots_60s", [obj], owner="test", meta={"session_date": "2026-11-27"})
    snap_id = uuid.uuid4()
    cov = {"session_date": "2026-11-27", "parts": {"quotes/native-1458.parquet": {"stream": "quotes", "object_sha256": obj.sha256, "rows": 1}}}

    def responder(sql: str, params):
        if "market.dataset_manifest" in sql:
            return [{
                "snapshot_id": snap_id, "dataset_id": "quote_snapshots_60s",
                "manifest_version": 7, "content_hash": man.sha256, "ready_at": now, "coverage_document": cov,
            }]
        if "core.instrument_alias" in sql:
            return [{"instrument_id": iid, "source_symbol": "600519"}]
        if "core.instrument_tag" in sql:
            return [{"instrument_id": iid, "node_id": "白酒"}]
        if "core.instrument" in sql:
            return [{
                "instrument_id": iid, "display_name": "贵州茅台",
                "board_code": "main", "is_risk_warning": False,
            }]
        return []

    conn = _FakeConn(responder)
    got = LS.get_live_quote_record(conn, lake, iid, now)
    assert got is not None
    snap, fresh, warns, refs = got
    assert fresh == "current"
    assert snap["quote"]["last_price_raw"] == "1520.5"
    assert snap["quote"]["bid_volume_shares"] == 1200
    assert warns[0]["code"] == "QUOTE_FROM_INTRADAY_RECORDING"
    assert refs[0]["snapshot_id"] == snap_id
    contracts.check("QuoteSnapshot", contracts.to_wire(snap))

    # Batch quotes contract check
    batch = LS.get_live_quotes_batch(conn, lake, [iid], now=now)
    contracts.check("LiveQuotesBatch", batch, contracts.backfill_id("live"))
    assert len(batch["items"]) == 1 and batch["items"][0]["pct_chg"] == "1.37"


def test_canonical_source_health_deduplicates_to_eleven():
    now = datetime(2026, 11, 28, 8, 0, tzinfo=UTC)

    def responder(sql: str, params):
        if "FROM ingest.source_health" in sql:
            return [
                {"source_id": "sina", "runtime_state": "healthy", "freshness_state": "current", "last_success_at": now, "updated_at": now},
                {"source_id": "tencent_ref", "runtime_state": "healthy", "freshness_state": "current", "last_success_at": now, "updated_at": now},
                {"source_id": "pulse_intraday_recorder", "runtime_state": "healthy", "freshness_state": "current", "last_success_at": now, "updated_at": now},
                {"source_id": "native_news_recorder", "runtime_state": "healthy", "freshness_state": "current", "last_success_at": now, "updated_at": now},
                {"source_id": "eastmoney_guba_comments", "runtime_state": "degraded", "freshness_state": "stale", "last_success_at": None, "updated_at": now},
                {"source_id": "unknown_legacy_partition_src", "runtime_state": "degraded", "freshness_state": "stale", "last_success_at": None, "updated_at": now},
            ]
        if "FROM intelligence.document_revision" in sql:
            return [
                {"source_id": "cls_telegraph", "latest_at": now},
                {"source_id": "eastmoney_news_724", "latest_at": now},
                {"source_id": "ths_news_724", "latest_at": now},
            ]
        if "FROM market.dataset_manifest" in sql:
            return [{"ready_at": now}]
        if "FROM calendar.snapshot" in sql:
            return [{"latest_at": now}]
        return []

    conn = _FakeConn(responder)
    deduped = NS._load_canonical_source_health(conn, now)
    ev = evaluate_polling_health(deduped, now=now)
    assert ev["total_sources"] == 13
    assert ev["healthy_count"] >= 5
    by_id = {d.source_id: d for d in ev["diagnostics"]}
    assert by_id["eastmoney_guba_comments"].runtime_state == "degraded"
    assert by_id["cls_telegraph"].runtime_state == "healthy"
    assert by_id["tencent"].runtime_state == "healthy"


def test_regime_adaptive_weights_and_autonomy_contract():
    def responder(sql: str, params):
        return []

    conn = _FakeConn(responder)
    w_bull, src_bull = NS._load_arena_voter_weights(conn, "composite", market_regime_code="bull_mainline")
    w_bear, src_bear = NS._load_arena_voter_weights(conn, "composite", market_regime_code="defensive_bear")
    assert "regime:bull_mainline" in src_bull
    assert "regime:defensive_bear" in src_bear
    assert w_bull["paper_aaai2024_sector_hypergraph"] > w_bear["paper_aaai2024_sector_hypergraph"]
    assert w_bear["paper_jf2026_margin_lottery_shield"] > w_bull["paper_jf2026_margin_lottery_shield"]

    sample_autonomy = {
        "generated_at": "2026-11-28T10:30:00Z",
        "overall_status": "healthy",
        "session_clock": LS.market_session_clock(datetime(2026, 11, 28, 10, 30, tzinfo=UTC)),
        "market_regime": {"code": "structural_rotation", "label": "结构轮动", "curve_gate_active": False, "recommended_exposure_pct": "75%"},
        "etf_hardware_pulse": None,
        "closed_loop_stages": [
            {"stage_id": "ingest", "title": "1. 数据采集", "schedule": "60s", "status": "ok", "metric": "3191只", "last_run_at": "2026-11-27T07:30:00Z"}
        ],
        "checks": [
            {"check_id": "analysis_release", "label": "分析发布", "status": "ok", "detail": "ok"}
        ],
        "recommendations": [],
        "evolution_summary": {"arena_season_id": "2026-S4-NEXUS", "sessions_evaluated": 120},
        "source_health": {"total_sources": 11, "healthy_count": 9},
        "scheduled_tasks": [],
        "latest_actions_taken": [],
        "patrol_history": [
            {"patrol_id": str(uuid.uuid4()), "checked_at": "2026-11-28T10:00:00Z", "overall_status": "healthy",
             "market_regime_code": "structural_rotation", "ok_count": 8, "warn_count": 0, "fail_count": 0, "actions_taken": []}
        ],
    }
    contracts.check("AutonomyOverviewResponse", sample_autonomy, contracts.backfill_id("live"))


def test_etf_hardware_pulse_regimes_and_contract():
    prior = [22e9] * 20
    etfs_surge = [
        {"symbol": "sh510300", "name": "沪深300ETF", "price": 4.21, "pct_chg": 4.10, "amount_yuan": 24e9},
        {"symbol": "sh512100", "name": "中证1000ETF", "price": 2.65, "pct_chg": 5.20, "amount_yuan": 24.6e9},
    ]
    hw = {
        "count": 447,
        "up_ratio_pct": 94.2,
        "avg_pct_chg": 7.85,
        "leaders": [
            {"instrument_id": str(uuid.uuid4()), "symbol": "688981", "display_name": "中芯国际", "price": "98.50", "pct_chg": "14.20"}
        ],
    }

    # 1) Low-base breakout
    low = evaluate_etf_hardware_pulse(
        etf_items=etfs_surge, prior_daily_totals_yuan=prior,
        market_avg_pct=4.5, hs300_ret20_pct=-1.2, tech_hw_stats=hw,
    )
    low["session_date"] = "2026-11-27"
    assert low["signal_code"] == "low_base_breakout"
    assert low["is_surge"] is True
    assert low["tech_hw_excess_pct"] == "3.35"
    contracts.check("EtfHardwarePulse", low, contracts.backfill_id("live"))

    # 2) Panic support surge
    panic = evaluate_etf_hardware_pulse(
        etf_items=etfs_surge, prior_daily_totals_yuan=prior,
        market_avg_pct=-2.25, hs300_ret20_pct=-3.5, tech_hw_stats=hw,
    )
    panic["session_date"] = "2026-11-20"
    assert panic["signal_code"] == "panic_support_surge"
    contracts.check("EtfHardwarePulse", panic, contracts.backfill_id("live"))

    # 3) High-level chase risk (HS300 already rallied > +8%)
    chase = evaluate_etf_hardware_pulse(
        etf_items=etfs_surge, prior_daily_totals_yuan=prior,
        market_avg_pct=2.1, hs300_ret20_pct=11.4, tech_hw_stats=hw,
    )
    chase["session_date"] = "2026-01-13"
    assert chase["signal_code"] == "high_level_chase_risk"
    contracts.check("EtfHardwarePulse", chase, contracts.backfill_id("live"))

    # 4) Normal volume
    normal = evaluate_etf_hardware_pulse(
        etf_items=[{"symbol": "sh510300", "name": "沪深300ETF", "price": 4.00, "pct_chg": 0.20, "amount_yuan": 21e9}],
        prior_daily_totals_yuan=prior, market_avg_pct=0.1, hs300_ret20_pct=1.0, tech_hw_stats=hw,
    )
    normal["session_date"] = "2026-11-26"
    assert normal["signal_code"] == "normal" and normal["is_surge"] is False
    contracts.check("EtfHardwarePulse", normal, contracts.backfill_id("live"))

    assert is_tech_hardware_sector("new_dzxx") is True
    assert is_tech_hardware_sector("new_dzqj") is True
    assert is_tech_hardware_sector("new_yqyb") is True
    assert is_tech_hardware_sector("new_mt") is False


def test_six_digit_alias_normalization_fixes_prefix_collision(tmp_path):
    lake = LakeStore(tmp_path)
    iid = uuid.uuid4()
    now = datetime(2026, 11, 27, 6, 58, 0, tzinfo=UTC)
    df = pl.DataFrame({
        "source_stream": ["quotes"],
        "source_part": ["quotes/native-1458.parquet"],
        "session_date": ["2026-11-27"],
        "code": ["600519"],
        "name": ["贵州茅台"],
        "price": [Decimal("1520.50")],
        "prev_close": [Decimal("1500.00")],
        "open": [Decimal("1505.00")],
        "high": [Decimal("1530.00")],
        "low": [Decimal("1501.00")],
        "limit_up": [Decimal("1650.00")],
        "limit_down": [Decimal("1350.00")],
        "bid1_px": [Decimal("1520.00")],
        "ask1_px": [Decimal("1520.50")],
        "bid1_lots": [12.0],
        "ask1_lots": [8.0],
        "amount_yuan": [3_200_000_000.0],
        "float_cap": [1_900_000_000_000.0],
        "turnover": [0.17],
        "volume_ratio": [1.35],
        "poll_at": [now],
        "quote_at": [now],
    })
    obj = lake.put_parquet(df, owner="test")
    man = lake.commit_manifest("quote_snapshots_60s", [obj], owner="test", meta={"session_date": "2026-11-27"})
    snap_id = uuid.uuid4()
    cov = {"session_date": "2026-11-27", "parts": {"quotes/native-1458.parquet": {"stream": "quotes", "object_sha256": obj.sha256, "rows": 1}}}

    def responder(sql: str, params):
        if "market.dataset_manifest" in sql:
            return [{
                "snapshot_id": snap_id, "dataset_id": "quote_snapshots_60s",
                "manifest_version": 8, "content_hash": man.sha256, "ready_at": now, "coverage_document": cov,
            }]
        if "core.instrument_alias" in sql:
            # Simulate Sina/Tencent sh-prefixed alias winning effective_from DESC
            return [{"instrument_id": iid, "source_symbol": "sh600519"}]
        if "core.instrument_tag" in sql:
            return [{"instrument_id": iid, "node_id": "new_dzxx"}]
        if "core.taxonomy_node" in sql:
            return [{"node_id": "new_dzxx", "display_name": "电子信息"}]
        if "core.instrument" in sql:
            return [{
                "instrument_id": iid, "display_name": "贵州茅台",
                "board_code": "main", "is_risk_warning": False,
            }]
        return []

    conn = _FakeConn(responder)
    meta = LS._load_instrument_meta(conn)
    assert "600519" in meta.by_code
    assert meta.by_code["600519"]["symbol"] == "600519"
    assert meta.by_code["600519"]["sector_display"] == "电子信息"
    got = LS.get_live_quote_record(conn, lake, iid, now)
    assert got is not None
    assert got[0]["quote"]["last_price_raw"] == "1520.5"

    # Also exercise nexus_service & workers.nexus prefix stripping under Python 3.13+
    from pulse.workers import nexus as NW

    def nexus_resp(sql: str, params):
        if "FROM core.instrument i" in sql:
            return [{
                "instrument_id": iid, "venue_code": "XSHG", "display_name": "贵州茅台",
                "board_code": "main", "is_risk_warning": False, "sym": "SH600519", "sec": "new_dzxx",
            }]
        if "core.instrument_alias" in sql:
            return [{"instrument_id": iid, "source_symbol": "SH600519"}]
        if "core.instrument_state" in sql:
            return [{"instrument_id": iid, "display_name": "贵州茅台", "board_code": "main", "is_risk_warning": False}]
        if "core.instrument_tag" in sql:
            return [{"node_id": "new_dzxx"}]
        return []

    nconn = _FakeConn(nexus_resp)
    ninfo = NS._load_instrument_info(nconn, iid)
    assert ninfo is not None and ninfo["symbol"] == "600519"
    sym_map, _, _ = NW._entity_lookups(nconn)
    assert sym_map.get("600519") == str(iid) and "SH600519" not in sym_map


def test_sina_news_and_sina_moneyflow_parsers():
    import json
    from pulse.adapters.sources import fundflow, sina_news
    from pulse.domain.intelligence import funding

    # 1) Sina 7x24 skip-not-break cursor redline + code extraction
    news_payload = json.dumps({
        "result": {"data": {"feed": {"list": [
            {"id": "100", "rich_text": "【置顶旧闻】央行发布流动性报告", "create_time": "2026-11-28 19:00:00", "is_focus": "1"},
            {"id": "101", "rich_text": "【半导体快讯】688981 中芯国际晶圆产能利用率提升", "create_time": "2026-11-28 21:25:00",
             "ext": json.dumps({"stocks": [{"market": "cn", "symbol": "sh688981"}]})},
        ]}}}
    }).encode("utf-8")
    items, skipped = sina_news.recorder_items(news_payload, seen_ids={"100"})
    assert skipped == 1
    assert len(items) == 1
    assert items[0]["item_id"] == "101"
    assert "688981" in items[0]["codes"]

    # 2) Sina MoneyFlow parser + distinct methodology series key
    mf_payload = json.dumps([
        {"opendate": "2026-11-27", "netamount": "514334185.04", "ratioamount": "0.0879",
         "r0_net": "476973541.66", "r1_net": "38985344.38", "r2_net": "-1595339.00", "r3_net": "-29362.00"}
    ]).encode("utf-8")
    res = fundflow.parse_sina_fundflow(mf_payload, "600519")
    assert len(res.days) == 1
    obs = funding.observations_from_sina_days(res.days, "600519")
    assert len(obs) == 6
    by_name = {o.metric_name: o for o in obs}
    assert by_name["main_net_inflow"].metric_namespace == "sina.fund_flow"
    assert by_name["main_net_inflow"].methodology_id != funding.METHODOLOGY_ID
    assert by_name["main_net_inflow_ratio"].value == Decimal("8.7900")


def test_autonomy_v140_schema_with_daily_attribution():
    sample_autonomy = {
        "generated_at": "2026-11-28T13:30:00Z",
        "overall_status": "healthy",
        "session_clock": LS.market_session_clock(datetime(2026, 11, 28, 13, 30, tzinfo=UTC)),
        "market_regime": {"code": "structural_rotation", "label": "结构轮动", "curve_gate_active": False, "recommended_exposure_pct": "75%"},
        "etf_hardware_pulse": None,
        "daily_attribution": {
            "tracked_books": [{"account_id": str(uuid.uuid4()), "book_key": "main_h5", "label": "前向主书", "trade_date": "2026-11-27", "nav_cny": "1012000.00", "cash_cny": "200000.00", "cumulative_return_pct": "+1.20", "holdings_count": 4}],
            "fusion_book": {"latest_date": "2026-11-27", "sessions": 80, "nav": "169.240", "gate_weight": "0.25", "curve_gate_active": True, "cumulative_return_pct": "+69.24"},
            "forward_ic": {"resolved_count": 2, "latest_session": "2026-11-20", "latest_rank_ic": "-0.121", "latest_top_decile_excess_pct": "+3.32"},
            "recent_pick_tracking": [],
            "alert_summary": {"active_rules": 3, "alerts_7d": 5, "watchlist_members": 2},
        },
        "closed_loop_stages": [
            {"stage_id": "ingest", "title": "1. 数据采集", "schedule": "60s", "status": "ok", "metric": "3191只", "last_run_at": "2026-11-27T07:30:00Z"}
        ],
        "checks": [
            {"check_id": "analysis_release", "label": "分析发布", "status": "ok", "detail": "ok"}
        ],
        "recommendations": [],
        "evolution_summary": {"arena_season_id": "2026-S4-NEXUS", "sessions_evaluated": 120},
        "source_health": {"total_sources": 11, "healthy_count": 9},
        "scheduled_tasks": [],
        "latest_actions_taken": [],
        "patrol_history": [],
    }
    contracts.check("AutonomyOverviewResponse", sample_autonomy, contracts.backfill_id("live"))


def test_all_a_market_pulse_aggregation_and_off_hours_source_health():
    from pulse.application import all_a_market_service as AAM

    assert AAM.classify_a_board("600519") == "main"
    assert AAM.classify_a_board("300308") == "chinext"
    assert AAM.classify_a_board("688981") == "star"
    assert AAM.classify_a_board("920505") == "bse"

    qt_raw = 'v_sh000001="1~上证指数~000001~3653.22~3674.49~3644.20~546740435~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~0~20261201150000~-21.27~-0.58~3667.18~3640.41~0~0~88729626~1.12";\n'
    parsed_idx = AAM.parse_tencent_qt_payload(qt_raw)
    assert len(parsed_idx) == 1 and parsed_idx[0]["code"] == "000001" and parsed_idx[0]["pct_chg"] == -0.58

    rows = [
        {"code": "600519", "name": "贵州茅台", "trade": "1500", "changepercent": 10.0, "amount": 5e9, "volume": 3e6},
        {"code": "300308", "name": "中际旭创", "trade": "494.81", "changepercent": 19.99, "amount": 8e9, "volume": 1e7},
        {"code": "688981", "name": "中芯国际", "trade": "98.5", "changepercent": -3.2, "amount": 6e9, "volume": 6e7},
        {"code": "920505", "name": "九菱科技", "trade": "28.3", "changepercent": 29.96, "amount": 1.1e8, "volume": 4e6},
    ]
    snap = AAM.aggregate_full_a_rows(rows, indices=[], fetched_at=datetime(2026, 12, 1, 7, 5, tzinfo=UTC))
    assert snap["breadth"]["total_listed"] == 4
    assert snap["breadth"]["active_traded"] == 4
    assert snap["breadth"]["up"] == 3 and snap["breadth"]["down"] == 1
    assert snap["breadth"]["limit_up"] == 3  # 10% main + 20% chinext + 30% bse!
    by_board = {b["board"]: b for b in snap["boards"]}
    assert by_board["main"]["limit_up"] == 1 and by_board["chinext"]["limit_up"] == 1 and by_board["bse"]["limit_up"] == 1

    # Off-hours healthy+not_expected sources must NOT be falsely marked silent/degraded
    now = datetime(2026, 12, 1, 14, 0, tzinfo=UTC)
    ev = evaluate_polling_health(
        [
            {"source_id": "sina", "runtime_state": "healthy", "freshness_state": "not_expected", "last_success_at": datetime(2026, 11, 30, 10, 0, tzinfo=UTC)},
            {"source_id": "cls_telegraph", "runtime_state": "healthy", "freshness_state": "current", "last_success_at": now},
        ],
        now=now,
    )
    by_sid = {d.source_id: d for d in ev["diagnostics"]}
    assert not by_sid["sina"].is_silent_warning
    assert by_sid["sina"].recommended_action == "off_hours_standby"


def test_fast_overlay_quote_at_str_and_sina_all_a_registry(tmp_path):
    from pulse.adapters.sources import registry
    from pulse.application import all_a_market_service as AAM

    # _fmt_utc_z must handle ISO strings from fast quote overlay without AttributeError
    assert LS._fmt_utc_z("2026-12-01T14:36:11Z") == "2026-12-01T14:36:11Z"
    assert LS._fmt_utc_z(datetime(2026, 12, 1, 14, 36, 11, tzinfo=UTC)) == "2026-12-01T14:36:11Z"
    assert LS._fmt_utc_z(None) is None

    # sina_all_a_market must be registered as a canonical EndpointSpec for ingest_repo.save_health
    spec = registry.spec("sina_all_a_market", "hs_a_breadth")
    assert spec.source_id == "sina_all_a_market"
    assert "sina_all_a_market" in registry.SOURCES

    # Wall-clock comparison overlays fresher indices onto disk snapshot
    lake_root = tmp_path / "lake"
    lake_root.mkdir()
    snap_path = AAM.snapshot_file_path(lake_root)
    snap_path.write_text('{"indices": [{"name": "上证指数", "price": "3600.00"}], "quote_at_cst": "2026-12-01 10:00:00 CST"}', encoding="utf-8")
    AAM._SNAPSHOT_MEM = None
    AAM._FAST_OVERLAY_INDICES = [{"name": "上证指数", "price": "3653.22", "quote_at_cst": "2026-12-01 15:00:00 CST"}]
    AAM._FAST_OVERLAY_WALL_AT = snap_path.stat().st_mtime + 10.0
    AAM._FAST_OVERLAY_ISO = "2026-12-01T07:00:00Z"
    try:
        loaded = AAM.load_full_a_snapshot(lake_root)
        assert loaded is not None
        assert loaded["indices"][0]["price"] == "3653.22"
        assert loaded["quote_at_cst"] == "2026-12-01 15:00:00 CST"
    finally:
        AAM._FAST_OVERLAY_INDICES = []
        AAM._FAST_OVERLAY_WALL_AT = 0.0
        AAM._FAST_OVERLAY_ISO = None
        AAM._SNAPSHOT_MEM = None


def test_quant_leader_companion_contagion_and_new_strategies():
    from pulse.domain.arena.top_papers_2026 import DailyStockBarSlice
    from pulse.domain.intelligence.quant_contagion import (
        detect_leader_companion_pairs,
        score_etf_surge_tech_hardware,
        score_intraday_vwap_pullback_t0,
        score_quant_leader_companion_guard,
    )

    # Synthetic 25-day leader ("情绪龙头") + tightly coupled companion ("伴生股") + 3 independent stocks
    # Leader rallies strongly for 20 days then cracks (-5.5%) on the last day; companion co-moves closely!
    leader_rets = [0.01, 0.04, 0.06, -0.02, 0.05, 0.08, -0.01, 0.04, 0.07, -0.03,
                   0.05, 0.09, -0.02, 0.06, 0.04, 0.08, -0.02, 0.05, 0.095, 0.03,
                   0.06, 0.04, 0.095, -0.055]
    comp_rets = [r * 0.85 + 0.002 for r in leader_rets[:-1]] + [-0.04]
    indep_rets_1 = [-0.005, 0.006, -0.003, 0.008, 0.002, -0.004, 0.007, 0.001, -0.002, 0.009,
                    -0.001, 0.005, 0.004, -0.003, 0.006, 0.002, -0.002, 0.005, 0.003, 0.004,
                    0.002, 0.003, 0.005, 0.008]

    def _mk(iid: str, sym: str, sec: str, rets: list[float], base: float = 10.0) -> DailyStockBarSlice:
        c = [base]
        for r in rets:
            c.append(round(c[-1] * (1.0 + r), 3))
        o = [round(x * 0.995, 3) for x in c]
        h = [round(x * 1.02, 3) for x in c]
        l = [round(x * 0.98, 3) for x in c]
        # Give leader a big upper shadow on crack day
        if sym == "002242":
            h[-1] = round(c[-2] * 1.05, 3)
        v = [1_000_000.0 * (1.5 if i == len(c) - 1 else 1.0) for i in range(len(c))]
        return DailyStockBarSlice(iid, sym, sec, tuple(o), tuple(h), tuple(l), tuple(c), tuple(v))

    slices = [
        _mk("L1", "002242", "new_jd", leader_rets, 12.0),
        _mk("C1", "000530", "new_jd", comp_rets, 8.0),
        _mk("S1", "600100", "new_dzxx", indep_rets_1, 15.0),
        _mk("S2", "600200", "new_dzqj", [r * 0.9 for r in indep_rets_1], 22.0),
        _mk("S3", "600300", "new_yh", [-r * 0.4 + 0.003 for r in indep_rets_1], 6.0),
    ]
    radar = detect_leader_companion_pairs(
        slices,
        name_by_iid={"L1": "情绪总龙", "C1": "伴生冷热", "S1": "硬件稳健", "S2": "电子器件", "S3": "稳健银行"},
        sector_name_by_node={"new_jd": "家电冷链", "new_dzxx": "电子信息"},
    )
    assert radar["high_risk_count"] >= 1
    p0 = radar["pairs"][0]
    assert p0["leader_symbol"] == "002242" and p0["companion_symbol"] == "000530"
    assert p0["risk_level"] == "high"
    assert "000530" in radar["stock_flags"]

    # Anti-quant guard must penalize cracking companion below steady independent stock
    sc_guard = score_quant_leader_companion_guard(slices)
    assert sc_guard["S1"] > sc_guard["C1"]

    # Tech hardware & intraday T+0 strategies must produce valid (0, 1] percentile ranks
    sc_hw = score_etf_surge_tech_hardware(slices)
    sc_t0 = score_intraday_vwap_pullback_t0(slices)
    assert len(sc_hw) == 5 and all(0.0 < v <= 1.0 for v in sc_hw.values())
    assert len(sc_t0) == 5 and all(0.0 < v <= 1.0 for v in sc_t0.values())


def test_horizon_scoring_outlier_resistance_and_strategy_vs_market_attribution():
    from pulse.domain.arena.horizon_scoring import (
        HORIZON_BY_KEY,
        allocate_horizon_weights,
        compute_robust_horizon_metrics,
        diagnose_strategy_effectiveness,
    )

    bench = [0.0005] * 60
    # Steady compounding strategy: +0.35% / day, low noise
    steady = [0.0035 if i % 3 != 0 else -0.001 for i in range(60)]
    # One-day lucky outlier strategy: mostly slightly negative, ONE +20% spike!
    one_day_lucky = [-0.0015] * 59 + [0.20]

    m_steady = compute_robust_horizon_metrics(steady, bench, horizon=HORIZON_BY_KEY["short"], trade_count=120)
    m_lucky = compute_robust_horizon_metrics(one_day_lucky, bench, horizon=HORIZON_BY_KEY["short"], trade_count=120)

    # Outlier-resistant robust return & objective score MUST prefer steady compounding over 1-day luck!
    assert m_steady["robust_return_pct"] > m_lucky["robust_return_pct"]
    assert m_steady["objective_return_score"] > m_lucky["objective_return_score"]
    assert m_steady["omega_ratio"] > 1.5

    # Bayesian shrinkage must pull tiny sample toward 50.0 neutral prior
    m_tiny = compute_robust_horizon_metrics(steady[:8], bench[:8], horizon=HORIZON_BY_KEY["swing"], trade_count=3)
    assert m_tiny["shrinkage_factor"] < 0.35
    assert m_tiny["shrinkage_factor"] < m_steady["shrinkage_factor"]

    # Separate weight allocation sums to 1.0 and gives higher share to higher-scoring strategy
    w = allocate_horizon_weights({"steady": m_steady["objective_return_score"], "lucky": m_lucky["objective_return_score"]})
    assert abs(sum(w.values()) - 1.0) < 1e-3
    assert w["steady"] > w["lucky"]

    # 2x2 Attribution: Strategy Degradation vs Market Regime Mismatch vs Effective
    d_eff = diagnose_strategy_effectiveness(
        m_steady,
        strategy_name="稳健战法",
        regime_code="range_chop",
        regime_label="箱体震荡",
        regime_fit=("range_chop",),
        horizon_label="短线（5日）",
    )
    assert d_eff["diagnosis_code"] == "effective"
    assert d_eff["weight_multiplier"] >= 1.0

    # Losing strategy whose regime_fit does NOT match current defensive_bear -> market_regime_mismatch (hibernate!)
    losing_rets = [-0.004] * 60
    m_lose = compute_robust_horizon_metrics(losing_rets, [-0.003] * 60, horizon=HORIZON_BY_KEY["swing"], trade_count=80)
    d_market = diagnose_strategy_effectiveness(
        m_lose,
        strategy_name="牛市主升战法",
        regime_code="defensive_bear",
        regime_label="防守避险",
        regime_fit=("bull_mainline",),
        horizon_label="波段（15日）",
    )
    assert d_market["diagnosis_code"] == "market_regime_mismatch"
    assert d_market["weight_multiplier"] == 0.45

    # Losing strategy in its OWN claimed home regime -> strategy_degradation (demote & substitute!)
    d_strat = diagnose_strategy_effectiveness(
        m_lose,
        strategy_name="失效震荡战法",
        regime_code="range_chop",
        regime_label="箱体震荡",
        regime_fit=("range_chop",),
        horizon_label="波段（15日）",
    )
    assert d_strat["diagnosis_code"] == "strategy_degradation"
    assert d_strat["weight_multiplier"] == 0.25


def test_controlled_llm_screener_model_guard_deterministic_scores_and_daily_cap(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from pulse.application import llm_screener_service as LLMS

    lake = LakeStore(tmp_path / "lake")
    monkeypatch.setenv("PULSE_LLM_SCREENER_DAILY_CAP", "1")
    LLMS._MEM_SNAPSHOT = None
    LLMS._MEM_MTIME = 0.0

    # 1) Model guard MUST block non-gpt-6-luna model BEFORE any network or DB call
    res_bad = LLMS.run_llm_stock_screener(None, lake, model="gpt-4o")
    assert res_bad["ok"] is False and res_bad["status"] == "model_not_allowed"

    # 2) Mock get_live_screener + ResponsesClient for bounded deterministic gpt-6-luna run
    fake_scr = {
        "market_regime": {"label": "震荡轮动", "recommended_exposure_pct": "60%"},
        "latest_flashes": [{"headline": "工信部加快推进算力硬件基础设施升级"}],
        "items": [
            {"instrument_id": "iid-1", "symbol": "600519", "display_name": "贵州茅台", "sector_name": "酿酒行业",
             "live_price": "1500.00", "pct_chg": "+1.20", "volume_ratio": "1.30", "turnover_pct": "0.45",
             "ensemble_score": "82.5", "voter_support_count": 8, "total_active_voters": 10},
            {"instrument_id": "iid-2", "symbol": "000530", "display_name": "冰山冷热", "sector_name": "机械行业",
             "live_price": "7.20", "pct_chg": "-5.10", "volume_ratio": "2.40", "turnover_pct": "12.50",
             "ensemble_score": "68.0", "voter_support_count": 5, "total_active_voters": 10},
        ],
    }
    monkeypatch.setattr(LS, "get_live_screener", lambda *a, **kw: fake_scr)

    class _FakeLlmClient:
        def ask(self, prompt, *, model, effort, system, max_output_tokens):
            assert model == "gpt-6-luna"
            assert max_output_tokens <= 4000
            reply_obj = {
                "market_view_cn": "震荡市优先低吸核心稳健标的，避开高位情绪伴生股。",
                "evaluations": [
                    {
                        "symbol": "600519", "verdict": "strong_buy", "risk_veto": False,
                        "holding_horizon": "波段5~15日",
                        "catalyst_thesis": "多策略高度共振且筹码稳固。",
                        "crowd_and_quant_risk": "无明显量化连坐风险。",
                        "entry_tactic": "回踩均线分批低吸。",
                    },
                    {
                        "symbol": "000530", "verdict": "avoid", "risk_veto": True,
                        "holding_horizon": "观望避开",
                        "catalyst_thesis": "属于跟风伴生走势，情绪龙头松动。",
                        "crowd_and_quant_risk": "高危量化带崩风险。",
                        "entry_tactic": "坚决观望不抄底。",
                    },
                ],
            }
            return SimpleNamespace(text=json.dumps(reply_obj, ensure_ascii=False), usage={"input_tokens": 500, "output_tokens": 220}, seconds=1.2, searches=0)

    res_ok = LLMS.run_llm_stock_screener(None, lake, top_n=5, client=_FakeLlmClient())
    assert res_ok["ok"] is True
    assert res_ok["model"] == "gpt-6-luna"
    assert len(res_ok["evaluations"]) == 2
    by_sym = {e["symbol"]: e for e in res_ok["evaluations"]}
    assert by_sym["600519"]["deterministic_score"] == 92.0
    assert by_sym["000530"]["deterministic_score"] == 5.0 and by_sym["000530"]["risk_veto"] is True

    # 3) Daily cap (1/day) MUST block a 2nd call cleanly!
    res_cap = LLMS.run_llm_stock_screener(None, lake, top_n=5, client=_FakeLlmClient())
    assert res_cap["ok"] is False and res_cap["status"] == "daily_cap_reached"


def test_stock_hydrator_prefixes_cache_and_all_a_quote_fallback(tmp_path):
    import json
    from pulse.application import all_a_market_service as AAM
    from pulse.application import stock_hydrator_service as SH

    assert SH.prefixed_symbol("600519") == "sh600519"
    assert SH.prefixed_symbol("688981") == "sh688981"
    assert SH.prefixed_symbol("300308") == "sz300308"
    assert SH.prefixed_symbol("920505") == "bj920505"
    assert SH.prefixed_symbol("830799", "bse") == "bj830799"

    lake = LakeStore(tmp_path / "lake")
    # Write a hydrated all_a_quotes_by_code.json and verify ChiNext quote resolves without 404
    qpath = AAM.quotes_file_path(lake.root)
    qpath.parent.mkdir(parents=True, exist_ok=True)
    qpath.write_text(json.dumps({
        "fetched_at_utc": "2026-12-02T03:30:00Z",
        "count": 1,
        "by_code": {
            "300308": {"code": "300308", "name": "中际旭创", "board": "chinext", "price": 148.5, "pct_chg": 4.25, "turnover": 3.1, "amount_yuan": 5.2e9, "quote_at_utc": "2026-12-02T03:30:00Z"},
        },
    }), encoding="utf-8")
    AAM._QUOTES_MEM = {}
    AAM._QUOTES_SIG = (0, 0)
    qrow = LS._resolve_stock_qrow(lake, None, "300308", "chinext", allow_network=False)
    assert qrow is not None and qrow["price"] == 148.5 and qrow["pct_chg"] == 4.25
    # Index board must NEVER match equity quotes (prevents 000001 index <-> Ping An Bank collision)
    assert LS._resolve_stock_qrow(lake, None, "000001", "index", allow_network=False) is None

    # Hydrated bar cache round-trip works offline in <1ms
    bfile = tmp_path / "hydrated" / "bars" / "300308.json"
    bfile.parent.mkdir(parents=True, exist_ok=True)
    bfile.write_text(json.dumps({
        "symbol": "300308",
        "fetched_ts": 9999999999.0,
        "bars": [{"d": f"2026-11-{i:02d}", "o": 100.0 + i, "h": 102.0 + i, "l": 99.0 + i, "c": 101.0 + i, "v": 1000000.0} for i in range(1, 25)],
    }), encoding="utf-8")
    SH._BARS_MEM.clear()
    bars = SH.hydrate_daily_bars(lake.root, "300308", "chinext", allow_network=False)
    assert len(bars) == 24 and bars[-1].c == 125.0


def test_all_a_partial_refresh_preserves_full_snapshot_and_merges_quotes(tmp_path, monkeypatch):
    import json
    from pulse.application import all_a_market_service as AAM

    lake = LakeStore(tmp_path / "lake")
    snap_path = AAM.snapshot_file_path(lake.root)
    q_path = AAM.quotes_file_path(lake.root)
    snap_path.parent.mkdir(parents=True, exist_ok=True)

    # Seed an existing full-market snapshot (5579 stocks) + 2 existing quotes
    snap_path.write_text(json.dumps({
        "schema_version": "all-a-market-pulse-v1",
        "breadth": {"total_listed": 5579, "active_traded": 5500, "up": 3000, "down": 2400},
        "indices": [{"code": "000001", "price": "3300.00"}],
    }), encoding="utf-8")
    q_path.write_text(json.dumps({
        "fetched_at_utc": "2026-12-02T05:00:00Z",
        "count": 2,
        "by_code": {
            "600519": {"code": "600519", "name": "贵州茅台", "price": 1480.0},
            "688981": {"code": "688981", "name": "中芯国际", "price": 130.0},
        },
    }), encoding="utf-8")

    # Simulate Sina returning total=5579, page 1 with 1 stock, then blocking on page 2!
    monkeypatch.setattr(AAM, "fetch_major_indices_live", lambda: [{"code": "000001", "price": "3312.50", "quote_at_cst": "2026-12-02 14:00:00 CST"}])

    def _fake_http(url: str, **kwargs) -> bytes:
        if "getHQNodeStockCount" in url:
            return b'"5579"'
        if "page=1&" in url:
            return json.dumps([
                {"code": "600519", "symbol": "sh600519", "name": "贵州茅台", "trade": "1492.00", "settlement": "1480.00", "changepercent": "0.81", "amount": "5000000000", "volume": "3000000", "turnoverratio": "0.25"}
            ]).encode("utf-8")
        raise RuntimeError("http_blocked_429")

    monkeypatch.setattr(AAM, "_http_get_bytes", _fake_http)

    res = AAM.refresh_full_a_snapshot(lake.root, pause_sec=0.0)
    # Full-market breadth (5579) MUST be preserved, while indices update cleanly
    assert res["breadth"]["total_listed"] == 5579
    assert res["partial_refresh_preserved"] is True
    assert res["indices"][0]["price"] == "3312.50"

    # Per-stock quote index MUST merge (600519 updated to 1492.0, 688981 preserved!)
    merged = json.loads(q_path.read_text(encoding="utf-8"))["by_code"]
    assert merged["600519"]["price"] == 1492.0
    assert merged["688981"]["price"] == 130.0


def test_audit_fixes_multiuser_principal_orderbook_futures_basis_live_regime_and_tech_hw(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from uuid import UUID

    from pulse.api import auth as AUTH
    from pulse.application import all_a_market_service as AAM
    from pulse.application import llm_screener_service as LLMS
    from pulse.application import nexus_service as NX
    from pulse.domain.arena import DailyStockBarSlice
    from pulse.domain.intelligence.etf_hardware_pulse import is_tech_hardware_sector

    # 1) Multi-user principal isolation: DemoMember != admin, DemoMember deterministic across requests
    monkeypatch.setenv("PULSE_ENV", "dev")
    monkeypatch.setenv("PULSE_DEV_PRINCIPAL", "00000000-0000-0000-0000-000000000001")
    req_admin = SimpleNamespace(cookies={}, state=SimpleNamespace(site_user={"username": "admin", "role": "admin"}))
    req_demomember = SimpleNamespace(cookies={}, state=SimpleNamespace(site_user={"username": "DemoMember", "role": "member"}))
    req_bob = SimpleNamespace(cookies={}, state=SimpleNamespace(site_user={"username": "bob", "role": "member"}))
    assert AUTH.principal(req_admin) == UUID("00000000-0000-0000-0000-000000000001")
    assert AUTH.principal(req_demomember) != AUTH.principal(req_admin)
    assert AUTH.principal(req_demomember) != AUTH.principal(req_bob)

    # 2) Shenwan Level-1 tech hardware detection
    assert is_tech_hardware_sector("sw1_dz", "电子") is True
    assert is_tech_hardware_sector("sw1_tx", "通信") is True
    assert is_tech_hardware_sector("sw1_jsj", "计算机") is True
    assert is_tech_hardware_sector("sw1_yh", "银行") is False

    # 3) Tencent 5-level orderbook + 委比 + valuation parsing (ZERO extra HTTP)
    parts = ["0"] * 50
    parts[1], parts[2], parts[3], parts[4], parts[5], parts[6] = "贵州茅台", "600519", "1488.00", "1490.00", "1489.00", "12345"
    # 5 bids (total 300 lots) vs 5 asks (total 100 lots) -> 委比 = +50.0%
    for lvl in range(5):
        parts[9 + lvl * 2], parts[10 + lvl * 2] = f"{1487 - lvl:.2f}", "60"
        parts[19 + lvl * 2], parts[20 + lvl * 2] = f"{1489 + lvl:.2f}", "20"
    parts[30], parts[31], parts[32], parts[33], parts[34], parts[37], parts[38] = "20261204113000", "-2.00", "-0.13", "1492.00", "1485.00", "180000", "0.25"
    parts[39], parts[44], parts[45], parts[46] = "21.50", "18600.00", "18600.00", "8.45"
    parsed = AAM.parse_tencent_qt_payload(f'v_sh600519="{"~".join(parts)}";')
    assert len(parsed) == 1
    p0 = parsed[0]
    assert p0["weibi_pct"] == 50.0
    assert len(p0["bids"]) == 5 and len(p0["asks"]) == 5
    assert p0["pe_ttm"] == 21.5 and p0["pb"] == 8.45 and p0["total_cap_yi"] == 18600.0

    # 4) CFFEX futures basis + global macro calculator
    ext = LS.ExtSnapshot(
        manifest_version=1,
        content_hash="h",
        session_date="2026-12-04",
        ready_at=None,
        items=(
            {"symbol": "IM2612", "name": "IM2612", "asset": "fut", "price": "6154.40", "prev_close": "6285.00", "pct_chg": "-2.08", "quote_at": None},
            {"symbol": "sh000852", "name": "中证1000", "asset": "idx", "price": "6205.60", "prev_close": "6315.79", "pct_chg": "-1.74", "quote_at": None},
            {"symbol": "hf_GC", "name": "纽约黄金", "asset": "cmd", "price": "3712.78", "prev_close": "3770.90", "pct_chg": "-1.54", "quote_at": None},
        ),
    )
    fb = LS.compute_live_futures_basis(ext)
    assert fb["ready"] is True
    assert fb["im_basis_pct"] == -0.83
    assert len(fb["global_macro"]) == 1

    # 5) Live intraday panic regime + Friday guard (2026-12-04 is Friday!)
    fri_utc = datetime(2026, 12, 4, 4, 30, tzinfo=timezone.utc)
    reg, is_panic = LS.apply_live_regime_overlay(
        {"code": "defensive_bear", "label": "旧标签", "recommended_exposure_pct": "25%"},
        {"breadth": {"active_traded": 5577, "up": 630, "down": 4901, "limit_down": 28, "median_pct_chg": "-2.20"}},
        fb,
        fri_utc,
    )
    assert is_panic is True
    assert reg["recommended_exposure_pct"] == "15%"
    assert reg["friday_overnight_guard"] is True
    assert "周五" in reg["label"]

    # 6) LLM switch file enforcement
    sw = tmp_path / "llm_screener.enabled"
    monkeypatch.setenv("PULSE_LLM_SCREENER_SWITCH_FILE", str(sw))
    assert LLMS.is_llm_screener_switch_enabled()[0] is False
    sw.write_text("on\n", encoding="utf-8")
    assert LLMS.is_llm_screener_switch_enabled()[0] is True
    sw.write_text("off\n", encoding="utf-8")
    assert LLMS.is_llm_screener_switch_enabled()[0] is False

    # 7) 11th adaptive classic playbook champion voter
    slices = [
        DailyStockBarSlice(
            instrument_id=f"iid-{i}",
            symbol=f"60000{i}",
            sector_node="sw1_dz",
            opens=tuple(10.0 + (0.01 * i if k % 2 == 0 else -0.005 * i) for k in range(30)),
            highs=tuple(10.1 + 0.02 * i for _ in range(30)),
            lows=tuple(9.9 - 0.01 * i for _ in range(30)),
            closes=tuple(10.0 + 0.005 * k * (1 if i == 1 else (1 if k % 2 == 0 else -1)) for k in range(30)),
            volumes=tuple(100000.0 for _ in range(30)),
        )
        for i in range(1, 5)
    ]
    champ_scores = NX._score_adaptive_playbook_champion(slices, market_regime_code="defensive_bear")
    assert len(champ_scores) == 4
    assert min(champ_scores.values()) == 0.0 and max(champ_scores.values()) == 1.0


def test_http_429_triggers_source_blocked_error_and_stops_immediately(tmp_path, monkeypatch):
    """Regression test for CRITICAL #2: urllib HTTPError(429/403) must raise SourceBlockedError and halt."""
    import urllib.error
    import urllib.request

    import pytest

    from pulse.application import all_a_market_service as AAM
    from pulse.application import stock_hydrator_service as SH

    calls: list[str] = []

    def fake_urlopen(req, timeout=10.0):
        calls.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", hdrs={}, fp=None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(AAM.SourceBlockedError, match="http_blocked_429"):
        AAM._http_get_bytes("https://vip.stock.finance.sina.com.cn/test")

    # Full-A fetch must abort on SINA_COUNT_URL 429 and NEVER proceed to SINA_HQ_URL
    monkeypatch.setattr(AAM, "fetch_major_indices_live", lambda: [])
    calls.clear()
    with pytest.raises(AAM.SourceBlockedError):
        AAM.refresh_full_a_snapshot(tmp_path / "lake", pause_sec=0.0)
    assert len(calls) == 1 and "getHQNodeStockCount" in calls[0]

    # Stock hydrator must arm block cooldown on 429
    SH._HOST_BLOCKED_UNTIL.clear()
    SH._QT_MEM.clear()
    monkeypatch.setattr(SH, "_network_allowed", lambda: True)
    monkeypatch.setattr(SH, "_pace_host", lambda host_key, min_interval=1.02: True)
    assert SH.hydrate_live_quote("600519", allow_network=True) is None
    assert SH._HOST_BLOCKED_UNTIL.get("tencent_qt", 0.0) > 0.0
    SH._HOST_BLOCKED_UNTIL.clear()


def test_pairwise_rank_corr_matrix_matches_exact_direct_formula():
    """Verify vectorized compute_pairwise_rank_corr_matrix matches compute_cross_sectional_rank_corr to 1e-4."""
    from datetime import date, timedelta
    import numpy as np

    from pulse.domain.benchmark.accounting import (
        compute_cross_sectional_rank_corr,
        compute_pairwise_rank_corr_matrix,
    )

    rng = np.random.default_rng(7)
    iids = [f"s{i}" for i in range(40)]
    hist = {}
    for code in ("a", "b", "c", "d"):
        hist[code] = {}
        for d_off in range(15):
            d = date(2026, 1, 1) + timedelta(days=d_off)
            # Include ties and a differing subset for 'd'
            n_sub = 30 if code == "d" else 40
            vals = np.round(rng.normal(size=n_sub), 1)
            hist[code][d] = {iids[k]: float(vals[k]) for k in range(n_sub)}

    codes = ["a", "b", "c", "d"]
    mat = compute_pairwise_rank_corr_matrix(hist, codes)
    for i, c1 in enumerate(codes):
        for j in range(i + 1, len(codes)):
            c2 = codes[j]
            exact = round(compute_cross_sectional_rank_corr(hist[c1], hist[c2]), 4)
            assert abs(mat[c1][c2] - exact) <= 1e-4, f"{c1}-{c2}: {mat[c1][c2]} vs {exact}"


def test_round3_backend_regressions_indicators_accounting_nexus_lake_llm(tmp_path, monkeypatch):
    """Regression suite for Round 3 adversarial backend findings."""
    from datetime import date, timedelta
    import math
    import pytest

    from pulse.application import llm_screener_service as LLMS
    from pulse.domain.benchmark.accounting import (
        compute_cross_sectional_rank_corr,
        compute_pairwise_rank_corr_matrix,
    )
    from pulse.domain.features import indicators as IND
    from pulse.workers import nexus as WN

    # 1. indicators.py: zero cancellation drift, no inf/nan poisoning, n < 1 raises ValueError
    assert IND.ma([1e16, 1.0, 1.0, 1.0], 3) == [None, None, pytest.approx(1e16 / 3.0), pytest.approx(1.0)]
    assert IND.ma([float("inf"), 1.0, 2.0, 3.0], 2) == [None, None, pytest.approx(1.5), pytest.approx(2.5)]
    with pytest.raises(ValueError):
        IND.volume_ratio([10.0, 20.0], n=0)
    with pytest.raises(ValueError):
        IND.kdj([10.0], [9.0], [9.5], n=0)
    assert IND.hhv([1.0, float("nan"), 3.0, 4.0], 2) == [None, None, None, 4.0]
    assert IND.llv([5.0, float("nan"), 3.0, 2.0], 2) == [None, None, None, 2.0]

    # 2. accounting.py: constant score vectors return 0.0 (never +/-1.0), None entries never crash
    d0 = date(2026, 2, 1)
    const_hist = {
        "c1": {d0 + timedelta(days=k): {f"s{i}": 1.0 for i in range(10)} for k in range(5)},
        "c2": {d0 + timedelta(days=k): {f"s{i}": 2.0 for i in range(10)} for k in range(5)},
        "c3": {d0 + timedelta(days=k): {f"s{i}": (None if i == 0 else float(i)) for i in range(10)} for k in range(5)},  # type: ignore[misc]
    }
    assert compute_cross_sectional_rank_corr(const_hist["c1"], const_hist["c2"]) == 0.0
    mat = compute_pairwise_rank_corr_matrix(const_hist, ["c1", "c2", "c3"])
    assert mat["c1"]["c2"] == 0.0
    assert math.isfinite(mat["c1"]["c3"])

    # 3. workers.nexus._match_entities: overlapping & same-start-index prefixes all match
    iids, secs = WN._match_entities(
        "中国石油化工与新能源汽车大涨",
        "",
        [],
        {},
        [("中国石油", "iid_petro"), ("中国石油化工", "iid_sinopec"), ("石油化工", "iid_chem")],
        [("新能源汽车", "sec_nev"), ("新能源", "sec_ne"), ("汽车", "sec_auto")],
    )
    assert iids == ["iid_chem", "iid_petro", "iid_sinopec"]
    assert secs == ["sec_auto", "sec_ne", "sec_nev"]

    # 4. LakeStore._ro(): missing catalog.sqlite3 raises FileNotFoundError without creating 0-byte file
    lake_dir = tmp_path / "lake_ro"
    lake = LakeStore(lake_dir)
    cat = lake_dir / "catalog.sqlite3"
    cat.unlink()
    with pytest.raises(FileNotFoundError):
        lake.read_object("0" * 64)
    assert not cat.exists()
    # Re-initializing LakeStore recreates schema cleanly
    lake2 = LakeStore(lake_dir)
    assert cat.exists() and cat.stat().st_size > 0
    _ = lake2

    # 5. llm_screener_service: hitting daily cap inside _LOCK with existing snapshot never self-deadlocks
    llm_lake = tmp_path / "llm_lake" / "lake"
    llm_lake.mkdir(parents=True)
    snap_file = LLMS.snapshot_path(llm_lake)
    snap_file.write_text('{"ok": true, "evaluations": []}', encoding="utf-8")
    day_cst = datetime.now(LLMS.CST).strftime("%Y-%m-%d")
    LLMS._append_ledger(llm_lake, {"day_cst": day_cst, "attempted": True})
    monkeypatch.setenv("PULSE_LLM_SCREENER_ENABLED", "1")
    monkeypatch.setenv("PULSE_LLM_SCREENER_DAILY_CAP", "1")
    # Bypass unlocked pre-check at top to hit the locked cap-check path directly
    orig_calls_today = LLMS._calls_today
    calls_n = {"n": 0}

    def fake_calls_today(lr, d):
        calls_n["n"] += 1
        return 0 if calls_n["n"] == 1 else orig_calls_today(lr, d)

    monkeypatch.setattr(LLMS, "_calls_today", fake_calls_today)
    monkeypatch.setattr(
        "pulse.application.live_screener_service.get_live_screener",
        lambda conn, lk, **kw: {"market_regime": {"label": "震荡"}, "items": [{"instrument_id": "id1", "symbol": "600519", "display_name": "茅台"}]},
    )
    monkeypatch.setattr("pulse.application.live_screener_service.get_quant_contagion_radar", lambda conn, lk: {"stock_flags": {}})

    class _DummyClient:
        def ask(self, *a, **kw):
            raise AssertionError("should not be called when cap reached")

    res = LLMS.run_llm_stock_screener(None, LakeStore(llm_lake), top_n=5, client=_DummyClient())
    assert res["ok"] is False and res["status"] == "daily_cap_reached" and res["latest"]["ok"] is True


def test_backfill_live_schema_v16_defs_and_version():
    """All live-lane & site-admin JSON endpoints validate against backfill_live.schema.json v1.6.0."""
    import json
    from importlib import resources

    from pulse import contracts

    raw = json.loads(
        resources.files("pulse.contracts").joinpath("data", "backfill_live.schema.json").read_text(encoding="utf-8")
    )
    assert raw["x-contract-version"] == "1.6.0"

    sid = contracts.backfill_id("live")
    uid = "00000000-0000-4000-8000-000000000001"
    ts = "2026-12-06T07:00:00Z"
    clock = {"phase": "post_close", "label": "已收盘", "is_trading": False, "is_live_quote_expected": False, "as_of_cst": "2026-12-06 15:00:00"}
    user = {
        "username": "admin", "display_name": "管理员", "role": "admin", "role_label_cn": "管理员（全部权限）",
        "is_admin": True, "enabled": True, "created_at": ts, "updated_at": ts, "last_login_at": None,
    }

    samples = {
        "AlertSyncSmartResponse": {"rules_initialized": 3, "smart_alerts_raised": 1, "smart_details": ["entry:600519"], "news_intents_raised": 0},
        "AlertResolveResponse": {"resolved_count": 1, "alert_ids": [uid]},
        "FullAMarketPulseResponse": {
            "ready": False, "session_clock": clock, "indices": [], "breadth": None, "boards": [],
            "histogram": [], "top_turnover": [], "top_gainers": [], "futures_basis": None, "recommend_scope_note": "ok",
        },
        "QuantContagionRadarResponse": {
            "pairs": [], "high_risk_count": None, "elevated_count": None, "opportunity_count": None,
            "error": True, "error_type": "RuntimeError", "summary_cn": "缺失", "stock_flags": {},
            "as_of_date": None, "generated_at": ts,
        },
        "StockDeepDiveResponse": {
            "generated_at": ts, "instrument_id": uid, "symbol": "600519", "display_name": "贵州茅台",
            "board_code": "main", "market_regime_label": "震荡市", "in_active_universe": True,
            "consensus_summary": {}, "strategy_ratings": [], "order_card": {}, "orderbook_5": None,
            "valuation": {}, "technical": {}, "capital_flow": {}, "news_catalyst": {},
            "sentiment_crowd": {}, "quant_contagion": None, "hot_money_seats": None, "llm_review": None,
        },
        "EvolutionDiagnosisResponse": {"ok": False, "ready": False, "message": "未运行", "horizons": {}, "auto_optimization_log": []},
        "LlmScreenerResponse": {"ok": False, "ready": False, "calls_used_today": 0, "daily_cap": 3, "evaluations": []},
        "RefreshLiveQuotesResponse": {
            "refreshed": False, "cached": True, "cooldown_remaining_s": 5.2,
            "indices_count": 6, "quotes_count": 50, "refreshed_at_utc": ts, "full_a_refresh_started": False,
        },
        "PatrolHealResponse": {
            "ok": True, "patrol_id": uid, "persisted": True, "checked_at": ts, "overall_status": "healthy",
            "market_regime": {}, "checks": [{"check_id": "c1", "label": "l", "status": "ok", "detail": "d"}],
            "actions_taken": [], "recommendations": [], "evolution_summary": {},
        },
        "SiteAuthMeResponse": {**user, "permissions_cn": ["管理"]},
        "SiteChangePasswordResponse": {"ok": True, "user": user, "message": "ok"},
        "SiteAdminUserListResponse": {"users": [user], "min_password_len": 12},
        "SiteAdminUserPasswordResponse": {"ok": True, "user": user, "generated_password": None, "message": "ok"},
        "SiteAdminUserStatusResponse": {"ok": True, "user": user, "message": "ok"},
        "SiteAdminDeleteUserResponse": {"ok": True, "deleted": user, "message": "ok"},
    }
    for def_name, payload in samples.items():
        contracts.check(def_name, payload, sid)

