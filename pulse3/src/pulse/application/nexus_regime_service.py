"""Nexus market regime detection, FOMC window, adaptive voter weights & 7-voter orthogonal signals.

Extracted from ``nexus_service``; depends only on ``nexus_data_loaders``.
"""
from __future__ import annotations

import json
import math
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import polars as pl
import psycopg

from pulse import config
from pulse.adapters.lake import LakeStore
from pulse.application.nexus_data_loaders import (
    DEFAULT_SEASON_ID,
    _resolve_release,
)
from pulse.domain.arena import (
    DailyStockBarSlice,
    build_full_taxonomy_catalog,
    run_swiss_glicko_season,
    score_aaai2024_sector_hypergraph,
    score_ijcai2026_prism_vq_moe,
    score_jf2026_margin_lottery_shield,
    score_jfqa2025_micro_tug_of_war,
    score_kdd2026_ebm_interpretable,
    score_ms2025_lot_momentum,
)
from pulse.domain.benchmark import price_limit_ratio
from pulse.domain.common import db_identity as _db_identity
from pulse.domain.intelligence.quant_contagion import (
    score_etf_surge_tech_hardware,
    score_intraday_vwap_pullback_t0,
    score_quant_leader_companion_guard,
)

# ---------------------------------------------------------------------------------------------------------
# Real Macro / Market Regime / FOMC / ETF Signals (Zero Hardcoding)
# ---------------------------------------------------------------------------------------------------------
def _read_fusion_nav_gate(conn: psycopg.Connection, as_of: datetime) -> tuple[bool | None, float | None]:
    """Inspect latest READY ``fusion_forward_log`` lake snapshot for the 20d NAV curve gate state."""
    man = conn.execute(
        "SELECT content_hash FROM market.dataset_manifest"
        " WHERE dataset_id='fusion_forward_log' AND manifest_state='READY' AND (ready_at IS NULL OR ready_at <= %s)"
        " ORDER BY ready_at DESC NULLS LAST, manifest_version DESC LIMIT 1",
        (as_of,),
    ).fetchone()
    if not man:
        return None, None
    try:
        lake = LakeStore(config.load().lake_root)
        df = lake.read_snapshot_frames(man["content_hash"])
        if df is None or df.height == 0 or "log" not in df.columns:
            return None, None
        main_df = df.filter(pl.col("log") == "main")
        if main_df.height == 0:
            return None, None
        navs: list[tuple[date, float, float | None, bool | None]] = []
        for r in main_df.iter_rows(named=True):
            try:
                p = json.loads(r["payload"])
                d_val = r.get("date") or p.get("date")
                if isinstance(d_val, str):
                    d_val = date.fromisoformat(d_val[:10])
                if d_val is None or d_val > as_of.date():
                    continue
                if p.get("nav") is not None:
                    gw = float(p["gate_w"]) if p.get("gate_w") is not None else None
                    nba = p.get("new_buys_allowed")
                    navs.append((d_val, float(p["nav"]), gw, bool(nba) if nba is not None else None))
            except Exception:
                continue
        if not navs:
            return None, None
        navs.sort(key=lambda x: x[0])
        latest_d, latest_nav, latest_gw, latest_nba = navs[-1]
        ma20 = sum(x[1] for x in navs[-20:]) / min(20, len(navs))
        gate_triggered = (
            (latest_nba is False)
            or (latest_gw is not None and latest_gw < 1.0)
            or (len(navs) >= 20 and latest_nav < ma20)
        )
        return gate_triggered, latest_nav
    except Exception:
        return None, None


_REGIME_LOCK = threading.Lock()
_REGIME_CACHE: dict[tuple, tuple[float, dict[str, Any]]] = {}
_REGIME_TTL = 120.0


