"""Broad-based ETF volume surge & Tech Hardware sector resonance classifier (pure domain).

Empirical basis (2023-12 .. 2026-11 strict PIT next-open backtest across 711 A-share sessions,
building on E074 / E089 and drafted as E102):
* Naive unconditional volume surges do NOT consistently predict 5-day upside; high-level surges
  (prior 20d HS300 return > +8%) open +1.7%~+2.3% higher on T+1 and average -3.7%~-4.3% over 5d.
* Conversely, panic-support surges (broad drop <= -1.5% with heavy ETF volume) and low-base
  breakout surges (HS300 20d return <= +3% with broad ETF volume surge) show strong subsequent
  tech-hardware (电子信息 / 电子器件 / 仪器仪表) leadership across 6/7 independent episodes.
* Because only ~7 independent episodes occur in 3 years, this module serves strictly as an
  evidence-based live monitor & high-level chase guard, never overriding frozen execution books.
"""
from __future__ import annotations

import math
from statistics import median
from typing import Any, Mapping, Sequence

CORE_BROAD_ETFS: tuple[str, ...] = (
    "sh510300",  # 沪深300ETF华泰柏瑞
    "sh510310",  # 沪深300ETF易方达
    "sz159919",  # 沪深300ETF嘉实
    "sh510050",  # 上证50ETF华夏
    "sh510500",  # 中证500ETF南方
    "sh512100",  # 中证1000ETF南方
    "sz159845",  # 中证1000ETF华夏
)

TECH_HARDWARE_NODES: frozenset[str] = frozenset({
    "new_dzxx",  # 电子信息 (legacy Sina)
    "new_dzqj",  # 电子器件 (legacy Sina)
    "new_yqyb",  # 仪器仪表 (legacy Sina)
    "sw1_dz",    # 申万一级：电子
    "sw1_tx",    # 申万一级：通信
    "sw1_jsj",   # 申万一级：计算机
    "半导体",
    "电子",
    "通信",
    "计算机",
    "消费电子",
    "元件",
    "光学光电子",
    "通信设备",
    "计算机设备",
})

TECH_HARDWARE_KEYWORDS: tuple[str, ...] = (
    "电子信息", "电子器件", "半导体", "芯片", "消费电子", "元件",
    "光学", "光模块", "通信设备", "算力", "硬件", "仪器仪表",
)


def is_tech_hardware_sector(sector_node: str | None, display_name: str | None = None) -> bool:
    """Return True when a sector node_id or display name belongs to the A-share Tech Hardware cohort."""
    s = (sector_node or "").strip()
    d = (display_name or "").strip()
    if s in TECH_HARDWARE_NODES or d in TECH_HARDWARE_NODES:
        return True
    hay = f"{s} {d}"
    return any(kw in hay for kw in TECH_HARDWARE_KEYWORDS)


