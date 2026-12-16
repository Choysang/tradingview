"""Nexus PIT data loaders, seeding, universe slices & canonical source health.

Leaf module extracted from ``nexus_service`` (zero imports from sibling ``nexus_*`` modules).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import polars as pl
import psycopg
from psycopg.types.json import Jsonb

from pulse import config, contracts
from pulse.adapters.lake import LakeStore
from pulse.application import bindings as B
from pulse.domain.arena import (
    DailyStockBarSlice,
    build_full_taxonomy_catalog,
    compute_amihud_illiquidity,
    run_swiss_glicko_season,
)
from pulse.domain.benchmark import DEFAULT_STANDARD, price_limit_ratio
from pulse.domain.common import db_identity as _db_identity
from pulse.domain.common import dec_or_none as _dec_or_none
from pulse.domain.intelligence import feeds
from pulse.domain.intelligence.guba_four_session import analyze_four_session_resonance
from pulse.domain.intelligence.macro_cross_verify import cross_verify_documents
from pulse.domain.intelligence.seat_personas import SEAT_PERSONA_REGISTRY, match_seat_persona
from pulse.domain.intelligence.source_normalizer import CANONICAL_MATRIX
from pulse.domain.technical.tv_pro import SimpleBar

CST = ZoneInfo("Asia/Shanghai")

DEFAULT_SEASON_ID = "2026-S4-NEXUS"

# Strictly aligned with source_normalizer.CANONICAL_MATRIX (all 13 canonical core.source IDs)
_ENSURE_SOURCES: dict[str, tuple[str, str]] = {
    "sina_all_a_market": ("Sina Full-A 5500+ Market Breadth (Main/ChiNext/STAR/BSE)", "https://vip.stock.finance.sina.com.cn"),
    "cninfo_announcements": ("CNINFO statutory announcements (Tier-1)", "http://www.cninfo.com.cn"),
    "cls_telegraph": ("CLS 7x24 telegraph (Tier-2)", "https://www.cls.cn/telegraph"),
    "sina_finance_724": ("Sina Finance 7x24 global & A-share telegraph (Tier-2)", "https://finance.sina.com.cn/7x24/"),
    "eastmoney_news_724": ("Eastmoney 7x24 fast news (Tier-3)", "https://kuaixun.eastmoney.com"),
    "ths_news_724": ("Tonghuashun 7x24 stock push (Tier-3)", "https://news.10jqka.com.cn"),
    "sina": ("Sina Finance quotes and daily bars", "https://finance.sina.com.cn"),
    "tencent": ("Tencent Finance quotes and bars", "https://gu.qq.com"),
    "eastmoney_lhb_disclosure": ("Eastmoney Dragon-Tiger List seat disclosure", "https://data.eastmoney.com/stock/tradedetail.html"),
    "eastmoney_guba_comments": ("Eastmoney Guba community attention proxy", "https://guba.eastmoney.com"),
    "eastmoney_fund_flow": ("Eastmoney fund flow order-size proxy", "https://data.eastmoney.com/zjlx/"),
    "sina_fund_flow": ("Sina Finance moneyflow daily order-tier fallback", "https://vip.stock.finance.sina.com.cn/moneyflow/"),
    "eastmoney_calendar": ("Eastmoney financial macro calendar", "https://data.eastmoney.com/cjrl/default.html"),
}

_CRUMBLE_SCHEMA_MAP = {
    "low": "low",
    "moderate": "moderate",
    "elevated": "moderate",
    "high": "high",
    "critical": "high",
    "unknown": "unknown",
}

_OUTBOX_PRODUCER_SPECS: tuple[tuple[str, str, str, str | None], ...] = (
    ("decision.published", "pulse.adapters.postgres.release", "PgAnalysisRelease", "publish"),
    ("account.updated", "pulse.application.account_service", "open_paper_account", None),
    ("source.health.changed", "pulse.adapters.postgres.ingest_repo", "save_health", None),
    ("actionability.ready", "pulse.application.account_service", "build_actionability", None),
)

_SURGE_COMPONENT_LABELS: tuple[tuple[str, str], ...] = (
    ("relative_strength_change", "相对强度跃升"),
    ("turnover_acceleration", "换手率加速度"),
    ("breadth", "成分扩散广度"),
    ("leader_confirmation", "前排龙头确认"),
    ("news_novelty", "多源新催化密度"),
    ("community_growth", "四时段讨论增速"),
    ("fund_proxy", "主力资金净流代理"),
)


def _fmt_dec(val: Any, decimals: int = 4) -> str | None:
    d = _dec_or_none(val)
    if d is None:
        return None
    return f"{d:.{decimals}f}"


def _sanitize_execution_plan_enums(plan: dict[str, Any]) -> dict[str, Any]:
    lvl = _CRUMBLE_SCHEMA_MAP.get(str(plan.get("crumble_risk_level") or "unknown"), "unknown")
    plan["crumble_risk_level"] = lvl
    guards = plan.get("neurosymbolic_guards")
    if isinstance(guards, dict):
        guards["crumble_risk_level"] = _CRUMBLE_SCHEMA_MAP.get(
            str(guards.get("crumble_risk_level") or lvl), "unknown"
        )
    return plan


# ---------------------------------------------------------------------------------------------------------
# Seed / Bootstrap Helper (Worker & Privileged Bootstrap ONLY — NEVER called on GET requests)
# ---------------------------------------------------------------------------------------------------------
def seed_nexus_tables(conn: psycopg.Connection) -> None:
    """Idempotently populate sources, normalization specs, seat personas, taxonomy, and prior Swiss Arena.

    Note: NEVER call this inside read/GET API handlers (``pulse_api`` does not own DML rights on these tables).
    Preserves existing empirical backtest rows in ``research.swiss_arena_season`` / ``rating``.
    """
    src_cnt = conn.execute(
        "SELECT count(*) AS n FROM core.source WHERE source_id = ANY(%s)", (list(_ENSURE_SOURCES.keys()),)
    ).fetchone()["n"]
    map_cnt = conn.execute("SELECT count(*) AS n FROM ingest.source_field_mapping").fetchone()["n"]
    stale_map_cnt = conn.execute(
        "SELECT count(*) AS n FROM ingest.source_field_mapping WHERE source_id IN ('eastmoney_lhb', 'eastmoney_guba', 'xinhua_finance')"
    ).fetchone()["n"]
    seat_cnt = conn.execute("SELECT count(*) AS n FROM intelligence.seat_battle_profile").fetchone()["n"]
    tax_cnt = conn.execute("SELECT count(*) AS n FROM strategy.taxonomy_catalog").fetchone()["n"]
    rat_cnt = conn.execute(
        "SELECT count(*) AS n FROM research.swiss_arena_rating WHERE season_id=%s", (DEFAULT_SEASON_ID,)
    ).fetchone()["n"]
    season_row = conn.execute(
        "SELECT season_id, evaluation_basis FROM research.swiss_arena_season WHERE season_id=%s", (DEFAULT_SEASON_ID,)
    ).fetchone()

    cards = build_full_taxonomy_catalog()
    if (
        src_cnt >= len(_ENSURE_SOURCES)
        and map_cnt >= len(CANONICAL_MATRIX)
        and stale_map_cnt == 0
        and seat_cnt >= len(SEAT_PERSONA_REGISTRY)
        and tax_cnt >= len(cards)
        and season_row is not None
        and rat_cnt >= len(cards)
    ):
        return

    now = datetime.now(timezone.utc)
    with conn.transaction():
        for sid, (title, url) in _ENSURE_SOURCES.items():
            conn.execute(
                "INSERT INTO core.source(source_id, display_name, provider_uri, default_origin_group, created_at)"
                " VALUES (%s, %s, %s, NULL, %s) ON CONFLICT (source_id) DO NOTHING",
                (sid, title, url, now),
            )
        if stale_map_cnt > 0:
            conn.execute("DELETE FROM ingest.source_field_mapping WHERE source_id IN ('eastmoney_lhb', 'eastmoney_guba', 'xinhua_finance')")
        domain_kind_map = {"capital_flow": "fundflow", "market_breadth": "quote"}
        for m in CANONICAL_MATRIX:
            db_domain_kind = domain_kind_map.get(m.domain_kind, m.domain_kind)
            conn.execute(
                "INSERT INTO ingest.source_field_mapping(mapping_id, source_id, domain_kind, raw_field_spec,"
                " canonical_field_spec, missing_policy, unit_guard_policy, schema_version, updated_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (mapping_id) DO UPDATE SET source_id=EXCLUDED.source_id,"
                " domain_kind=EXCLUDED.domain_kind,"
                " raw_field_spec=EXCLUDED.raw_field_spec, canonical_field_spec=EXCLUDED.canonical_field_spec,"
                " missing_policy=EXCLUDED.missing_policy, unit_guard_policy=EXCLUDED.unit_guard_policy,"
                " schema_version=EXCLUDED.schema_version, updated_at=EXCLUDED.updated_at",
                (
                    m.mapping_id, m.source_id, db_domain_kind,
                    Jsonb({"fields": list(m.raw_fields), "sentinels": list(m.missing_sentinels)}),
                    Jsonb({"fields": list(m.canonical_fields), "tier": m.authority_tier, "fallback_group": m.fallback_group}),
                    m.missing_policy, m.unit_guard_policy, m.schema_version, now,
                ),
            )
        for sp in SEAT_PERSONA_REGISTRY:
            conn.execute(
                "INSERT INTO intelligence.seat_battle_profile(persona_id, persona_code, persona_label, category,"
                " match_patterns_json, empirical_d1_gap, empirical_d5_excess, style_summary, counter_tactic, effective_note, updated_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (persona_id) DO UPDATE SET persona_label=EXCLUDED.persona_label,"
                " match_patterns_json=EXCLUDED.match_patterns_json, updated_at=EXCLUDED.updated_at",
                (
                    sp.persona_id, sp.persona_code, sp.persona_label, sp.category,
                    Jsonb([sp.regex_pattern]),
                    Decimal(sp.empirical_d1_gap_pct) if sp.empirical_d1_gap_pct else None,
                    Decimal(sp.empirical_d5_excess_pct) if sp.empirical_d5_excess_pct else None,
                    sp.style_summary, sp.counter_tactic, sp.effective_note, now,
                ),
            )
        for c in cards:
            conn.execute(
                "INSERT INTO strategy.taxonomy_catalog(strategy_code, display_name, layer, horizon_bucket, paradigm,"
                " portfolio_role, cluster_id, regime_fit_json, paper_citation, summary, updated_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (strategy_code) DO UPDATE SET display_name=EXCLUDED.display_name,"
                " layer=EXCLUDED.layer, horizon_bucket=EXCLUDED.horizon_bucket, paradigm=EXCLUDED.paradigm,"
                " portfolio_role=EXCLUDED.portfolio_role, cluster_id=EXCLUDED.cluster_id,"
                " regime_fit_json=EXCLUDED.regime_fit_json, paper_citation=EXCLUDED.paper_citation,"
                " summary=EXCLUDED.summary, updated_at=EXCLUDED.updated_at",
                (
                    c.strategy_code, c.display_name, c.layer, c.horizon_bucket, c.paradigm,
                    c.portfolio_role, c.cluster_id, Jsonb(list(c.regime_fit)), c.paper_citation, c.summary, now,
                ),
            )

        is_empirical = bool(season_row and season_row["evaluation_basis"] == "empirical_backtest_gips_v1")
        if season_row is None or rat_cnt < len(cards):
            season = run_swiss_glicko_season(cards, rounds=5, season_id=DEFAULT_SEASON_ID)
            if not is_empirical:
                conn.execute(
                    "INSERT INTO research.swiss_arena_season(season_id, benchmark_standard, rounds_completed,"
                    " evaluation_basis, sessions_evaluated, pairings_json, correlation_json, evaluated_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT (season_id) DO UPDATE SET rounds_completed=EXCLUDED.rounds_completed,"
                    " evaluation_basis=EXCLUDED.evaluation_basis, sessions_evaluated=EXCLUDED.sessions_evaluated,"
                    " pairings_json=EXCLUDED.pairings_json, correlation_json=EXCLUDED.correlation_json,"
                    " evaluated_at=EXCLUDED.evaluated_at",
                    (
                        DEFAULT_SEASON_ID, DEFAULT_STANDARD.standard_id, season["rounds_completed"],
                        season["evaluation_basis"], int(season["sessions_evaluated"]),
                        Jsonb(season["recent_pairings"]), Jsonb(season.get("pairwise_corr") or {}), now,
                    ),
                )
            for st in season["strategies"]:
                conn.execute(
                    "INSERT INTO research.swiss_arena_rating(season_id, strategy_code, glicko_mu, glicko_phi, glicko_sigma,"
                    " conservative_score, swiss_wins, swiss_draws, swiss_losses, net_return_pct, excess_return_pct,"
                    " sharpe_ratio, max_drawdown_pct, nw_t_stat, worst_cvar_pct, rre_stability, pfs_robustness,"
                    " evaluation_source, is_cluster_champion, lifecycle_tier, ensemble_weight, ram_floor_weight, updated_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT (season_id, strategy_code) DO NOTHING",
                    (
                        DEFAULT_SEASON_ID, st["strategy_code"],
                        Decimal(st["glicko_mu"]), Decimal(st["glicko_phi"]), Decimal(st["glicko_sigma"]),
                        Decimal(st["conservative_score"]),
                        int(st["swiss_wins"]), int(st["swiss_draws"]), int(st["swiss_losses"]),
                        _dec_or_none(st["net_return_pct"]), _dec_or_none(st["excess_return_pct"]),
                        _dec_or_none(st["sharpe_ratio"]), _dec_or_none(st["max_drawdown_pct"]),
                        _dec_or_none(st["nw_t_stat"]), _dec_or_none(st["worst_cvar_pct"]),
                        _dec_or_none(st["rre_stability"]), _dec_or_none(st["pfs_robustness"]),
                        st["evaluation_source"], bool(st["is_cluster_champion"]), st["lifecycle_tier"],
                        Decimal(st["ensemble_weight"]), Decimal(st["ram_floor_weight"]), now,
                    ),
                )


# Compatibility alias for worker & privileged scripts
ensure_nexus_seeded = seed_nexus_tables


# ---------------------------------------------------------------------------------------------------------
# Read-Only Shared Lookups (PIT-Strict)
# ---------------------------------------------------------------------------------------------------------
def _resolve_release(conn: psycopg.Connection, release_id: UUID | None) -> dict[str, Any] | None:
    if release_id is not None:
        return conn.execute(
            "SELECT release_id, decision_as_of, availability_policy_version FROM decision.release"
            " WHERE release_id=%s AND release_state IN ('READY','SUPERSEDED')",
            (release_id,),
        ).fetchone()
    slot = conn.execute(
        "SELECT r.release_id, r.decision_as_of, r.availability_policy_version"
        " FROM decision.release_slot s JOIN decision.release r ON r.release_id = s.current_release_id"
        " WHERE s.slot_key=%s AND r.release_state IN ('READY','SUPERSEDED')",
        (B.SLOT_KEY,),
    ).fetchone()
    if slot:
        return slot
    return conn.execute(
        "SELECT release_id, decision_as_of, availability_policy_version FROM decision.release"
        " WHERE release_state IN ('READY','SUPERSEDED') ORDER BY decision_as_of DESC LIMIT 1"
    ).fetchone()


def _load_instrument_info(conn: psycopg.Connection, instrument_id: UUID) -> dict[str, Any] | None:
    inst = conn.execute(
        "SELECT i.instrument_id, i.venue_code, s.display_name, s.board_code, s.is_risk_warning,"
        " (SELECT a.source_symbol FROM core.instrument_alias a WHERE a.instrument_id=i.instrument_id"
        "  ORDER BY CASE WHEN a.source_symbol ~ '^[0-9]{6}$' THEN 0 ELSE 1 END, a.effective_from DESC LIMIT 1) AS sym,"
        " (SELECT t.node_id FROM core.instrument_tag t WHERE t.instrument_id=i.instrument_id"
        "  ORDER BY t.available_at DESC, t.effective_from DESC LIMIT 1) AS sec"
        " FROM core.instrument i"
        " LEFT JOIN LATERAL (SELECT display_name, board_code, is_risk_warning FROM core.instrument_state st"
        "                    WHERE st.instrument_id=i.instrument_id ORDER BY st.effective_from DESC, st.state_version DESC LIMIT 1) s ON true"
        " WHERE i.instrument_id=%s",
        (instrument_id,),
    ).fetchone()
    if not inst:
        return None
    raw_sym = str(inst["sym"] or "").strip()
    sym = re.sub(r"^(?:sh|sz|bj)", "", raw_sym, flags=re.IGNORECASE) if raw_sym else str(instrument_id)[:8]
    return {
        "instrument_id": inst["instrument_id"],
        "symbol": sym,
        "display_name": inst["display_name"] or sym,
        "board_code": inst["board_code"],
        "sector_node": inst["sec"],
        "is_risk_warning": bool(inst["is_risk_warning"]),
    }


def _load_daily_bars_pit(conn: psycopg.Connection, instrument_id: UUID, as_of: datetime, limit: int = 360) -> list[SimpleBar]:
    rows = conn.execute(
        "SELECT DISTINCT ON (trade_date) trade_date, open_price_raw o, high_price_raw h, low_price_raw l,"
        " close_price_raw c, volume_shares v"
        " FROM market.bar_projection"
        " WHERE instrument_id=%s AND timeframe='1d' AND available_at <= %s"
        "   AND open_price_raw IS NOT NULL AND high_price_raw IS NOT NULL"
        "   AND low_price_raw IS NOT NULL AND close_price_raw IS NOT NULL"
        " ORDER BY trade_date DESC, available_at DESC LIMIT %s",
        (instrument_id, as_of, limit),
    ).fetchall()
    rows.reverse()
    return [
        SimpleBar(
            d=r["trade_date"],
            o=float(r["o"]),
            h=float(r["h"]),
            l=float(r["l"]),
            c=float(r["c"]),
            v=float(r["v"] or 0),
        )
        for r in rows
    ]


def _lake_parquet_paths(manifest_hash: str) -> list[Path]:
    root = config.load().lake_root
    mpath = root / "manifests" / f"{manifest_hash}.json"
    data = mpath.read_bytes()
    if hashlib.sha256(data).hexdigest() != manifest_hash:
        raise ValueError(f"manifest hash mismatch: {manifest_hash}")
    doc = json.loads(data)
    return [root / m["path"] for m in doc.get("members", []) if str(m.get("path", "")).endswith(".parquet")]


def _load_bars_with_adjustment(
    conn: psycopg.Connection,
    instrument_id: UUID,
    as_of: datetime,
    requested_mode: str,
    limit: int = 360,
    *,
    symbol: str | None = None,
    board_code: str | None = None,
) -> tuple[list[SimpleBar], list[SimpleBar], str, str, float | None]:
    """Load PIT daily bars honoring ``raw``, ``forward_adjusted``, and ``backward_adjusted``.

    Falls back to on-demand hydrated daily K-lines (``stock_hydrator_service``) when ``market.bar_projection``
    has < 20 bars (covering all ChiNext / STAR / BSE and newly listed mainboard stocks seamlessly).
    """
    raw_rows = conn.execute(
        "SELECT DISTINCT ON (trade_date) trade_date, open_price_raw o, high_price_raw h, low_price_raw l,"
        " close_price_raw c, volume_shares v, turnover_amount_cny amt"
        " FROM market.bar_projection"
        " WHERE instrument_id=%s AND timeframe='1d' AND available_at <= %s"
        "   AND open_price_raw IS NOT NULL AND high_price_raw IS NOT NULL"
        "   AND low_price_raw IS NOT NULL AND close_price_raw IS NOT NULL"
        " ORDER BY trade_date DESC, available_at DESC LIMIT %s",
        (instrument_id, as_of, limit),
    ).fetchall()
    raw_rows.reverse()
    raw_bars = [
        SimpleBar(
            d=r["trade_date"],
            o=float(r["o"]),
            h=float(r["h"]),
            l=float(r["l"]),
            c=float(r["c"]),
            v=float(r["v"] or 0),
        )
        for r in raw_rows
    ]
    hydrated_note = False
    if len(raw_bars) < 20 and symbol and board_code != "index":
        try:
            from pulse.application import stock_hydrator_service as SH

            hb = SH.hydrate_daily_bars(config.load().lake_root, symbol, board_code, count=min(360, max(limit, 260)))
            if len(hb) > len(raw_bars):
                raw_bars = hb[-limit:]
                hydrated_note = True
        except Exception:
            pass
    latest_turnover: float | None = None
    if raw_rows:
        last_r = raw_rows[-1]
        if last_r["amt"] is not None:
            latest_turnover = float(last_r["amt"])
        elif last_r["c"] is not None and last_r["v"] is not None:
            latest_turnover = float(last_r["c"]) * float(last_r["v"])
    elif raw_bars:
        latest_turnover = raw_bars[-1].c * raw_bars[-1].v

    if requested_mode == "raw":
        note = "不复权原始可交易价（全市场按需日线补采缓存）" if hydrated_note else "不复权原始可交易价（market.bar_projection PIT）"
        return raw_bars, raw_bars, "raw", note, latest_turnover

    try:
        prefer_native = B.refdata_source() == "native"
    except ValueError:
        prefer_native = False

    if requested_mode == "forward_adjusted":
        ds_candidates = (
            ("bars_native_fwd_adjusted_1d", "bars_legacy_fwd_adjusted_1d")
            if prefer_native
            else ("bars_legacy_fwd_adjusted_1d", "bars_native_fwd_adjusted_1d")
        )
        fallback_note = "当前库无前复权湖快照，已回退原始价"
        ok_label = "前复权研究价"
    else:
        ds_candidates = ("bars_legacy_bwd_adjusted_1d", "bars_native_bwd_adjusted_1d", "bars_backward_adjusted_1d")
        fallback_note = "当前库无后复权湖快照，已回退原始价"
        ok_label = "后复权研究价"

    mans = conn.execute(
        "SELECT dataset_id, content_hash, ready_at, manifest_version FROM market.dataset_manifest"
        " WHERE dataset_id = ANY(%s) AND manifest_state='READY' AND (ready_at IS NULL OR ready_at <= %s)"
        " ORDER BY ready_at DESC NULLS LAST, manifest_version DESC",
        (list(ds_candidates), as_of),
    ).fetchall()
    by_ds = {m["dataset_id"]: m for m in mans}
    ordered_mans = [by_ds[ds] for ds in ds_candidates if ds in by_ds]

    for man in ordered_mans:
        try:
            paths = _lake_parquet_paths(man["content_hash"])
            if not paths:
                continue
            lf = pl.scan_parquet(paths).filter(pl.col("instrument_id") == str(instrument_id))
            frame = lf.collect()
            if frame.height == 0:
                continue
            if "revision" in frame.columns and "available_at" in frame.columns:
                frame = B.latest_visible_revision(frame, as_of)
            elif "available_at" in frame.columns:
                frame = frame.filter(pl.col("available_at") <= as_of)
            frame = frame.sort("trade_date").tail(limit)
            if frame.height == 0:
                continue

            o_col = "open_price" if "open_price" in frame.columns else ("open" if "open" in frame.columns else "open_price_raw")
            h_col = "high_price" if "high_price" in frame.columns else ("high" if "high" in frame.columns else "high_price_raw")
            l_col = "low_price" if "low_price" in frame.columns else ("low" if "low" in frame.columns else "low_price_raw")
            c_col = "close_price" if "close_price" in frame.columns else ("close" if "close" in frame.columns else "close_price_raw")
            v_col = "volume_shares" if "volume_shares" in frame.columns else ("volume" if "volume" in frame.columns else None)

            adj_bars: list[SimpleBar] = []
            for row in frame.iter_rows(named=True):
                o_v, h_v, l_v, c_v = row.get(o_col), row.get(h_col), row.get(l_col), row.get(c_col)
                if o_v is None or h_v is None or l_v is None or c_v is None:
                    continue
                if float(c_v) <= 0:
                    continue
                v_v = float(row.get(v_col) or 0.0) if v_col else 0.0
                td = row["trade_date"]
                if isinstance(td, datetime):
                    td = td.date()
                elif isinstance(td, str):
                    td = date.fromisoformat(td[:10])
                adj_bars.append(SimpleBar(d=td, o=float(o_v), h=float(h_v), l=float(l_v), c=float(c_v), v=v_v))

            if adj_bars:
                return (
                    adj_bars,
                    raw_bars,
                    requested_mode,
                    f"{ok_label}（{man['dataset_id']} · LakeStore PIT；买卖区间、做T与网格挂单仍按原始可交易价计算）",
                    latest_turnover,
                )
        except Exception:
            continue

    return raw_bars, raw_bars, "raw", fallback_note, latest_turnover


def _load_float_cap_cny(conn: psycopg.Connection, instrument_id: UUID, as_of: datetime) -> float | None:
    """Read real PIT circulating market cap (CNY) from ``instrument_circulating_cap_*`` LakeStore snapshot."""
    try:
        prefer_native = B.refdata_source() == "native"
    except ValueError:
        prefer_native = False
    cap_datasets = (
        ["instrument_circulating_cap_native", "instrument_circulating_cap_legacy"]
        if prefer_native
        else ["instrument_circulating_cap_legacy", "instrument_circulating_cap_native"]
    )
    mans = conn.execute(
        "SELECT dataset_id, content_hash FROM market.dataset_manifest"
        " WHERE dataset_id = ANY(%s) AND manifest_state='READY' AND (ready_at IS NULL OR ready_at <= %s)"
        " ORDER BY ready_at DESC NULLS LAST, manifest_version DESC",
        (cap_datasets, as_of),
    ).fetchall()
    by_ds = {m["dataset_id"]: m for m in mans}
    for ds in cap_datasets:
        man = by_ds.get(ds)
        if not man:
            continue
        try:
            paths = _lake_parquet_paths(man["content_hash"])
            if not paths:
                continue
            lf = pl.scan_parquet(paths).filter(pl.col("instrument_id") == str(instrument_id))
            df = lf.collect()
            if df.height == 0:
                continue
            if "available_at" in df.columns:
                df = df.filter(pl.col("available_at") <= as_of)
            if df.height == 0:
                continue
            sort_cols = [c for c in ("as_of", "available_at") if c in df.columns]
            if sort_cols:
                df = df.sort(sort_cols)
            val = df["float_cap_cny"][-1]
            if val is not None:
                f_val = float(val)
                if math.isfinite(f_val) and f_val > 0:
                    return f_val
        except Exception:
            continue
    return None


def _load_recent_fund_flow(
    conn: psycopg.Connection,
    instrument_id: UUID,
    as_of: datetime,
    *,
    symbol: str | None = None,
    board_code: str | None = None,
) -> dict[str, Any]:
    """Load recent single-provider main/large order flow observations, hydrating via Sina MoneyFlow when absent."""
    rows = conn.execute(
        "SELECT source_id, observation_window_end, metric_name, canonical_value"
        " FROM ("
        "   SELECT DISTINCT ON (source_id, observation_window_end, metric_namespace, metric_name, methodology_version)"
        "          source_id, observation_window_end, metric_name, canonical_value"
        "   FROM intelligence.funding_observation"
        "   WHERE instrument_id=%s AND available_at <= %s"
        "     AND metric_name IN ('main_net_inflow', 'main_net_inflow_ratio', 'large_net_inflow', 'super_large_net_inflow')"
        "   ORDER BY source_id, observation_window_end, metric_namespace, metric_name, methodology_version, revision DESC"
        " ) latest"
        " ORDER BY observation_window_end DESC LIMIT 40",
        (instrument_id, as_of),
    ).fetchall()
    if not rows:
        if symbol and board_code != "index":
            try:
                from pulse.application import stock_hydrator_service as SH

                h_days = SH.hydrate_fund_flow(config.load().lake_root, symbol, board_code, limit=10)
                if h_days:
                    mains = [float(x["main_net_cny"]) for x in h_days if x.get("main_net_cny") is not None]
                    if mains:
                        latest_m = mains[0]
                        sum_5d = sum(mains[:5])
                        ratio = h_days[0].get("main_ratio_pct")
                        return {
                            "has_data": True,
                            "latest_main_net_cny": latest_m,
                            "main_net_5d_cny": sum_5d,
                            "latest_ratio_pct": float(ratio) if ratio is not None else None,
                            "net_large_order_positive": (latest_m > 0) if abs(latest_m) > 1e-6 else None,
                        }
            except Exception:
                pass
        return {"has_data": False, "latest_main_net_cny": None, "main_net_5d_cny": None, "latest_ratio_pct": None, "net_large_order_positive": None}

    # Pin strictly to the freshest provider so Eastmoney & Sina methodologies are never mixed
    primary_source = rows[0]["source_id"]
    rows = [r for r in rows if r["source_id"] == primary_source]

    by_win_main: dict[datetime, float] = {}
    latest_ratio: float | None = None
    for r in rows:
        val = r["canonical_value"]
        if val is None:
            continue
        fval = float(val)
        mname = r["metric_name"]
        w_end = r["observation_window_end"]
        if mname == "main_net_inflow":
            by_win_main.setdefault(w_end, fval)
        elif mname == "main_net_inflow_ratio" and latest_ratio is None:
            latest_ratio = fval

    if not by_win_main:
        # Try deriving sum of large + super_large for latest window if main_net_inflow absent
        win_latest = rows[0]["observation_window_end"]
        lg_vals = [
            float(r["canonical_value"])
            for r in rows
            if r["observation_window_end"] == win_latest
            and r["metric_name"] in ("large_net_inflow", "super_large_net_inflow")
            and r["canonical_value"] is not None
        ]
        if lg_vals:
            latest_main = sum(lg_vals)
            return {
                "has_data": True,
                "latest_main_net_cny": latest_main,
                "main_net_5d_cny": latest_main,
                "latest_ratio_pct": latest_ratio,
                "net_large_order_positive": latest_main > 0,
            }
        return {"has_data": False, "latest_main_net_cny": None, "main_net_5d_cny": None, "latest_ratio_pct": latest_ratio, "net_large_order_positive": None}

    ordered_wins = sorted(by_win_main.keys(), reverse=True)
    latest_main = by_win_main[ordered_wins[0]]
    sum_5d = sum(by_win_main[w] for w in ordered_wins[:5])
    return {
        "has_data": True,
        "latest_main_net_cny": latest_main,
        "main_net_5d_cny": sum_5d,
        "latest_ratio_pct": latest_ratio,
        "net_large_order_positive": (latest_main > 0) if abs(latest_main) > 1e-6 else None,
    }


def _load_recent_lhb_for_stock(conn: psycopg.Connection, instrument_id: UUID, as_of: datetime) -> tuple[date | None, list[dict[str, Any]]]:
    rep = conn.execute(
        "SELECT report_revision_id, window_end FROM intelligence.seat_report"
        " WHERE instrument_id=%s AND available_at <= %s ORDER BY window_end DESC, available_at DESC LIMIT 1",
        (instrument_id, as_of),
    ).fetchone()
    if not rep:
        return None, []
    rows = conn.execute(
        "SELECT raw_seat_name, side, canonical_amount_cny FROM intelligence.seat_report_row"
        " WHERE report_revision_id=%s ORDER BY side, rank",
        (rep["report_revision_id"],),
    ).fetchall()
    return rep["window_end"], [
        {
            "seat_name": r["raw_seat_name"],
            "side": r["side"],
            "buy_cny": float(r["canonical_amount_cny"] or 0) if r["side"] == "buy" else 0.0,
            "sell_cny": float(r["canonical_amount_cny"] or 0) if r["side"] == "sell" else 0.0,
        }
        for r in rows
    ]


def _load_recent_guba_for_stock(conn: psycopg.Connection, instrument_id: UUID, as_of: datetime) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load Guba posts (resolving titles from ``analysis_payload`` or LakeStore raw HTML) plus stored session pulses."""
    iid_s = str(instrument_id)
    since = as_of - timedelta(days=14)
    rows = conn.execute(
        "SELECT c.post_id, c.author_pseudonym, c.post_created_at, c.available_at, c.analysis_payload,"
        " r.content_hash AS raw_hash, r.source_id AS raw_source_id"
        " FROM intelligence.community_observation c"
        " LEFT JOIN ingest.raw_object r ON r.raw_object_id = c.raw_object_id"
        " WHERE c.available_at <= %s AND c.available_at >= %s"
        "   AND (c.analysis_payload->'instrument_ids' ? %s OR c.analysis_payload->>'instrument_id' = %s)"
        " ORDER BY c.available_at DESC LIMIT 120",
        (as_of, since, iid_s, iid_s),
    ).fetchall()

    raw_title_cache: dict[str, dict[str, str]] = {}
    lake: LakeStore | None = None
    out: list[dict[str, Any]] = []

    for r in rows:
        p = r["analysis_payload"] or {}
        title = str(p.get("title") or p.get("headline") or "").strip()
        if not title and r.get("raw_hash") and r.get("raw_source_id") == "eastmoney_guba_comments":
            rh = str(r["raw_hash"])
            if rh not in raw_title_cache:
                title_map: dict[str, str] = {}
                try:
                    if lake is None:
                        lake = LakeStore(config.load().lake_root)
                    raw_bytes = lake.read_object(rh, verify=False)
                    parsed = feeds.parse_guba_list(raw_bytes)
                    for gp in parsed.posts:
                        title_map[str(gp.post_id)] = gp.title
                except Exception:
                    title_map = {}
                raw_title_cache[rh] = title_map
            title = raw_title_cache[rh].get(str(r["post_id"]), "")

        out.append({
            "post_id": r["post_id"],
            "title": title,
            "author_hash": r["author_pseudonym"] or p.get("author_hash") or "",
            "published_at": r["post_created_at"] or r["available_at"],
        })

    pulse_rows = conn.execute(
        "SELECT DISTINCT ON (session_bucket) session_bucket, post_count, unique_authors, bullish_ratio,"
        " divergence_index, abnormal_attn_z, sir_contagion_slope, crowd_verdict, claim_checks_json, trade_date"
        " FROM intelligence.session_sentiment_pulse"
        " WHERE instrument_id=%s AND available_at <= %s"
        " ORDER BY session_bucket, trade_date DESC, available_at DESC",
        (instrument_id, as_of),
    ).fetchall()

    return out, pulse_rows


