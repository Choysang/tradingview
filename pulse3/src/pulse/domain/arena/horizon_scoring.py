"""Horizon-Specific Outlier-Resistant Strategy Return Scoring, Bayesian Weighting & Failure Attribution.

Scientific Foundation (cross-checked against institutional multi-strategy quant literature):
1. Strict Horizon Separation (Short 5d / Swing 15d / Long 40d):
   Strategies behave very differently across holding horizons; each strategy is backtested
   and scored SEPARATELY per horizon rather than sharing one blended score.
2. Outlier-Resistant Return Estimation (Prevents 1-day lucky spikes from corrupting ranks):
   - 5%-95% Winsorization + iterative Huber M-estimator (dampens extreme single-day tail noise).
   - Horizon-matched Exponentially Weighted Moving Average (EWMA) return (half-life: Short=20d,
     Swing=45d, Long=75d) so scores reflect recent regime effectiveness without 1-day whipsaw.
3. Asymmetric Downside-Aware Return Quality:
   - Omega Ratio (total gains / total losses above 0 threshold; non-parametric, handles fat tails).
   - Sortino Ratio (penalizes downside deviation only, never punishing upside breakouts).
   - Calmar Ratio (return / max drawdown).
4. Bayesian Shrinkage Weighting + RAM Worst-Case Floor:
   Shrinks noisy/low-sample strategy return scores toward neutral prior via ``n / (n + n_prior)``,
   converting per-horizon robust return scores into smooth, non-concentrated voter weights.
5. 2x2 Failure Attribution ("Is it a Strategy Problem or a Market Regime Problem?"):
   Separates ``effective`` vs ``market_regime_mismatch`` (auto-hibernate/dampen weight without
   destroying parameters) vs ``strategy_degradation`` (auto-demote & promote stronger orthogonal
   substitute from the empirical pool).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence


@dataclass(frozen=True)
class HorizonSpec:
    key: str
    label_cn: str
    hold_sessions: int
    eval_window_days: int
    ewma_half_life_days: float
    prior_trade_shrink: float


HORIZON_SPECS: tuple[HorizonSpec, ...] = (
    HorizonSpec(key="short", label_cn="短线（持有5个交易日）", hold_sessions=5, eval_window_days=60, ewma_half_life_days=20.0, prior_trade_shrink=12.0),
    HorizonSpec(key="swing", label_cn="波段（持有15个交易日）", hold_sessions=15, eval_window_days=120, ewma_half_life_days=45.0, prior_trade_shrink=8.0),
    HorizonSpec(key="long", label_cn="长线（持有40个交易日）", hold_sessions=40, eval_window_days=180, ewma_half_life_days=75.0, prior_trade_shrink=5.0),
)

HORIZON_BY_KEY: dict[str, HorizonSpec] = {h.key: h for h in HORIZON_SPECS}


def winsorize(values: Sequence[float], lower_q: float = 0.05, upper_q: float = 0.95) -> list[float]:
    clean = [float(v) for v in values if v is not None and math.isfinite(v)]
    if len(clean) < 5:
        return clean
    s = sorted(clean)
    n = len(s)
    lo = s[max(0, int(lower_q * (n - 1)))]
    hi = s[min(n - 1, int(upper_q * (n - 1)))]
    return [min(hi, max(lo, v)) for v in clean]


def huber_location(values: Sequence[float], *, k: float = 1.345, max_iter: int = 20) -> float:
    """Iterative Huber M-estimator (outlier-resistant robust mean)."""
    clean = [float(v) for v in values if v is not None and math.isfinite(v)]
    if not clean:
        return 0.0
    if len(clean) <= 2:
        return sum(clean) / len(clean)
    s = sorted(clean)
    n = len(s)
    med = s[n // 2] if n % 2 == 1 else 0.5 * (s[n // 2 - 1] + s[n // 2])
    abs_dev = sorted(abs(x - med) for x in clean)
    mad = abs_dev[n // 2] if n % 2 == 1 else 0.5 * (abs_dev[n // 2 - 1] + abs_dev[n // 2])
    scale = max(1.4826 * mad, 1e-6)
    mu = med
    for _ in range(max_iter):
        num = 0.0
        den = 0.0
        for x in clean:
            r = x - mu
            a = abs(r)
            w = 1.0 if a <= k * scale else (k * scale / a)
            num += w * x
            den += w
        if den <= 1e-12:
            break
        nxt = num / den
        if abs(nxt - mu) <= 1e-7:
            mu = nxt
            break
        mu = nxt
    return mu


def ewma_mean(values: Sequence[float], *, half_life: float) -> float:
    """Exponentially weighted mean giving higher weight to recent observations."""
    clean = [float(v) for v in values if v is not None and math.isfinite(v)]
    if not clean:
        return 0.0
    hl = max(1.0, float(half_life))
    decay = math.log(2.0) / hl
    n = len(clean)
    num = 0.0
    den = 0.0
    for idx, v in enumerate(clean):
        age = (n - 1) - idx
        w = math.exp(-decay * age)
        num += w * v
        den += w
    return num / den if den > 1e-12 else 0.0


def compute_robust_horizon_metrics(
    daily_returns: Sequence[float],
    bench_daily_returns: Sequence[float],
    *,
    horizon: HorizonSpec,
    trade_count: int,
) -> dict[str, Any]:
    """Compute outlier-resistant return metrics and 0-100 objective return score for one horizon."""
    n = min(len(daily_returns), len(bench_daily_returns))
    if n < 5 or trade_count <= 0:
        return {
            "sessions": n,
            "trade_count": trade_count,
            "raw_return_pct": None,
            "bench_return_pct": None,
            "excess_return_pct": None,
            "robust_return_pct": None,
            "ewma_return_pct": None,
            "omega_ratio": None,
            "sortino_ratio": None,
            "calmar_ratio": None,
            "max_drawdown_pct": None,
            "win_day_rate_pct": None,
            "shrinkage_factor": 0.0,
            "objective_return_score": 50.0,
        }

    # Restrict to the horizon's evaluation window
    w_len = min(n, horizon.eval_window_days)
    r_seq = [float(x) for x in daily_returns[-w_len:]]
    b_seq = [float(x) for x in bench_daily_returns[-w_len:]]
    ex_seq = [r - b for r, b in zip(r_seq, b_seq)]

    # Compounded raw & benchmark cumulative returns
    nav = 1.0
    peak = 1.0
    max_dd = 0.0
    b_nav = 1.0
    for r, b in zip(r_seq, b_seq):
        nav *= (1.0 + max(-0.25, min(0.25, r)))
        b_nav *= (1.0 + max(-0.25, min(0.25, b)))
        if nav > peak:
            peak = nav
        dd = (peak - nav) / peak if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd

    raw_ret_pct = (nav - 1.0) * 100.0
    bench_ret_pct = (b_nav - 1.0) * 100.0
    excess_ret_pct = raw_ret_pct - bench_ret_pct

    # Outlier-resistant return: 5%-95% winsorized + Huber M-estimator scaled to horizon window
    win_r = winsorize(r_seq, 0.05, 0.95)
    win_ex = winsorize(ex_seq, 0.05, 0.95)
    huber_daily_r = huber_location(win_r)
    huber_daily_ex = huber_location(win_ex)
    ewma_daily_r = ewma_mean(win_r, half_life=horizon.ewma_half_life_days)
    ewma_daily_ex = ewma_mean(win_ex, half_life=horizon.ewma_half_life_days)

    robust_ret_pct = ((1.0 + huber_daily_r) ** w_len - 1.0) * 100.0
    ewma_ret_pct = ((1.0 + ewma_daily_r) ** w_len - 1.0) * 100.0
    robust_ex_pct = ((1.0 + huber_daily_ex) ** w_len - 1.0) * 100.0
    ewma_ex_pct = ((1.0 + ewma_daily_ex) ** w_len - 1.0) * 100.0

    # Non-parametric Omega ratio (total gains / total losses on winsorized series)
    gains = sum(r for r in win_r if r > 0.0)
    losses = sum(-r for r in win_r if r < 0.0)
    omega = min(5.0, gains / max(losses, 1e-5)) if (gains > 0 or losses > 0) else 1.0

    # Downside-only Sortino ratio (annualized 242 trading days)
    dn_sq = [min(0.0, r) ** 2 for r in win_r]
    dn_dev = math.sqrt(sum(dn_sq) / max(1, len(dn_sq)))
    sortino = max(-5.0, min(6.0, (huber_daily_r / max(dn_dev, 0.002)) * math.sqrt(242.0)))

    # Calmar ratio (annualized robust return / max drawdown)
    ann_robust = ((1.0 + huber_daily_r) ** 242 - 1.0) * 100.0
    calmar = max(-5.0, min(8.0, ann_robust / max(max_dd * 100.0, 2.0)))

    win_days = sum(1 for r in r_seq if r > 0.0)
    win_rate = (win_days / max(1, len(r_seq))) * 100.0

    # Return-first objective composite (scaled cleanly to 0..100, resistant to 1-day outliers):
    # 45% robust absolute return + 30% robust & EWMA excess return vs market + 15% Omega payoff + 10% Calmar/Sortino drawdown protection
    blended_ret_signal = 0.55 * robust_ret_pct + 0.45 * ewma_ret_pct
    blended_ex_signal = 0.55 * robust_ex_pct + 0.45 * ewma_ex_pct

    # Sigmoid-bounded normalization so extreme fat tails can never explode scores
    ret_pts = 50.0 + 38.0 * math.tanh(blended_ret_signal / 18.0)
    ex_pts = 50.0 + 38.0 * math.tanh(blended_ex_signal / 14.0)
    omega_pts = 50.0 + 35.0 * math.tanh((omega - 1.0) / 0.65)
    risk_pts = 50.0 + 30.0 * math.tanh((0.5 * sortino + 0.5 * calmar) / 2.2)

    raw_score = 0.42 * ret_pts + 0.33 * ex_pts + 0.15 * omega_pts + 0.10 * risk_pts

    # Bayesian shrinkage toward neutral prior (50.0) when trade count is small
    shrink = trade_count / (trade_count + horizon.prior_trade_shrink)
    shrunk_score = 50.0 + shrink * (raw_score - 50.0)

    return {
        "sessions": w_len,
        "trade_count": int(trade_count),
        "raw_return_pct": round(raw_ret_pct, 2),
        "bench_return_pct": round(bench_ret_pct, 2),
        "excess_return_pct": round(excess_ret_pct, 2),
        "robust_return_pct": round(robust_ret_pct, 2),
        "ewma_return_pct": round(ewma_ret_pct, 2),
        "robust_excess_pct": round(robust_ex_pct, 2),
        "omega_ratio": round(omega, 2),
        "sortino_ratio": round(sortino, 2),
        "calmar_ratio": round(calmar, 2),
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "win_day_rate_pct": round(win_rate, 1),
        "shrinkage_factor": round(shrink, 2),
        "objective_return_score": round(max(5.0, min(98.0, shrunk_score)), 1),
    }


def allocate_horizon_weights(
    score_by_strategy: Mapping[str, float],
    *,
    temperature: float = 10.0,
    min_uniform_floor: float = 0.18,
) -> dict[str, float]:
    """Convert horizon-specific Bayesian-shrunk return scores into stable portfolio weights (Softmax + RAM floor)."""
    if not score_by_strategy:
        return {}
    n = len(score_by_strategy)
    temp = max(2.0, float(temperature))
    max_s = max(score_by_strategy.values())
    exps = {k: math.exp(max(-20.0, min(0.0, (float(v) - max_s) / temp))) for k, v in score_by_strategy.items()}
    tot = sum(exps.values()) or 1.0
    eps = max(0.0, min(0.5, float(min_uniform_floor)))
    unif = 1.0 / n
    return {k: round((1.0 - eps) * (exps[k] / tot) + eps * unif, 4) for k in score_by_strategy}


def diagnose_strategy_effectiveness(
    metrics: Mapping[str, Any],
    *,
    strategy_name: str,
    regime_code: str,
    regime_label: str,
    regime_fit: Sequence[str],
    horizon_label: str,
) -> dict[str, Any]:
    """2x2 Attribution: distinguish 'Effective' vs 'Market Regime Mismatch (行情问题)' vs 'Strategy Degradation (策略问题)'."""
    rob_ret = metrics.get("robust_return_pct")
    rob_ex = metrics.get("robust_excess_pct")
    bench_ret = metrics.get("bench_return_pct")
    omega = metrics.get("omega_ratio")
    score = float(metrics.get("objective_return_score") or 50.0)
    trades = int(metrics.get("trade_count") or 0)

    if rob_ret is None or trades < 3:
        return {
            "diagnosis_code": "insufficient_sample",
            "diagnosis_label": "样本积累中",
            "cause_type": "待观测",
            "auto_action": "保持低仓位观察，待成交样本充足后再调权",
            "weight_multiplier": 0.70,
            "plain_reason": f"该战法在{horizon_label}近期触发次数较少（仅 {trades} 笔），暂按保守先验处理，防止被偶然波动误导。",
        }

    in_fit = (not regime_fit) or (regime_code in regime_fit)
    bear_or_weak_market = (regime_code == "defensive_bear") or (bench_ret is not None and float(bench_ret) <= -2.0)

    # Case 1: Clearly effective (positive robust return OR beats market meaningfully with healthy Omega)
    if (float(rob_ret) >= 0.5 and float(omega or 1.0) >= 1.0) or (float(rob_ex or 0.0) >= 1.5 and score >= 52.0):
        return {
            "diagnosis_code": "effective",
            "diagnosis_label": "运行有效 · 主力增配",
            "cause_type": "战法有效",
            "auto_action": "保持或提升该周期话语权，继续担任选股主力",
            "weight_multiplier": 1.15 if score >= 62.0 else 1.02,
            "plain_reason": (
                f"在{horizon_label}去极值稳健收益 {float(rob_ret):+.2f}%（跑赢大盘 {float(rob_ex or 0.0):+.2f}%，"
                f"盈亏比 {float(omega or 1.0):.2f}），表现扎实可靠。"
            ),
        }

    # Case 2: Market Regime Mismatch ("行情问题，不是策略坏了！")
    if (not in_fit) or (bear_or_weak_market and float(rob_ex or 0.0) >= -4.5):
        return {
            "diagnosis_code": "market_regime_mismatch",
            "diagnosis_label": "行情不匹配 · 自动降权休眠",
            "cause_type": "行情问题（非策略失效）",
            "auto_action": "不乱改策略参数！自动将当前话语权调降至 0.45 倍休眠避险，待擅长行情回归自动唤醒",
            "weight_multiplier": 0.45,
            "plain_reason": (
                f"当前大盘处于「{regime_label}」（基准 {float(bench_ret or 0.0):+.2f}%），"
                f"不在「{strategy_name}」最擅长的行情窗口内；亏损主要由系统性行情引起，策略本身逻辑未坏，只需缩减权重休眠保护。"
            ),
        }

    # Case 3: Genuine Strategy Degradation ("策略自身问题 → 自动降级 + 替补晋升！")
    return {
        "diagnosis_code": "strategy_degradation",
        "diagnosis_label": "策略自身退化 · 自动降级调优",
        "cause_type": "策略问题（需自动优化替补）",
        "auto_action": "自动压低该周期权重至 0.25 倍并移出核心主力，由同周期近期稳健收益最高的低相关战法顶替上场",
        "weight_multiplier": 0.25,
        "plain_reason": (
            f"在{horizon_label}同期大盘环境允许（基准 {float(bench_ret or 0.0):+.2f}%）的情况下，"
            f"该战法去极值稳健收益仍为 {float(rob_ret):+.2f}%（跑输大盘 {float(rob_ex or 0.0):+.2f}%，盈亏比 {float(omega or 1.0):.2f}），"
            f"判定为策略因子阶段性失效，已触发自动降级并启用优胜替补。"
        ),
    }
