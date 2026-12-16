"""Nexus Stock Pro Workbench service (TV-26 ratings, VPVR, Intraday-T, Grid, LHB personas, Guba 4-session).

Extracted from ``nexus_service``; depends only on ``nexus_data_loaders``.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from pulse import config, contracts
from pulse.adapters.lake import LakeStore
from pulse.application.nexus_data_loaders import (
    CST,
    _load_bars_with_adjustment,
    _load_float_cap_cny,
    _load_instrument_info,
    _load_recent_fund_flow,
    _load_recent_guba_for_stock,
    _load_recent_lhb_for_stock,
    _load_stock_news_clusters,
    _merge_session_pulse_fallback,
    _resolve_release,
    _sanitize_execution_plan_enums,
)
from pulse.domain.arena import DailyStockBarSlice, compute_amihud_illiquidity
from pulse.domain.common import dec_or_none as _dec_or_none
from pulse.domain.execution.grid_and_t import build_adaptive_grid_plan, build_intraday_t_plan
from pulse.domain.intelligence.guba_four_session import analyze_four_session_resonance
from pulse.domain.intelligence.realtime_adjuster import build_realtime_news_strategy_adjustment
from pulse.domain.intelligence.seat_personas import analyze_lhb_battle, match_seat_persona
from pulse.domain.technical.tv_pro import (
    SimpleBar,
    compute_all_pivot_points,
    compute_pro_signals_and_markers,
    compute_tv_technical_rating,
    compute_vpvr_profile,
    resample_bars,
)

# ---------------------------------------------------------------------------------------------------------
# 1. Stock Pro Workbench (100% Market Coverage + PostgreSQL Cache + RAPTOR Real-Time Adjustment)
# ---------------------------------------------------------------------------------------------------------
def get_stock_pro_analysis(
    conn: psycopg.Connection,
    *,
    instrument_id: UUID,
    timeframe: str = "1d",
    adjustment_mode: str = "raw",
    release_id: UUID | None = None,
    base_sellable_shares: int = 1000,
    available_cash_cny: float = 50000.0,
    grid_mode: str = "atr_adaptive",
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return ``(NexusStockProAnalysis, release_row)``; None if instrument or release missing."""
    eff_tf = "1d" if timeframe in ("1m", "5m", "15m", "1h") else timeframe
    rel = _resolve_release(conn, release_id)
    if rel is None:
        return None, None
    info = _load_instrument_info(conn, instrument_id)
    if info is None:
        return None, rel

    rid: UUID = rel["release_id"]
    as_of: datetime = rel["decision_as_of"]
    cur_rel = _resolve_release(conn, None) if release_id is not None else rel
    is_current_release = (release_id is None) or (cur_rel is not None and cur_rel["release_id"] == rid)

    # Probe today's live intraday quote in-memory (<1ms, zero network I/O) when viewing the active release
    live_bar_q: dict[str, Any] | None = None
    live_bar_date: date | None = None
    if is_current_release and info["board_code"] != "index":
        try:
            from pulse.adapters.lake import LakeStore as _LSStore
            from pulse.application import live_screener_service as _LS

            _lake = _LSStore(config.load().lake_root)
            _board = _LS.load_latest_board(conn, _lake)
            _q = _LS._resolve_stock_qrow(_lake, _board, info["symbol"], info["board_code"], allow_network=False)
            if _q and _q.get("price") and float(_q["price"]) > 0:
                live_bar_q = _q
                _qdt = _q.get("quote_at") or _q.get("poll_at")
                if isinstance(_qdt, datetime):
                    live_bar_date = _qdt.astimezone(CST).date()
                elif _q.get("session_date"):
                    try:
                        live_bar_date = date.fromisoformat(str(_q["session_date"])[:10])
                    except ValueError:
                        live_bar_date = None
        except Exception:
            live_bar_q = None
            live_bar_date = None

    is_default_params = (
        base_sellable_shares == 1000
        and abs(available_cash_cny - 50000.0) < 0.01
        and grid_mode == "atr_adaptive"
    )
    cache_key = hashlib.sha256(f"{instrument_id}|{rid}|{eff_tf}|{adjustment_mode}".encode("utf-8")).hexdigest()

    if is_default_params:
        cached = conn.execute(
            "SELECT payload_json, computed_at FROM decision.stock_workbench_cache WHERE cache_key_hash=%s",
            (cache_key,),
        ).fetchone()
        cache_fresh = True
        if cached and is_current_release:
            lt_row = conn.execute(
                "SELECT GREATEST("
                " COALESCE((SELECT MAX(recorded_at) FROM intelligence.realtime_signal_adjustment), '1970-01-01'::timestamptz),"
                " COALESCE((SELECT MAX(recorded_at) FROM intelligence.cross_source_cluster), '1970-01-01'::timestamptz),"
                " COALESCE((SELECT MAX(available_at) FROM intelligence.funding_observation WHERE instrument_id=%s), '1970-01-01'::timestamptz),"
                " COALESCE((SELECT MAX(available_at) FROM intelligence.seat_report WHERE instrument_id=%s), '1970-01-01'::timestamptz)"
                ") AS ts",
                (instrument_id, instrument_id),
            ).fetchone()
            latest_intel_ts = lt_row["ts"] if lt_row else None
            if latest_intel_ts is not None and (cached["computed_at"] is None or cached["computed_at"] < latest_intel_ts):
                cache_fresh = False
            # Also invalidate stale cache whenever today's live intraday quote is on a newer date or moved > 0.35%
            if cache_fresh and live_bar_q is not None and isinstance(cached["payload_json"], dict):
                c_bars = cached["payload_json"].get("kline_bars") or []
                if c_bars:
                    last_c_date = str(c_bars[-1].get("date") or "")[:10]
                    last_c_px = float(c_bars[-1].get("close") or 0.0)
                    live_px = float(live_bar_q["price"])
                    if live_bar_date and last_c_date and live_bar_date.isoformat() > last_c_date:
                        cache_fresh = False
                    elif last_c_px > 0 and abs(live_px - last_c_px) / last_c_px >= 0.0035:
                        cache_fresh = False
        if (
            cached
            and cache_fresh
            and isinstance(cached["payload_json"], dict)
            and "realtime_adjustment" in cached["payload_json"]
            and "kline_bars" in cached["payload_json"]
            and len(cached["payload_json"].get("kline_bars") or []) > 0
            and "price_basis_note" in cached["payload_json"]
        ):
            payload = dict(cached["payload_json"])
            payload["cached_in_postgres"] = True
            return payload, rel

    daily_bars, raw_daily_bars, eff_adj_mode, price_basis_note, latest_turnover_cny = _load_bars_with_adjustment(
        conn,
        instrument_id,
        as_of,
        adjustment_mode,
        limit=360,
        symbol=info["symbol"],
        board_code=info["board_code"],
    )
    exec_bars = list(raw_daily_bars) if raw_daily_bars else list(daily_bars)
    daily_bars = list(daily_bars)

    # Splice TODAY's genuine live intraday bar (is_final=False) onto active-release daily & execution bars
    # so K-lines, MA/MACD/RSI/ADX/SuperTrend, VPVR, support/resistance and order plans NEVER freeze at yesterday!
    if is_current_release and live_bar_q is not None and live_bar_date is not None and daily_bars:
        l_px = float(live_bar_q["price"])
        l_op = float(live_bar_q.get("open") or l_px)
        l_hi = max(float(live_bar_q.get("high") or l_px), l_px, l_op)
        l_lo = min(float(live_bar_q.get("low") or l_px), l_px, l_op)
        l_vol = float(live_bar_q.get("volume_shares") or 0.0)
        if l_px > 0 and l_op > 0 and l_lo > 0 and l_hi >= l_lo and live_bar_date >= daily_bars[-1].d:
            live_sb = SimpleBar(d=live_bar_date, o=l_op, h=l_hi, l=l_lo, c=l_px, v=max(0.0, l_vol))
            if daily_bars[-1].d == live_bar_date:
                daily_bars[-1] = live_sb
            else:
                daily_bars.append(live_sb)
            if exec_bars:
                if exec_bars[-1].d == live_bar_date:
                    exec_bars[-1] = live_sb
                else:
                    exec_bars.append(live_sb)
            if live_bar_q.get("amount_yuan") and float(live_bar_q["amount_yuan"]) > 0:
                latest_turnover_cny = float(live_bar_q["amount_yuan"])
            if "盘中实时" not in price_basis_note:
                price_basis_note = f"{price_basis_note}；已叠加今日（{live_bar_date.isoformat()}）盘中实时未收盘K线与指标"

    # Multi-timeframe TradingView 26-Indicator Ratings (1d / 1w / 1mo / 1y)
    mtf_ratings = []
    tf_weights = {"1d": 0.40, "1w": 0.30, "1mo": 0.20, "1y": 0.10}
    w_num, w_den = 0.0, 0.0
    for tf_k in ("1d", "1w", "1mo", "1y"):
        tf_bars = resample_bars(daily_bars, tf_k)
        rt = compute_tv_technical_rating(tf_bars, tf_k)
        mtf_ratings.append(rt)
        sc_str = rt["summary"]["score"]
        if sc_str is not None:
            sc_f = float(sc_str)
            w_num += tf_weights[tf_k] * sc_f
            w_den += tf_weights[tf_k]

    mtf_res_score = (w_num / w_den) if w_den > 0 else None
    if mtf_res_score is None:
        mtf_label = "unavailable"
    elif mtf_res_score < -0.5:
        mtf_label = "strong_sell"
    elif mtf_res_score < -0.1:
        mtf_label = "sell"
    elif mtf_res_score <= 0.1:
        mtf_label = "neutral"
    elif mtf_res_score <= 0.5:
        mtf_label = "buy"
    else:
        mtf_label = "strong_buy"

    active_bars = resample_bars(daily_bars, eff_tf if eff_tf in ("1d", "1w", "1mo", "1y") else "1d")
    pivots = compute_all_pivot_points(active_bars, eff_tf if eff_tf in ("1d", "1w", "1mo", "1y") else "1d")
    vpvr = compute_vpvr_profile(daily_bars)
    pro_signals, chart_markers = compute_pro_signals_and_markers(active_bars)

    kline_bars = [
        {
            "trade_date": b.d.isoformat(),
            "open": f"{b.o:.2f}",
            "high": f"{b.h:.2f}",
            "low": f"{b.l:.2f}",
            "close": f"{b.c:.2f}",
            "volume": f"{b.v:.0f}",
        }
        for b in active_bars[-120:]
    ]

    # Real Float Cap & Turnover -> 4D Fake-Institution LHB Check
    float_cap_cny = _load_float_cap_cny(conn, instrument_id, as_of)
    lhb_date, lhb_rows = _load_recent_lhb_for_stock(conn, instrument_id, as_of)
    seat_battle = analyze_lhb_battle(
        lhb_rows,
        report_date=lhb_date,
        float_cap_cny=float_cap_cny,
        turnover_cny=latest_turnover_cny,
    )

    # Live view sees real-time breaking flashes & fresh fallback fund-flow; pinned release stays strictly PIT at as_of
    intel_cutoff = max(as_of, datetime.now(timezone.utc)) if release_id is None else as_of

    # Real Capital / Fund Flow Observations (PG funding_observation -> Sina MoneyFlow on-demand hydration)
    fund_flow = _load_recent_fund_flow(
        conn, instrument_id, intel_cutoff, symbol=info["symbol"], board_code=info["board_code"]
    )

    # Strict Stock-Filtered Cross-Verified News
    verified_clusters = _load_stock_news_clusters(
        conn, intel_cutoff, instrument_id, info["symbol"], info["display_name"], limit=40
    )
    has_neg_notice = any(c["polarity"] == "negative" and c["tier"] == "tier1_official" for c in verified_clusters)

    # 4-Session Guba Resonance & Fact-Check (with real fund_flow net_large_order_positive!)
    ret5_pct = ((daily_bars[-1].c / daily_bars[-6].c - 1.0) * 100.0) if len(daily_bars) >= 6 and daily_bars[-6].c > 0 else None
    rvol_f = float(pro_signals["rvol_20d"]) if pro_signals["rvol_20d"] is not None else None
    guba_posts, pulse_rows = _load_recent_guba_for_stock(conn, instrument_id, as_of)
    retail_res = analyze_four_session_resonance(
        guba_posts,
        price_change_5d_pct=ret5_pct,
        rvol_20d=rvol_f,
        lhasa_buyer_count=seat_battle["lhasa_buyer_count"],
        one_day_raider_count=seat_battle["one_day_raider_count"],
        has_negative_official_notice=has_neg_notice,
        net_large_order_positive=fund_flow["net_large_order_positive"],
    )
    retail_res = _merge_session_pulse_fallback(retail_res, pulse_rows)

    # All tradable CNY execution prices (intraday-T, grid, RAPTOR base, action plan, raw chart lines) stay strictly on raw tradable prices
    if eff_adj_mode == "raw":
        exec_vpvr = vpvr
        exec_pro_signals = pro_signals
    else:
        exec_vpvr = compute_vpvr_profile(exec_bars)
        exec_pro_signals, _ = compute_pro_signals_and_markers(exec_bars)

    poc_f = float(exec_vpvr["poc"]) if exec_vpvr["poc"] is not None else None
    val_f = float(exec_vpvr["val"]) if exec_vpvr["val"] is not None else None
    vah_f = float(exec_vpvr["vah"]) if exec_vpvr["vah"] is not None else None
    board_code_eff = info["board_code"] or "main"
    is_rw = bool(info["is_risk_warning"])

    t_plan = _sanitize_execution_plan_enums(
        build_intraday_t_plan(
            exec_bars,
            base_sellable_shares=base_sellable_shares,
            available_cash_cny=available_cash_cny,
            supertrend_dir=pro_signals["supertrend_dir"],
            lhasa_buyer_count=seat_battle["lhasa_buyer_count"],
            vpvr_poc=poc_f,
            board_code=board_code_eff,
            is_risk_warning=is_rw,
        )
    )
    grid_plan = _sanitize_execution_plan_enums(
        build_adaptive_grid_plan(
            exec_bars,
            mode=grid_mode,
            total_budget_cny=max(available_cash_cny, 50000.0) if base_sellable_shares > 0 else max(available_cash_cny, 10000.0),
            vpvr_val=val_f,
            vpvr_vah=vah_f,
            board_code=board_code_eff,
            is_risk_warning=is_rw,
        )
    )

    # Real-Time News RAPTOR Black-Litterman + Amihud Illiquidity + Controlled gpt-6-luna Guard
    stock_slice = DailyStockBarSlice(
        instrument_id=str(instrument_id),
        symbol=info["symbol"],
        sector_node=info.get("sector_node"),
        opens=tuple(b.o for b in exec_bars),
        highs=tuple(b.h for b in exec_bars),
        lows=tuple(b.l for b in exec_bars),
        closes=tuple(b.c for b in exec_bars),
        volumes=tuple(b.v for b in exec_bars),
    )
    amihud_val = compute_amihud_illiquidity(stock_slice)
    avg_turnover_20d: float | None = None
    if len(exec_bars) >= 5:
        turns = [b.c * b.v for b in exec_bars[-20:] if b.c > 0 and b.v > 0]
        if turns:
            avg_turnover_20d = sum(turns) / len(turns)
    elif latest_turnover_cny is not None:
        avg_turnover_20d = latest_turnover_cny

    spam_ratio_f = float(retail_res["template_spam_ratio"]) if retail_res.get("template_spam_ratio") is not None else None
    atr_f = float(exec_pro_signals["atr_14"]) if exec_pro_signals["atr_14"] is not None else None

    rt_adj = build_realtime_news_strategy_adjustment(
        symbol=info["symbol"],
        display_name=info["display_name"],
        verified_clusters=verified_clusters,
        as_of=as_of,
        instrument_id=str(instrument_id),
        sector_node=info.get("sector_node"),
        base_entry_price=exec_bars[-1].c if exec_bars else None,
        atr_14=atr_f,
        supertrend_dir=pro_signals["supertrend_dir"] if pro_signals["supertrend_dir"] != "unavailable" else "neutral",
        rvol_20d=rvol_f,
        lhasa_buyer_count=seat_battle["lhasa_buyer_count"],
        one_day_raider_count=seat_battle["one_day_raider_count"],
        template_spam_ratio=spam_ratio_f,
        amihud_illiquidity=amihud_val,
        avg_daily_turnover_cny=avg_turnover_20d,
        has_negative_official_notice=has_neg_notice,
    )
    llm_v = rt_adj["llm_view"]
    llm_sum = llm_v["summary"]
    rt_exec = rt_adj["execution_plan"]
    realtime_adjustment = {
        "tilt_bps": f"{float(rt_adj['tilt_bps']):.1f}",
        "action_directive": rt_adj["action_directive"],
        "liquidity_filter_triggered": bool(rt_adj["liquidity_filter_triggered"]),
        "risk_veto_reasons": list(rt_adj["risk_veto_reasons"]),
        "llm_model_used": rt_adj["llm_model_used"],
        "llm_status": str(rt_adj["llm_status"]),
        "guard_message": str(llm_v["guard_message"]),
        "bull_points": list(llm_sum["bull_points"]),
        "bear_points": list(llm_sum["bear_points"]),
        "holding_plan": str(rt_exec["holding_plan"]),
    }

    # Synthesize Unified Action Plan & Chart Lines reflecting RAPTOR + Fund Flow + Microstructure
    risk_vetoes: list[str] = []
    if info["is_risk_warning"]:
        risk_vetoes.append("ST/风险警示标的：执行严格仓位隔离")
    if seat_battle["lhasa_buyer_count"] >= 3:
        risk_vetoes.append(f"龙虎榜拉萨天团{seat_battle['lhasa_buyer_count']}席位扎堆(E048负超额预警)")
    if seat_battle["one_day_raider_count"] >= 1:
        risk_vetoes.append("上塘路/联储等一日游砸盘席位现身买榜")
    if seat_battle["fake_institution_check"]["verdict"] == "quant_fake_institution_risk":
        risk_vetoes.append("疑似量化假机构席位诱多(E094/E098风险)")
    if retail_res["crowd_state"] == "overheated_reversal_risk":
        risk_vetoes.append("股吧四时段SIR情绪过热反转预警(PBFJ 2024)")
    if has_neg_notice or rt_adj["action_directive"] == "risk_veto":
        risk_vetoes.append("实时风控/法定披露存在重大负面否决信号(E070/E088)")

    tech_has = bool(daily_bars and mtf_res_score is not None)
    tech_sc: float | None = (((mtf_res_score or 0.0) + 1.0) * 50.0) if tech_has else None

    micro_has = bool(seat_battle.get("has_recent_lhb") or retail_res.get("crowd_state") not in (None, "no_data", "insufficient_data"))
    micro_sc: float | None = (
        max(
            10.0,
            min(
                95.0,
                62.0
                - 14.0 * seat_battle["lhasa_buyer_count"]
                - 18.0 * seat_battle["one_day_raider_count"]
                + 10.0 * seat_battle["synergy_leader_count"]
                - (12.0 if seat_battle["fake_institution_check"]["verdict"] == "quant_fake_institution_risk" else 0.0),
            ),
        )
        if micro_has
        else None
    )

    news_has = bool(verified_clusters or abs(float(rt_adj["tilt_bps"])) > 0.05)
    news_sc: float | None = (
        max(5.0, min(95.0, 50.0 + float(rt_adj["tilt_bps"]) * 0.25))
        if news_has
        else None
    )

    cap_has = bool(fund_flow["has_data"] or rvol_f is not None)
    cap_sc: float | None = None
    if cap_has:
        c_val = 50.0
        if rvol_f is not None:
            if 0.9 <= rvol_f <= 2.2 and pro_signals["supertrend_dir"] == "bullish":
                c_val += 10.0
            elif rvol_f > 3.0:
                c_val -= 5.0
        if fund_flow["has_data"]:
            if fund_flow["latest_ratio_pct"] is not None:
                c_val += max(-24.0, min(28.0, float(fund_flow["latest_ratio_pct"]) * 2.5))
            elif fund_flow["latest_main_net_cny"] is not None:
                c_val += 14.0 if fund_flow["latest_main_net_cny"] > 0 else -12.0
        cap_sc = max(5.0, min(95.0, c_val))

    # Normalize composite score strictly across dimensions with genuine observed evidence (never pad missing dims with 50/62)
    pillar_terms = [
        (0.35, tech_sc),
        (0.25, cap_sc),
        (0.20, news_sc),
        (0.20, micro_sc),
    ]
    w_sum = sum(w for w, v in pillar_terms if v is not None)
    if w_sum > 0:
        comp_sc: float | None = max(5.0, min(95.0, sum(w * v for w, v in pillar_terms if v is not None) / w_sum))
    else:
        comp_sc = None

    chart_lines: list[dict[str, Any]] = []
    if exec_bars:
        last_c = exec_bars[-1].c
        atr_eff = atr_f if atr_f and atr_f > 0 else last_c * 0.025
        e_lo = max(0.01, min(last_c * 0.992, poc_f or last_c * 0.985))
        e_hi = max(e_lo, last_c * 1.005)
        stop_p = max(0.01, e_lo - 1.8 * atr_eff)
        tp1 = last_c + 2.0 * atr_eff
        tp2 = max(tp1 * 1.03, vah_f or (last_c + 3.5 * atr_eff))

        # Apply RAPTOR real-time execution directives onto entry / stop / targets
        if rt_adj["action_directive"] == "catalyst_boost":
            if rt_exec.get("entry_low"):
                e_lo = min(e_lo, float(rt_exec["entry_low"]))
            if rt_exec.get("take_profit_price"):
                tp1 = max(tp1, float(rt_exec["take_profit_price"]))
        elif rt_adj["action_directive"] == "tighten_stop_grid":
            if rt_exec.get("stop_loss_price"):
                stop_p = max(stop_p, float(rt_exec["stop_loss_price"]))
            if rt_exec.get("entry_high"):
                e_hi = min(e_hi, float(rt_exec["entry_high"]))
                e_lo = min(e_lo, e_hi)

        entry_low, entry_high = f"{e_lo:.2f}", f"{e_hi:.2f}"
        stop_loss, target_1, target_2 = f"{stop_p:.2f}", f"{tp1:.2f}", f"{tp2:.2f}"

        chart_lines.extend([
            {"id": "nx-entry-lo", "price": entry_low, "title": "低吸挂单下沿", "tone": "plan", "dashed": True},
            {"id": "nx-stop", "price": stop_loss, "title": "硬性止损线", "tone": "risk", "dashed": False},
            {"id": "nx-tp1", "price": target_1, "title": "第一目标止盈", "tone": "exit", "dashed": True},
        ])
        if exec_vpvr["poc"]:
            chart_lines.append({"id": "nx-poc", "price": exec_vpvr["poc"], "title": "筹码核心成交密集区", "tone": "draw", "dashed": True})
    else:
        entry_low = entry_high = stop_loss = target_1 = target_2 = None

    if risk_vetoes:
        verdict = "risk_avoid"
        max_pos = "0%"
        hold_h = "观望规避（等待风险信号消化）"
    elif rt_adj["action_directive"] == "tighten_stop_grid":
        verdict = "hold_and_grid_t" if (comp_sc is None or comp_sc < 66.0) else "accumulate_on_dip"
        max_pos = rt_exec.get("max_position_pct") or "3%"
        hold_h = "短线防守<=3个交易日（收紧止损与网格步长）"
    elif comp_sc is not None and comp_sc >= 66.0 and pro_signals["supertrend_dir"] == "bullish":
        verdict = "strong_priority"
        max_pos = rt_exec.get("max_position_pct") if rt_adj["action_directive"] == "catalyst_boost" else "10%"
        hold_h = "5~10个交易日（配合正T降本）"
    elif comp_sc is not None and comp_sc >= 54.0:
        verdict = "accumulate_on_dip"
        max_pos = "5%~8%"
        hold_h = "5~20个交易日（回踩POC/S1分批低吸）"
    elif len(daily_bars) >= 20:
        verdict = "hold_and_grid_t"
        max_pos = "5%"
        hold_h = "箱体网格/底仓做T降本周期"
    else:
        verdict = "watch_wait"
        max_pos = "0%"
        hold_h = "观察等待K线与量能完备"

    _dir_cn = {
        "catalyst_boost": "催化加分看多",
        "tighten_stop_grid": "收紧止损防震荡",
        "risk_veto": "负面风险否决",
        "neutral_monitor": "正常跟踪观察",
    }.get(str(rt_adj["action_directive"]), "正常跟踪观察")
    _div_cn = {
        "bullish_bottom_div": "出现底背离止跌迹象",
        "bearish_top_div": "出现顶背离滞涨警示",
        "none": "暂无明显背离",
    }.get(str(pro_signals["macd_divergence"]), "暂无明显背离")
    rationale = [
        f"多周期技术趋势共振：{mtf_label}（综合评分 {(mtf_res_score + 1.0) * 50.0:.0f}分）" if mtf_res_score is not None else "多周期技术指标仍在预热积累中",
        f"筹码密集分布：主力成本重心 {vpvr['poc'] or '—'} 元，核心成交区间 [{vpvr['val'] or '—'} ~ {vpvr['vah'] or '—'}]，当前获利盘比例 {vpvr['winner_ratio'] or '—'}",
        f"盘中突发消息风控：{_dir_cn}（修正幅度 {rt_adj['tilt_bps']:+.1f} 基点），流动性体检{'流动性偏弱已限仓' if rt_adj['liquidity_filter_triggered'] else '正常通过'}",
        f"量价形态信号：{'、'.join(pro_signals['volume_patterns'])}；均线趋势背离：{_div_cn}",
        seat_battle["opponent_strategy"],
    ]

    payload = contracts.to_wire({
        "instrument_id": instrument_id,
        "symbol": info["symbol"],
        "display_name": info["display_name"],
        "board_code": info["board_code"],
        "release_id": rid,
        "decision_as_of": contracts.utc_z(as_of),
        "cached_in_postgres": False,
        "cache_key_hash": cache_key,
        "timeframe": eff_tf,
        "adjustment_mode": eff_adj_mode,
        "price_basis_note": price_basis_note,
        "kline_bars": kline_bars,
        "multi_timeframe_ratings": mtf_ratings,
        "mtf_resonance_label": mtf_label,
        "mtf_resonance_score": f"{mtf_res_score:.3f}" if mtf_res_score is not None else None,
        "pivot_points": pivots,
        "vpvr": vpvr,
        "pro_signals": pro_signals,
        "chart_lines": chart_lines,
        "chart_markers": chart_markers,
        "action_plan": {
            "verdict": verdict,
            "composite_score": f"{comp_sc:.1f}" if (daily_bars and comp_sc is not None) else None,
            "entry_low": entry_low,
            "entry_high": entry_high,
            "stop_loss": stop_loss,
            "target_1": target_1,
            "target_2": target_2,
            "holding_sessions": hold_h,
            "max_position_pct": max_pos,
            "risk_vetoes": risk_vetoes,
            "pillar_scores": {
                "technical": f"{tech_sc:.1f}" if tech_sc is not None else None,
                "capital_flow": f"{cap_sc:.1f}" if cap_sc is not None else None,
                "news_catalyst": f"{news_sc:.1f}" if news_sc is not None else None,
                "sentiment_micro": f"{micro_sc:.1f}" if micro_sc is not None else None,
            },
            "rationale": rationale,
        },
        "realtime_adjustment": realtime_adjustment,
        "intraday_t_plan": t_plan,
        "grid_plan": grid_plan,
        "retail_resonance": retail_res,
        "seat_battle": seat_battle,
        "verified_news": [
            {
                "cluster_id": c["cluster_id"],
                "headline": c["headline"],
                "tier": c["tier"],
                "verification_state": c["verification_state"],
                "sources": c["sources"],
                "polarity": c["polarity"],
                "published_at": c["published_at"],
                "bull_bear_note": c["bull_bear_note"],
            }
            for c in verified_clusters[:8]
        ],
    })

    if is_default_params and eff_adj_mode == adjustment_mode:
        try:
            with conn.transaction():
                conn.execute(
                    "INSERT INTO decision.stock_workbench_cache(cache_key_hash, instrument_id, release_id, timeframe,"
                    " adjustment_mode, decision_as_of, payload_json, computed_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT (instrument_id, release_id, timeframe, adjustment_mode)"
                    " DO UPDATE SET cache_key_hash=EXCLUDED.cache_key_hash, decision_as_of=EXCLUDED.decision_as_of,"
                    " payload_json=EXCLUDED.payload_json, computed_at=EXCLUDED.computed_at",
                    (cache_key, instrument_id, rid, eff_tf, adjustment_mode, as_of, Jsonb(payload), datetime.now(timezone.utc)),
                )
        except psycopg.errors.InsufficientPrivilege:
            pass

    return payload, rel
