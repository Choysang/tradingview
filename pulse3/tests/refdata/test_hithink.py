"""Offline unit & integration tests for Tonghuashun (HiThink / Fuyao) adapter, warehouse, QFQ math, and CLI."""
from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from pulse.adapters.sources import hithink as H
from pulse.adapters.sources import registry
from pulse.adapters.sources.http import RateLimitedClient, SourceBlocked, TransportFailure
from pulse.application.hithink_service import (
    DS_ABNORMAL_MONITOR,
    DS_ADJ_EVENTS,
    DS_ANOMALY_ANALYSIS,
    DS_AUCTION_BENCHMARK,
    DS_AUCTION_OPPORTUNITIES,
    DS_AUCTION_SNAPSHOT,
    DS_BARS_QFQ,
    DS_BARS_RAW,
    DS_CALENDAR,
    DS_FINANCIALS_PIT,
    DS_FUTURES_BASIS,
    DS_HOT_STOCK_LIST,
    DS_INDEX_BARS,
    DS_IPO_CALENDAR,
    DS_LHB_HOT_MONEY,
    DS_LHB_STOCKS,
    DS_LIMIT_BREAK_POOL,
    DS_LIMIT_DOWN_POOL,
    DS_LIMIT_UP_LADDER,
    DS_LIMIT_UP_POOL,
    DS_LIMIT_UP_STATS,
    DS_NEWS_FLASH,
    DS_SECTOR_CATALOG,
    DS_SECTOR_MEMBERSHIP_PIT,
    DS_SKYROCKET_LIST,
    DS_TICKERS,
    DS_TICKERS_NAME_HIST,
    DS_VALUATIONS_PIT,
    HithinkWarehouseService,
    compute_ratio_qfq,
    reconcile_bars,
)
from pulse.domain.market import capability
from pulse.workers import hithink as hithink_worker

CST = timezone(timedelta(hours=8))


def _ms(d: str) -> int:
    dt = datetime.fromisoformat(d + "T00:00:00+08:00")
    return int(dt.timestamp() * 1000)


def _parquet_bytes(rows: list[dict]) -> bytes:
    buf = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(rows), buf)
    return buf.getvalue()


def _ok_json(data: object, req_id: str = "req-1") -> httpx.Response:
    return httpx.Response(200, json={"code": 0, "message": "success", "request_id": req_id, "data": data})


def _err_json(code: int, message: str = "err", req_id: str = "req-err") -> httpx.Response:
    return httpx.Response(200, json={"code": code, "message": message, "request_id": req_id, "data": None})


# ── 1. Key loading, validation & secret hygiene ─────────────────────────────
def test_read_key_precedence_and_validation(tmp_path: Path) -> None:
    key_file = tmp_path / "hithink.key"
    key_file.write_text("dummy-test-key-from-file\nsecond-line-ignored\n", encoding="utf-8")
    assert H.read_key(env={H.ENV_KEY_FILE: str(key_file), H.ENV_API_KEY: "env-key"}, allow_user_credentials=False) == "dummy-test-key-from-file"
    assert H.read_key(env={H.ENV_API_KEY: "env-key-only"}, allow_user_credentials=False) == "env-key-only"

    bad = tmp_path / "bad.key"
    bad.write_text("key with space", encoding="utf-8")
    with pytest.raises(H.HithinkKeyError, match="bad_key"):
        H.read_key(path=bad, allow_user_credentials=False)

    with pytest.raises(H.HithinkKeyError, match="no_key"):
        H.read_key(env={}, allow_user_credentials=False)


def test_to_thscode_and_parameter_guards() -> None:
    assert H.to_thscode("600519") == "600519.SH"
    assert H.to_thscode("000001") == "000001.SZ"
    assert H.to_thscode("300033") == "300033.SZ"
    assert H.to_thscode("430047") == "430047.BJ"
    assert H.to_thscode("830799") == "830799.BJ"
    assert H.to_thscode("sh600519") == "600519.SH"
    assert H.to_thscode("600519.sh") == "600519.SH"

    client = RateLimitedClient(min_interval_seconds=0.0, transport=httpx.MockTransport(lambda req: _ok_json({})))
    with H.HithinkAdapter(client, api_key="test-key") as adp:
        with pytest.raises(ValueError, match="1..10"):
            adp.financials_batch("income-statements", [f"60000{i}.SH" for i in range(11)])
        with pytest.raises(ValueError, match="mutually exclusive"):
            adp.financials_batch("income-statements", ["600519.SH"], limit=4, start_ms=1, end_ms=2)
        with pytest.raises(ValueError, match="1..100"):
            adp.valuations_snapshot([f"600{i:03d}.SH" for i in range(101)])
        with pytest.raises(ValueError, match="1..100"):
            adp.auction_snapshot([f"600{i:03d}.SH" for i in range(101)])
        with pytest.raises(ValueError, match="1..50"):
            adp.anomaly_analysis_stock([f"600{i:03d}.SH" for i in range(51)])


