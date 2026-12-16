"""Endpoint & source registration for Tonghuashun (HiThink / Fuyao) official financial data API."""
from __future__ import annotations

from . import hithink as H

_BASE = {
    "timezone": "Asia/Shanghai",
    "official_api": True,
    "entitlement_status": "official_api_key_authenticated",
    "auth": "X-api-key header from PULSE_HITHINK_KEY_FILE / HITHINK_FINANCE_API_KEY",
    "rate_limit": "<=1 request/second per host (PULSE_HOST_PACING_DIR shared lock); stop on HTTP 429 or code=4001",
    "on_block": "open circuit immediately; never retry-storm",
    "attribution": "数据由同花顺金融数据 API 提供",
}

_DAY = 86400


def register(add, spec_cls, sources: dict) -> None:
    """Register Tonghuashun Fuyao source and all enabled public endpoints."""
    sources[H.SOURCE_ID] = (
        "Tonghuashun (HiThink Fuyao) official financial data API (Market Dumps, PIT financials, short-term pools, LHB, sectors, auction, news)",
        H.DEFAULT_BASE_URL,
    )

    def ep(
        endpoint_id: str,
        contract: str,
        transport: str,
        stale: int,
        dataset: str | None = None,
        **extra,
    ) -> None:
        add(
            spec_cls(
                H.SOURCE_ID,
                endpoint_id,
                H.SCHEMA_VERSION,
                H.MAPPING_VERSION,
                contract,
                transport,
                stale,
                None,
                None,
                {**_BASE, "endpoint": endpoint_id, **extra},
                True,
                dataset,
            )
        )

    # Full-market Parquet dumps
    ep(
        H.EP_DUMP_DAILY_K,
        "CanonicalBar",
        "batch",
        7 * _DAY,
        "bars_hithink_raw_1d",
        history="10 years full A-share (~9.45M rows, SH/SZ/BJ)",
        prices="raw unadjusted CNY",
        units="volume=shares, turnover=CNY yuan",
    )
    ep(
        H.EP_DUMP_DAILY_K_10D,
        "CanonicalBar",
        "batch",
        2 * _DAY,
        "bars_hithink_raw_1d",
        history="rolling 10 trading days incremental Parquet (~55k rows)",
        prices="raw unadjusted CNY",
        units="volume=shares, turnover=CNY yuan",
    )
    ep(
        H.EP_DUMP_ADJ_FACTORS,
        "EvidenceDocument",
        "batch",
        2 * _DAY,
        "corp_actions_hithink",
        history="full-history ex-dividend / bonus / allotment events (1991+)",
    )

    # Meta & calendar
    ep(H.EP_TICKERS_LIST, "EvidenceDocument", "batch", 2 * _DAY, "tickers_hithink", scope="SH/SZ/BJ all A-shares, indices, ETFs, futures")
    ep(H.EP_TRADING_DAYS, "EvidenceDocument", "batch", 2 * _DAY, "calendar_hithink_1y", history="rolling [today - 1y, today]")
    ep(H.EP_IPO_CALENDAR, "EvidenceDocument", "batch", 2 * _DAY, "ipo_hithink")

    # Prices, PIT financials & daily PIT valuations
    ep(H.EP_PRICES_SNAPSHOT, "CanonicalQuote", "poll", 300, None, units="volume=shares, turnover=CNY yuan")
    ep(H.EP_PRICES_HISTORICAL_BATCH, "CanonicalBar", "poll", 2 * _DAY, None, batch_limit=10)
    ep(
        H.EP_FINANCIALS_INCOME_BATCH,
        "EvidenceDocument",
        "batch",
        7 * _DAY,
        "financials_hithink_pit",
        batch_limit=10,
        pit_verified="report_date_ms is true disclosure date (verified distinct from period_end_ms)",
    )
    ep(H.EP_FINANCIALS_BALANCE_BATCH, "EvidenceDocument", "batch", 7 * _DAY, "financials_hithink_pit", batch_limit=10)
    ep(H.EP_FINANCIALS_CASHFLOW_BATCH, "EvidenceDocument", "batch", 7 * _DAY, "financials_hithink_pit", batch_limit=10)
    ep(
        H.EP_VALUATIONS_SNAPSHOT,
        "EvidenceDocument",
        "batch",
        2 * _DAY,
        "valuations_hithink_pit_1d",
        batch_limit=100,
        notes="snapshot-only upstream; daily persistence builds clean forward PIT PE/PB/PS/PCF",
    )

    # Short-term special data
    ep(H.EP_LIMIT_UP_POOL, "EvidenceDocument", "batch", 2 * _DAY, "pools_hithink_limit_up", precision="limit_up_time HH:MM")
    ep(H.EP_LIMIT_DOWN_POOL, "EvidenceDocument", "batch", 2 * _DAY, "pools_hithink_limit_down")
    ep(H.EP_LIMIT_BREAK_POOL, "EvidenceDocument", "batch", 2 * _DAY, "pools_hithink_limit_break")
    ep(H.EP_LIMIT_UP_LADDER, "EvidenceDocument", "batch", 2 * _DAY, "pools_hithink_ladder", history="30 trading days")
    ep(H.EP_LIMIT_UP_STATS, "EvidenceDocument", "batch", 2 * _DAY, "pools_hithink_stats", history="1 year")
    ep(H.EP_DRAGON_TIGER_LIST, "EvidenceDocument", "batch", 2 * _DAY, "lhb_hithink", history="1 year; all/org/hot_money")
    ep(H.EP_DRAGON_TIGER_INST, "EvidenceDocument", "batch", 2 * _DAY, "lhb_hithink_inst", history="1 year")
    ep(H.EP_ABNORMAL_MONITOR, "EvidenceDocument", "batch", 2 * _DAY, "abnormal_monitor_hithink")
    ep(H.EP_ANOMALY_LIST, "EvidenceDocument", "batch", 2 * _DAY, "anomaly_analysis_hithink")
    ep(H.EP_HOT_STOCK_LIST, "EvidenceDocument", "batch", 2 * _DAY, "hot_list_hithink")
    ep(H.EP_SKYROCKET_LIST, "EvidenceDocument", "batch", 2 * _DAY, "skyrocket_list_hithink")
    ep(H.EP_HOT_STOCK_HISTORY, "EvidenceDocument", "batch", 7 * _DAY, "hot_list_history_hithink", history="1 year")
    ep(
        H.EP_AUCTION_SNAPSHOT,
        "CanonicalQuote",
        "poll",
        _DAY,
        "auction_hithink_snapshot",
        batch_limit=100,
        units="auction_volume=LOTS (x100=shares), auction_amount=CNY yuan, float_market_cap=CNY yuan",
    )
    ep(H.EP_AUCTION_BENCHMARK, "EvidenceDocument", "batch", 2 * _DAY, "auction_hithink_benchmark")
    ep(H.EP_AUCTION_OPPORTUNITIES, "EvidenceDocument", "batch", 2 * _DAY, "auction_hithink_opportunities")

    # Indices & sectors
    ep(H.EP_INDEX_CATALOG, "EvidenceDocument", "batch", 7 * _DAY, "sectors_hithink_catalog")
    ep(
        H.EP_INDEX_CONSTITUENTS,
        "EvidenceDocument",
        "batch",
        7 * _DAY,
        "sector_membership_hithink_pit",
        notes="current constituents only; dated snapshots build forward PIT sector membership",
    )
    ep(H.EP_INDEX_HISTORICAL_BATCH, "CanonicalBar", "batch", 7 * _DAY, "index_bars_hithink_1d", history="rolling 5 years", batch_limit=10)

    # Official news & futures basis
    ep(H.EP_NEWS_FLASH_LIST, "EvidenceDocument", "poll", 1800, "news_hithink_flash")
    ep(H.EP_NEWS_NOTICE_LIST, "EvidenceDocument", "poll", 6 * 3600, "news_hithink_notice")
    ep(H.EP_FUTURES_BASIS_LATEST, "EvidenceDocument", "batch", 2 * _DAY, "futures_basis_hithink")
