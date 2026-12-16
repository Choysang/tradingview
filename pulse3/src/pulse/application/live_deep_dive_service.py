"""Plain-Chinese Stock Deep-Dive Workbench (extracted from ``live_screener_service``).

Combines multi-strategy consensus across Short/Swing/Long horizons, consolidated entry/T/stop/TP order card,
technical + capital flow + news + sentiment + quant contagion, hot-money LHB seat personas, and LLM review.
"""
from __future__ import annotations

import math
import threading
import time
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from pulse import contracts
from pulse.adapters.lake import LakeStore
from pulse.application import live_market_board as _LMB
from pulse.application import nexus_service as N
from pulse.application.live_market_board import (
    CST,
    UTC,
    _load_instrument_meta,
    _resolve_stock_qrow,
    load_latest_board,
)
from pulse.domain.common import db_identity as _db_identity
from pulse.domain.common import normalize_a_code as _normalize_a_code
from pulse.domain.common import to_float as _to_float

# ---------------------------------------------------------------------------------------------------------
# All-in-One Plain-Chinese Stock Deep-Dive Workbench (Multi-Strategy Consensus + Order Card + LHB + Quant + LLM)
# ---------------------------------------------------------------------------------------------------------
_UNIV_SIG_LOCK = threading.Lock()
_EXT_VOTER_LOCK = threading.Lock()
_EXT_VOTER_CACHE: dict[tuple[str, str, str, str], tuple[float, dict[str, float]]] = {}
_EXT_VOTER_TTL_SECONDS = 45.0
_EXT_VOTER_MAX_ENTRIES = 256
_UNIV_SIG_CACHE: tuple[float, str, dict[str, Any]] | None = None
_UNIV_SIG_TTL_SECONDS = 45.0


def _get_cached_universe_voters(conn: psycopg.Connection, release_id: UUID, as_of: datetime) -> dict[str, Any]:
    """Cache 10-voter universe signals and per-horizon weights for 45s so deep-dive pages open instantaneously."""
    global _UNIV_SIG_CACHE
    cache_key = f"{_db_identity(conn)}|{release_id}"
    now_m = time.monotonic()
    with _UNIV_SIG_LOCK:
        if _UNIV_SIG_CACHE is not None and _UNIV_SIG_CACHE[1] == cache_key and (now_m - _UNIV_SIG_CACHE[0]) < _UNIV_SIG_TTL_SECONDS:
            return _UNIV_SIG_CACHE[2]

    regime = N._detect_real_market_regime(conn, as_of)
    slices, info_map, baseline_pct = N._load_universe_slices(conn, release_id, as_of, max_stocks=260)
    voter_signals = N._compute_7_voter_signals(slices, baseline_pct, market_regime_code=regime["code"])

    horizon_weights: dict[str, dict[str, float]] = {}
    weight_sources: dict[str, str] = {}
    for hk in ("short", "swing", "long", "composite"):
        hw, hsrc = N._load_arena_voter_weights(
            conn,
            hk,
            market_regime_code=regime["code"],
            curve_gate_active=bool(regime["curve_gate_active"]),
        )
        horizon_weights[hk] = hw
        weight_sources[hk] = hsrc

    bundle = {
        "regime": regime,
        "slices": slices,
        "info_map": info_map,
        "voter_signals": voter_signals,
        "horizon_weights": horizon_weights,
        "weight_sources": weight_sources,
    }
    with _UNIV_SIG_LOCK:
        _UNIV_SIG_CACHE = (now_m, cache_key, bundle)
    return bundle


def _rating_cn_for_score(score_100: float | None) -> tuple[str, str]:
    if score_100 is None:
        return "数据缺失", "neutral"
    if score_100 >= 80.0:
        return "强烈看好", "strong_buy"
    if score_100 >= 65.0:
        return "看好", "buy"
    if score_100 >= 45.0:
        return "中性观望", "neutral"
    return "偏弱谨慎", "caution"


def _fmt_cny_wan(val: float | None) -> str:
    if val is None or not math.isfinite(val):
        return "—"
    abs_v = abs(val)
    if abs_v >= 1e8:
        return f"{val / 1e8:+.2f}亿元"
    return f"{val / 1e4:+.1f}万元"


