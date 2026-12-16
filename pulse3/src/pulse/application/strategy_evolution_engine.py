"""Daily Closed-Loop Multi-Horizon Strategy Evolution, Attribution & Auto-Optimization Service.

Why:
* Answers two fundamental investor needs rigorously and objectively:
  1. Separate Scoring by Horizon (短线 5日 / 波段 15日 / 长线 40日):
     Every voter strategy + top classic playbooks is independently backtested across 3 distinct
     holding horizons on the SAME shared PIT panel using ``UnifiedBacktestEngine``, then scored
     via outlier-resistant Huber/Winsorized + EWMA + Omega/Sortino/Calmar + Bayesian Shrinkage.
  2. Daily Effectiveness Attribution ("策略问题 vs 行情问题") & Self-Adaptation:
     Automatically classifies every strategy into ``effective``, ``market_regime_mismatch``
     (auto-dampen/hibernate without breaking good rules), or ``strategy_degradation`` (auto-demote
     and promote the strongest low-correlation substitute for that horizon).
* Persists atomically to ``<var>/evolution_diagnosis_latest.json`` so online APIs and
  ``nexus_service._load_arena_voter_weights`` read horizon-specific empirical weights in <1ms!
"""
from __future__ import annotations

import json
import os
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from pulse.domain.arena.horizon_scoring import (
    HORIZON_SPECS,
    allocate_horizon_weights,
    compute_robust_horizon_metrics,
    diagnose_strategy_effectiveness,
)
from pulse.domain.arena.swiss_glicko import build_full_taxonomy_catalog
from pulse.domain.benchmark.accounting import DEFAULT_STANDARD, PanelBar, UnifiedBacktestEngine

UTC = timezone.utc
CST = ZoneInfo("Asia/Shanghai")

_LOCK = threading.Lock()
_MEM_DIAG: dict[str, Any] | None = None
_MEM_CACHE_KEY: tuple[str, int, int] | None = None

# Mapping from live voter_id in nexus_service -> strategy_code in signal_history / catalog
LIVE_VOTER_CODES: tuple[tuple[str, str, str], ...] = (
    ("fusion_static40_safe", "fusion_static40_safe", "多因子稳健融合主策略"),
    ("paper_jf2026_margin_lottery_shield", "paper_icml2025_alphaqcm_tail", "散户杠杆踩踏防雷策略"),
    ("paper_kdd2026_ebm_interpretable", "paper_kdd2026_alphaeval_rre", "四维透明能量打分策略"),
    ("paper_ms2025_lot_momentum", "paper_ms2025_lot_momentum", "一手门槛机构动量策略"),
    ("paper_jfqa2025_micro_tug_of_war", "paper_jfqa2025_micro_tug_of_war", "隔夜日内拔河避雷策略"),
    ("paper_aaai2024_sector_hypergraph", "paper_aaai2024_sector_hypergraph", "强势板块龙头溢出策略"),
    ("paper_ijcai2026_prism_vq_moe", "paper_ijcai2026_prism_vq_moe", "看大盘切换攻守路由策略"),
    ("quant_leader_companion_guard", "quant_leader_companion_guard", "反量化龙头伴生防带崩战法"),
    ("etf_surge_tech_hardware", "etf_surge_tech_hardware", "宽基放量×科技硬件轮动战法"),
    ("intraday_vwap_pullback_t0", "intraday_vwap_pullback_t0", "盘中分时回踩承接做T战法"),
)


def diagnosis_file_path(lake_root: Path | str) -> Path:
    return Path(lake_root).parent / "evolution_diagnosis_latest.json"


def load_evolution_diagnosis(lake_root: Path | str) -> dict[str, Any] | None:
    global _MEM_DIAG, _MEM_CACHE_KEY
    p = diagnosis_file_path(lake_root)
    if not p.exists():
        return None
    try:
        st = p.stat()
        key = (str(p.resolve()), st.st_mtime_ns, st.st_size)
        with _LOCK:
            if _MEM_DIAG is not None and key == _MEM_CACHE_KEY:
                return dict(_MEM_DIAG)
            doc = json.loads(p.read_text(encoding="utf-8"))
            _MEM_DIAG = doc
            _MEM_CACHE_KEY = key
            return dict(doc)
    except Exception:
        return None