def evaluate_etf_hardware_pulse(
    *,
    etf_items: Sequence[Mapping[str, Any]],
    prior_daily_totals_yuan: Sequence[float],
    market_avg_pct: float | None,
    hs300_ret20_pct: float | None,
    tech_hw_stats: Mapping[str, Any] | None = None,
    surge_threshold: float = 1.60,
) -> dict[str, Any]:
    """Classify current broad-based ETF volume regime and Tech Hardware relative leadership."""
    valid_etfs: list[dict[str, Any]] = []
    total_amt = 0.0
    pct_vals: list[float] = []
    for it in etf_items:
        amt = it.get("amount_yuan")
        amt_f = float(amt) if amt is not None and math.isfinite(float(amt)) and float(amt) > 0 else None
        pct = it.get("pct_chg")
        pct_f = float(pct) if pct is not None and math.isfinite(float(pct)) else None
        if amt_f is not None:
            total_amt += amt_f
        if pct_f is not None:
            pct_vals.append(pct_f)
        valid_etfs.append({
            "symbol": str(it.get("symbol") or ""),
            "name": str(it.get("name") or it.get("symbol") or ""),
            "price": f"{float(it['price']):.3f}" if it.get("price") is not None else None,
            "pct_chg": f"{pct_f:.2f}" if pct_f is not None else None,
            "amount_yuan": f"{amt_f:.2f}" if amt_f is not None else None,
        })

    clean_prior = [float(x) for x in prior_daily_totals_yuan if x is not None and math.isfinite(float(x)) and float(x) > 0]
    baseline_med = float(median(clean_prior[-20:])) if clean_prior else None
    vol_ratio = (total_amt / baseline_med) if (baseline_med and baseline_med > 0 and total_amt > 0) else None
    etf_avg_pct = (sum(pct_vals) / len(pct_vals)) if pct_vals else None

    hw = tech_hw_stats or {}
    hw_avg = hw.get("avg_pct_chg")
    hw_avg_f = float(hw_avg) if hw_avg is not None and math.isfinite(float(hw_avg)) else None
    hw_excess = (hw_avg_f - market_avg_pct) if (hw_avg_f is not None and market_avg_pct is not None) else None

    if vol_ratio is None:
        signal_code = "awaiting_baseline"
        signal_label = "宽基ETF量能基准积累中"
        action_hint = "正在累积宽基ETF20日成交额中位数基准，暂不做放量定性。"
        is_surge = False
    elif vol_ratio >= surge_threshold:
        is_surge = True
        eff_ret = market_avg_pct if market_avg_pct is not None else (etf_avg_pct or 0.0)
        if eff_ret <= -1.5:
            signal_code = "panic_support_surge"
            signal_label = "暴跌托底放量 · 护盘信号"
            action_hint = (
                "宽基ETF放量对冲恐慌下跌（类似类平准资金托底），切忌恐慌割肉；"
                "3年实证次日往往低开给承接窗口，20日维度科技硬件（电子信息/器件）领涨弹性最强。"
            )
        elif hs300_ret20_pct is not None and hs300_ret20_pct > 8.0 and eff_ret > 0:
            signal_code = "high_level_chase_risk"
            signal_label = "高位放量加速 · 防追高预警"
            action_hint = (
                f"沪深300近20日已累计上涨 {hs300_ret20_pct:+.1f}%，高位放量次日易大幅高开后回吐（3年实证5日全A平均-3.7%）；"
                "严禁次日高开追涨，优先等待回踩低吸区间或网格降本。"
            )
        elif eff_ret > 0 and (hs300_ret20_pct is None or hs300_ret20_pct <= 5.0):
            signal_code = "low_base_breakout"
            signal_label = "低位放量启动 · 科技硬件共振"
            action_hint = (
                "宽基ETF低位放量长阳启动（历史3年低位放量后5日科技硬件超额+3.4%、20日+8.1%）；"
                "重点盯防次日开盘跳空幅度，优先选择尚在低吸区间内且基本面/资金共振的科技硬件前排。"
            )
        else:
            signal_code = "elevated_surge_mixed"
            signal_label = "宽基放量震荡 · 观察持续性"
            action_hint = "宽基ETF显著放量但位置处于中位震荡区，需观察次日成交延续性与科技硬件是否保持相对强弱。"
    elif vol_ratio >= 1.25:
        is_surge = False
        signal_code = "elevated_watch"
        signal_label = "宽基温和放量 · 关注主线切换"
        action_hint = "宽基ETF成交较20日中位数温和放大，持续观察是否演化为低位放量共振。"
    else:
        is_surge = False
        signal_code = "normal"
        signal_label = "宽基量能常态"
        action_hint = "宽基ETF成交处于常规区间，按常规多策略正交排序与个股低吸纪律执行。"

    return {
        "signal_code": signal_code,
        "signal_label": signal_label,
        "is_surge": is_surge,
        "etf_count": len(valid_etfs),
        "total_amount_yuan": f"{total_amt:.2f}" if total_amt > 0 else None,
        "baseline_median_yuan": f"{baseline_med:.2f}" if baseline_med else None,
        "baseline_days": len(clean_prior),
        "volume_ratio": f"{vol_ratio:.2f}" if vol_ratio is not None else None,
        "etf_avg_pct": f"{etf_avg_pct:.2f}" if etf_avg_pct is not None else None,
        "hs300_ret20_pct": f"{hs300_ret20_pct:.2f}" if hs300_ret20_pct is not None else None,
        "tech_hw_count": int(hw.get("count") or 0),
        "tech_hw_up_ratio_pct": f"{float(hw['up_ratio_pct']):.1f}" if hw.get("up_ratio_pct") is not None else None,
        "tech_hw_avg_pct": f"{hw_avg_f:.2f}" if hw_avg_f is not None else None,
        "tech_hw_excess_pct": f"{hw_excess:.2f}" if hw_excess is not None else None,
        "tech_hw_leaders": list(hw.get("leaders") or [])[:5],
        "etf_items": valid_etfs,
        "action_hint": action_hint,
        "empirical_note": "3年PIT次日开盘探索实证(7段独立行情，6/7次科技硬件20日跑赢全A，高位放量5日均值-3.7%)；已起草E102前向预注册，不覆盖冻结主书。",
    }
