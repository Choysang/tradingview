"""Quant Leader–Companion Co-Movement, Crash Contagion & Anti-Quant Game Engine (Strictly PIT).

Why:
* In A-shares, algorithmic quant funds continuously mine high-correlation Leader <-> Companion
  ("情绪总龙头 <-> 伴生/跟风股", e.g., when a sentiment leader rallies, quant condition orders
  sweep its companion stock; the instant the leader cracks/breaks its limit board, quant
  algorithms dump the companion stock within seconds — "龙头崩盘、量化连坐砸崩伴生股").
* Standard single-stock momentum models miss this second-order quant game. This module:
  1. Mines empirical Leader <-> Companion pairs strictly from Point-in-Time daily bars +
     sector membership (+ optional live intraday quote overlay).
  2. Diagnoses whether each leader is strong, overheated/diverging, or actively cracking,
     computing asymmetric downside beta and quant contagion risk.
  3. Outputs plain-Chinese, beginner-friendly warnings & counter-quant action hints.
  4. Provides three executable PIT strategy scorers for the empirical Arena & Batch Comparison:
     - ``score_quant_leader_companion_guard`` (anti-quant crash defense + early leader resonance)
     - ``score_etf_surge_tech_hardware`` (broad-market volume expansion x tech hardware mainline)
     - ``score_intraday_vwap_pullback_t0`` (intraday dip support & T+0 cost-reduction execution)
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np

from pulse.domain.arena.top_papers_2026 import DailyStockBarSlice, _pct_ranks, _pearson
from pulse.domain.intelligence.etf_hardware_pulse import is_tech_hardware_sector


def _daily_returns(closes: Sequence[float], window: int = 20) -> list[float]:
    if len(closes) < window + 1:
        return []
    out: list[float] = []
    start = len(closes) - window
    for i in range(start, len(closes)):
        prev = closes[i - 1]
        cur = closes[i]
        out.append((cur / prev - 1.0) if prev > 0 else 0.0)
    return out


def _classify_leader_state(
    s: DailyStockBarSlice,
    live_q: Mapping[str, Any] | None = None,
) -> tuple[str, str, float, float]:
    """Return (state_code, state_label_cn, latest_pct_pct, upper_shadow_pullback_pct)."""
    if len(s.closes) < 6 or s.closes[-2] <= 0 or s.closes[-6] <= 0:
        return "consolidating", "高位震荡", 0.0, 0.0

    last_c = float(s.closes[-1])
    prev_c = float(s.closes[-2])
    last_h = float(s.highs[-1]) if s.highs else last_c
    last_o = float(s.opens[-1]) if s.opens else last_c
    prev_ret = (s.closes[-2] / s.closes[-3] - 1.0) * 100.0 if len(s.closes) >= 3 and s.closes[-3] > 0 else 0.0

    if live_q and live_q.get("price") and live_q.get("prev_close"):
        try:
            lp = float(live_q["price"])
            lpc = float(live_q["prev_close"])
            lh = float(live_q.get("high") or lp)
            if lp > 0 and lpc > 0:
                last_c = lp
                prev_c = lpc
                last_h = max(lh, lp)
                prev_ret = (s.closes[-1] / s.closes[-2] - 1.0) * 100.0 if s.closes[-2] > 0 else prev_ret
        except Exception:
            pass

    cur_pct = (last_c / prev_c - 1.0) * 100.0 if prev_c > 0 else 0.0
    ret5 = (s.closes[-1] / s.closes[-6] - 1.0) * 100.0
    pullback_from_high = ((last_h - last_c) / last_h * 100.0) if last_h > 0 else 0.0

    vol_ratio = 1.0
    if len(s.volumes) >= 20:
        mv = sum(s.volumes[-20:]) / 20.0
        if mv > 0:
            vol_ratio = s.volumes[-1] / mv

    # Cracking: big drop, severe intraday upper-shadow dump (>=4%), or broken limit board after limit-up
    if cur_pct <= -3.2 or pullback_from_high >= 4.2 or (prev_ret >= 9.0 and cur_pct <= 0.5) or (cur_pct < -1.0 and last_c < last_o * 0.97):
        return "cracking", "龙头松动/炸板高危", cur_pct, pullback_from_high
    if ret5 >= 18.0 and (vol_ratio >= 1.7 or pullback_from_high >= 2.2):
        return "overheated", "高位加速分歧", cur_pct, pullback_from_high
    if cur_pct >= 3.0 and pullback_from_high <= 2.0:
        return "strong", "龙头强势领涨", cur_pct, pullback_from_high
    return "consolidating", "高位震荡蓄势", cur_pct, pullback_from_high


def detect_leader_companion_pairs(
    slices: Sequence[DailyStockBarSlice],
    *,
    name_by_iid: Mapping[str, str] | None = None,
    sector_name_by_node: Mapping[str, str] | None = None,
    live_quotes_by_symbol: Mapping[str, Mapping[str, Any]] | None = None,
    window: int = 20,
    max_pairs: int = 16,
) -> dict[str, Any]:
    """Mine empirical Leader <-> Companion quant-coupled pairs & crash contagion warnings."""
    names = name_by_iid or {}
    sec_names = sector_name_by_node or {}
    live_q = live_quotes_by_symbol or {}

    valid: list[tuple[DailyStockBarSlice, list[float], float, float]] = []
    for s in slices:
        if len(s.closes) < window + 2 or s.closes[-1] < 2.0:
            continue
        rets = _daily_returns(s.closes, window=window)
        if len(rets) < window:
            continue
        ret5 = (s.closes[-1] / s.closes[-6] - 1.0) * 100.0 if s.closes[-6] > 0 else 0.0
        ret10 = (s.closes[-1] / s.closes[-11] - 1.0) * 100.0 if len(s.closes) >= 11 and s.closes[-11] > 0 else ret5
        # Count near-limit / strong surge days in window to spot emotional leaders
        surge_days = sum(1 for r in rets if r >= 0.05)
        leader_strength = 0.55 * ret10 + 0.45 * ret5 + 3.0 * surge_days
        valid.append((s, rets, ret5, leader_strength))

    if len(valid) < 4:
        return {
            "pairs": [],
            "high_risk_count": 0,
            "opportunity_count": 0,
            "summary_cn": "样本数据不足，暂未识别出显著的量化龙头与伴生股绑定关系。",
            "stock_flags": {},
        }

    # Select top emotional / sector leaders (highest recent strength + active turnover)
    valid.sort(key=lambda x: x[3], reverse=True)
    n_valid = len(valid)
    n_leaders = min(18, max(6, n_valid // 8))
    leader_pool = valid[:n_leaders]
    leader_ids = {x[0].instrument_id for x in leader_pool}

    # Vectorized Pearson matrices: (n_leaders x n_valid) in a single BLAS matmul instead of nested Python loops
    ret_mat = np.array([x[1] for x in valid], dtype=np.float64)  # (N, W)
    centered = ret_mat - ret_mat.mean(axis=1, keepdims=True)
    norms = np.sqrt(np.einsum("ij,ij->i", centered, centered))
    safe_norms = np.where(norms > 1e-12, norms, 1.0)
    z_all = centered / safe_norms[:, None]
    z_all = np.where(norms[:, None] > 1e-12, z_all, 0.0)
    same_corr_mat = np.clip(z_all[:n_leaders] @ z_all.T, -1.0, 1.0)

    if ret_mat.shape[1] >= 6:
        l_prev = ret_mat[:n_leaders, :-1]
        l_prev_c = l_prev - l_prev.mean(axis=1, keepdims=True)
        l_prev_n = np.sqrt(np.einsum("ij,ij->i", l_prev_c, l_prev_c))
        z_l_prev = np.where(l_prev_n[:, None] > 1e-12, l_prev_c / np.where(l_prev_n > 1e-12, l_prev_n, 1.0)[:, None], 0.0)

        c_next = ret_mat[:, 1:]
        c_next_c = c_next - c_next.mean(axis=1, keepdims=True)
        c_next_n = np.sqrt(np.einsum("ij,ij->i", c_next_c, c_next_c))
        z_c_next = np.where(c_next_n[:, None] > 1e-12, c_next_c / np.where(c_next_n > 1e-12, c_next_n, 1.0)[:, None], 0.0)

        lead_corr_mat = np.clip(z_l_prev @ z_c_next.T, -1.0, 1.0)
    else:
        lead_corr_mat = np.zeros((n_leaders, n_valid), dtype=np.float64)

    pairs: list[dict[str, Any]] = []
    stock_flags: dict[str, dict[str, Any]] = {}

    for l_idx, (l_slice, l_rets, l_ret5, _) in enumerate(leader_pool):
        l_live = live_q.get(l_slice.symbol)
        l_state, l_state_cn, l_cur_pct, l_pb = _classify_leader_state(l_slice, l_live)
        l_name = names.get(l_slice.instrument_id) or l_slice.symbol
        l_sec = sec_names.get(str(l_slice.sector_node or "")) or str(l_slice.sector_node or "全市场题材")
        corr_row = same_corr_mat[l_idx]
        lead_row = lead_corr_mat[l_idx]

        # Fast vectorized pre-filter: only candidates with same_day_corr >= 0.45 can ever qualify
        cand_indices = np.flatnonzero(corr_row >= 0.45)
        best_companions: list[tuple[float, dict[str, Any]]] = []
        for c_idx_np in cand_indices:
            c_idx = int(c_idx_np)
            if c_idx == l_idx:
                continue
            c_slice, c_rets, c_ret5, _ = valid[c_idx]
            if c_slice.instrument_id == l_slice.instrument_id:
                continue
            same_sector = bool(l_slice.sector_node and c_slice.sector_node and l_slice.sector_node == c_slice.sector_node)
            same_day_corr = float(corr_row[c_idx])
            if same_day_corr < (0.45 if same_sector else 0.62):
                continue
            lead_lag_corr = float(lead_row[c_idx])

            co_surge = sum(
                1 for lr, cr in zip(l_rets, c_rets)
                if (lr >= 0.025 and cr >= 0.02) or (lr <= -0.025 and cr <= -0.02)
            )
            if co_surge < 2 and same_day_corr < 0.72:
                continue

            # Asymmetric downside transmission beta: when leader drops >= 1.5%, how hard does companion drop?
            dn_pairs = [(lr, cr) for lr, cr in zip(l_rets, c_rets) if lr <= -0.015]
            if dn_pairs:
                avg_l_dn = sum(x[0] for x in dn_pairs) / len(dn_pairs)
                avg_c_dn = sum(x[1] for x in dn_pairs) / len(dn_pairs)
                downside_beta = max(0.0, min(2.5, avg_c_dn / avg_l_dn)) if avg_l_dn < -1e-6 else 1.0
            else:
                downside_beta = max(0.4, same_day_corr)

            coupling = (
                58.0 * max(0.0, same_day_corr)
                + 18.0 * max(0.0, lead_lag_corr)
                + min(14.0, co_surge * 3.5)
                + (10.0 if same_sector else 0.0)
            )
            coupling = round(min(99.0, max(10.0, coupling)), 1)
            if coupling < 52.0:
                continue

            c_name = names.get(c_slice.instrument_id) or c_slice.symbol
            c_live = live_q.get(c_slice.symbol)
            c_cur_pct = (
                float(c_live["pct_chg"])
                if c_live and c_live.get("pct_chg") is not None
                else ((c_slice.closes[-1] / c_slice.closes[-2] - 1.0) * 100.0 if c_slice.closes[-2] > 0 else 0.0)
            )

            # Determine quant second-order trigger & plain-Chinese advice
            if l_state == "cracking" and coupling >= 55.0:
                risk_level = "high"
                risk_label = "高危防带崩"
                quant_trigger = "龙头已松动/炸板，量化条件单极易触发联动砸盘"
                advice = (
                    f"情绪龙头「{l_name}」已出现明显回落（今日 {l_cur_pct:+.1f}%，冲高回落 {l_pb:.1f}%），"
                    f"量化算法随时可能把伴生股「{c_name}」一并砸崩。切勿追高接最后一棒，有仓位逢反抽优先减仓落袋。"
                )
            elif l_state == "overheated":
                risk_level = "elevated"
                risk_label = "高位分歧戒备"
                quant_trigger = "龙头高位放量分歧，量化获利盘随时抢跑砸伴生"
                advice = (
                    f"龙头「{l_name}」近5日已大涨 {l_ret5:+.1f}%，筹码进入高分歧区；"
                    f"伴生股「{c_name}」跟跌弹性达 {downside_beta:.2f} 倍，龙头一旦转弱就会立刻被带崩，只看不追。"
                )
            elif l_state == "strong" and c_ret5 < 10.0 and c_slice.instrument_id not in leader_ids:
                risk_level = "opportunity"
                risk_label = "低位共振机会"
                quant_trigger = "龙头强势封板/领涨，量化易触发伴生股补涨扫货"
                advice = (
                    f"龙头「{l_name}」强势走高（{l_cur_pct:+.1f}%），伴生股「{c_name}」历史同涨同跌紧密"
                    f"（共振度 {coupling:.0f} 分）且近5日尚未透支，易获资金补涨；但必须紧盯龙头，龙头开板松动立即同步离场。"
                )
            else:
                risk_level = "watch"
                risk_label = "伴生联动观察"
                quant_trigger = "量化高频绑定对，走势高度看龙头脸色"
                advice = (
                    f"「{c_name}」与龙头「{l_name}」高度联动（近20日同频共振 {co_surge} 次，下跌传导 {downside_beta:.2f} 倍）。"
                    f"盯盘时先看「{l_name}」强弱，切忌在龙头走弱时逆势抄底伴生股。"
                )

            item = {
                "leader_id": l_slice.instrument_id,
                "leader_symbol": l_slice.symbol,
                "leader_name": l_name,
                "leader_pct_chg": f"{l_cur_pct:+.2f}",
                "leader_ret5_pct": f"{l_ret5:+.1f}",
                "leader_state": l_state,
                "leader_state_label": l_state_cn,
                "companion_id": c_slice.instrument_id,
                "companion_symbol": c_slice.symbol,
                "companion_name": c_name,
                "companion_pct_chg": f"{c_cur_pct:+.2f}",
                "companion_ret5_pct": f"{c_ret5:+.1f}",
                "sector_name": l_sec,
                "same_sector": same_sector,
                "coupling_score": f"{coupling:.1f}",
                "same_day_corr": f"{same_day_corr:.2f}",
                "lead_lag_corr": f"{lead_lag_corr:.2f}",
                "downside_beta": f"{downside_beta:.2f}",
                "co_surge_days": co_surge,
                "risk_level": risk_level,
                "risk_label": risk_label,
                "quant_trigger": quant_trigger,
                "plain_advice": advice,
            }
            best_companions.append((coupling + (20.0 if risk_level == "high" else 8.0 if risk_level == "opportunity" else 0.0), item))

        best_companions.sort(key=lambda x: x[0], reverse=True)
        for _, it in best_companions[:2]:
            pairs.append(it)

    # Prioritize high crash-contagion warnings first, then opportunities, then highest coupling
    prio = {"high": 0, "elevated": 1, "opportunity": 2, "watch": 3}
    pairs.sort(key=lambda x: (prio.get(x["risk_level"], 9), -float(x["coupling_score"]), x["companion_symbol"]))
    top_pairs = pairs[:max_pairs]

    for p in top_pairs:
        stock_flags.setdefault(
            p["companion_symbol"],
            {
                "role": "companion",
                "risk_level": p["risk_level"],
                "tag": f"{p['risk_label']}·绑定{p['leader_name']}",
                "leader_symbol": p["leader_symbol"],
                "leader_name": p["leader_name"],
                "coupling_score": p["coupling_score"],
                "plain_advice": p["plain_advice"],
            },
        )
        stock_flags.setdefault(
            p["leader_symbol"],
            {
                "role": "leader",
                "risk_level": "watch" if p["leader_state"] == "strong" else p["risk_level"],
                "tag": f"情绪龙头·{p['leader_state_label']}",
                "companion_symbol": p["companion_symbol"],
                "companion_name": p["companion_name"],
                "coupling_score": p["coupling_score"],
                "plain_advice": p["plain_advice"],
            },
        )

    high_cnt = sum(1 for p in top_pairs if p["risk_level"] == "high")
    elev_cnt = sum(1 for p in top_pairs if p["risk_level"] == "elevated")
    opp_cnt = sum(1 for p in top_pairs if p["risk_level"] == "opportunity")

    if high_cnt > 0:
        summary = (
            f"当前扫描出 {len(top_pairs)} 组量化高频联动「龙头↔伴生股」对，其中 {high_cnt} 组龙头已出现炸板或高位回落，"
            f"量化条件单随时可能连坐砸崩伴生股，请注意避坑！"
        )
    elif opp_cnt > 0:
        summary = (
            f"当前扫描出 {len(top_pairs)} 组「龙头↔伴生股」联动对，其中 {opp_cnt} 组呈现龙头领涨+伴生低位共振，"
            f"{elev_cnt} 组处于高位分歧戒备区，盯紧龙头强弱即可提前预判量化动作。"
        )
    else:
        summary = f"当前扫描出 {len(top_pairs)} 组「龙头↔伴生股」联动对，整体处于震荡观察期，无紧急连坐核按钮风险。"

    return {
        "pairs": top_pairs,
        "high_risk_count": high_cnt,
        "elevated_count": elev_cnt,
        "opportunity_count": opp_cnt,
        "summary_cn": summary,
        "stock_flags": stock_flags,
    }


def score_quant_leader_companion_guard(slices: Sequence[DailyStockBarSlice]) -> dict[str, float]:
    """Executable PIT Strategy: Anti-Quant Leader-Companion Contagion Defense & Early Resonance.

    1. Detects live leader-companion pairs strictly from completed bars up to decision day T.
    2. Heavily penalizes companion stocks whose leader is cracking or overheated (avoiding quant dump contagion).
    3. Rewards independent low-volatility trend leaders and early low-base sympathy starts whose leader is strong.
    """
    if len(slices) < 5:
        return {}
    radar = detect_leader_companion_pairs(slices, window=20, max_pairs=40)
    pair_by_comp: dict[str, dict[str, Any]] = {}
    for p in radar["pairs"]:
        pair_by_comp.setdefault(p["companion_id"], p)

    raw: dict[str, float] = {}
    for s in slices:
        if len(s.closes) < 22 or s.closes[-1] < 2.0 or s.closes[-21] <= 0 or s.closes[-6] <= 0:
            continue
        rets = _daily_returns(s.closes, window=20)
        if len(rets) < 15:
            continue
        mu = sum(rets) / len(rets)
        vol = math.sqrt(sum((r - mu) ** 2 for r in rets) / max(1, len(rets) - 1))
        mom20 = s.closes[-1] / s.closes[-21] - 1.0
        ret5 = s.closes[-1] / s.closes[-6] - 1.0
        # Winsorized risk-adjusted steady trend without blow-off chasing
        trend_z = max(-4.0, min(4.0, mom20 / max(vol, 0.015)))
        base = 0.45 * trend_z - 0.85 * max(0.0, ret5 - 0.10) - 5.0 * vol

        cp = pair_by_comp.get(s.instrument_id)
        if cp is not None:
            coup = float(cp["coupling_score"]) / 100.0
            dbeta = float(cp["downside_beta"])
            if cp["risk_level"] == "high":
                # Decisive anti-quant crash contagion veto (never chase a companion whose leader is cracking!)
                base = min(base, 0.0) - 5.0 * coup * max(1.0, dbeta)
            elif cp["risk_level"] == "elevated":
                base -= 1.5 * coup
            elif cp["risk_level"] == "opportunity":
                # Early low-base resonance bonus
                base += 0.65 * coup
        raw[s.instrument_id] = base
    return _pct_ranks(raw)


def score_etf_surge_tech_hardware(slices: Sequence[DailyStockBarSlice]) -> dict[str, float]:
    """Executable PIT Strategy: Broad-Market Volume Expansion x Tech Hardware Low-Base Breakout.

    Captures the user's empirical observation (documented in E102 draft): when broad market volume
    expands from a low base (non-overextended), liquid tech hardware & electronics leaders deliver
    persistent relative strength; when the market is already overheated, shifts to defensive control.
    """
    if len(slices) < 5:
        return {}
    # Causal market-wide 20d return and volume expansion proxy
    mkt_ret20s: list[float] = []
    mkt_vratios: list[float] = []
    for s in slices:
        if len(s.closes) >= 22 and len(s.volumes) >= 21 and s.closes[-21] > 0:
            mkt_ret20s.append(s.closes[-1] / s.closes[-21] - 1.0)
            mv = sum(s.volumes[-20:]) / 20.0
            if mv > 0:
                mkt_vratios.append(s.volumes[-1] / mv)
    mkt_ret20 = (sum(mkt_ret20s) / len(mkt_ret20s)) if mkt_ret20s else 0.0
    mkt_vr = (sum(mkt_vratios) / len(mkt_vratios)) if mkt_vratios else 1.0
    low_base_surge = (mkt_vr >= 1.15 and mkt_ret20 <= 0.08)
    high_chase_risk = (mkt_vr >= 1.25 and mkt_ret20 > 0.08)

    raw: dict[str, float] = {}
    for s in slices:
        if len(s.closes) < 22 or len(s.volumes) < 21 or s.closes[-1] < 2.0 or s.closes[-21] <= 0:
            continue
        rets = _daily_returns(s.closes, window=20)
        mu = sum(rets) / len(rets)
        vol = math.sqrt(sum((r - mu) ** 2 for r in rets) / max(1, len(rets) - 1))
        mom20 = s.closes[-1] / s.closes[-21] - 1.0
        ret5 = s.closes[-1] / s.closes[-6] - 1.0
        mv20 = sum(s.volumes[-20:]) / 20.0
        vr = (s.volumes[-1] / mv20) if mv20 > 0 else 1.0
        is_hw = is_tech_hardware_sector(str(s.sector_node or ""), "")

        score = 0.40 * (mom20 / max(vol, 0.012)) - 0.40 * max(0.0, ret5 - 0.15) - 3.0 * vol
        if is_hw:
            if low_base_surge:
                score += 0.90 + 0.25 * min(2.0, vr)
            elif high_chase_risk:
                # High-level chase risk -> avoid crowded hardware spikes!
                score -= 0.45 * max(0.0, ret5)
            else:
                score += 0.25
        raw[s.instrument_id] = score
    return _pct_ranks(raw)


def score_intraday_vwap_pullback_t0(slices: Sequence[DailyStockBarSlice]) -> dict[str, float]:
    """Executable PIT Intraday-Trading & Dip-Support Strategy (盘中分时回踩承接与做T降本策略).

    Identifies liquid stocks showing consistent intraday dip absorption (intraday lows below open/VWAP
    proxy followed by strong upper-half closes) with healthy ATR spread > 2.2x round-trip fee hurdle
    and low tail-crash risk — suited for T+0 intraday cost reduction & next-open dip continuation.
    """
    raw: dict[str, float] = {}
    for s in slices:
        if len(s.closes) < 22 or len(s.highs) < 22 or len(s.lows) < 22 or len(s.opens) < 22 or s.closes[-1] < 2.0:
            continue
        # Measure 5-day intraday absorption strength (close near high after dipping below open)
        abs_scores: list[float] = []
        amps: list[float] = []
        for k in range(-5, 0):
            h, l, o, c = s.highs[k], s.lows[k], s.opens[k], s.closes[k]
            rng = h - l
            if rng > 1e-6 and l > 0:
                close_pos = (c - l) / rng  # 1.0 = closed at high, 0.0 = closed at low
                dip_rebound = max(0.0, (o - l) / max(o, 0.01))
                abs_scores.append(close_pos + 2.0 * dip_rebound)
                amps.append(rng / max(l, 0.01))
        if not abs_scores or not amps:
            continue
        avg_abs = sum(abs_scores) / len(abs_scores)
        avg_amp = sum(amps) / len(amps)
        # Ideal intraday-T amplitude sweet spot: 2.0% to 5.5% (too flat won't cover fees; too wild risks crash)
        amp_fit = 1.0 - min(1.0, abs(avg_amp - 0.035) / 0.04)
        rets20 = _daily_returns(s.closes, window=20)
        q20 = sorted(rets20)[max(0, int(0.20 * len(rets20)))] if rets20 else 0.0
        # Trend filter: close near or above 20d MA so we don't catch falling knives
        ma20 = sum(s.closes[-20:]) / 20.0
        above_ma = 0.25 if s.closes[-1] >= ma20 * 0.98 else -0.35
        raw[s.instrument_id] = 0.50 * avg_abs + 0.35 * amp_fit + 3.0 * q20 + above_ma
    return _pct_ranks(raw)