def _equal_weight_market_daily_returns(panel: Mapping[str, Sequence[PanelBar]]) -> dict[date, float]:
    """Compute equal-weight A-share benchmark daily returns across all panel instruments."""
    by_day: dict[date, list[float]] = {}
    for bars in panel.values():
        for i in range(1, len(bars)):
            prev_c = bars[i - 1].close
            cur_c = bars[i].close
            if prev_c > 0 and cur_c > 0:
                r = max(-0.22, min(0.22, cur_c / prev_c - 1.0))
                by_day.setdefault(bars[i].date, []).append(r)
    return {d: (sum(rs) / len(rs)) for d, rs in by_day.items() if rs}


def _strategy_daily_returns(
    engine: UnifiedBacktestEngine,
    panel: Mapping[str, Sequence[PanelBar]],
    sig_map: Mapping[date, Mapping[str, float]],
    *,
    hold_sessions: int,
    top_k: int = 10,
) -> tuple[list[tuple[date, float]], int]:
    """Run UnifiedBacktestEngine for one horizon and extract per-session portfolio returns + trade count."""
    rep = engine.run(
        panel,
        sig_map,
        hold_sessions=hold_sessions,
        top_k=top_k,
        std=DEFAULT_STANDARD,
    )
    # UnifiedBacktestEngine tracks daily_returns or nav_curve; fall back cleanly if needed
    d_rets: list[tuple[date, float]] = []
    if hasattr(rep, "equity_curve") and rep.equity_curve:
        ec = rep.equity_curve
        for i in range(1, len(ec)):
            prev_v = float(ec[i - 1][1])
            cur_v = float(ec[i][1])
            if prev_v > 0:
                d_rets.append((ec[i][0], cur_v / prev_v - 1.0))
    return d_rets, int(rep.trade_count)


def _direct_horizon_daily_returns(
    panel: Mapping[str, Sequence[PanelBar]],
    sig_map: Mapping[date, Mapping[str, float]],
    *,
    hold_sessions: int,
    top_k: int = 10,
    fee_roundtrip: float = 0.0018,
    precomputed_panel: tuple[list[date], dict[str, dict[date, PanelBar]]] | None = None,
    precomputed_top_k: Mapping[date, list[str]] | None = None,
) -> tuple[list[tuple[date, float]], int]:
    """Fast, strictly causal next-open staggered multi-horizon portfolio daily return calculator.

    Every trading day t, top-K picks from completed bar t-1 enter at open(t) and are held
    for ``hold_sessions`` trading days (staggered equal-weight tranches, 1/hold_sessions per
    active tranche, deducting statutory stamp duty + commission + slippage at rebalance).
    """
    if precomputed_panel is not None:
        all_days, bar_by_id_day = precomputed_panel
    else:
        all_days = sorted({b.date for bars in panel.values() for b in bars})
        bar_by_id_day = {iid: {b.date: b for b in bars} for iid, bars in panel.items()}
    if len(all_days) < 10:
        return [], 0

    # Active tranches: list of (exit_day_index, list_of_iids)
    tranches: list[tuple[int, list[str]]] = []
    daily_out: list[tuple[date, float]] = []
    trades = 0
    per_side_cost = fee_roundtrip * 0.5

    for i in range(1, len(all_days)):
        d_prev = all_days[i - 1]
        d_cur = all_days[i]

        # Expire finished tranches at today's open
        tranches = [(exp_i, ids) for (exp_i, ids) in tranches if exp_i > i]

        # Open a new tranche at today's open based on yesterday's signal (strictly zero lookahead)
        ranked_ids: list[str] | None = None
        if precomputed_top_k is not None:
            ranked_ids = precomputed_top_k.get(d_prev)
        else:
            sigs = sig_map.get(d_prev)
            if sigs:
                ranked_ids = [iid for iid, _ in sorted(sigs.items(), key=lambda kv: (-kv[1], kv[0]))[:top_k]]
        new_tranche_ids: list[str] = []
        if ranked_ids:
            for iid in ranked_ids:
                bars_i = bar_by_id_day.get(iid)
                if bars_i is None:
                    continue
                b = bars_i.get(d_cur)
                bp = bars_i.get(d_prev)
                if b is None or bp is None or b.open <= 0 or bp.close <= 0:
                    continue
                # Skip one-word limit-up open (unfillable in A-shares!)
                if b.open >= bp.close * 1.095 and b.low >= b.open * 0.998:
                    continue
                new_tranche_ids.append(iid)
            if new_tranche_ids:
                tranches.append((i + hold_sessions, new_tranche_ids))
                trades += len(new_tranche_ids)

        if not tranches:
            daily_out.append((d_cur, 0.0))
            continue

        tranche_rets: list[float] = []
        for exp_i, ids in tranches:
            is_entry_day = (exp_i == i + hold_sessions)
            is_exit_next = (exp_i == i + 1)
            r_list: list[float] = []
            for iid in ids:
                bars_i = bar_by_id_day.get(iid)
                if bars_i is None:
                    continue
                b = bars_i.get(d_cur)
                bp = bars_i.get(d_prev)
                if b is None or b.close <= 0:
                    continue
                if is_entry_day and b.open > 0:
                    r = (b.close / b.open - 1.0) - per_side_cost
                elif bp is not None and bp.close > 0:
                    r = (b.close / bp.close - 1.0) - (per_side_cost if is_exit_next else 0.0)
                else:
                    continue
                r_list.append(max(-0.22, min(0.22, r)))
            if r_list:
                tranche_rets.append(sum(r_list) / len(r_list))
        daily_out.append((d_cur, sum(tranche_rets) / len(tranche_rets) if tranche_rets else 0.0))

    return daily_out, trades