def _detect_real_market_regime(conn: psycopg.Connection, as_of: datetime) -> dict[str, Any]:
    """Compute live market regime from ``market.bar_projection`` MA20 breadth, limit-ups, amount ratio & Fusion gate."""
    max_td_row = conn.execute(
        "SELECT MAX(trade_date) AS td, COUNT(*) AS n_recent FROM market.bar_projection"
        " WHERE timeframe='1d' AND trade_date BETWEEN %s AND %s AND available_at <= %s",
        (as_of.date() - timedelta(days=7), as_of.date(), as_of),
    ).fetchone()
    until_d = max_td_row["td"] if (max_td_row and max_td_row["td"]) else None
    if until_d is None:
        max_any = conn.execute(
            "SELECT MAX(trade_date) AS td FROM market.bar_projection"
            " WHERE timeframe='1d' AND trade_date <= %s AND available_at <= %s",
            (as_of.date(), as_of),
        ).fetchone()
        until_d = max_any["td"] if (max_any and max_any["td"]) else as_of.date()

    f_man = conn.execute(
        "SELECT manifest_version FROM market.dataset_manifest"
        " WHERE dataset_id='fusion_forward_log' AND manifest_state='READY' AND (ready_at IS NULL OR ready_at <= %s)"
        " ORDER BY ready_at DESC NULLS LAST, manifest_version DESC LIMIT 1",
        (as_of,),
    ).fetchone()
    ckey = (
        _db_identity(conn),
        until_d,
        int(max_td_row["n_recent"]) if max_td_row else 0,
        f_man["manifest_version"] if f_man else None,
        as_of.isoformat()[:19],
    )
    now_m = time.monotonic()
    with _REGIME_LOCK:
        hit = _REGIME_CACHE.get(ckey)
        if hit is not None and now_m - hit[0] <= _REGIME_TTL:
            return dict(hit[1])

    since_d = until_d - timedelta(days=48)

    # Single-pass scan over the ~32 recent trading sessions for both MA20/limit-ups AND daily market turnover
    rows_all = conn.execute(
        "WITH inst_st AS ("
        "   SELECT DISTINCT ON (instrument_id) instrument_id, board_code, is_risk_warning"
        "   FROM core.instrument_state WHERE available_at <= %s"
        "   ORDER BY instrument_id, effective_from DESC, state_version DESC"
        "),"
        " b_dedup AS ("
        "   SELECT DISTINCT ON (instrument_id, trade_date)"
        "          instrument_id, trade_date, close_price_raw::float8 AS c,"
        "          COALESCE(turnover_amount_cny::float8, close_price_raw::float8 * COALESCE(volume_shares, 0)::float8) AS amt"
        "   FROM market.bar_projection"
        "   WHERE timeframe='1d' AND trade_date BETWEEN %s AND %s AND available_at <= %s"
        "     AND close_price_raw IS NOT NULL AND close_price_raw > 0"
        "   ORDER BY instrument_id, trade_date, available_at DESC"
        "),"
        " win AS ("
        "   SELECT b.instrument_id, b.trade_date, b.c, b.amt,"
        "          LAG(b.c) OVER (PARTITION BY b.instrument_id ORDER BY b.trade_date) AS prev_c,"
        "          AVG(b.c) OVER (PARTITION BY b.instrument_id ORDER BY b.trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma20,"
        "          COUNT(*) OVER (PARTITION BY b.instrument_id ORDER BY b.trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS cnt"
        "   FROM b_dedup b"
        "),"
        " daily_amt AS ("
        "   SELECT trade_date, SUM(amt) AS tot_amt FROM b_dedup GROUP BY trade_date ORDER BY trade_date DESC LIMIT 22"
        "),"
        " max_d AS (SELECT MAX(trade_date) AS d FROM daily_amt)"
        " SELECT 'bar' AS rec_kind, w.instrument_id, w.trade_date, w.c, w.prev_c, w.ma20, w.cnt,"
        "        COALESCE(s.board_code, 'main') AS board_code, COALESCE(s.is_risk_warning, false) AS is_rw, NULL::float8 AS tot_amt"
        " FROM win w JOIN max_d m ON w.trade_date = m.d"
        " LEFT JOIN inst_st s ON s.instrument_id = w.instrument_id"
        " UNION ALL"
        " SELECT 'amt' AS rec_kind, NULL::uuid, trade_date, NULL::float8, NULL::float8, NULL::float8, NULL::bigint,"
        "        NULL::text, NULL::boolean, tot_amt"
        " FROM daily_amt",
        (as_of, since_d, until_d, as_of),
    ).fetchall()

    bars = [r for r in rows_all if r["rec_kind"] == "bar"]
    amt_rows = sorted([r for r in rows_all if r["rec_kind"] == "amt"], key=lambda r: r["trade_date"], reverse=True)

    fusion_gate, fusion_nav = _read_fusion_nav_gate(conn, as_of)

    if not bars:
        res = {
            "code": "range_chop",
            "label": "等待市场日线投影完善",
            "curve_gate_active": bool(fusion_gate),
            "recommended_exposure_pct": "50%",
            "summary": "当前时点尚无足够日线截面样本，维持中性半仓观察与严格止损。",
            "breadth_ma20_pct": None,
            "limit_up_count": None,
            "amount_ratio": None,
            "etf_surge_active": False,
        }
        with _REGIME_LOCK:
            if len(_REGIME_CACHE) > 32:
                _REGIME_CACHE.clear()
            _REGIME_CACHE[ckey] = (now_m, res)
        return dict(res)

    latest_d = bars[0]["trade_date"]
    ma_eligible = [r for r in bars if int(r["cnt"]) >= 5] or bars
    above_ma20 = sum(1 for r in ma_eligible if float(r["c"]) >= float(r["ma20"]))
    breadth_ma20_pct = round(100.0 * above_ma20 / max(1, len(ma_eligible)), 1)

    limit_up_count = 0
    for r in bars:
        pc = r["prev_c"]
        if pc is None or pc <= 0:
            continue
        lim_r = float(price_limit_ratio(r["board_code"], latest_d, is_risk_warning=bool(r["is_rw"])))
        up_px = round(float(pc) * (1.0 + lim_r), 2)
        if float(r["c"]) >= up_px - 0.01:
            limit_up_count += 1

    amount_ratio: float | None = None
    if len(amt_rows) >= 3:
        latest_amt = float(amt_rows[0]["tot_amt"] or 0.0)
        hist_amts = sorted(float(r["tot_amt"] or 0.0) for r in amt_rows[1:] if (r["tot_amt"] or 0) > 0)
        if hist_amts and latest_amt > 0:
            med_amt = hist_amts[len(hist_amts) // 2]
            if med_amt > 0:
                amount_ratio = round(latest_amt / med_amt, 2)

    etf_surge_active = bool(amount_ratio is not None and amount_ratio >= 1.80)
    try:
        from pulse.adapters.lake import LakeStore
        from pulse.application import live_screener_service as _LS

        lake_root = config.load().lake_root
        if lake_root.exists():
            ep = _LS.get_etf_hardware_pulse(conn, LakeStore(lake_root))
            if ep.get("volume_ratio") is not None:
                # Only treat genuine non-chase broad-ETF volume surges as positive ETF surge signals
                # (empirical 3y PIT backtest: high_level_chase_risk averages -3.7% over 5d).
                etf_surge_active = ep.get("signal_code") in (
                    "panic_support_surge",
                    "low_base_breakout",
                    "elevated_surge_mixed",
                )
    except Exception:
        pass
    curve_gate_active = bool(fusion_gate) or (breadth_ma20_pct < 28.0)

    if curve_gate_active or breadth_ma20_pct < 32.0:
        code = "defensive_bear"
        label = "防御防守体制 · 净值闸门收紧" if fusion_gate else "弱势防御体制 · 宽度跌破警戒线"
        exposure = "25%" if fusion_gate else "35%"
        summary = (
            f"实测站上MA20宽度 {breadth_ma20_pct:.1f}%、涨停 {limit_up_count} 家"
            f"{f'、20日净值均线闸门触发(NAV={fusion_nav:.3f})' if fusion_gate and fusion_nav else ''}，"
            "收紧敞口并优先启用下尾防线与抗跌策略。"
        )
    elif breadth_ma20_pct >= 62.0 and (amount_ratio is None or amount_ratio >= 1.15):
        code = "bull_mainline"
        label = "主升进攻体制 · 宽基放量共振"
        exposure = "85%"
        summary = (
            f"实测站上MA20宽度 {breadth_ma20_pct:.1f}%、涨停 {limit_up_count} 家"
            f"{f'、全市场量比 {amount_ratio:.2f}x' if amount_ratio is not None else ''}，"
            "趋势与成交量共振，多策略加权偏向动量龙头与板块超边溢出。"
        )
    elif breadth_ma20_pct >= 45.0:
        code = "structural_rotation"
        label = "结构性主线轮动 · 20日净值均线护航"
        exposure = "75%"
        summary = (
            f"实测站上MA20宽度 {breadth_ma20_pct:.1f}%、涨停 {limit_up_count} 家"
            f"{f'、量比 {amount_ratio:.2f}x' if amount_ratio is not None else ''}，"
            "基于GIPS-AShare-2026统一基准与瑞士轮冠军簇正交合成，优选高胜率轮动主线。"
        )
    else:
        code = "range_chop"
        label = "震荡分化轮动 · 控仓网格降本"
        exposure = "55%"
        summary = (
            f"实测站上MA20宽度 {breadth_ma20_pct:.1f}%、涨停 {limit_up_count} 家，"
            "结构分化期控制追高仓位，强化日内正倒T与网格低吸降本。"
        )

    res = {
        "code": code,
        "label": label,
        "curve_gate_active": curve_gate_active,
        "recommended_exposure_pct": exposure,
        "summary": summary,
        "breadth_ma20_pct": breadth_ma20_pct,
        "limit_up_count": limit_up_count,
        "amount_ratio": amount_ratio,
        "etf_surge_active": etf_surge_active,
    }
    with _REGIME_LOCK:
        if len(_REGIME_CACHE) > 32:
            _REGIME_CACHE.clear()
        _REGIME_CACHE[ckey] = (now_m, res)
    return dict(res)


def _check_fomc_window(conn: psycopg.Connection, as_of: datetime) -> bool:
    """Detect whether ±2 days around ``as_of`` falls inside an FOMC / Fed rate decision window."""
    d_lo = as_of.date() - timedelta(days=2)
    d_hi = as_of.date() + timedelta(days=2)
    cal_hit = conn.execute(
        "SELECT 1 FROM calendar.event_revision"
        " WHERE available_at <= %s"
        "   AND COALESCE((scheduled_at AT TIME ZONE 'Asia/Shanghai')::date, scheduled_date) BETWEEN %s AND %s"
        "   AND status <> 'cancelled'"
        "   AND (name ILIKE '%%FOMC%%' OR name ILIKE '%%美联储%%' OR name ILIKE '%%议息%%' OR name ILIKE '%%Federal Reserve%%')"
        " LIMIT 1",
        (as_of, d_lo, d_hi),
    ).fetchone()
    if cal_hit:
        return True
    news_hit = conn.execute(
        "SELECT 1 FROM intelligence.cross_source_cluster"
        " WHERE available_at BETWEEN %s AND %s"
        "   AND (headline ILIKE '%%FOMC%%' OR headline ILIKE '%%美联储议息%%' OR headline ILIKE '%%美联储利率决议%%')"
        " LIMIT 1",
        (as_of - timedelta(days=2), as_of),
    ).fetchone()
    return bool(news_hit)


# ---------------------------------------------------------------------------------------------------------
# Arena & Independent Multi-Horizon Weight Loading (Horizon-Specific Empirical Return Weights -> Arena Fallback)
# ---------------------------------------------------------------------------------------------------------
_TRACK_AFFINITY: dict[str, dict[str, float]] = {
    "composite": {
        "fusion_static40_safe": 1.00,
        "paper_jf2026_margin_lottery_shield": 0.90,
        "paper_kdd2026_ebm_interpretable": 0.88,
        "paper_jfqa2025_micro_tug_of_war": 0.85,
        "paper_ms2025_lot_momentum": 0.82,
        "paper_aaai2024_sector_hypergraph": 0.82,
        "paper_ijcai2026_prism_vq_moe": 0.82,
        "quant_leader_companion_guard": 0.92,
        "etf_surge_tech_hardware": 0.86,
        "intraday_vwap_pullback_t0": 0.78,
        "adaptive_playbook_champion": 0.92,
    },
    "short": {
        "quant_leader_companion_guard": 1.25,
        "paper_jfqa2025_micro_tug_of_war": 1.20,
        "intraday_vwap_pullback_t0": 1.15,
        "paper_aaai2024_sector_hypergraph": 1.12,
        "etf_surge_tech_hardware": 1.05,
        "adaptive_playbook_champion": 1.00,
        "fusion_static40_safe": 0.90,
        "paper_kdd2026_ebm_interpretable": 0.72,
        "paper_ms2025_lot_momentum": 0.58,
        "paper_jf2026_margin_lottery_shield": 0.50,
        "paper_ijcai2026_prism_vq_moe": 0.45,
    },
    "swing": {
        "etf_surge_tech_hardware": 1.22,
        "paper_ms2025_lot_momentum": 1.18,
        "paper_jf2026_margin_lottery_shield": 1.05,
        "adaptive_playbook_champion": 1.04,
        "paper_kdd2026_ebm_interpretable": 0.98,
        "paper_aaai2024_sector_hypergraph": 0.95,
        "fusion_static40_safe": 0.92,
        "quant_leader_companion_guard": 0.85,
        "paper_ijcai2026_prism_vq_moe": 0.78,
        "intraday_vwap_pullback_t0": 0.65,
        "paper_jfqa2025_micro_tug_of_war": 0.58,
    },
    "long": {
        "paper_ijcai2026_prism_vq_moe": 1.28,
        "paper_jf2026_margin_lottery_shield": 1.25,
        "adaptive_playbook_champion": 1.12,
        "paper_kdd2026_ebm_interpretable": 1.08,
        "fusion_static40_safe": 0.95,
        "paper_ms2025_lot_momentum": 0.72,
        "etf_surge_tech_hardware": 0.70,
        "quant_leader_companion_guard": 0.55,
        "paper_aaai2024_sector_hypergraph": 0.42,
        "paper_jfqa2025_micro_tug_of_war": 0.35,
        "intraday_vwap_pullback_t0": 0.35,
    },
}

_VOTER_TO_CATALOG_CODE = {
    "fusion_static40_safe": "fusion_static40_safe",
    "paper_jf2026_margin_lottery_shield": "paper_icml2025_alphaqcm_tail",
    "paper_kdd2026_ebm_interpretable": "paper_kdd2026_alphaeval_rre",
    "paper_ms2025_lot_momentum": "paper_ms2025_lot_momentum",
    "paper_jfqa2025_micro_tug_of_war": "paper_jfqa2025_micro_tug_of_war",
    "paper_aaai2024_sector_hypergraph": "paper_aaai2024_sector_hypergraph",
    "paper_ijcai2026_prism_vq_moe": "paper_ijcai2026_prism_vq_moe",
    "quant_leader_companion_guard": "quant_leader_companion_guard",
    "etf_surge_tech_hardware": "etf_surge_tech_hardware",
    "intraday_vwap_pullback_t0": "intraday_vwap_pullback_t0",
    "adaptive_playbook_champion": "pb:low_volatility",
}

_VOTER_DISPLAY_NAMES = {
    "fusion_static40_safe": "多因子稳健融合主策略",
    "paper_jf2026_margin_lottery_shield": "散户杠杆防雷低波策略",
    "paper_kdd2026_ebm_interpretable": "四维透明能量打分策略",
    "paper_ms2025_lot_momentum": "一手门槛机构动量策略",
    "paper_jfqa2025_micro_tug_of_war": "隔夜日内拔河避雷策略",
    "paper_aaai2024_sector_hypergraph": "强势板块龙头溢出策略",
    "paper_ijcai2026_prism_vq_moe": "大盘攻守自动切换策略",
    "quant_leader_companion_guard": "反量化龙头伴生防带崩战法",
    "etf_surge_tech_hardware": "宽基放量×科技硬件轮动战法",
    "intraday_vwap_pullback_t0": "盘中分时回踩承接做T战法",
    "adaptive_playbook_champion": "52战法进化晋级冠军（动态替补）",
}

_VOTER_EXPLAIN_CN = {
    "fusion_static40_safe": "综合动量、换手、回撤控制与流动性，筛选走势稳健且不追高爆雷的核心底仓标的。",
    "paper_jf2026_margin_lottery_shield": "避开高换手搏傻与杠杆踩踏股，优选筹码扎实、波动温和的抗跌优质票。",
    "paper_kdd2026_ebm_interpretable": "从趋势强弱、筹码稳固、买卖顺畅、量价健康四个通俗维度综合拆解打分。",
    "paper_ms2025_lot_momentum": "捕捉高价/高一手门槛带来散户拥挤度低、由机构稳步推升的中期趋势动量。",
    "paper_jfqa2025_micro_tug_of_war": "对比隔夜跳空与日内承接力度，剔除高开低走诱多票，选出日内越走越强的标的。",
    "paper_aaai2024_sector_hypergraph": "识别同板块领涨龙头向低位中军的资金溢出，顺着主线板块买核心不买杂毛。",
    "paper_ijcai2026_prism_vq_moe": "随大盘牛熊震荡状态自动切换进攻与防守选股侧重，适应当前市场节奏。",
    "quant_leader_companion_guard": "追踪龙头与跟风伴生股的量化条件单联动，龙头转弱自动扣分防被带崩。",
    "etf_surge_tech_hardware": "结合宽基指数基金放量增量信号，重点挖掘科技硬件及上游核心景气环节。",
    "intraday_vwap_pullback_t0": "评估收盘承接位置与量价弹性，优选适合低吸承接和滚动做T降低成本的标的。",
    "adaptive_playbook_champion": "由每日三周期进化诊断从52套经典战法中自动挑出当下最适配、低相关的胜出战法热晋级参与选股（防御行情优先低波防守与冰点反抽，强势行情优先海龟趋势）。",
}

# Deterministic market-regime adaptive multipliers: automatically tilt strategy weights to match current A-share regime.
_REGIME_VOTER_MULTIPLIER: dict[str, dict[str, float]] = {
    "bull_mainline": {
        "fusion_static40_safe": 1.00,
        "paper_aaai2024_sector_hypergraph": 1.28,
        "etf_surge_tech_hardware": 1.26,
        "paper_ms2025_lot_momentum": 1.22,
        "paper_jfqa2025_micro_tug_of_war": 1.15,
        "quant_leader_companion_guard": 1.12,
        "adaptive_playbook_champion": 1.10,
        "intraday_vwap_pullback_t0": 1.05,
        "paper_kdd2026_ebm_interpretable": 1.00,
        "paper_ijcai2026_prism_vq_moe": 0.95,
        "paper_jf2026_margin_lottery_shield": 0.85,
    },
    "structural_rotation": {
        "fusion_static40_safe": 1.05,
        "etf_surge_tech_hardware": 1.20,
        "paper_aaai2024_sector_hypergraph": 1.18,
        "paper_ijcai2026_prism_vq_moe": 1.16,
        "quant_leader_companion_guard": 1.14,
        "adaptive_playbook_champion": 1.12,
        "paper_kdd2026_ebm_interpretable": 1.10,
        "intraday_vwap_pullback_t0": 1.08,
        "paper_ms2025_lot_momentum": 1.02,
        "paper_jfqa2025_micro_tug_of_war": 1.00,
        "paper_jf2026_margin_lottery_shield": 1.00,
    },
    "range_chop": {
        "paper_jf2026_margin_lottery_shield": 1.24,
        "quant_leader_companion_guard": 1.20,
        "adaptive_playbook_champion": 1.18,
        "paper_kdd2026_ebm_interpretable": 1.18,
        "intraday_vwap_pullback_t0": 1.18,
        "paper_ijcai2026_prism_vq_moe": 1.15,
        "fusion_static40_safe": 1.10,
        "paper_jfqa2025_micro_tug_of_war": 1.05,
        "etf_surge_tech_hardware": 0.92,
        "paper_ms2025_lot_momentum": 0.85,
        "paper_aaai2024_sector_hypergraph": 0.85,
    },
    "defensive_bear": {
        "paper_jf2026_margin_lottery_shield": 1.40,
        "adaptive_playbook_champion": 1.35,
        "quant_leader_companion_guard": 1.32,
        "fusion_static40_safe": 1.25,
        "paper_kdd2026_ebm_interpretable": 1.22,
        "paper_ijcai2026_prism_vq_moe": 1.15,
        "intraday_vwap_pullback_t0": 0.95,
        "paper_jfqa2025_micro_tug_of_war": 0.80,
        "etf_surge_tech_hardware": 0.75,
        "paper_ms2025_lot_momentum": 0.72,
        "paper_aaai2024_sector_hypergraph": 0.68,
    },
}


def _load_arena_voter_weights(
    conn: psycopg.Connection,
    horizon_track: str,
    *,
    market_regime_code: str | None = None,
    curve_gate_active: bool = False,
) -> tuple[dict[str, float], str]:
    """Load horizon-specific empirical return weights first (separate for short/swing/long/composite),
    falling back seamlessly to PG Swiss-Glicko2 Arena ratings when the evolution file is absent."""
    eff_regime = "defensive_bear" if curve_gate_active else (market_regime_code or "")
    reg_mults = _REGIME_VOTER_MULTIPLIER.get(eff_regime, {})

    # 1. Preferred: Independent Short (5d) / Swing (15d) / Long (40d) empirical return weights!
    try:
        from pulse.application import strategy_evolution_engine as SEE

        diag = SEE.load_evolution_diagnosis(config.load().lake_root)
        h_map = (diag or {}).get("horizon_voter_weights") or {}
        raw_hw = h_map.get(horizon_track)
        if isinstance(raw_hw, dict) and any(float(v or 0.0) > 0 for v in raw_hw.values()):
            diag_regime = str((diag or {}).get("market_regime_code") or "")
            out_hw: dict[str, float] = {}
            for vid in _VOTER_TO_CATALOG_CODE:
                w = float(raw_hw.get(vid, 0.0) or 0.0)
                if vid == "adaptive_playbook_champion" and w <= 0:
                    # Allocate 10% dynamic share to the evolution-promoted classic playbook champion
                    w = 0.10 * (reg_mults.get(vid, 1.0) if eff_regime and reg_mults else 1.0)
                if w <= 0:
                    continue
                # If caller requested a different live regime than diagnosis snapshot, apply mild adaptation
                if eff_regime and reg_mults and eff_regime != diag_regime:
                    w *= 0.5 + 0.5 * reg_mults.get(vid, 1.0)
                out_hw[vid] = round(w, 6)
            if out_hw:
                tot_w = sum(out_hw.values()) or 1.0
                out_hw = {k: round(v / tot_w, 6) for k, v in out_hw.items()}
                src = f"pg:horizon_empirical:{horizon_track}"
                if eff_regime:
                    src = f"{src}|regime:{eff_regime}"
                return out_hw, src
    except Exception:
        pass

    # 2. Fallback: PG Swiss-Glicko2 Arena ratings adapted by horizon affinity & market regime
    season_row = conn.execute(
        "SELECT season_id, evaluation_basis FROM research.swiss_arena_season"
        " ORDER BY CASE WHEN season_id=%s THEN 0 ELSE 1 END, evaluated_at DESC LIMIT 1",
        (DEFAULT_SEASON_ID,),
    ).fetchone()

    rating_map: dict[str, tuple[float, float, str, bool]] = {}  # code -> (raw_weight, conservative_score, lifecycle_tier, is_champion)
    source_tag = "in_memory_prior_unseeded"

    if season_row:
        r_rows = conn.execute(
            "SELECT strategy_code, ensemble_weight, ram_floor_weight, conservative_score, lifecycle_tier, is_cluster_champion"
            " FROM research.swiss_arena_rating WHERE season_id=%s",
            (season_row["season_id"],),
        ).fetchall()
        if r_rows:
            for r in r_rows:
                w = float(r["ensemble_weight"] or 0.0) + float(r["ram_floor_weight"] or 0.0)
                cs = float(r["conservative_score"] or 1500.0)
                tier = str(r.get("lifecycle_tier") or "promoted_active")
                is_ch = bool(r.get("is_cluster_champion"))
                rating_map[r["strategy_code"]] = (w, cs, tier, is_ch)
            source_tag = f"pg:{season_row['season_id']}:{season_row.get('evaluation_basis') or 'unknown'}"

    if not rating_map:
        season = run_swiss_glicko_season(build_full_taxonomy_catalog(), rounds=5, season_id=DEFAULT_SEASON_ID)
        for st in season["strategies"]:
            w = float(st["ensemble_weight"] or 0.0) + float(st["ram_floor_weight"] or 0.0)
            cs = float(st["conservative_score"] or 1500.0)
            tier = str(st.get("lifecycle_tier") or "promoted_active")
            is_ch = bool(st.get("is_cluster_champion"))
            rating_map[st["strategy_code"]] = (w, cs, tier, is_ch)

    avg_pos_w = sum(w for w, _, _, _ in rating_map.values() if w > 0) / max(1, sum(1 for w, _, _, _ in rating_map.values() if w > 0))
    aff_map = _TRACK_AFFINITY.get(horizon_track, _TRACK_AFFINITY["composite"])
    if eff_regime and reg_mults:
        source_tag = f"{source_tag}|regime:{eff_regime}"

    out_weights: dict[str, float] = {}
    for voter_id, cat_code in _VOTER_TO_CATALOG_CODE.items():
        w_arena, cs, tier, is_ch = rating_map.get(cat_code, (0.0, 1500.0, "promoted_active", False))
        aff = aff_map.get(voter_id, 0.5)
        reg_m = reg_mults.get(voter_id, 1.0)
        if tier == "retired":
            base_w = 0.0
        elif w_arena > 0:
            base_w = w_arena
        elif tier in ("champion_active", "promoted_active") or is_ch:
            glicko_scale = max(0.32, min(0.88, (cs - 1200.0) / 350.0))
            base_w = max(0.06, avg_pos_w * glicko_scale)
        else:
            base_w = max(0.04, avg_pos_w * 0.30) if cs >= 1350.0 else 0.0
        if base_w > 0:
            out_weights[voter_id] = round(base_w * aff * reg_m, 6)

    return out_weights, source_tag


def get_regime_adaptation_breakdown(conn: psycopg.Connection, *, horizon_track: str = "composite") -> dict[str, Any]:
    """Return transparent breakdown of how live market regime adapts multi-horizon voter weights."""
    rel = _resolve_release(conn, None)
    as_of = rel["decision_as_of"] if rel else datetime.now(timezone.utc)
    regime = _detect_real_market_regime(conn, as_of)
    base_w, base_src = _load_arena_voter_weights(conn, horizon_track, market_regime_code=None, curve_gate_active=False)
    adapted_w, adapted_src = _load_arena_voter_weights(
        conn, horizon_track, market_regime_code=regime["code"], curve_gate_active=bool(regime["curve_gate_active"])
    )
    eff_regime = "defensive_bear" if regime["curve_gate_active"] else regime["code"]
    mults = _REGIME_VOTER_MULTIPLIER.get(eff_regime, {})
    tot_base = sum(base_w.values()) or 1.0
    tot_adp = sum(adapted_w.values()) or 1.0

    rows = []
    for vid in _VOTER_TO_CATALOG_CODE:
        bw = base_w.get(vid, 0.0)
        aw = adapted_w.get(vid, 0.0)
        m = mults.get(vid, 1.0)
        direction = "boosted" if m > 1.03 else ("dampened" if m < 0.97 else "neutral")
        rows.append({
            "voter_id": vid,
            "display_name": _VOTER_DISPLAY_NAMES.get(vid, vid),
            "base_share_pct": f"{(bw / tot_base) * 100.0:.1f}",
            "regime_multiplier": f"{m:.2f}",
            "adapted_share_pct": f"{(aw / tot_adp) * 100.0:.1f}",
            "direction": direction,
        })
    rows.sort(key=lambda x: -float(x["adapted_share_pct"]))
    return {
        "effective_regime_code": eff_regime,
        "regime_label": regime["label"],
        "curve_gate_active": bool(regime["curve_gate_active"]),
        "recommended_exposure_pct": regime["recommended_exposure_pct"],
        "weight_source": adapted_src if adapted_w else base_src,
        "voters": rows,
    }


def _active_promoted_playbook_code(market_regime_code: str) -> str:
    """Resolve the evolution-promoted classic playbook champion for live voting (regime-guarded)."""
    try:
        from pulse.application import strategy_evolution_engine as SEE

        diag = SEE.load_evolution_diagnosis(config.load().lake_root)
        horizons = (diag or {}).get("horizons") or {}
        # In defensive_bear, guard against chase-limit-up playbooks (Vault empirical card: chase limit-up loses)
        # and prefer proven defensive / oversold / low-volatility champions from top_substitutes.
        defensive_preferred = ("pb:low_volatility", "pb:ice_point_reflex", "pb:ma20_pullback", "pb:turtle_55")
        cands: list[str] = []
        for hk in ("swing", "short", "long"):
            for sub in (horizons.get(hk) or {}).get("top_substitutes") or []:
                sc = str(sub.get("strategy_code") or sub.get("code") or "")
                if sc and sc not in cands:
                    cands.append(sc)
        if market_regime_code == "defensive_bear":
            for pref in defensive_preferred:
                if pref in cands:
                    return pref
            return "pb:low_volatility"
        for sc in cands:
            if sc in ("pb:low_volatility", "pb:turtle_55", "pb:ice_point_reflex", "pb:ma20_pullback"):
                return sc
    except Exception:
        pass
    return "pb:low_volatility" if market_regime_code == "defensive_bear" else "pb:turtle_55"


def _score_adaptive_playbook_champion(
    slices: list[DailyStockBarSlice],
    *,
    market_regime_code: str,
) -> dict[str, float]:
    """Execute the daily evolution-promoted classic playbook as a live PIT cross-sectional voter [0..1]."""
    pb_code = _active_promoted_playbook_code(market_regime_code)
    raw: dict[str, float] = {}
    for sl in slices:
        cs = sl.closes
        hs = sl.highs
        ls = sl.lows
        vs = sl.volumes
        n = len(cs)
        if n < 20 or cs[-1] <= 0:
            continue
        c_last = cs[-1]
        if pb_code == "pb:low_volatility":
            # Low 20-day return volatility + shallow drawdown from 20d high + gentle positive slope
            rets = [(cs[i] / cs[i - 1] - 1.0) for i in range(n - 19, n) if cs[i - 1] > 0]
            if len(rets) < 10:
                continue
            mean_r = sum(rets) / len(rets)
            vol = math.sqrt(sum((r - mean_r) ** 2 for r in rets) / len(rets))
            hi20 = max(hs[-20:])
            dd20 = (c_last / hi20 - 1.0) if hi20 > 0 else -0.1
            ret20 = (c_last / cs[-20] - 1.0) if cs[-20] > 0 else 0.0
            raw[sl.instrument_id] = (-vol * 18.0) + (dd20 * 3.5) + max(-0.12, min(0.12, ret20)) * 2.0
        elif pb_code == "pb:turtle_55":
            # 55-day Donchian channel strength with controlled 5-day extension
            win = min(55, n)
            hi55 = max(hs[-win:])
            lo55 = min(ls[-win:])
            pos = ((c_last - lo55) / (hi55 - lo55)) if hi55 > lo55 else 0.5
            ret5 = (c_last / cs[-6] - 1.0) if n >= 6 and cs[-6] > 0 else 0.0
            raw[sl.instrument_id] = pos * 2.5 - max(0.0, ret5 - 0.12) * 4.0
        elif pb_code == "pb:ice_point_reflex":
            # Oversold 5-day pullback with intraday lower-shadow stabilization
            ret5 = (c_last / cs[-6] - 1.0) if n >= 6 and cs[-6] > 0 else 0.0
            rng = hs[-1] - ls[-1]
            lower_wick = ((min(sl.opens[-1], c_last) - ls[-1]) / rng) if rng > 0 else 0.0
            raw[sl.instrument_id] = (-ret5 * 4.0) + lower_wick * 1.5
        else:
            # pb:ma20_pullback: close near rising MA20 with contracting pullback volume
            ma20 = sum(cs[-20:]) / 20.0
            ma20_prev = sum(cs[-25:-5]) / 20.0 if n >= 25 else ma20
            slope = ((ma20 / ma20_prev) - 1.0) if ma20_prev > 0 else 0.0
            dist = abs(c_last / ma20 - 1.0) if ma20 > 0 else 0.1
            v5 = sum(vs[-5:]) / 5.0
            v20 = sum(vs[-20:]) / 20.0
            v_shrink = max(-1.0, min(1.0, 1.0 - (v5 / v20))) if v20 > 0 else 0.0
            raw[sl.instrument_id] = slope * 8.0 - dist * 6.0 + v_shrink * 0.6

    if not raw:
        return {}
    ordered = sorted(raw.items(), key=lambda kv: (kv[1], kv[0]))
    denom = max(1, len(ordered) - 1)
    return {iid: round(idx / denom, 6) for idx, (iid, _) in enumerate(ordered)}


def _compute_7_voter_signals(
    slices: list[DailyStockBarSlice],
    baseline_pct: dict[str, float],
    *,
    market_regime_code: str,
) -> dict[str, dict[str, float]]:
    """Compute all 11 orthogonal quantitative voter signals (10 core + 1 evolution-promoted classic champion)."""
    s_shd = score_jf2026_margin_lottery_shield(slices)
    s_mom = score_ms2025_lot_momentum(slices)
    s_tow = score_jfqa2025_micro_tug_of_war(slices)
    s_sec = score_aaai2024_sector_hypergraph(slices)
    return {
        "fusion_static40_safe": baseline_pct,
        "paper_jf2026_margin_lottery_shield": s_shd,
        "paper_kdd2026_ebm_interpretable": score_kdd2026_ebm_interpretable(slices),
        "paper_ms2025_lot_momentum": s_mom,
        "paper_jfqa2025_micro_tug_of_war": s_tow,
        "paper_aaai2024_sector_hypergraph": s_sec,
        "paper_ijcai2026_prism_vq_moe": score_ijcai2026_prism_vq_moe(
            slices,
            market_regime=market_regime_code,
            precomputed=(s_mom, s_tow, s_sec, s_shd),
        ),
        "quant_leader_companion_guard": score_quant_leader_companion_guard(slices),
        "etf_surge_tech_hardware": score_etf_surge_tech_hardware(slices),
        "intraday_vwap_pullback_t0": score_intraday_vwap_pullback_t0(slices),
        "adaptive_playbook_champion": _score_adaptive_playbook_champion(slices, market_regime_code=market_regime_code),
    }


_compute_10_voter_signals = _compute_7_voter_signals


def _slice_atr14(sl: DailyStockBarSlice | None) -> float | None:
    if sl is None or len(sl.closes) < 5:
        return None
    n = len(sl.closes)
    start = max(1, n - 14)
    trs = [
        max(sl.highs[i] - sl.lows[i], abs(sl.highs[i] - sl.closes[i - 1]), abs(sl.lows[i] - sl.closes[i - 1]))
        for i in range(start, n)
    ]
    if not trs:
        return sl.closes[-1] * 0.025
    atr = sum(trs) / len(trs)
    return atr if atr > 0 else sl.closes[-1] * 0.025