# ── 2. Envelope error codes, circuit breaker & presigned URL sanitization ───
def test_business_code_4001_opens_circuit_immediately() -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return _err_json(4001, "rate limit exceeded", "req-4001")

    client = RateLimitedClient(min_interval_seconds=0.0, transport=httpx.MockTransport(handler))
    with H.HithinkAdapter(client, api_key="test-key") as adp:
        with pytest.raises(SourceBlocked, match="4001"):
            adp.trading_days()
        assert client.circuit_open is True
        # Second call MUST fail immediately without hitting transport
        with pytest.raises(SourceBlocked, match="circuit_open"):
            adp.trading_days()
    assert calls == 1


def test_envelope_error_classification_and_presigned_sanitization() -> None:
    responses = iter(
        [
            _err_json(2004, "client only"),
            _err_json(3002, "not ready"),
            _err_json(1002, "bad param"),
            _err_json(5003, "upstream down"),
        ]
    )
    client = RateLimitedClient(min_interval_seconds=0.0, transport=httpx.MockTransport(lambda req: next(responses)))
    with H.HithinkAdapter(client, api_key="test-key") as adp:
        with pytest.raises(H.HithinkAuthError) as e1:
            adp.trading_days()
        assert e1.value.code == 2004
        with pytest.raises(H.HithinkDataNotReady):
            adp.trading_days()
        with pytest.raises(H.HithinkRequestError):
            adp.trading_days()
        with pytest.raises(TransportFailure):
            adp.trading_days()

    # Presigned URL query secret must NEVER leak into sanitized_object_url or error messages
    secret_qs = "X-Amz-Signature=SUPERSECRET12345"

    def fail_dump(req: httpx.Request) -> httpx.Response:
        if "download-url" in str(req.url):
            return _ok_json({"presigned_url": f"https://s3.example.com/dumps/k.parquet?{secret_qs}", "presigned_url_expires_at": "2026-12-16T13:00:00Z"})
        return httpx.Response(403, text="expired")

    c2 = RateLimitedClient(min_interval_seconds=0.0, transport=httpx.MockTransport(fail_dump))
    with H.HithinkAdapter(c2, api_key="test-key", dump_transport=httpx.MockTransport(fail_dump)) as adp2:
        with pytest.raises(SourceBlocked) as exc_info:
            adp2.download_market_dump("daily-k-10d")
        assert c2.circuit_open and exc_info.value.status == 403
        assert secret_qs not in str(exc_info.value)
        assert "https://s3.example.com/dumps/k.parquet" in str(exc_info.value)