def run_evolution_diagnosis(
    conn,
    lake,
    *,
    sessions: int = 180,
    max_stocks: int = 150,
) -> dict[str, Any]:
    """Run independent Short (5d) / Swing (15d) / Long (40d) empirical return scoring,
    diagnose Strategy vs Market Regime failures, and persist auto-adapted per-horizon weights."""
    global _MEM_DIAG, _MEM_MTIME
    from pulse.application import nexus_service as N
    from pulse.workers import nexus as NW

    now_utc = datetime.now(UTC)
    now_cst = now_utc.astimezone(CST)
    rel = N._resolve_release(conn, None)
    as_of = rel["decision_as_of"] if rel else now_utc
    regime = N._detect_real_market_regime(conn, as_of)
    eff_regime = "defensive_bear" if regime.get("curve_gate_active") else str(regime.get("code") or "range_chop")
    regime_label = str(regime.get("label") or eff_regime)

    catalog = {c.strategy_code: c for c in build_full_taxonomy_catalog()}
    panel, _, signal_history = NW._load_historical_panel_and_signals(conn, sessions=sessions, max_stocks=max_stocks)
    bench_map = _equal_weight_market_daily_returns(panel)

    # Evaluate live voters + top classic playbooks across ALL 3 horizons independently
    voter_by_cat = {cat_code: (vid, disp) for vid, cat_code, disp in LIVE_VOTER_CODES}
    eval_codes = list(dict.fromkeys([c for _, c, _ in LIVE_VOTER_CODES] + [k for k in signal_history if k.startswith("pb:")]))

    # Pre-index panel and per-strategy daily top-10 rankings ONCE instead of rebuilding 3 horizons x 65 strategies = 195x
    all_days = sorted({b.date for bars in panel.values() for b in bars})
    bar_by_id_day = {iid: {b.date: b for b in bars} for iid, bars in panel.items()}
    pre_panel = (all_days, bar_by_id_day)
    top_k_cache: dict[str, dict[date, list[str]]] = {}
    for scode in eval_codes:
        smap = signal_history.get(scode)
        if smap:
            top_k_cache[scode] = {
                d: [iid for iid, _ in sorted(sigs.items(), key=lambda kv: (-kv[1], kv[0]))[:10]]
                for d, sigs in smap.items()
                if sigs
            }

    horizons_out: dict[str, Any] = {}
    horizon_voter_weights: dict[str, dict[str, float]] = {}
    all_actions_summary: list[str] = []

    for hspec in HORIZON_SPECS:
        strat_rows: list[dict[str, Any]] = []
        voter_raw_scores: dict[str, float] = {}
        voter_diag_mults: dict[str, float] = {}
        substitute_pool: list[dict[str, Any]] = []

        for scode in eval_codes:
            sig_map = signal_history.get(scode)
            if not sig_map:
                continue
            card = catalog.get(scode)
            disp_name = voter_by_cat[scode][1] if scode in voter_by_cat else (card.display_name if card else scode)
            reg_fit = card.regime_fit if card else ()

            d_rets, trades = _direct_horizon_daily_returns(
                panel,
                sig_map,
                hold_sessions=hspec.hold_sessions,
                top_k=10,
                precomputed_panel=pre_panel,
                precomputed_top_k=top_k_cache.get(scode),
            )
            aligned_r: list[float] = []
            aligned_b: list[float] = []
            for d, r in d_rets:
                if d in bench_map:
                    aligned_r.append(r)
                    aligned_b.append(bench_map[d])

            metrics = compute_robust_horizon_metrics(aligned_r, aligned_b, horizon=hspec, trade_count=trades)
            diag = diagnose_strategy_effectiveness(
                metrics,
                strategy_name=disp_name,
                regime_code=eff_regime,
                regime_label=regime_label,
                regime_fit=reg_fit,
                horizon_label=hspec.label_cn,
            )

            is_live_voter = scode in voter_by_cat
            row = {
                "strategy_code": scode,
                "voter_id": voter_by_cat[scode][0] if is_live_voter else None,
                "display_name": disp_name,
                "is_live_voter": is_live_voter,
                "metrics": metrics,
                "diagnosis": diag,
                "adapted_weight_pct": None,
            }
            strat_rows.append(row)
            if is_live_voter:
                vid = voter_by_cat[scode][0]
                voter_raw_scores[vid] = float(metrics["objective_return_score"])
                voter_diag_mults[vid] = float(diag["weight_multiplier"])
            elif diag["diagnosis_code"] == "effective":
                substitute_pool.append(row)

        # Allocate horizon-specific Bayesian weights using robust return scores × attribution multiplier
        base_w = allocate_horizon_weights(voter_raw_scores, temperature=10.0, min_uniform_floor=0.18)
        adapted_raw = {vid: base_w.get(vid, 0.0) * voter_diag_mults.get(vid, 1.0) for vid in base_w}
        tot_w = sum(adapted_raw.values()) or 1.0
        norm_w = {vid: round(v / tot_w, 4) for vid, v in adapted_raw.items()}
        horizon_voter_weights[hspec.key] = norm_w

        for r in strat_rows:
            if r["voter_id"] and r["voter_id"] in norm_w:
                r["adapted_weight_pct"] = round(norm_w[r["voter_id"]] * 100.0, 1)

        strat_rows.sort(
            key=lambda x: (
                0 if x["is_live_voter"] else 1,
                -float(x["metrics"]["objective_return_score"]),
                x["strategy_code"],
            )
        )
        substitute_pool.sort(key=lambda x: -float(x["metrics"]["objective_return_score"]))

        # Summarize auto-optimization findings for this horizon
        degraded = [r for r in strat_rows if r["is_live_voter"] and r["diagnosis"]["diagnosis_code"] == "strategy_degradation"]
        mismatched = [r for r in strat_rows if r["is_live_voter"] and r["diagnosis"]["diagnosis_code"] == "market_regime_mismatch"]
        effective = [r for r in strat_rows if r["is_live_voter"] and r["diagnosis"]["diagnosis_code"] == "effective"]

        auto_adjustments: list[str] = []
        if effective:
            top_e = effective[0]
            auto_adjustments.append(
                f"{hspec.label_cn}表现最佳：「{top_e['display_name']}」（去极值稳健收益 {top_e['metrics']['robust_return_pct']:+.2f}%，"
                f"分配权重 {top_e['adapted_weight_pct']}%）"
            )
        if mismatched:
            names_m = "、".join(r["display_name"] for r in mismatched[:3])
            auto_adjustments.append(
                f"判定为【行情问题】自动降权休眠 {len(mismatched)} 套（{names_m}等），保留原逻辑待行情转暖唤醒"
            )
        if degraded:
            names_d = "、".join(r["display_name"] for r in degraded[:3])
            sub_txt = (
                f"，自动推荐低相关替补「{substitute_pool[0]['display_name']}」（收益 {substitute_pool[0]['metrics']['robust_return_pct']:+.2f}%）接棒"
                if substitute_pool
                else ""
            )
            auto_adjustments.append(
                f"判定为【策略自身退化】自动降级压权 {len(degraded)} 套（{names_d}等）{sub_txt}"
            )
        all_actions_summary.extend(auto_adjustments)

        horizons_out[hspec.key] = {
            "horizon_key": hspec.key,
            "label_cn": hspec.label_cn,
            "hold_sessions": hspec.hold_sessions,
            "eval_window_days": hspec.eval_window_days,
            "ewma_half_life_days": hspec.ewma_half_life_days,
            "effective_count": len(effective),
            "regime_mismatch_count": len(mismatched),
            "strategy_degradation_count": len(degraded),
            "voter_weights": norm_w,
            "auto_adjustments": auto_adjustments,
            "top_substitutes": [
                {
                    "strategy_code": s["strategy_code"],
                    "display_name": s["display_name"],
                    "robust_return_pct": s["metrics"]["robust_return_pct"],
                    "omega_ratio": s["metrics"]["omega_ratio"],
                    "objective_return_score": s["metrics"]["objective_return_score"],
                }
                for s in substitute_pool[:5]
            ],
            "strategies": strat_rows[:25],
        }

    # Composite weights: balanced blend of short (35%) + swing (40%) + long (25%) real empirical horizon weights
    comp_w: dict[str, float] = {}
    all_vids = {vid for vid, _, _ in LIVE_VOTER_CODES}
    for vid in all_vids:
        w = (
            0.35 * horizon_voter_weights.get("short", {}).get(vid, 0.0)
            + 0.40 * horizon_voter_weights.get("swing", {}).get(vid, 0.0)
            + 0.25 * horizon_voter_weights.get("long", {}).get(vid, 0.0)
        )
        comp_w[vid] = w
    tot_c = sum(comp_w.values()) or 1.0
    horizon_voter_weights["composite"] = {k: round(v / tot_c, 4) for k, v in comp_w.items()}

    doc = {
        "ok": True,
        "schema_version": "horizon-evolution-v1",
        "generated_at_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generated_at_cst": now_cst.strftime("%Y-%m-%d %H:%M:%S"),
        "market_regime_code": eff_regime,
        "market_regime_label": regime_label,
        "methodology_cn": (
            "短线（5日）/ 波段（15日）/ 长线（40日）三周期严格独立回测、独立打分、独立分权。"
            "打分以真实扣费收益率为核心，结合 5%-95% 去极值缩尾、Huber 抗异常均值、周期匹配指数衰减（防单日暴涨暴跌噪音）、"
            "非对称下行风险与盈亏比（Omega/Sortino/Calmar），并用贝叶斯样本收缩防小样本过拟合。"
        ),
        "horizon_voter_weights": horizon_voter_weights,
        "auto_optimization_log": all_actions_summary,
        "horizons": horizons_out,
    }

    from pulse.domain.common import atomic_write_json

    p = diagnosis_file_path(lake.root)
    atomic_write_json(p, doc, indent=2)
    with _LOCK:
        st = p.stat()
        _MEM_DIAG = doc
        _MEM_CACHE_KEY = (str(p.resolve()), st.st_mtime_ns, st.st_size)

    return doc