def get_stock_deep_dive(
    conn: psycopg.Connection,
    lake: LakeStore,
    instrument_id: UUID,
) -> dict[str, Any] | None:
    """Comprehensive plain-Chinese deep-dive analysis for a single stock:
    1) Per-strategy consensus ratings & explanations across Short/Swing/Long horizons
    2) Consolidated recommended buy / pullback / intraday-T / stop / TP order card
    3) Technical + Main-Force Capital Flow + Verified News + Sentiment/Quant Contagion
    4) Famous Hot-Money / Institutional LHB Seat Personas (T+1 & 5d holding behavior)
    5) Controlled LLM (gpt-6-luna) qualitative review & risk veto
    """
    from pulse.application import llm_screener_service as LLMS
    from pulse.application import strategy_evolution_engine as SEE

    pro, _ = N.get_stock_pro_analysis(conn, instrument_id=instrument_id)
    if pro is None:
        return None

    now_utc = datetime.now(UTC)
    iid_s = str(instrument_id)
    sym = _normalize_a_code(pro.get("symbol"))
    display_name = str(pro.get("display_name") or sym)
    rid = UUID(str(pro["release_id"]))
    rel = N._resolve_release(conn, rid)
    as_of = rel["decision_as_of"] if rel else now_utc

    # Live quote fusion (5s fast overlay -> 60s board -> full-A 5,579 -> Tencent qt; NEVER fake daily close as live!)
    board_dd = load_latest_board(conn, lake)
    qrow_dd = _resolve_stock_qrow(lake, board_dd, sym, pro.get("board_code"), allow_network=True)
    latest_price = _to_float((qrow_dd or {}).get("price"))
    pct_chg = _to_float((qrow_dd or {}).get("pct_chg"))
    vol_ratio = _to_float((qrow_dd or {}).get("volume_ratio"))
    turnover_pct = _to_float((qrow_dd or {}).get("turnover"))
    quote_time_cst = None
    ref_dt = (qrow_dd or {}).get("quote_at") or (qrow_dd or {}).get("poll_at")
    if ref_dt is not None:
        try:
            qt_dt = ref_dt if isinstance(ref_dt, datetime) else datetime.fromisoformat(str(ref_dt).replace("Z", "+00:00"))
            quote_time_cst = qt_dt.astimezone(CST).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            quote_time_cst = str(ref_dt)
    if latest_price is not None:
        price_basis = "live"
        price_basis_label_cn = "盘中实时报价"
    else:
        bars = pro.get("kline_bars") or []
        if bars and _to_float(bars[-1].get("close")) is not None:
            price_basis = "previous_close"
            price_basis_label_cn = f"暂无实时报价（参考最近收盘价 {bars[-1].get('date')}）"
        else:
            price_basis = "missing"
            price_basis_label_cn = "暂无可用报价"

    # Extract 5-level orderbook + 委比 & live valuation (PE_TTM / PB / market caps) — ZERO extra HTTP!
    bids_dd = list((qrow_dd or {}).get("bids") or [])
    asks_dd = list((qrow_dd or {}).get("asks") or [])
    weibi_dd = _to_float((qrow_dd or {}).get("weibi_pct"))
    if weibi_dd is None:
        weibi_verdict_cn = "暂无五档委比数据"
    elif weibi_dd >= 35.0:
        weibi_verdict_cn = f"买盘挂单显著占优（委比 {weibi_dd:+.1f}%，承接积极）"
    elif weibi_dd >= 10.0:
        weibi_verdict_cn = f"买盘略强于卖盘（委比 {weibi_dd:+.1f}%）"
    elif weibi_dd <= -35.0:
        weibi_verdict_cn = f"上方压单较重（委比 {weibi_dd:+.1f}%，谨防抛压）"
    elif weibi_dd <= -10.0:
        weibi_verdict_cn = f"卖盘挂单偏多（委比 {weibi_dd:+.1f}%）"
    else:
        weibi_verdict_cn = f"买卖五档基本均衡（委比 {weibi_dd:+.1f}%）"

    orderbook_5 = {
        "has_data": bool(bids_dd or asks_dd),
        "bids": bids_dd,
        "asks": asks_dd,
        "weibi_pct": round(weibi_dd, 2) if weibi_dd is not None else None,
        "weibi_verdict_cn": weibi_verdict_cn,
    }
    _tcap = _to_float((qrow_dd or {}).get("total_cap_yi"))
    _fcap = _to_float((qrow_dd or {}).get("float_cap_yi"))
    if _tcap is None and _to_float((qrow_dd or {}).get("total_cap")):
        _tcap = round(float((qrow_dd or {})["total_cap"]) / 1e8, 2)
    if _fcap is None and _to_float((qrow_dd or {}).get("float_cap")):
        _fcap = round(float((qrow_dd or {})["float_cap"]) / 1e8, 2)
    valuation_dd = {
        "pe_ttm": _to_float((qrow_dd or {}).get("pe_ttm")),
        "pb": _to_float((qrow_dd or {}).get("pb")),
        "total_cap_yi": _tcap,
        "float_cap_yi": _fcap,
    }

    # 1. Per-strategy ratings & independent Short / Swing / Long horizon consensus scores
    univ = _get_cached_universe_voters(conn, rid, as_of)
    voter_signals: dict[str, dict[str, float]] = univ["voter_signals"]
    horizon_weights: dict[str, dict[str, float]] = univ["horizon_weights"]

    # If the stock wasn't inside the top-260 liquid universe (e.g. 贵州茅台, 中际旭创, 中芯国际),
    # append its own DailyStockBarSlice to the 260-stock cross-section (<15ms!) so it gets TRUE 10-strategy scores!
    in_universe = any(iid_s in sigs for sigs in voter_signals.values())
    if not in_universe:
        k_bars = pro.get("kline_bars") or []
        regime_code_s = str((univ.get("regime") or {}).get("code") or "range_chop")
        ext_key = (_db_identity(conn), str(pro.get("release_id") or ""), regime_code_s, iid_s)
        cached_ext: dict[str, float] | None = None
        now_m = time.monotonic()
        with _EXT_VOTER_LOCK:
            hit = _EXT_VOTER_CACHE.get(ext_key)
            if hit is not None and (now_m - hit[0]) <= _EXT_VOTER_TTL_SECONDS:
                cached_ext = hit[1]
        if cached_ext is not None:
            voter_signals = {vid: {iid_s: v} for vid, v in cached_ext.items()}
            in_universe = True
        elif len(k_bars) >= 15 and univ.get("slices"):
            try:
                from pulse.domain.arena import DailyStockBarSlice

                meta_idx = _load_instrument_meta(conn)
                m_info = meta_idx.by_iid.get(iid_s) or {}
                extra_sl = DailyStockBarSlice(
                    instrument_id=iid_s,
                    symbol=sym,
                    sector_node=m_info.get("sector_node"),
                    opens=tuple(float(b["open"]) for b in k_bars),
                    highs=tuple(float(b["high"]) for b in k_bars),
                    lows=tuple(float(b["low"]) for b in k_bars),
                    closes=tuple(float(b["close"]) for b in k_bars),
                    volumes=tuple(float(b.get("volume") or 0.0) for b in k_bars),
                )
                ext_slices = list(univ["slices"]) + [extra_sl]
                # Derive baseline percentile proxy for fusion_static40_safe from 20d return vs volatility
                base_map = dict(voter_signals.get("fusion_static40_safe") or {})
                cs_arr = extra_sl.closes
                r20 = (cs_arr[-1] / cs_arr[-min(20, len(cs_arr))] - 1.0) if cs_arr[-min(20, len(cs_arr))] > 0 else 0.0
                rets = [(cs_arr[i] / cs_arr[i - 1] - 1.0) for i in range(max(1, len(cs_arr) - 20), len(cs_arr)) if cs_arr[i - 1] > 0]
                vol20 = (sum((x - sum(rets) / len(rets)) ** 2 for x in rets) / max(1, len(rets))) ** 0.5 if rets else 0.03
                raw_s40 = max(0.05, min(0.95, 0.50 + 1.8 * r20 - 3.5 * max(0.0, vol20 - 0.025)))
                base_map[iid_s] = round(raw_s40, 4)
                voter_signals = N._compute_7_voter_signals(
                    ext_slices,
                    base_map,
                    market_regime_code=str((univ.get("regime") or {}).get("code") or "range_chop"),
                )
                per_stock = {vid: float(sigs[iid_s]) for vid, sigs in voter_signals.items() if iid_s in sigs}
                with _EXT_VOTER_LOCK:
                    if len(_EXT_VOTER_CACHE) >= _EXT_VOTER_MAX_ENTRIES:
                        oldest_key = min(_EXT_VOTER_CACHE, key=lambda k: _EXT_VOTER_CACHE[k][0])
                        _EXT_VOTER_CACHE.pop(oldest_key, None)
                    _EXT_VOTER_CACHE[ext_key] = (time.monotonic(), per_stock)
                in_universe = True
            except Exception:
                pass
    diag_doc = SEE.load_evolution_diagnosis(lake.root) or {}
    diag_by_horizon = diag_doc.get("horizons") or {}

    def _norm_share(hw: dict[str, float], vid: str) -> float:
        tot = sum(hw.values()) or 1.0
        return round((hw.get(vid, 0.0) / tot) * 100.0, 1)

    strategy_rows: list[dict[str, Any]] = []
    horizon_weighted_num = {"short": 0.0, "swing": 0.0, "long": 0.0, "composite": 0.0}
    horizon_weighted_den = {"short": 0.0, "swing": 0.0, "long": 0.0, "composite": 0.0}
    bullish_count = 0

    for vid in N._VOTER_TO_CATALOG_CODE:
        pct_val = voter_signals.get(vid, {}).get(iid_s)
        if pct_val is None:
            # Fallback neutral baseline derived from stock's own technical + action score when outside top-260
            base_comp = _to_float((pro.get("action_plan") or {}).get("composite_score")) or 50.0
            score_100 = round(max(25.0, min(78.0, base_comp)), 1)
            pct_eff = score_100 / 100.0
            evaluated_in_univ = False
        else:
            pct_eff = float(pct_val)
            score_100 = round(pct_eff * 100.0, 1)
            evaluated_in_univ = True

        rating_cn, tone = _rating_cn_for_score(score_100)
        if score_100 >= 65.0:
            bullish_count += 1

        for hk in ("short", "swing", "long", "composite"):
            w = float(horizon_weights.get(hk, {}).get(vid, 0.0))
            if w > 0:
                horizon_weighted_num[hk] += w * score_100
                horizon_weighted_den[hk] += w

        # Pull horizon diagnosis tag (effective / market_regime_mismatch / strategy_degradation) from swing horizon
        diag_tag = "正常生效"
        for st_row in (diag_by_horizon.get("swing") or {}).get("strategies") or []:
            if st_row.get("voter_id") == vid:
                diag_tag = str((st_row.get("diagnosis") or {}).get("diagnosis_label_cn") or "正常生效")
                break

        base_explain = N._VOTER_EXPLAIN_CN.get(vid, "多维度量化选股评估。")
        if evaluated_in_univ:
            if score_100 >= 80.0:
                verdict_note = f"在全市场核心活跃股中排名前 {max(1, int(round(100 - score_100)))}%，该战法给出极高评价。"
            elif score_100 >= 65.0:
                verdict_note = f"处于全市场前 {max(1, int(round(100 - score_100)))}% 强区，符合该战法精选标准。"
            elif score_100 >= 45.0:
                verdict_note = "处于全市场中游位置，信号尚不够突出，建议结合其他战法综合看。"
            else:
                verdict_note = "该战法当前偏谨慎，提醒留意对应维度的短板或风控条件。"
        else:
            verdict_note = "该股暂未进入本日成交前260主评估池，按个股自身量价与筹码实时估算。"

        strategy_rows.append({
            "voter_id": vid,
            "display_name": N._VOTER_DISPLAY_NAMES.get(vid, vid),
            "score": score_100,
            "rating_cn": rating_cn,
            "tone": tone,
            "weight_short_pct": _norm_share(horizon_weights.get("short", {}), vid),
            "weight_swing_pct": _norm_share(horizon_weights.get("swing", {}), vid),
            "weight_long_pct": _norm_share(horizon_weights.get("long", {}), vid),
            "weight_composite_pct": _norm_share(horizon_weights.get("composite", {}), vid),
            "strategy_health_cn": diag_tag,
            "explanation_cn": f"{base_explain}{verdict_note}",
        })

    strategy_rows.sort(key=lambda x: (-float(x["score"]), -float(x["weight_composite_pct"])))
    total_quant_voters = len(strategy_rows)

    horizon_scores: dict[str, dict[str, Any]] = {}
    _h_labels = {
        "short": ("短线（5日）", "侧重隔夜日内承接、龙头联动防带崩与分时量价弹性"),
        "swing": ("波段（15日）", "侧重趋势中军、宽基放量轮动与机构持续动量"),
        "long": ("长线（40日）", "侧重低波防雷、基本面筹码稳固与大盘体制适应"),
        "composite": ("综合优选", "按短线35%+波段40%+长线25%独立实证分权共振"),
    }
    for hk, (h_cn, h_desc) in _h_labels.items():
        sc_h = round(horizon_weighted_num[hk] / horizon_weighted_den[hk], 1) if horizon_weighted_den[hk] > 0 else None
        r_cn, r_tone = _rating_cn_for_score(sc_h)
        horizon_scores[hk] = {
            "horizon_key": hk,
            "label_cn": h_cn,
            "score": sc_h,
            "rating_cn": r_cn,
            "tone": r_tone,
            "description_cn": h_desc,
            "weight_source": univ["weight_sources"].get(hk),
        }

    # Check controlled LLM (gpt-6-luna) review
    llm_all = LLMS.get_llm_verdict_by_symbol(lake.root)
    llm_snap = LLMS.load_latest_llm_screener(lake.root)
    llm_ev = llm_all.get(sym)
    if llm_ev:
        llm_review = {
            "evaluated": True,
            "model": (llm_snap or {}).get("model") or "gpt-6-luna",
            "generated_at_cst": (llm_snap or {}).get("generated_at_cst"),
            "verdict": llm_ev.get("verdict"),
            "verdict_label": llm_ev.get("verdict_label"),
            "risk_veto": bool(llm_ev.get("risk_veto")),
            "deterministic_score": llm_ev.get("deterministic_score"),
            "holding_horizon": llm_ev.get("holding_horizon"),
            "catalyst_thesis": llm_ev.get("catalyst_thesis"),
            "crowd_and_quant_risk": llm_ev.get("crowd_and_quant_risk"),
            "entry_tactic": llm_ev.get("entry_tactic"),
        }
    else:
        llm_review = {
            "evaluated": False,
            "model": "gpt-6-luna",
            "generated_at_cst": (llm_snap or {}).get("generated_at_cst"),
            "verdict": None,
            "verdict_label": "尚未进入本轮大模型前10名复核名单",
            "risk_veto": False,
            "deterministic_score": None,
            "holding_horizon": None,
            "catalyst_thesis": "当前受控大模型默认每次仅对综合优选前10名做低成本精研；如需复核，可在「策略与进化」页点击一键触发大模型复核。",
            "crowd_and_quant_risk": "暂无大模型专项排雷记录，请以左侧量化与龙虎榜风控结果为准。",
            "entry_tactic": "按下方集中推荐挂单区间分批低吸执行。",
        }

    if bullish_count >= 7:
        consensus_level = "多策略高度共振（强烈一致看好）"
    elif bullish_count >= 5:
        consensus_level = "多策略偏多共振（多数战法看好）"
    elif bullish_count >= 3:
        consensus_level = "策略存在一定分歧（建议结合买点观察）"
    else:
        consensus_level = "多数策略偏谨慎（不建议盲目追高）"

    # 2. Consolidated Recommended Buy / Order Card
    ap = pro.get("action_plan") or {}
    t_plan = pro.get("intraday_t_plan") or {}
    vpvr = pro.get("vpvr") or {}
    pivots = pro.get("pivot_points") or []
    classic_p = next((p for p in pivots if str(p.get("method") or "").lower() in ("traditional", "classic")), pivots[0] if pivots else {})
    s1_price = classic_p.get("s1")
    r1_price = classic_p.get("r1")

    _verdict_cn_map = {
        "strong_priority": "优先关注·逢低分批建仓",
        "accumulate_on_dip": "回踩低吸·不追高",
        "hold_and_grid_t": "底仓做T降本·震荡高抛低吸",
        "watch_wait": "先观察等待·信号尚不充分",
        "risk_avoid": "存在风险否决·建议暂避观望",
    }
    raw_verdict = str(ap.get("verdict") or "watch_wait")
    action_verdict_cn = _verdict_cn_map.get(raw_verdict, "理性观察·按纪律执行")
    if llm_review.get("risk_veto"):
        action_verdict_cn = "大模型排雷警示·建议谨慎观望"

    e_lo_s = ap.get("entry_low")
    e_hi_s = ap.get("entry_high")
    pullback_add = s1_price or vpvr.get("val") or e_lo_s
    t_buy = t_plan.get("buy_zone_high") or t_plan.get("buy_zone_low")
    t_sell = t_plan.get("sell_zone_low") or t_plan.get("sell_zone_high")
    stop_s = ap.get("stop_loss")
    tp1_s = ap.get("target_1") or r1_price
    tp2_s = ap.get("target_2")

    order_discipline_cn = (
        f"建议在 {e_lo_s or '—'} ~ {e_hi_s or '—'} 元区间分批挂单低吸（切忌开盘拉升无脑追高）；"
        f"若盘中回踩至 {pullback_add or '—'} 元强支撑附近企稳可补第二笔；"
        f"一旦收盘有效跌破 {stop_s or '—'} 元坚决止损；反弹至 {tp1_s or '—'} / {tp2_s or '—'} 元分批兑现利润。"
    )
    order_card = {
        "action_verdict": raw_verdict,
        "action_verdict_cn": action_verdict_cn,
        "latest_price": f"{latest_price:.2f}" if latest_price is not None else None,
        "price_basis": price_basis,
        "price_basis_label_cn": price_basis_label_cn,
        "pct_chg": f"{pct_chg:+.2f}" if pct_chg is not None else None,
        "quote_time_cst": quote_time_cst,
        "initial_buy_low": e_lo_s,
        "initial_buy_high": e_hi_s,
        "pullback_add_price": pullback_add,
        "intraday_t_buy": t_buy,
        "intraday_t_sell": t_sell,
        "hard_stop_loss": stop_s,
        "take_profit_1": tp1_s,
        "take_profit_2": tp2_s,
        "max_position_pct": ap.get("max_position_pct") or "5%",
        "holding_horizon_cn": ap.get("holding_sessions") or ap.get("holding_horizon") or "5~15个交易日",
        "risk_vetoes": list(ap.get("risk_vetoes") or []),
        "order_discipline_cn": order_discipline_cn,
    }

    # 3. Main-Force Capital Flow & Volume-Price Surge (PG intelligence.funding_observation -> Sina MoneyFlow on-demand)
    ff_rows = conn.execute(
        "SELECT DISTINCT ON (observation_window_end::date, metric_name)"
        "       observation_window_end::date AS trade_day, metric_name, canonical_value::float8 AS val"
        " FROM intelligence.funding_observation"
        " WHERE instrument_id = %s AND available_at <= %s"
        "   AND metric_name IN ('main_net_inflow', 'super_large_net_inflow', 'main_net_inflow_ratio')"
        " ORDER BY observation_window_end::date DESC, metric_name, revision DESC"
        " LIMIT 24",
        (instrument_id, as_of),
    ).fetchall()
    ff_by_day: dict[str, dict[str, float]] = {}
    for r in ff_rows:
        d_s = str(r["trade_day"])
        ff_by_day.setdefault(d_s, {})[str(r["metric_name"])] = float(r["val"])
    sorted_days = sorted(ff_by_day.keys(), reverse=True)[:5]
    ff_history = [
        {
            "trade_date": d_s,
            "main_net_cny": ff_by_day[d_s].get("main_net_inflow"),
            "main_net_text": _fmt_cny_wan(ff_by_day[d_s].get("main_net_inflow")),
            "super_large_net_cny": ff_by_day[d_s].get("super_large_net_inflow"),
            "super_large_text": _fmt_cny_wan(ff_by_day[d_s].get("super_large_net_inflow")),
            "main_ratio_pct": round(ff_by_day[d_s]["main_net_inflow_ratio"], 2) if "main_net_inflow_ratio" in ff_by_day[d_s] else None,
        }
        for d_s in sorted_days
    ]
    if not ff_history and sym and pro.get("board_code") != "index":
        try:
            from pulse.application import stock_hydrator_service as SH

            h_days = SH.hydrate_fund_flow(lake.root, sym, pro.get("board_code"), limit=10)
            ff_history = [
                {
                    "trade_date": str(x["trade_date"]),
                    "main_net_cny": x.get("main_net_cny"),
                    "main_net_text": _fmt_cny_wan(_to_float(x.get("main_net_cny"))),
                    "super_large_net_cny": x.get("super_large_net_cny"),
                    "super_large_text": _fmt_cny_wan(_to_float(x.get("super_large_net_cny"))),
                    "main_ratio_pct": x.get("main_ratio_pct"),
                }
                for x in h_days[:5]
            ]
        except Exception:
            pass
    latest_main = ff_history[0]["main_net_cny"] if ff_history else None
    valid_mains = [x["main_net_cny"] for x in ff_history if x["main_net_cny"] is not None]
    sum_5d_main = sum(valid_mains) if valid_mains else None
    inflow_days = sum(1 for v in valid_mains if v > 0)
    if sum_5d_main is not None and sum_5d_main > 0 and inflow_days >= 3:
        cap_verdict_cn = "增量主力资金持续净流入（大资金在拿货）"
    elif latest_main is not None and latest_main > 0:
        cap_verdict_cn = "最新交易日主力资金净流入（出现承接回流）"
    elif sum_5d_main is not None and sum_5d_main < 0:
        cap_verdict_cn = "近5日主力资金整体净流出（谨防边拉边撤）"
    else:
        cap_verdict_cn = "近期资金流向数据平稳，建议结合量比与换手观察"

    capital_flow = {
        "has_data": bool(ff_history),
        "verdict_cn": cap_verdict_cn,
        "latest_main_text": _fmt_cny_wan(latest_main),
        "five_day_net_text": _fmt_cny_wan(sum_5d_main),
        "inflow_days_of_5": inflow_days,
        "volume_ratio": f"{vol_ratio:.2f}" if vol_ratio is not None else None,
        "turnover_pct": f"{turnover_pct:.2f}%" if turnover_pct is not None else None,
        "rvol_20d": (pro.get("pro_signals") or {}).get("rvol_20d"),
        "daily_history": ff_history,
    }

    # 4. Quant Leader-Companion Contagion & Crowd Check
    from pulse.application import live_screener_service as _LS

    q_radar = _LS.get_quant_contagion_radar(conn, lake)
    q_flag = (q_radar.get("stock_flags") or {}).get(sym) or (q_radar.get("stock_flags") or {}).get(iid_s)
    matched_pairs = [
        p for p in (q_radar.get("pairs") or [])
        if p.get("leader_symbol") == sym or p.get("companion_symbol") == sym or p.get("leader_id") == iid_s or p.get("companion_id") == iid_s
    ]
    if q_flag:
        is_leader = q_flag.get("role") == "leader"
        p0 = matched_pairs[0] if matched_pairs else {}
        quant_contagion = {
            "detected": True,
            "role_cn": "核心情绪龙头" if is_leader else "量化伴生跟风股",
            "bound_stock_name": q_flag.get("companion_name") if is_leader else q_flag.get("leader_name"),
            "bound_stock_symbol": q_flag.get("companion_symbol") if is_leader else q_flag.get("leader_symbol"),
            "risk_level": q_flag.get("risk_level") or "watch",
            "risk_label_cn": q_flag.get("tag") or p0.get("risk_label") or "量化联动关注",
            "coupling_score": q_flag.get("coupling_score"),
            "downside_beta": p0.get("downside_beta"),
            "warning_cn": q_flag.get("plain_advice") or p0.get("plain_advice") or "留意龙头与伴生股联动风险。",
            "pairs": matched_pairs[:3],
        }
    else:
        quant_contagion = {
            "detected": False,
            "role_cn": "独立走势标的（未发现强绑定量化连坐关系）",
            "bound_stock_name": None,
            "bound_stock_symbol": None,
            "risk_level": "normal",
            "risk_label_cn": "无连坐带崩警报",
            "coupling_score": None,
            "downside_beta": None,
            "warning_cn": "近20日未检测到该股与大热门情绪龙头存在高耦合量化伴生绑定，被龙头骤崩连坐砸盘的概率较低。",
            "pairs": [],
        }

    # 5. Technical, News, Sentiment & Famous Hot-Money / Institutional LHB Seat Analysis
    ps = pro.get("pro_signals") or {}
    rr = pro.get("retail_resonance") or {}
    sb = pro.get("seat_battle") or {}
    rt = pro.get("realtime_adjustment") or {}

    _crowd_cn = {
        "overheated_reversal_risk": "散户讨论过热（谨防一致性太高反杀）",
        "healthy_divergence": "多空分歧健康（情绪尚未过热，利于换手推升）",
        "cold_unnoticed": "散户关注度偏低（筹码相对干净，不易踩踏）",
        "panic_washout": "散户恐慌割肉（接近情绪冰点，留意错杀反弹）",
    }.get(str(rr.get("crowd_state") or ""), "散户讨论平稳")

    _fake_inst_cn = {
        "likely_real_institution": "真机构大概率（席位与流通盘、换手特征吻合）",
        "quant_fake_institution_risk": "高危：疑似量化马甲假机构（次日极易高开砸盘！）",
        "mixed_or_insufficient": "中性或暂无足够龙虎榜样本，需结合次日竞价确认",
    }.get(str((sb.get("fake_institution_check") or {}).get("verdict") or ""), "暂无足够样本")

    seats_clean = []
    for s_it in sb.get("seats") or []:
        side_cn = {"buy": "净买入", "sell": "净卖出", "both": "做T对倒"}.get(str(s_it.get("side")), "交易")
        d1_g = s_it.get("empirical_d1_gap_pct")
        d5_e = s_it.get("empirical_d5_excess_pct")
        d1_desc = f"历史次日（T+1）平均开盘溢价约 {d1_g}%" if d1_g is not None else "暂无次日统计"
        d5_desc = f"历史5日波段平均超额收益约 {d5_e}%" if d5_e is not None else "暂无5日统计"
        seats_clean.append({
            "seat_name": s_it.get("seat_name"),
            "side": s_it.get("side"),
            "side_cn": side_cn,
            "net_amount_text": _fmt_cny_wan(_to_float(s_it.get("net_amount_cny"))),
            "persona_label": s_it.get("persona_label"),
            "style_summary": s_it.get("style_summary"),
            "next_day_t1_behavior": d1_desc,
            "medium_term_5d_behavior": d5_desc,
            "counter_tactic": s_it.get("counter_tactic"),
        })

    fake_chk = sb.get("fake_institution_check") or {}
    fake_reasons = fake_chk.get("reasons") or []
    fake_reason_txt = fake_chk.get("explanation") or ("；".join(str(x) for x in fake_reasons) if fake_reasons else None)
    hot_money_seats = {
        "has_lhb": bool(sb.get("has_recent_lhb") or sb.get("has_lhb") or seats_clean),
        "latest_report_date": sb.get("report_date") or sb.get("latest_report_date"),
        "lhasa_buyer_count": int(sb.get("lhasa_buyer_count") or 0),
        "one_day_raider_count": int(sb.get("one_day_raider_count") or 0),
        "synergy_leader_count": int(sb.get("synergy_leader_count") or 0),
        "fake_institution_verdict_cn": _fake_inst_cn,
        "fake_institution_reason": fake_reason_txt,
        "opponent_strategy_cn": sb.get("opponent_strategy") or "近期无龙虎榜上榜记录，说明以常规场内资金或机构趋势资金主导。",
        "seats": seats_clean,
    }

    pillars = ap.get("pillar_scores") or {}
    technical_summary = {
        "technical_score": pillars.get("technical"),
        "capital_score": pillars.get("capital_flow"),
        "news_score": pillars.get("news_catalyst"),
        "microstructure_score": pillars.get("sentiment_micro"),
        "mtf_label_cn": {
            "strong_buy": "多周期共振强买",
            "buy": "多周期偏多看涨",
            "neutral": "多周期震荡中性",
            "sell": "多周期偏弱承压",
            "strong_sell": "多周期明显走弱",
        }.get(str(pro.get("mtf_resonance_label") or ""), "多周期震荡中性"),
        "trend_cn": "趋势多头向上" if ps.get("supertrend_dir") == "bullish" else ("趋势空头偏弱" if ps.get("supertrend_dir") == "bearish" else "趋势暂不明确"),
        "cost_center_price": vpvr.get("poc"),
        "value_area": f"{vpvr.get('val') or '—'} ~ {vpvr.get('vah') or '—'}",
        "winner_ratio": vpvr.get("winner_ratio"),
        "volume_patterns": list(ps.get("volume_patterns") or []),
        "rationale_cn": list(ap.get("rationale") or []),
    }

    news_catalyst = {
        "directive_cn": {
            "catalyst_boost": "利好催化加分",
            "tighten_stop_grid": "盘中消息偏谨慎·收紧止损",
            "risk_veto": "重大负面排雷·触发否决",
            "neutral_monitor": "暂无突发异动消息·常规观察",
        }.get(str(rt.get("action_directive") or ""), "常规观察"),
        "bull_points": list(rt.get("bull_points") or []),
        "bear_points": list(rt.get("bear_points") or []),
        "holding_plan_cn": rt.get("holding_plan"),
        "verified_news": list(pro.get("verified_news") or [])[:8],
    }

    sentiment_crowd = {
        "crowd_verdict_cn": _crowd_cn,
        "total_posts": int(rr.get("total_posts") or 0),
        "dominant_session_cn": {
            "pre_market": "盘前发酵",
            "intraday": "盘中热议",
            "midday_break": "午间发酵",
            "post_market": "盘后复盘",
        }.get(str(rr.get("dominant_session") or ""), "全天平稳"),
        "summary_cn": rr.get("summary") or "近期股吧散户讨论平稳，未出现极端抱团过热信号。",
    }

    return contracts.to_wire({
        "generated_at": contracts.utc_z(now_utc),
        "instrument_id": iid_s,
        "symbol": sym,
        "display_name": display_name,
        "board_code": pro.get("board_code"),
        "market_regime_label": (univ["regime"] or {}).get("label") or "震荡市",
        "in_active_universe": in_universe,
        "consensus_summary": {
            "bullish_strategy_count": bullish_count,
            "total_strategy_count": total_quant_voters,
            "consensus_level_cn": consensus_level,
            "horizon_scores": horizon_scores,
        },
        "strategy_ratings": strategy_rows,
        "order_card": order_card,
        "orderbook_5": orderbook_5,
        "valuation": valuation_dd,
        "technical": technical_summary,
        "capital_flow": capital_flow,
        "news_catalyst": news_catalyst,
        "sentiment_crowd": sentiment_crowd,
        "quant_contagion": quant_contagion,
        "hot_money_seats": hot_money_seats,
        "llm_review": llm_review,
    })