# ── 3. Vectorized Ratio Forward-Adjustment (QFQ) math ───────────────────────
def test_compute_ratio_qfq_dividend_bonus_allotment_and_future_ex_date() -> None:
    raw_bars = pl.DataFrame(
        [
            # Day 1: pre-ex close = 100
            {"thscode": "600519.SH", "ticker": "600519", "exchange": "SH", "trade_date": "2026-06-01", "date_ms": _ms("2026-06-01"), "open": 100.0, "high": 102.0, "low": 99.0, "close": 100.0, "volume": 1000.0, "turnover": 100000.0, "currency": "CNY"},
            # Day 2: cash dividend d=10 -> P_ex = 90, k1 = 0.9; market closes flat at 90
            {"thscode": "600519.SH", "ticker": "600519", "exchange": "SH", "trade_date": "2026-06-02", "date_ms": _ms("2026-06-02"), "open": 90.0, "high": 91.0, "low": 89.0, "close": 90.0, "volume": 1200.0, "turnover": 108000.0, "currency": "CNY"},
            # Day 3: +10% to 99
            {"thscode": "600519.SH", "ticker": "600519", "exchange": "SH", "trade_date": "2026-06-03", "date_ms": _ms("2026-06-03"), "open": 90.0, "high": 99.0, "low": 90.0, "close": 99.0, "volume": 1500.0, "turnover": 145000.0, "currency": "CNY"},
            # Day 4: 10-for-5 bonus (b=0.5) + allotment (r=0.5, p=9) -> P_ex = (99 + 4.5) / 2.0 = 51.75, k2 = 51.75/99
            {"thscode": "600519.SH", "ticker": "600519", "exchange": "SH", "trade_date": "2026-06-04", "date_ms": _ms("2026-06-04"), "open": 51.75, "high": 53.0, "low": 51.0, "close": 51.75, "volume": 3000.0, "turnover": 155250.0, "currency": "CNY"},
            # Second stock (000001.SZ) with independent ex-dividend on Day 3 -> ensures multi-stock group isolation
            {"thscode": "000001.SZ", "ticker": "000001", "exchange": "SZ", "trade_date": "2026-06-02", "date_ms": _ms("2026-06-02"), "open": 10.0, "high": 10.2, "low": 9.9, "close": 10.0, "volume": 5000.0, "turnover": 50000.0, "currency": "CNY"},
            {"thscode": "000001.SZ", "ticker": "000001", "exchange": "SZ", "trade_date": "2026-06-03", "date_ms": _ms("2026-06-03"), "open": 9.0, "high": 9.1, "low": 8.9, "close": 9.0, "volume": 5000.0, "turnover": 45000.0, "currency": "CNY"},
        ]
    )
    adj_events = pl.DataFrame(
        [
            # Pre-history event (before Day 1) -> must be ignored
            {"thscode": "600519.SH", "ticker": "600519", "ex_date": "2025-06-01", "ex_date_ms": _ms("2025-06-01"), "dividend_per_share": 5.0, "per_share_bonus": 0.0, "allotment_ratio": 0.0, "allotment_price": 0.0, "currency": "CNY"},
            # Day 2 cash dividend
            {"thscode": "600519.SH", "ticker": "600519", "ex_date": "2026-06-02", "ex_date_ms": _ms("2026-06-02"), "dividend_per_share": 10.0, "per_share_bonus": 0.0, "allotment_ratio": 0.0, "allotment_price": 0.0, "currency": "CNY"},
            # Day 4 bonus + allotment
            {"thscode": "600519.SH", "ticker": "600519", "ex_date": "2026-06-04", "ex_date_ms": _ms("2026-06-04"), "dividend_per_share": 0.0, "per_share_bonus": 0.5, "allotment_ratio": 0.5, "allotment_price": 9.0, "currency": "CNY"},
            # Future announced ex-date (like 2026-12-23 on 2026-12-16) -> MUST NOT adjust current bars!
            {"thscode": "600519.SH", "ticker": "600519", "ex_date": "2026-12-23", "ex_date_ms": _ms("2026-12-23"), "dividend_per_share": 25.6, "per_share_bonus": 0.0, "allotment_ratio": 0.0, "allotment_price": 0.0, "currency": "CNY"},
            # 000001.SZ cash dividend d=1 on Day 3
            {"thscode": "000001.SZ", "ticker": "000001", "ex_date": "2026-06-03", "ex_date_ms": _ms("2026-06-03"), "dividend_per_share": 1.0, "per_share_bonus": 0.0, "allotment_ratio": 0.0, "allotment_price": 0.0, "currency": "CNY"},
        ]
    )
    qfq_all = compute_ratio_qfq(raw_bars, adj_events)
    qfq = qfq_all.filter(pl.col("thscode") == "600519.SH").sort("trade_date")
    closes = qfq["close_qfq"].to_list()
    factors = qfq["fwd_factor"].to_list()

    k1 = 0.9
    k2 = 51.75 / 99.0
    assert factors[3] == pytest.approx(1.0)
    assert factors[2] == pytest.approx(k2)
    assert factors[1] == pytest.approx(k2)
    assert factors[0] == pytest.approx(k1 * k2)
    # Exact 0% return across Day 1 -> Day 2, +10% across Day 2 -> Day 3, 0% across Day 3 -> Day 4
    assert closes[1] / closes[0] == pytest.approx(1.0)
    assert closes[2] / closes[1] == pytest.approx(1.1)
    assert closes[3] / closes[2] == pytest.approx(1.0)
    assert closes[3] == pytest.approx(51.75)

    qfq_pa = qfq_all.filter(pl.col("thscode") == "000001.SZ").sort("trade_date")
    assert qfq_pa["fwd_factor"].to_list() == pytest.approx([0.9, 1.0])
    assert qfq_pa["close_qfq"].to_list() == pytest.approx([9.0, 9.0])

    # Reconcile helper sanity
    rec_ok = reconcile_bars(raw_bars, raw_bars)
    assert rec_ok["overlap_rows"] == 6 and rec_ok["close_mismatch_rows"] == 0
    bad_ref = raw_bars.with_columns((pl.col("close") * 1.01).alias("close"))
    rec_bad = reconcile_bars(raw_bars, bad_ref)
    assert rec_bad["close_mismatch_rows"] == 6