def _merge_session_pulse_fallback(
    retail_res: dict[str, Any],
    pulse_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """When ``community_observation`` lacks raw rows/titles but ``session_sentiment_pulse`` is present, surface stored pulse."""
    if retail_res.get("total_posts", 0) > 0 or not pulse_rows:
        return retail_res
    from pulse.domain.intelligence.guba_four_session import SESSION_DEFS

    by_b = {r["session_bucket"]: r for r in pulse_rows}
    sessions_wire = []
    tot_posts = 0
    abn_z = None
    sir_slope = None
    claims: list[dict[str, Any]] = []
    verdict = "quiet_ignored"
    for key, label in SESSION_DEFS:
        pr = by_b.get(key)
        if not pr:
            sessions_wire.append({
                "session_bucket": key, "label": label, "post_count": 0, "unique_authors": 0,
                "bullish_ratio": None, "divergence_index": None, "dominant_topic": "暂无该时段样本",
                "heat_state": "no_data",
            })
            continue
        pc = int(pr["post_count"] or 0)
        tot_posts += pc
        br = float(pr["bullish_ratio"]) if pr["bullish_ratio"] is not None else 0.5
        if pr.get("abnormal_attn_z") is not None:
            abn_z = f"{float(pr['abnormal_attn_z']):.2f}"
        if pr.get("sir_contagion_slope") is not None:
            sir_slope = f"{float(pr['sir_contagion_slope']):+.2f}"
        if pr.get("crowd_verdict") in ("overheated_reversal_risk", "healthy_divergence", "early_discovery", "quiet_ignored"):
            verdict = pr["crowd_verdict"]
        for ck in (pr.get("claim_checks_json") or []):
            if isinstance(ck, dict) and ck.get("retail_claim"):
                claims.append({
                    "retail_claim": str(ck["retail_claim"]),
                    "verdict": ck.get("verdict") if ck.get("verdict") in ("supported_by_facts", "contradicted_by_facts", "unverified_noise") else "unverified_noise",
                    "objective_evidence": str(ck.get("objective_evidence") or "来自session_sentiment_pulse聚合观测"),
                })
        heat = "overheated_warning" if pc >= 25 and br >= 0.78 else ("warming" if pc >= 8 else ("normal" if pc >= 3 else "cold"))
        sessions_wire.append({
            "session_bucket": key,
            "label": label,
            "post_count": pc,
            "unique_authors": int(pr["unique_authors"] or 0),
            "bullish_ratio": _fmt_dec(pr["bullish_ratio"], 2),
            "divergence_index": _fmt_dec(pr["divergence_index"], 2),
            "dominant_topic": "基于四时段情绪脉冲落库聚合统计",
            "heat_state": heat,
        })

    if tot_posts == 0:
        return retail_res
    return {
        "total_posts": tot_posts,
        "template_spam_ratio": None,
        "abnormal_attention_z": abn_z,
        "sir_contagion_slope": sir_slope,
        "crowd_state": verdict,
        "sessions": sessions_wire,
        "claim_checks": claims[:5],
        "synthesized_judgment": f"已加载库内四时段情绪脉冲（合计样本 {tot_posts} 帖，状态={verdict}）。",
    }


def _stock_ref_tokens(meta: dict[str, Any]) -> set[str]:
    tokens: set[str] = {str(x) for x in (meta.get("instrument_ids") or [])}
    tokens.update(str(x) for x in (meta.get("instrument_codes") or []))
    srefs = meta.get("stock_refs")
    raw_val = srefs.get("raw_value") if isinstance(srefs, dict) else (srefs if isinstance(srefs, str) else "")
    if raw_val:
        tokens.update(re.findall(r"(?<!\d)(\d{6})(?!\d)", str(raw_val)))
    return tokens


def _doc_matches_stock(
    title: str,
    meta: dict[str, Any],
    *,
    iid_s: str,
    symbol: str | None,
    display_name: str | None,
) -> bool:
    tokens = _stock_ref_tokens(meta)
    if iid_s in tokens:
        return True
    if symbol and symbol in tokens:
        return True
    if symbol and symbol in title:
        return True
    if display_name and len(display_name.strip()) >= 2:
        clean_name = display_name.replace("*", "").replace("ST", "").strip()
        if len(clean_name) >= 2 and clean_name in title:
            return True
    return False


def _load_recent_docs(
    conn: psycopg.Connection,
    as_of: datetime,
    instrument_id: UUID | None = None,
    limit: int = 80,
    *,
    symbol: str | None = None,
    display_name: str | None = None,
) -> list[dict[str, Any]]:
    if instrument_id is not None:
        iid_s = str(instrument_id)
        if symbol is None and display_name is None:
            inf = _load_instrument_info(conn, instrument_id)
            if inf:
                symbol = inf["symbol"]
                display_name = inf["display_name"]
        sym_pat = f"%{symbol}%" if symbol else "%__NONE__%"
        clean_name = (display_name or "").replace("*", "").replace("ST", "").strip()
        name_pat = f"%{clean_name}%" if len(clean_name) >= 2 else "%__NONE__%"
        rows = conn.execute(
            "SELECT document_revision_id, source_id, title, published_at, available_at, field_quality"
            " FROM intelligence.document_revision"
            " WHERE available_at <= %s"
            "   AND ("
            "       (field_quality->'instrument_ids') ? %s"
            "       OR (field_quality->'instrument_codes') ? %s"
            "       OR COALESCE(field_quality->'stock_refs'->>'raw_value', '') LIKE %s"
            "       OR title LIKE %s"
            "       OR (%s <> '%%__NONE__%%' AND title LIKE %s)"
            "   )"
            " ORDER BY available_at DESC LIMIT %s",
            (as_of, iid_s, symbol or "__NONE__", sym_pat, sym_pat, name_pat, name_pat, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT document_revision_id, source_id, title, published_at, available_at, field_quality"
            " FROM intelligence.document_revision"
            " WHERE available_at <= %s ORDER BY available_at DESC LIMIT %s",
            (as_of, limit),
        ).fetchall()
        iid_s = None

    out = []
    for r in rows:
        meta = r["field_quality"] or {}
        title = r["title"] or ""
        if iid_s and not _doc_matches_stock(title, meta, iid_s=iid_s, symbol=symbol, display_name=display_name):
            continue
        insts = list(_stock_ref_tokens(meta))
        out.append({
            "doc_id": str(r["document_revision_id"]),
            "source_id": r["source_id"],
            "title": title,
            "body": "",
            "published_at": r["published_at"] or r["available_at"],
            "instrument_ids": insts,
            "sector_nodes": list(meta.get("sector_nodes") or []),
        })
    return out


def _load_stock_news_clusters(
    conn: psycopg.Connection,
    as_of: datetime,
    instrument_id: UUID,
    symbol: str,
    display_name: str,
    limit: int = 40,
) -> list[dict[str, Any]]:
    """Combine stock-matched ``cross_source_cluster`` rows and stock-matched ``document_revision`` clusters."""
    iid_s = str(instrument_id)
    sym_pat = f"%{symbol}%"
    clean_name = display_name.replace("*", "").replace("ST", "").strip()
    name_pat = f"%{clean_name}%" if len(clean_name) >= 2 else "%__NONE__%"

    db_clusters = conn.execute(
        "SELECT cluster_id, fingerprint_hash, headline, highest_tier, verification_state,"
        " corroboration_count, confidence_score, polarity, sources_json, instrument_ids_json,"
        " sector_nodes_json, bull_bear_debate, first_published_at, available_at"
        " FROM intelligence.cross_source_cluster"
        " WHERE available_at <= %s"
        "   AND ("
        "       instrument_ids_json ? %s"
        "       OR instrument_ids_json ? %s"
        "       OR headline LIKE %s"
        "       OR (%s <> '%%__NONE__%%' AND headline LIKE %s)"
        "   )"
        " ORDER BY available_at DESC LIMIT %s",
        (as_of, iid_s, symbol, sym_pat, name_pat, name_pat, limit),
    ).fetchall()

    merged: list[dict[str, Any]] = []
    seen_fp: set[str] = set()
    for c in db_clusters:
        fp = str(c["fingerprint_hash"])
        seen_fp.add(fp)
        debate = c["bull_bear_debate"] or {}
        pub = c["first_published_at"] or c["available_at"]
        merged.append({
            "cluster_id": c["cluster_id"],
            "fingerprint_hash": fp,
            "headline": c["headline"],
            "tier": c["highest_tier"],
            "verification_state": c["verification_state"],
            "corroboration_count": int(c["corroboration_count"]),
            "confidence_score": f"{float(c['confidence_score']):.2f}",
            "sources": list(c["sources_json"] or []),
            "polarity": c["polarity"],
            "affected_sectors": list(c["sector_nodes_json"] or []),
            "instrument_ids": list(c["instrument_ids_json"] or []),
            "published_at": contracts.utc_z(pub),
            "bull_bear_note": str(debate.get("note") or ""),
        })

    docs = _load_recent_docs(conn, as_of, instrument_id=instrument_id, limit=limit, symbol=symbol, display_name=display_name)
    for cl in cross_verify_documents(docs, as_of=as_of):
        if cl["fingerprint_hash"] not in seen_fp:
            seen_fp.add(cl["fingerprint_hash"])
            merged.append(cl)
    return merged


def _classify_sector_role(rank_in_sector: int, ret5: float, avg_vol: float, sec_median_vol: float) -> str:
    if rank_in_sector == 1 and ret5 > 0.04:
        return "leader_1"
    if rank_in_sector == 2 and ret5 > 0.02:
        return "leader_2"
    if avg_vol >= max(1.0, sec_median_vol * 2.0):
        return "core_capacity"
    if ret5 >= 0.07:
        return "pioneer"
    if ret5 <= 0.01 and rank_in_sector <= 5:
        return "catchup"
    return "member"


def _load_microstructure_flags(
    conn: psycopg.Connection,
    uids: list[UUID],
    as_of: datetime,
) -> tuple[dict[str, tuple[bool, bool]], dict[str, float]]:
    """Batch-load LHB (lhasa_flag, one_day_raider_flag) and Guba abnormal_z per instrument."""
    if not uids:
        return {}, {}
    lhb_flags: dict[str, tuple[bool, bool]] = {}
    lhb_since = as_of.date() - timedelta(days=10)
    seat_rows = conn.execute(
        "WITH latest_rep AS ("
        "   SELECT DISTINCT ON (instrument_id) instrument_id, report_revision_id, window_end"
        "   FROM intelligence.seat_report"
        "   WHERE instrument_id = ANY(%s) AND window_end >= %s AND available_at <= %s"
        "   ORDER BY instrument_id, window_end DESC, available_at DESC"
        ")"
        " SELECT lr.instrument_id, lr.window_end, sr.raw_seat_name, sr.side"
        " FROM latest_rep lr JOIN intelligence.seat_report_row sr ON sr.report_revision_id = lr.report_revision_id",
        (uids, lhb_since, as_of),
    ).fetchall()
    by_inst_seats: dict[str, list[dict[str, Any]]] = {}
    for r in seat_rows:
        by_inst_seats.setdefault(str(r["instrument_id"]), []).append(r)
    for iid_s, srows in by_inst_seats.items():
        lhasa_b = 0
        raiders = 0
        for sr in srows:
            if sr["side"] != "buy":
                continue
            sp = match_seat_persona(sr["raw_seat_name"] or "", sr["window_end"])
            if sp is None:
                continue
            if sp.category == "lhasa_retail_corps":
                lhasa_b += 1
            elif sp.category == "one_day_dump_raider":
                raiders += 1
        lhb_flags[iid_s] = (lhasa_b >= 2, raiders >= 1)

    guba_z: dict[str, float] = {}
    pulse_rows = conn.execute(
        "SELECT DISTINCT ON (instrument_id) instrument_id, abnormal_attn_z"
        " FROM intelligence.session_sentiment_pulse"
        " WHERE instrument_id = ANY(%s) AND available_at <= %s AND abnormal_attn_z IS NOT NULL"
        " ORDER BY instrument_id, trade_date DESC, available_at DESC",
        (uids, as_of),
    ).fetchall()
    for pr in pulse_rows:
        guba_z[str(pr["instrument_id"])] = float(pr["abnormal_attn_z"])

    guba_since = as_of - timedelta(days=5)
    obs_rows = conn.execute(
        "SELECT c.analysis_payload->>'instrument_id' AS iid, count(*) AS cnt"
        " FROM intelligence.community_observation c"
        " WHERE c.available_at BETWEEN %s AND %s AND c.analysis_payload->>'instrument_id' = ANY(%s)"
        " GROUP BY 1",
        (guba_since, as_of, [str(u) for u in uids]),
    ).fetchall()
    for orow in obs_rows:
        iid_s = orow["iid"]
        if iid_s and iid_s not in guba_z:
            cnt = int(orow["cnt"] or 0)
            guba_z[iid_s] = round((math.log(1.0 + cnt) - math.log(1.0 + 8.0)) / 0.45, 2)

    return lhb_flags, guba_z


def _build_slices_for_instruments(
    conn: psycopg.Connection,
    uids: list[UUID],
    as_of: datetime,
    *,
    taxonomy_id: str | None = None,
    lookback_days: int = 95,
) -> tuple[list[DailyStockBarSlice], dict[str, dict[str, Any]]]:
    if not uids:
        return [], {}

    tag_cond = " AND t.taxonomy_id = %s" if taxonomy_id else ""

    meta_rows = conn.execute(
        "SELECT i.instrument_id, s.display_name, s.board_code, s.is_risk_warning,"
        " (SELECT a.source_symbol FROM core.instrument_alias a WHERE a.instrument_id=i.instrument_id"
        "  ORDER BY CASE WHEN a.source_symbol ~ '^[0-9]{6}$' THEN 0 ELSE 1 END, a.effective_from DESC LIMIT 1) AS sym,"
        f" (SELECT t.node_id FROM core.instrument_tag t WHERE t.instrument_id=i.instrument_id AND t.available_at <= %s"
        f"  AND (t.effective_to IS NULL OR t.effective_to > %s){tag_cond}"
        "  ORDER BY t.effective_from DESC, t.available_at DESC LIMIT 1) AS sec"
        " FROM core.instrument i"
        " LEFT JOIN LATERAL (SELECT display_name, board_code, is_risk_warning FROM core.instrument_state st"
        "                    WHERE st.instrument_id=i.instrument_id ORDER BY st.effective_from DESC, st.state_version DESC LIMIT 1) s ON true"
        " WHERE i.instrument_id = ANY(%s)",
        (as_of, as_of, *([taxonomy_id] if taxonomy_id else []), uids),
    ).fetchall()
    info_map = {
        str(r["instrument_id"]): {
            "symbol": re.sub(r"^(?:sh|sz|bj)", "", str(r["sym"] or "").strip(), flags=re.IGNORECASE) or str(r["instrument_id"])[:8],
            "display_name": r["display_name"] or re.sub(r"^(?:sh|sz|bj)", "", str(r["sym"] or "").strip(), flags=re.IGNORECASE) or str(r["instrument_id"])[:8],
            "sector_node": r["sec"],
            "board_code": r["board_code"],
            "is_risk_warning": bool(r["is_risk_warning"]),
        }
        for r in meta_rows
    }

    max_td_row = conn.execute(
        "SELECT MAX(trade_date) AS td FROM market.bar_projection"
        " WHERE instrument_id = ANY(%s) AND timeframe='1d' AND trade_date <= %s AND available_at <= %s",
        (uids, as_of.date(), as_of),
    ).fetchone()
    anchor_d = max_td_row["td"] if (max_td_row and max_td_row["td"]) else as_of.date()
    since = anchor_d - timedelta(days=max(lookback_days, 160))
    bar_rows = conn.execute(
        "SELECT DISTINCT ON (instrument_id, trade_date) instrument_id, trade_date,"
        " open_price_raw o, high_price_raw h, low_price_raw l, close_price_raw c, volume_shares v"
        " FROM market.bar_projection"
        " WHERE instrument_id = ANY(%s) AND timeframe='1d' AND trade_date BETWEEN %s AND %s AND available_at <= %s"
        "   AND open_price_raw IS NOT NULL AND close_price_raw IS NOT NULL"
        " ORDER BY instrument_id, trade_date ASC, available_at DESC",
        (uids, since, anchor_d, as_of),
    ).fetchall()

    lhb_flags, guba_z = _load_microstructure_flags(conn, uids, as_of)

    grouped: dict[str, list[Any]] = {}
    for b in bar_rows:
        grouped.setdefault(str(b["instrument_id"]), []).append(b)

    slices: list[DailyStockBarSlice] = []
    for iid_s, brows in grouped.items():
        inf = info_map.get(iid_s, {})
        lh_flag, rd_flag = lhb_flags.get(iid_s, (False, False))
        slices.append(DailyStockBarSlice(
            instrument_id=iid_s,
            symbol=inf.get("symbol", iid_s[:8]),
            sector_node=inf.get("sector_node"),
            opens=tuple(float(x["o"]) for x in brows),
            highs=tuple(float(x["h"] or x["c"]) for x in brows),
            lows=tuple(float(x["l"] or x["c"]) for x in brows),
            closes=tuple(float(x["c"]) for x in brows),
            volumes=tuple(float(x["v"] or 0) for x in brows),
            abnormal_guba_z=guba_z.get(iid_s),
            lhasa_flag=lh_flag,
            one_day_raider_flag=rd_flag,
        ))
    return slices, info_map


def _load_universe_slices(
    conn: psycopg.Connection, rel_id: UUID, as_of: datetime, max_stocks: int = 260
) -> tuple[list[DailyStockBarSlice], dict[str, dict[str, Any]], dict[str, float]]:
    ranked_rows = conn.execute(
        "SELECT DISTINCT ON (e.instrument_id) e.instrument_id, e.alpha_rank, e.relative_rank_score"
        " FROM decision.ranking_entry e JOIN decision.ranking_run r USING (ranking_id)"
        " WHERE r.release_id=%s AND r.ranking_scope='market'"
        " ORDER BY e.instrument_id, e.alpha_rank ASC LIMIT %s",
        (rel_id, max_stocks),
    ).fetchall()
    if not ranked_rows:
        ranked_rows = conn.execute(
            "SELECT i.instrument_id, 999 AS alpha_rank, 0.5 AS relative_rank_score"
            " FROM core.instrument i WHERE i.instrument_type='equity' LIMIT %s",
            (min(max_stocks, 120),),
        ).fetchall()

    uids = [r["instrument_id"] for r in ranked_rows]
    baseline_pct: dict[str, float] = {}
    n_rk = max(1, len(ranked_rows))
    sorted_rk = sorted(ranked_rows, key=lambda x: (int(x["alpha_rank"]), str(x["instrument_id"])))
    for idx, r in enumerate(sorted_rk):
        baseline_pct[str(r["instrument_id"])] = (n_rk - idx) / n_rk

    slices, info_map = _build_slices_for_instruments(conn, uids, as_of, lookback_days=95)
    return slices, info_map, baseline_pct


_CANONICAL_SOURCE_IDS: frozenset[str] = frozenset(s.source_id for s in CANONICAL_MATRIX)
_SOURCE_HEALTH_ALIAS: dict[str, tuple[str, ...]] = {
    "eastmoney_lhb": ("eastmoney_lhb_disclosure",),
    "eastmoney_guba": ("eastmoney_guba_comments",),
    "tencent_ref": ("tencent",),
    "pulse_intraday_recorder": ("tencent",),
    "sina_ref": ("sina",),
}


def _load_canonical_source_health(conn: psycopg.Connection, now: datetime) -> list[dict[str, Any]]:
    """Deduplicate ``ingest.source_health`` onto the 11 canonical sources in ``CANONICAL_MATRIX``.

    Historical partition-scoped rows (e.g. one row per daily partition) previously fed 350+ duplicate
    entries into ``evaluate_polling_health``. We pick the healthiest/newest row per source_id,
    project native recorder activity onto its canonical source_id when fresher, and emit at most
    one row per canonical source so ``total_sources`` is stably 11.
    """
    raw_rows = conn.execute(
        "SELECT DISTINCT ON (source_id)"
        "       source_id, runtime_state, freshness_state,"
        "       COALESCE(last_new_record_at, last_transport_ok_at) AS last_success_at,"
        "       updated_at"
        " FROM ingest.source_health"
        " ORDER BY source_id,"
        "          CASE WHEN runtime_state = 'healthy' AND freshness_state = 'current' THEN 0"
        "               WHEN runtime_state = 'healthy' THEN 1"
        "               ELSE 2 END,"
        "          COALESCE(last_new_record_at, last_transport_ok_at, updated_at) DESC NULLS LAST,"
        "          updated_at DESC"
    ).fetchall()

    by_sid: dict[str, dict[str, Any]] = {}
    native_news_row: dict[str, Any] | None = None

    def _better(cand: dict[str, Any], cur: dict[str, Any] | None) -> bool:
        if cur is None:
            return True
        c_ts = cand.get("last_success_at") or cand.get("updated_at")
        p_ts = cur.get("last_success_at") or cur.get("updated_at")
        c_ok = cand.get("runtime_state") == "healthy"
        p_ok = cur.get("runtime_state") == "healthy"
        if c_ok != p_ok:
            # Prefer the fresher observation if it happened more recently; otherwise prefer healthy
            if c_ts and p_ts and c_ts > p_ts:
                return True
            if c_ts and p_ts and p_ts > c_ts:
                return False
            return c_ok
        if c_ts and p_ts:
            return c_ts > p_ts
        return c_ts is not None

    for r in raw_rows:
        sid = str(r["source_id"] or "")
        entry = {
            "source_id": sid,
            "runtime_state": r["runtime_state"],
            "freshness_state": r["freshness_state"],
            "last_success_at": r["last_success_at"],
            "updated_at": r["updated_at"],
        }
        if sid == "native_news_recorder":
            native_news_row = entry
            continue
        if sid in _CANONICAL_SOURCE_IDS:
            if _better(entry, by_sid.get(sid)):
                by_sid[sid] = entry
        elif sid in _SOURCE_HEALTH_ALIAS:
            for target in _SOURCE_HEALTH_ALIAS[sid]:
                mapped = {**entry, "source_id": target}
                if _better(mapped, by_sid.get(target)):
                    by_sid[target] = mapped

    # Augment news sources with actual latest document_revision timestamps (native_news_recorder writes canonical source_ids here)
    doc_rows = conn.execute(
        "SELECT source_id, MAX(available_at) AS latest_at"
        " FROM intelligence.document_revision"
        " WHERE source_id = ANY(%s)"
        " GROUP BY source_id",
        (list(_CANONICAL_SOURCE_IDS),),
    ).fetchall()
    for dr in doc_rows:
        sid = str(dr["source_id"])
        latest_at = dr["latest_at"]
        if latest_at is None:
            continue
        cur = by_sid.get(sid)
        cur_ts = cur.get("last_success_at") if cur else None
        if cur is None or (cur_ts is None or latest_at > cur_ts):
            age_h = (now - latest_at).total_seconds() / 3600.0
            fresh = "current" if age_h <= 24.0 else "stale"
            rstate = "healthy" if (native_news_row is None or native_news_row.get("runtime_state") == "healthy") else str(native_news_row["runtime_state"])
            by_sid[sid] = {
                "source_id": sid,
                "runtime_state": rstate,
                "freshness_state": fresh,
                "last_success_at": latest_at,
                "updated_at": latest_at,
            }

    # Check latest intraday quote_snapshots_60s manifest for tencent live quote health
    q_man = conn.execute(
        "SELECT ready_at FROM market.dataset_manifest"
        " WHERE dataset_id='quote_snapshots_60s' AND manifest_state='READY'"
        " ORDER BY ready_at DESC NULLS LAST, manifest_version DESC LIMIT 1"
    ).fetchone()
    if q_man and q_man["ready_at"] is not None:
        q_at = q_man["ready_at"]
        cur = by_sid.get("tencent")
        cur_ts = cur.get("last_success_at") if cur else None
        if cur is None or (cur_ts is None or q_at > cur_ts):
            age_h = (now - q_at).total_seconds() / 3600.0
            by_sid["tencent"] = {
                "source_id": "tencent",
                "runtime_state": "healthy",
                "freshness_state": "current" if age_h <= 72.0 else "stale",
                "last_success_at": q_at,
                "updated_at": q_at,
            }

    # Check calendar.snapshot for eastmoney_calendar when source_health lacks a fresher record
    cal_row = conn.execute("SELECT MAX(created_at) AS latest_at FROM calendar.snapshot").fetchone()
    if cal_row and cal_row["latest_at"] is not None:
        c_at = cal_row["latest_at"]
        cur = by_sid.get("eastmoney_calendar")
        cur_ts = cur.get("last_success_at") if cur else None
        if cur is None or (cur_ts is None or c_at > cur_ts):
            age_h = (now - c_at).total_seconds() / 3600.0
            by_sid["eastmoney_calendar"] = {
                "source_id": "eastmoney_calendar",
                "runtime_state": "healthy",
                "freshness_state": "current" if age_h <= 168.0 else "stale",
                "last_success_at": c_at,
                "updated_at": c_at,
            }

    return [by_sid[s.source_id] for s in CANONICAL_MATRIX if s.source_id in by_sid]


def _hub_watermark(conn: psycopg.Connection) -> tuple:
    row = conn.execute(
        "SELECT"
        " (SELECT MAX(recorded_at) FROM intelligence.cross_source_cluster) AS cl_ts,"
        " (SELECT COUNT(*) FROM intelligence.cross_source_cluster) AS cl_n,"
        " (SELECT MAX(recorded_at) FROM intelligence.realtime_signal_adjustment) AS rt_ts,"
        " (SELECT COUNT(*) FROM intelligence.realtime_signal_adjustment) AS rt_n,"
        " (SELECT MAX(evaluated_at) FROM research.swiss_arena_season) AS ar_ts,"
        " (SELECT MAX(updated_at) FROM ingest.source_health) AS sh_ts,"
        " (SELECT COUNT(*) FROM ingest.source_health) AS sh_n,"
        " (SELECT MAX(available_at) FROM intelligence.document_revision) AS doc_ts,"
        " (SELECT COUNT(*) FROM intelligence.document_revision) AS doc_n"
    ).fetchone()
    if not row:
        return ()
    return (
        row["cl_ts"], int(row["cl_n"]),
        row["rt_ts"], int(row["rt_n"]),
        row["ar_ts"],
        row["sh_ts"], int(row["sh_n"]),
        row["doc_ts"], int(row["doc_n"]),
    )
