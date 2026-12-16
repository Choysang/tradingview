"""Controlled LLM (gpt-6-luna) Catalyst & Risk-Veto Stock Screener Strategy (llm_hybrid).

Why:
* Integrates OpenAI's ``gpt-6-luna`` as a first-class ``llm_hybrid`` strategy in Pulse 3's
  Strategy Evolution Arena and Stock Deep-Dive Workbench while honoring EVERY guardrail:
  1. Check the selected model against the configured allow-list before any paid request.
  2. API key read exclusively from ``PULSE_OPENAI_KEY_FILE`` at call time via ``responses_client.read_key``
     and NEVER printed, logged, stored, or echoed in errors.
  3. Hard daily call cap (default 6 batch calls/day, tracked in ``<var>/llm_screener_ledger.jsonl``)
     and max output token bound (``4000`` tokens) so cost stays strictly tiny and predictable.
  4. Vault AI-Engineering Redline: LLM ONLY produces structured qualitative judgements
     (``verdict``, ``risk_veto``, ``catalyst_thesis``, ``crowd_and_quant_risk``, ``entry_tactic``,
     ``holding_horizon``); numerical scores and rankings are computed strictly by deterministic Python.
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from pulse.adapters.models import call_ledger, llm_router, model_guard
from pulse.adapters.models import responses_client as RC

UTC = timezone.utc
CST = ZoneInfo("Asia/Shanghai")

DEFAULT_LLM_MODEL = "gpt-6-luna"
DEFAULT_DAILY_CALL_CAP = 6
MAX_OUTPUT_TOKENS = 4000
GEMINI_MAX_OUTPUT_TOKENS = 16384

# Deterministic score mapping from qualitative LLM verdict (Vault redline: never trust arbitrary LLM scores)
VERDICT_TO_SCORE: dict[str, float] = {
    "strong_buy": 0.92,
    "buy": 0.76,
    "neutral": 0.50,
    "caution": 0.25,
    "avoid": 0.08,
}

VERDICT_LABEL_CN: dict[str, str] = {
    "strong_buy": "强烈看好（逻辑与资金共振）",
    "buy": "偏多看好（可择机低吸）",
    "neutral": "中性观察（等待进一步催化）",
    "caution": "偏谨慎（谨防高位分歧或带崩）",
    "avoid": "建议避雷（存在逻辑/筹码硬伤）",
}

_LOCK = threading.Lock()
_MEM_SNAPSHOT: dict[str, Any] | None = None
_MEM_CACHE_KEY: tuple[str, int, int] | None = None

SYSTEM_PROMPT = """你是一名严格遵守A股交易规则（T+1、涨跌停板、防前视偏差）的资深机构策略研究员，专门为普通股票投资者提供大白话、不忽悠的定性复核研判。
你将收到若干只已由多套量化战法初筛出的A股候选股票及其客观数据（最新价、涨跌幅、换手、量比、板块、主力资金、龙虎榜、量化龙头伴生关系、近期快讯）。
请严格按以下要求输出纯 JSON（不要输出任何多余文字或 Markdown 代码块之外的说明）：
1. 不要编造未提供的财务数字或内幕消息；缺乏催化或存在明显高位/跟风/带崩风险时必须如实给 caution 或 avoid。
2. 所有文字必须用通俗易懂的中文大白话，禁止堆砌英文缩写或黑话。
3. 严格输出如下 JSON 结构：
{
  "market_view_cn": "一句话概括当前这批前排股反映出的市场赚钱效应与操作总原则",
  "evaluations": [
    {
      "symbol": "6位股票代码",
      "verdict": "strong_buy | buy | neutral | caution | avoid",
      "risk_veto": false,
      "holding_horizon": "短线1~3日 | 波段5~15日 | 中线20日以上 | 观望避开",
      "catalyst_thesis": "1~2句大白话说明这只股票的核心看点或缺乏看点的原因",
      "crowd_and_quant_risk": "1句大白话评估情绪抱团、游资砸盘或量化连坐带崩风险",
      "entry_tactic": "1句大白话给出买点节奏建议（如回踩均线低吸/不追高/先观望）"
    }
  ]
}"""


def snapshot_path(lake_root: Path | str) -> Path:
    return Path(lake_root).parent / "llm_screener_latest.json"


def ledger_path(lake_root: Path | str) -> Path:
    return Path(lake_root).parent / "llm_screener_ledger.jsonl"


def switch_file_path() -> Path | None:
    """Explicit switch file controlling the paid LLM screener lane (AGENTS.md redline)."""
    explicit = os.environ.get("PULSE_LLM_SCREENER_SWITCH_FILE")
    if explicit:
        return Path(explicit)
    for key_env in ("PULSE_OPENAI_KEY_FILE", "PULSE_GEMINI_KEY_FILE"):
        key_file = os.environ.get(key_env)
        if key_file:
            return Path(key_file).parent / "llm_screener.enabled"
    return None


def is_llm_screener_switch_enabled() -> tuple[bool, str]:
    """Return ``(enabled, reason)``. Explicit env or switch file must be ON when configured."""
    env_flag = os.environ.get("PULSE_LLM_SCREENER_ENABLED")
    if env_flag is not None and env_flag.strip().lower() in ("0", "false", "off", "no"):
        return False, "环境变量 PULSE_LLM_SCREENER_ENABLED 已关闭"
    sw = switch_file_path()
    if sw is None:
        return False, "未配置大模型选股开关文件"
    if not sw.exists():
        return False, f"大模型选股开关文件未启用（请确认 {sw.name} 存在）"
    try:
        raw = sw.read_text(encoding="utf-8-sig").strip().lower()
    except (OSError, UnicodeError):
        return False, "无法读取大模型选股开关文件"
    if raw in ("0", "false", "off", "no", "disabled"):
        return False, f"开关文件 {sw.name} 当前已设为关闭"
    return True, "switch_enabled"


def _daily_cap() -> int:
    try:
        v = int(os.environ.get("PULSE_LLM_SCREENER_DAILY_CAP", str(DEFAULT_DAILY_CALL_CAP)))
        return max(0, min(20, v))
    except ValueError as exc:
        raise call_ledger.LedgerError("invalid PULSE_LLM_SCREENER_DAILY_CAP") from exc


def _calls_today(lake_root: Path | str, today_cst: str) -> int:
    return call_ledger.count(ledger_path(lake_root), today_cst, day_field="day_cst", attempts_only=True)


def _append_ledger(lake_root: Path | str, entry: Mapping[str, Any]) -> None:
    path = ledger_path(lake_root)
    with call_ledger.locked(path):
        call_ledger.append_locked(path, entry)


def _cap_reached(lake_root: Path | str, used: int, cap: int) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "daily_cap_reached",
        "detail": f"今日大模型研判额度已用满（{used}/{cap} 次），已自动拦截防超支；请查看今日已生成结果。",
        "calls_used_today": used,
        "daily_cap": cap,
        "latest": load_latest_llm_screener(lake_root),
    }


def _load_latest_unlocked(lake_root: Path | str) -> dict[str, Any] | None:
    """Caller must hold ``_LOCK``."""
    global _MEM_SNAPSHOT, _MEM_CACHE_KEY
    p = snapshot_path(lake_root)
    if not p.exists():
        return None
    try:
        st = p.stat()
        key = (str(p.resolve()), st.st_mtime_ns, st.st_size)
        if _MEM_SNAPSHOT is not None and key == _MEM_CACHE_KEY:
            return dict(_MEM_SNAPSHOT)
        doc = json.loads(p.read_text(encoding="utf-8"))
        _MEM_SNAPSHOT = doc
        _MEM_CACHE_KEY = key
        return dict(doc)
    except Exception:
        return None


def load_latest_llm_screener(lake_root: Path | str) -> dict[str, Any] | None:
    """Load the latest persisted gpt-6-luna screening report (<1ms)."""
    with _LOCK:
        return _load_latest_unlocked(lake_root)


def get_llm_verdict_by_symbol(lake_root: Path | str) -> dict[str, dict[str, Any]]:
    snap = load_latest_llm_screener(lake_root)
    if not snap:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for ev in snap.get("evaluations") or []:
        sym = str(ev.get("symbol") or "").strip()
        if sym:
            out[sym] = ev
    return out


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    txt = (raw_text or "").strip()
    # Strip optional markdown code fences
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, flags=re.DOTALL)
    if m:
        txt = m.group(1)
    else:
        i0 = txt.find("{")
        i1 = txt.rfind("}")
        if i0 != -1 and i1 > i0:
            txt = txt[i0 : i1 + 1]
    obj = json.loads(txt)
    if not isinstance(obj, dict):
        raise ValueError("llm_reply_not_json_object")
    return obj


def _normalize_evaluations(
    parsed: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    by_sym = {str(c.get("symbol") or ""): c for c in candidates}
    market_view = str(parsed.get("market_view_cn") or "大模型已完成本批前排候选股的定性逻辑与风险排雷复核。").strip()[:300]
    raw_evs = parsed.get("evaluations") if isinstance(parsed.get("evaluations"), list) else []
    seen: set[str] = set()
    clean: list[dict[str, Any]] = []
    for item in raw_evs:
        if not isinstance(item, dict):
            continue
        sym = re.sub(r"[^0-9]", "", str(item.get("symbol") or ""))[:6]
        if not sym or sym in seen or sym not in by_sym:
            continue
        seen.add(sym)
        cand = by_sym[sym]
        verdict = str(item.get("verdict") or "neutral").strip().lower()
        if verdict not in VERDICT_TO_SCORE:
            verdict = "neutral"
        risk_veto = bool(item.get("risk_veto", False)) or (verdict == "avoid")
        det_score = 0.05 if risk_veto else VERDICT_TO_SCORE[verdict]
        clean.append({
            "instrument_id": cand.get("instrument_id"),
            "symbol": sym,
            "display_name": cand.get("display_name") or sym,
            "sector_name": cand.get("sector_name") or "综合",
            "live_price": cand.get("live_price"),
            "pct_chg": cand.get("pct_chg"),
            "verdict": verdict,
            "verdict_label": VERDICT_LABEL_CN[verdict],
            "risk_veto": risk_veto,
            "deterministic_score": round(det_score * 100.0, 1),
            "deterministic_pct": det_score,
            "holding_horizon": str(item.get("holding_horizon") or "波段5~15日")[:24],
            "catalyst_thesis": str(item.get("catalyst_thesis") or "暂无额外逻辑补充。")[:240],
            "crowd_and_quant_risk": str(item.get("crowd_and_quant_risk") or "保持常规仓位控制，留意盘中量价承接。")[:180],
            "entry_tactic": str(item.get("entry_tactic") or "回踩支撑分批关注，不盲目追高。")[:160],
        })
    clean.sort(key=lambda x: (-float(x["deterministic_score"]), x["symbol"]))
    return market_view, clean


def run_llm_stock_screener(
    conn,
    lake,
    *,
    top_n: int = 10,
    model: str | None = None,
    client: Any | None = None,
) -> dict[str, Any]:
    """Run one bounded controlled-LLM batch review over the top multi-strategy candidates and persist results."""
    global _MEM_SNAPSHOT, _MEM_CACHE_KEY
    now_utc = datetime.now(UTC)
    now_cst = now_utc.astimezone(CST)
    day_cst = now_cst.strftime("%Y-%m-%d")
    cap = _daily_cap()
    used_today = _calls_today(lake.root, day_cst)

    resolved_model = llm_router.resolve_default_model(
        explicit=model,
        env_var="PULSE_LLM_SCREENER_MODEL",
        fallback=DEFAULT_LLM_MODEL,
    )
    # Enforce model and switch before gathering candidates or contacting the provider.
    try:
        eff_model = model_guard.require_allowed(resolved_model)
    except model_guard.ModelNotAllowed as exc:
        return {"ok": False, "status": "model_not_allowed", "detail": str(exc), "calls_used_today": used_today, "daily_cap": cap}

    if client is None:
        sw_ok, sw_reason = is_llm_screener_switch_enabled()
        if not sw_ok:
            return {
                "ok": False,
                "status": "switch_disabled",
                "detail": sw_reason,
                "calls_used_today": used_today,
                "daily_cap": cap,
            }

    if used_today >= cap:
        return _cap_reached(lake.root, used_today, cap)

    # 2. Gather top multi-strategy consensus candidates + quant contagion + latest flashes
    from pulse.application import live_screener_service as LS

    scr = LS.get_live_screener(conn, lake, track="composite", preset="all", limit=max(5, min(top_n, 12)))
    cands = list(scr.get("items") or [])[: max(5, min(top_n, 12))]
    if not cands:
        return {"ok": False, "status": "no_candidates", "detail": "当前暂无多策略候选股可供大模型复核。", "calls_used_today": used_today, "daily_cap": cap}

    regime = scr.get("market_regime") or {}
    flashes = [f.get("headline") for f in (scr.get("latest_flashes") or [])[:6] if f.get("headline")]
    compact_rows = [
        {
            "symbol": c.get("symbol"),
            "name": c.get("display_name"),
            "sector": c.get("sector_name") or c.get("sector_node") or "未分类",
            "price": c.get("live_price"),
            "pct_chg": c.get("pct_chg"),
            "volume_ratio": c.get("volume_ratio"),
            "turnover_pct": c.get("turnover_pct"),
            "quant_consensus_score": c.get("ensemble_score"),
            "voter_support": f"{c.get('voter_support_count')}/{c.get('total_active_voters')}",
            "entry_zone": f"{c.get('entry_low')}~{c.get('entry_high')}" if c.get("entry_low") else None,
            "tags": c.get("tags") or [],
            "risk_flags": c.get("risk_flags") or [],
            "catalyst_hint": c.get("catalyst_summary") or "",
        }
        for c in cands
    ]

    prompt_payload = {
        "as_of_cst": now_cst.strftime("%Y-%m-%d %H:%M CST"),
        "market_regime": regime.get("label") or "震荡市",
        "recommended_exposure": regime.get("recommended_exposure_pct") or "50%",
        "recent_market_headlines": flashes,
        "candidates": compact_rows,
    }
    prompt_text = (
        "请对以下多策略初筛出的 A 股前排候选标的做逐只定性复核与风险排雷，结合当前大盘环境给出纯 JSON 结果：\n"
        + json.dumps(prompt_payload, ensure_ascii=False, separators=(",", ":"))
    )

    # 3. Acquire key & construct provider client (never logging or printing key)
    owns_client = client is None
    if client is None:
        try:
            api_key = (
                llm_router.read_key_for_model(eff_model)
                if llm_router.is_gemini_model(eff_model)
                else RC.read_key()
            )
        except RC.KeyProblem as exc:
            provider_label = "Google Gemini" if llm_router.is_gemini_model(eff_model) else "OpenAI"
            return {"ok": False, "status": exc.code, "detail": f"未检测到有效的 {provider_label} 密钥文件（{exc.code}）。", "calls_used_today": used_today, "daily_cap": cap}
    # The CLI and HTTP worker can race for the same last slot. Re-read inside the OS lock.
    path = ledger_path(lake.root)
    with call_ledger.locked(path):
        reserved_at = datetime.now(UTC)
        day_cst = reserved_at.astimezone(CST).date().isoformat()
        used_today = _calls_today(lake.root, day_cst)
        if used_today < cap:
            call_ledger.append_locked(path, {
                "ts_utc": reserved_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "day_cst": day_cst,
                "model": eff_model,
                "attempted": True,
                "candidates_count": len(compact_rows),
                "stage": "pre_send",
            })
    if used_today >= cap:
        return _cap_reached(lake.root, used_today, cap)

    if client is None:
        client = (
            llm_router.open_client_for_model(eff_model, api_key)
            if llm_router.is_gemini_model(eff_model)
            else RC.ResponsesClient(api_key)
        )
    eff_effort = llm_router.default_effort_for_model(eff_model, openai_effort="low")
    eff_max_tokens = GEMINI_MAX_OUTPUT_TOKENS if llm_router.is_gemini_model(eff_model) else MAX_OUTPUT_TOKENS
    try:
        reply = client.ask(
            prompt_text,
            model=eff_model,
            effort=eff_effort,
            system=SYSTEM_PROMPT,
            max_output_tokens=eff_max_tokens,
        )
    except RC.CallStop as exc:
        _append_ledger(lake.root, {"ts_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "day_cst": day_cst, "model": eff_model, "attempted": False, "status": "stopped", "reason": exc.reason})
        return {"ok": False, "status": exc.reason, "detail": f"大模型接口触发风控熔断停止（{exc.reason}），请核查额度或速率限制。", "calls_used_today": used_today + 1, "daily_cap": cap}
    except RC.CallFailed as exc:
        _append_ledger(lake.root, {"ts_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "day_cst": day_cst, "model": eff_model, "attempted": False, "status": "failed", "reason": exc.label})
        return {"ok": False, "status": exc.label, "detail": f"大模型调用暂时失败（{exc.label}），请稍后重试。", "calls_used_today": used_today + 1, "daily_cap": cap}
    finally:
        if owns_client and hasattr(client, "close"):
            client.close()

    try:
        parsed = _extract_json_object(reply.text)
        market_view, evaluations = _normalize_evaluations(parsed, cands)
    except Exception as exc:
        return {
            "ok": False,
            "status": "parse_error",
            "detail": f"大模型返回内容未能解析为规范 JSON（{type(exc).__name__}）。",
            "calls_used_today": used_today + 1,
            "daily_cap": cap,
        }

    doc = {
        "ok": True,
        "status": "completed",
        "model": eff_model,
        "generated_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generated_at_cst": datetime.now(UTC).astimezone(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "day_cst": day_cst,
        "market_regime_label": regime.get("label") or "震荡市",
        "market_view_cn": market_view,
        "evaluated_count": len(evaluations),
        "strong_buy_count": sum(1 for e in evaluations if e["verdict"] == "strong_buy"),
        "buy_count": sum(1 for e in evaluations if e["verdict"] == "buy"),
        "avoid_or_veto_count": sum(1 for e in evaluations if e["risk_veto"] or e["verdict"] in ("caution", "avoid")),
        "calls_used_today": used_today + 1,
        "daily_cap": cap,
        "latency_seconds": reply.seconds,
        "web_searches": reply.searches,
        "usage": reply.usage,
        "evaluations": evaluations,
        "rule_note": "严格遵守确定性打分原则：大模型仅负责定性逻辑研判与排雷，具体分数与排序由确定性代码统一映射，每日严格限额。",
    }

    from pulse.domain.common import atomic_write_json

    p = snapshot_path(lake.root)
    with _LOCK:
        atomic_write_json(p, doc, indent=2)
        st = p.stat()
        _MEM_SNAPSHOT = doc
        _MEM_CACHE_KEY = (str(p.resolve()), st.st_mtime_ns, st.st_size)
    _append_ledger(lake.root, {
        "ts_utc": doc["generated_at_utc"],
        "day_cst": day_cst,
        "model": eff_model,
        "attempted": False,
        "status": "completed",
        "evaluated_count": len(evaluations),
        "latency_seconds": reply.seconds,
        "web_searches": reply.searches,
    })
    return doc