# ── 4. Full offline warehouse sync & CLI worker verification ────────────────
def test_warehouse_full_sync_and_cli_exit_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dump_k_blob = _parquet_bytes(
        [
            {"thscode": "600519.SH", "currency": "CNY", "interval": "1d", "adjusted": "none", "date_ms": _ms("2026-12-15"), "open_price": 1530.0, "high_price": 1540.0, "low_price": 1520.0, "close_price": 1525.0, "volume": 3600000.0, "turnover": 5500000000.0},
            {"thscode": "600519.SH", "currency": "CNY", "interval": "1d", "adjusted": "none", "date_ms": _ms("2026-12-16"), "open_price": 1521.0, "high_price": 1528.0, "low_price": 1503.0, "close_price": 1514.0, "volume": 2820000.0, "turnover": 4272000000.0},
        ]
    )
    dump_adj_blob = _parquet_bytes(
        [
            {"thscode": "600519.SH", "ticker": "600519", "ex_date_ms": _ms("2026-12-23"), "dividend_per_share": 25.6, "per_share_bonus": 0.0, "allotment_ratio": 0.0, "allotment_price": 0.0, "currency": "CNY"},
        ]
    )

    def router(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        q = dict(req.url.params)
        if path.startswith("/s3/daily-k"):
            return httpx.Response(200, content=dump_k_blob)
        if path.startswith("/s3/adj"):
            return httpx.Response(200, content=dump_adj_blob)
        if path in ("/api/dump/market-dumps/daily-k/download-url", "/api/dump/market-dumps/daily-k-10d/download-url"):
            return _ok_json({"presigned_url": "https://fuyao.aicubes.cn/s3/daily-k?sig=secret", "presigned_url_expires_at": "2026-12-16T14:00:00Z"})
        if path == "/api/dump/market-dumps/adjustment-factors/download-url":
            return _ok_json({"presigned_url": "https://fuyao.aicubes.cn/s3/adj?sig=secret", "presigned_url_expires_at": "2026-12-16T14:00:00Z"})
        if path == "/api/meta/tickers/list":
            return _ok_json({"timestamp": _ms("2026-12-16"), "item": [{"thscode": "600519.SH", "ticker": "600519", "name": "贵州茅台", "exchange": "SH", "asset_type": "a-share", "currency": "CNY", "list_date": "2001-08-27", "end_date": None, "last_trade_date": None, "last_delivery_date": None}]})
        if path == "/api/a-share/calendar/trading-days":
            return _ok_json({"timestamp": _ms("2026-12-16"), "item": [{"date_ms": _ms("2026-12-15"), "date": "20261215"}, {"date_ms": _ms("2026-12-16"), "date": "20261216"}]})
        if path == "/api/a-share/ipo/calendar-list":
            return _ok_json({"market": q.get("market"), "status": q.get("status"), "item": [{"thscode": "920285.BJ", "ticker": "920285", "name": "新股甲", "subscription_code": "920285", "subscription_date": "2026-12-18", "listing_date": None, "issue_price": 20.3}]})
        if path == "/api/futures/basis/main-continuous-latest":
            return _ok_json({"timestamp": _ms("2026-12-16"), "item": [{"thscode": "IF.L8", "ticker": "IF", "name": "沪深300主连", "variety_name": "沪深300", "spot_publish_date": "2026-12-16", "spot_price": 4000.0, "close_price": 3995.0, "settle_price": 3996.0, "close_basis": -5.0, "settle_basis": -4.0, "close_basis_rate": -0.00125, "settle_basis_rate": -0.001}]})
        if path == "/api/a-share/valuations/snapshot":
            return _ok_json({"timestamp": _ms("2026-12-16"), "total": 1, "item": [{"thscode": "600519.SH", "ticker": "600519", "name": "贵州茅台", "pe_ttm": 21.3, "pe_mrq": 20.8, "pb_mrq": 7.1, "ps_ttm": 10.3, "pcf_ttm": 19.7}]})
        if path in ("/api/a-share/special-data/limit-up-pool", "/api/a-share/special-data/limit-down-pool", "/api/a-share/special-data/limit-break-pool"):
            return _ok_json({"timestamp": _ms("2026-12-16"), "pagination": {"total": 1, "pages": 1, "size": 200, "page": 1}, "item": [{"thscode": "603986.SH", "ticker": "603986", "name": "兆易创新", "last_price": 118.23, "price_change_ratio_pct": 10.0, "limit_up_time": "09:34", "limit_up_reason": "存储芯片", "continue_day_cnt": 2, "seal_money": 1.2e8, "open_times": 1}]})
        if path == "/api/a-share/special-data/limit-up-statistics":
            return _ok_json({"timestamp": _ms("2026-12-16"), "trade_date": "2026-12-16", "seal_rate": 0.65, "open_stock_count": 15, "limit_up_stock_count": 28, "touched_limit_up_stock_count": 43, "page_boards": [], "exact_boards": []})
        if path == "/api/a-share/special-data/limit-up-ladder":
            return _ok_json({"timestamp": _ms("2026-12-16"), "item": [{"date": "20261216", "boards": {"two_board": [{"thscode": "603986.SH", "ticker": "603986", "name": "兆易创新", "board_num": 2, "seal_nextday": None, "sign_level": 1}]}}]})
        if path == "/api/a-share/special-data/dragon-tiger-list":
            bt = q.get("board_type", "all")
            if bt == "hot_money":
                return _ok_json({"trade_date": "2026-12-16", "board_type": "hot_money", "stock_items": [], "hot_money_items": [{"name": "章盟主", "buying": 80000000.0, "rows": [{"thscode": "603986.SH", "ticker": "603986", "name": "兆易创新", "range_days": 1, "hot_money_item_net_value": 80000000.0, "hot_money_item_net_rate": 0.08, "limit_reason": "存储芯片"}]}]})
            return _ok_json({"trade_date": "2026-12-16", "board_type": bt, "stock_items": [{"thscode": "603986.SH", "ticker": "603986", "name": "兆易创新", "range_days": 1, "change": 0.1, "net_value": 1.2e8, "net_rate": 0.12, "buy_value": 2.0e8, "sell_value": 0.8e8, "amount": 1.0e9, "hot_rank": 3, "limit_reason": "存储芯片", "org_net_value": 5.0e7, "org_net_rate": 0.05, "org_buy_num": 2, "org_sell_num": 0, "hot_money_net_value": 7.0e7, "hot_money_net_rate": 0.07, "concept_list": [{"name": "存储芯片"}]}], "hot_money_items": []})
        if path == "/api/a-share/special-data/abnormal-monitor-list":
            return _ok_json({"pagination": {"page": 1, "size": 30, "total": 1, "has_next": False}, "item": [{"thscode": "600825.SH", "name": "新华传媒", "start_date_ms": _ms("2026-12-10"), "end_date_ms": _ms("2026-12-24"), "monitor_type": 1, "monitor_label": "严重异动"}]})
        if path == "/api/a-share/special-data/anomaly-analysis-list":
            return _ok_json({"timestamp": _ms("2026-12-16"), "item": [{"thscode": "600519.SH", "stock_name": "贵州茅台", "tag_name": "大涨", "analysis_content": "白酒板块拉升", "keyword_list": ["白酒"]}]})
        if path in ("/api/a-share/special-data/hot-stock-list", "/api/a-share/special-data/skyrocket-list"):
            return _ok_json({"timestamp": _ms("2026-12-16"), "item": [{"thscode": "600519.SH", "ticker": "600519", "name": "贵州茅台", "rank": 1, "heat": "1941909", "rank_change": 5, "rank_trend": "up"}]})
        if path == "/api/a-share/auction/short-term-benchmark":
            return _ok_json({"date": "2026-12-16", "date_ms": _ms("2026-12-16"), "item": [{"thscode": "600519.SH", "ticker": "600519", "name": "贵州茅台", "auction_pct": 1.2, "tags": ["高开"]}]})
        if path == "/api/a-share/special-data/auction-stock-opportunities":
            return _ok_json({"trade_date": "2026-12-16", "pagination": {"page": 1, "size": 20, "total": 1, "has_next": False}, "item": [{"thscode": "603190.SH", "ticker": "603190", "name": "亚通精工", "warn_type": "68710", "warn_name": "涨停试盘", "warn_timestamp": _ms("2026-12-16") + 33900000, "bid_price": 16.03, "bid_change_ratio": 0.05, "bid_amount": 137858.0, "previous_amount": 29087826.0, "bid_volume": 8600.0, "previous_volume": 1847020.0, "explain": "1.0", "grade": None}]})
        if path == "/api/a-share/auction/snapshot":
            return _ok_json({"timestamp": _ms("2026-12-16") + 33900000, "auction_phase": "closed", "data_status": "final", "total": 1, "item": [{"thscode": "600519.SH", "ticker": "600519", "name": "贵州茅台", "auction_price": 1521.11, "auction_pct": -0.25, "auction_volume": 131.0, "auction_amount": 19926541.0, "auction_unmatched": 3.0, "auction_turnover_pct": 0.001, "auction_yesterday_ratio_pct": 0.35, "auction_volume_ratio": 0.65, "pre_close_price": 1525.0, "open_price": 1521.11, "last_price": 1514.02, "float_market_cap": 1.89e12}]})
        if path == "/api/news/flash/list":
            return _ok_json({"items": [{"id": "5833519", "seq": "682579071", "title": "重要快讯", "summary": "摘要", "encoded_url": "https://news.10jqka.com.cn/a.shtml", "create_time_ms": _ms("2026-12-16"), "update_time_ms": _ms("2026-12-16"), "tags": [{"id": 21103, "name": "A股"}]}]})
        if path == "/api/a-share-index/prices/historical-batch":
            return _ok_json({"interval": "1d", "adjust": None, "item": [{"thscode": "000001.SH", "timestamp": _ms("2026-12-16"), "item": [{"date_ms": _ms("2026-12-16"), "open_price": 3400.0, "high_price": 3420.0, "low_price": 3390.0, "close_price": 3410.0, "volume": 3e8, "turnover": 4e11}]}]})
        if path == "/api/a-share-index/catalog/ths-index-list":
            return _ok_json({"timestamp": _ms("2026-12-16"), "item": [{"thscode": "881101.TI", "name": "种植业与林业"}]})
        if path == "/api/a-share-index/constituents/ths-stock-list":
            return _ok_json({"timestamp": _ms("2026-12-16"), "item": [{"thscode": "600519.SH", "ticker": "600519", "name": "贵州茅台"}]})
        if path.startswith("/api/a-share/financials/"):
            return _ok_json({"item": [{"thscode": "600519.SH", "timestamp": _ms("2026-09-30"), "item": [{"thscode": "600519.SH", "ticker": "600519", "period": "quarterly", "fiscal_year": 2026, "fiscal_period": "Q3", "report_date_ms": _ms("2026-10-31"), "period_end_ms": _ms("2026-09-30"), "currency": "CNY", "operating_income": 1.3e11, "net_profit": 6.5e10, "basic_eps": 51.0}]}]})
        raise AssertionError(f"unexpected path: {path}")

    transport = httpx.MockTransport(router)
    client = RateLimitedClient(min_interval_seconds=0.0, transport=transport)
    lake = tmp_path / "lake"
    with H.HithinkAdapter(client, api_key="test-key", dump_transport=transport) as adp:
        svc = HithinkWarehouseService(lake, adp, archive_raw=True)
        rep = svc.run_daily(dump_mode="full", with_valuations=True, with_major_indices=True)
        assert rep.ok is True and rep.blocked is False

        auc_out = svc.sync_auction_snapshot(["600519.SH"], stage="final")
        assert auc_out["fetched"] == 1
        auc_df = pl.read_parquet(svc.dataset_path(DS_AUCTION_SNAPSHOT))
        assert auc_df["auction_volume_lots"][0] == pytest.approx(131.0)
        assert auc_df["auction_shares"][0] == pytest.approx(13100.0)

        sec_out = svc.sync_sectors(tags=("industry",), max_sectors=5)
        assert sec_out["sectors_fetched"] == 1 and sec_out["membership_rows_fetched"] == 1

        fin_out = svc.sync_financials_pit(period="quarterly", limit=4, max_codes=10)
        assert fin_out["codes_processed"] == 1 and fin_out["fetched_rows"] == 3
        fin_df = pl.read_parquet(svc.dataset_path(DS_FINANCIALS_PIT))
        assert fin_df["report_date"][0] == "2026-10-31"
        assert fin_df["period_end"][0] == "2026-09-30"

        st = svc.status()
        for expected_ds in (
            DS_BARS_RAW, DS_ADJ_EVENTS, DS_BARS_QFQ, DS_TICKERS, DS_TICKERS_NAME_HIST,
            DS_CALENDAR, DS_VALUATIONS_PIT, DS_FINANCIALS_PIT, DS_LIMIT_UP_POOL,
            DS_LIMIT_DOWN_POOL, DS_LIMIT_BREAK_POOL, DS_LIMIT_UP_STATS, DS_LIMIT_UP_LADDER,
            DS_LHB_STOCKS, DS_LHB_HOT_MONEY, DS_ABNORMAL_MONITOR, DS_ANOMALY_ANALYSIS,
            DS_HOT_STOCK_LIST, DS_SKYROCKET_LIST, DS_AUCTION_SNAPSHOT, DS_AUCTION_BENCHMARK,
            DS_AUCTION_OPPORTUNITIES, DS_SECTOR_CATALOG, DS_SECTOR_MEMBERSHIP_PIT,
            DS_INDEX_BARS, DS_NEWS_FLASH, DS_IPO_CALENDAR, DS_FUTURES_BASIS,
        ):
            assert expected_ds in st["datasets"], f"missing dataset {expected_ds}"

    # Worker guard tests (offline)
    assert hithink_worker.main(["--lake", str(lake), "--min-interval", "0.5", "status"]) == 1
    assert hithink_worker.main(["--lake", str(lake), "status"]) == 0
    off_file = tmp_path / "hithink.off"
    off_file.write_text("paused", encoding="utf-8")
    monkeypatch.setenv(H.ENV_SWITCH_OFF_FILE, str(off_file))
    assert hithink_worker.main(["--lake", str(lake), "sync-meta"]) == 3


def test_rows_to_df_handles_late_non_null_after_row_100() -> None:
    from pulse.application.hithink_service import _rows_to_df

    rows = [{"thscode": f"88{i:04d}.TI", "exchange": None, "price": 10} for i in range(120)]
    rows.append({"thscode": "000001.SZ", "exchange": "SZ", "price": 10.5})
    df = _rows_to_df(rows)
    assert df.height == 121
    assert df["exchange"][120] == "SZ"
    assert df["price"][120] == pytest.approx(10.5)


def test_registry_and_capability_wired() -> None:
    assert H.SOURCE_ID in registry.SOURCES
    for ep in (
        H.EP_DUMP_DAILY_K, H.EP_DUMP_DAILY_K_10D, H.EP_DUMP_ADJ_FACTORS,
        H.EP_TICKERS_LIST, H.EP_TRADING_DAYS, H.EP_VALUATIONS_SNAPSHOT,
        H.EP_FINANCIALS_INCOME_BATCH, H.EP_LIMIT_UP_POOL, H.EP_DRAGON_TIGER_LIST,
        H.EP_ABNORMAL_MONITOR, H.EP_HOT_STOCK_LIST, H.EP_AUCTION_SNAPSHOT,
        H.EP_INDEX_CONSTITUENTS, H.EP_NEWS_FLASH_LIST, H.EP_FUTURES_BASIS_LATEST,
    ):
        spec = registry.spec(H.SOURCE_ID, ep)
        assert spec.policy["official_api"] is True

    raw_cap = capability.REGISTRY["bars_hithink_raw_1d"]
    qfq_cap = capability.REGISTRY["bars_hithink_fwd_adjusted_1d"]
    assert capability.TURNOVER_AMOUNT in raw_cap.features
    assert capability.RAW_PRICES in raw_cap.features
    assert capability.TURNOVER_AMOUNT in qfq_cap.features
    assert capability.ADJUSTED_PRICES in qfq_cap.features
