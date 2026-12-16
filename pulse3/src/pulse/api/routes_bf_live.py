"""Live lane reads (docs/LEGACY_TRIAGE.md #5/#124). Contract: ``backfill_live.schema.json``.

``GET /v1/x/bf/live/seal-clock?session_date=``  first-seal histogram and cumulative curve of one session (latest when omitted).
``GET /v1/x/bf/live/seal-facts?instrument_id=&session_date=``  first/last seal, broken count, close seal amount of one stock.
Both serve the READY ``intraday_seal_facts`` dataset built from the imported recorder snapshots; every figure is estimated from
60 s snapshots and says so. A session without published facts is a 404 for the clock and ``status: no_dataset`` for the stock read.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import date
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import StreamingResponse

from pulse import config
from pulse.adapters.lake import LakeStore
from pulse.adapters.models.call_ledger import LedgerError
from pulse.api import deps
from pulse.api import site_auth as SA
from pulse.api.auth import principal
from pulse.api.deps import conn_dep
from pulse.api.envelope import ApiError, meta, respond_backfill
from pulse.application import alert_service as ALERTS
from pulse.application import autonomy_service as AUTO
from pulse.application import live_screener_service as LS
from pulse.application.bf_live_service import LiveService

router = APIRouter(prefix="/v1/x/bf/live")
LANE = "live"
WARNING = {"code": "ESTIMATED_FROM_60S_SNAPSHOTS", "message": "封板时间等数字由约 60 秒一次的快照估算，不是逐笔数据",
           "affected_component": "intraday_seal_facts", "evidence_ref": None}


def _svc(conn) -> LiveService:
    return LiveService(conn, LakeStore(config.load().lake_root))


def _coverage(observed: int) -> dict:
    return {"policy_version": "bf-live-v1", "expected_count": None, "observed_count": observed, "missing_count": None,
            "unverifiable_reasons": ["estimated_from_60s_snapshots"]}


def _as_of(data: dict):
    src = data.get("source")
    return src["available_at"] if src else None


def _pin(conn, release_id: UUID | None, session_date: date | None):
    """A release pins the read: its session and its decision_as_of cutoff (only READY/SUPERSEDED releases)."""
    if release_id is None:
        return session_date, None
    from pulse.api.routes_decision import _release_meta
    from pulse.application.market_today_service import release_session_date

    m = _release_meta(conn, release_id)
    sess = session_date or release_session_date(conn, LakeStore(config.load().lake_root), release_id)
    return sess, m["decision_as_of"]


@router.get("/seal-clock", openapi_extra={"x-auth": "public"})
def seal_clock(request: Request, session_date: date | None = None, bucket_minutes: int = 5, release_id: UUID | None = None,
               conn=Depends(conn_dep)):
    principal(request)
    if bucket_minutes not in (1, 2, 3, 5, 10, 15, 30):
        raise ApiError(400, "INVALID_CONTRACT", "bucket_minutes 必须能整除 60 且不超过 30")
    session_date, cutoff = _pin(conn, release_id, session_date)
    data = _svc(conn).seal_clock(session_date, bucket_minutes, cutoff)
    if data is None:
        raise ApiError(404, "NOT_FOUND", "该交易日没有封板事实（尚未导入盘中记录）")
    return respond_backfill(LANE, "SealClock", data, meta(decision_as_of=_as_of(data), quality_status="partial", coverage=_coverage(data["instruments_observed"]),
                                                          warnings=[WARNING]))


@router.get("/seal-facts", openapi_extra={"x-auth": "public"})
def seal_facts(instrument_id: UUID, request: Request, session_date: date | None = None, release_id: UUID | None = None,
               conn=Depends(conn_dep)):
    principal(request)
    session_date, cutoff = _pin(conn, release_id, session_date)
    data = _svc(conn).seal_fact(instrument_id, session_date, cutoff)
    ok = data["status"] == "ok"
    return respond_backfill(LANE, "SealFacts", data, meta(decision_as_of=_as_of(data), quality_status="partial" if ok else "valid",
                                                          coverage=_coverage(1 if ok else 0), warnings=[WARNING] if ok else None))


@router.get(
    "/screener",
    operation_id="getLiveStockScreener",
    summary="全市场实时行情与正交多策略选股雷达（融合60s/20s快照、低吸区间、RAPTOR催化与多源快讯）",
    openapi_extra={"x-auth": "public"},
)
def live_screener(
    request: Request,
    track: str = Query("composite", description="选股赛道：composite/short/swing/long/all_market"),
    preset: str = Query("all", description="快速筛选：all/in_entry_zone/limit_up_strong/volume_surge/raptor_catalyst/watch_pool/tech_hardware/watchlist"),
    sector: str | None = Query(None, description="按板块过滤"),
    q: str | None = Query(None, description="按股票代码或名称实时检索"),
    exclude_st: bool = Query(True, description="是否剔除ST与风险警示股"),
    min_pct: float | None = Query(None, description="最小实时涨跌幅(%)"),
    max_pct: float | None = Query(None, description="最大实时涨跌幅(%)"),
    min_volume_ratio: float | None = Query(None, description="最小量比"),
    min_turnover: float | None = Query(None, description="最小换手率(%)"),
    sort_by: str | None = Query(None, description="排序字段：ensemble_score/pct_chg/amount_yuan/volume_ratio/turnover_pct/entry_distance_pct"),
    sort_dir: str = Query("desc", description="排序方向：desc/asc"),
    limit: int = Query(80, ge=1, le=200, description="返回数量上限"),
    conn=Depends(conn_dep),
):
    pid = None
    if preset == "watchlist":
        try:
            pid = principal(request)
        except Exception:
            pid = None
    data = LS.get_live_screener(
        conn,
        LakeStore(config.load().lake_root),
        track=track,
        preset=preset,
        sector=sector,
        q=q,
        exclude_st=exclude_st,
        min_pct=min_pct,
        max_pct=max_pct,
        min_volume_ratio=min_volume_ratio,
        min_turnover=min_turnover,
        sort_by=sort_by,
        sort_dir=sort_dir,
        limit=limit,
        principal_id=pid,
    )
    quoted = int((data.get("breadth") or {}).get("quoted_count") or 0)
    return respond_backfill(
        LANE,
        "LiveScreenerResponse",
        data,
        meta(
            release_id=UUID(data["release_id"]) if data.get("release_id") else None,
            decision_as_of=data.get("decision_as_of"),
            quality_status="valid" if quoted > 0 else "partial",
            coverage=_coverage(quoted),
        ),
    )


@router.get(
    "/quotes",
    operation_id="getLiveQuotesBatch",
    summary="批量查询全市场个股最新盘中快照行情（来自 quote_snapshots_60s）",
    openapi_extra={"x-auth": "public"},
)
def live_quotes_batch(
    ids: str = Query(..., description="逗号分隔的 instrument_id UUID 列表（最多120只）"),
    conn=Depends(conn_dep),
):
    raw_ids = [s.strip() for s in ids.split(",") if s.strip()]
    if not raw_ids:
        raise ApiError(400, "INVALID_CONTRACT", "ids 不能为空")
    parsed: list[UUID] = []
    for raw in raw_ids[:120]:
        try:
            parsed.append(UUID(raw))
        except ValueError as exc:
            raise ApiError(400, "INVALID_CONTRACT", f"非法 instrument_id: {raw}") from exc
    data = LS.get_live_quotes_batch(conn, LakeStore(config.load().lake_root), parsed)
    return respond_backfill(
        LANE,
        "LiveQuotesBatch",
        data,
        meta(quality_status="valid" if data["items"] else "partial", coverage=_coverage(len(data["items"]))),
    )


@router.get(
    "/autonomy",
    operation_id="getAutonomyOverview",
    summary="闭环自运行总控：定时巡检自愈、股市体制权重自适应、瑞士轮实证进化与全链路状态",
    openapi_extra={"x-auth": "public"},
)
def autonomy_overview(conn=Depends(conn_dep)):
    data = AUTO.get_autonomy_overview(conn, LakeStore(config.load().lake_root))
    return respond_backfill(
        LANE,
        "AutonomyOverviewResponse",
        data,
        meta(
            quality_status="valid" if data["overall_status"] == "healthy" else "partial",
            coverage=_coverage(len(data["checks"])),
        ),
    )


@router.post(
    "/alerts/sync-smart",
    operation_id="syncSmartAlerts",
    summary="一键启用默认P0/P1/P2规则并立即执行智能信号与消息告警扫描",
    openapi_extra={"x-auth": "operator"},
)
def sync_smart_alerts(request: Request, conn=Depends(conn_dep)):
    SA.require_admin(request)
    pid = principal(request)
    lake = LakeStore(config.load().lake_root)
    with conn.transaction():
        inited = ALERTS.init_default_rules(conn, pid)
    smart = ALERTS.evaluate_smart_market_alerts(conn, lake)
    news_scan = ALERTS.scan(conn)
    return respond_backfill(
        LANE,
        "AlertSyncSmartResponse",
        {
            "rules_initialized": len(inited),
            "smart_alerts_raised": int(smart.get("raised") or 0),
            "smart_details": smart.get("details") or [],
            "news_intents_raised": int(news_scan.get("intents") or 0),
        },
        meta(quality_status="valid"),
    )


@router.post(
    "/alerts/resolve",
    operation_id="resolveUserAlerts",
    summary="标记单条或全部未处理告警为已解决并写入不可变处理记录",
    openapi_extra={"x-auth": "operator"},
)
def resolve_user_alerts(request: Request, body: dict | None = Body(default=None), conn=Depends(conn_dep)):
    SA.require_admin(request)
    pid = principal(request)
    payload = body or {}
    raw_ids = payload.get("alert_ids") or []
    parsed_ids: list[UUID] = []
    for raw in raw_ids:
        try:
            parsed_ids.append(UUID(str(raw)))
        except Exception:
            raise ApiError(400, "INVALID_CONTRACT", f"非法 alert_id: {raw}")
    res = ALERTS.resolve_alerts(
        conn,
        pid,
        alert_ids=parsed_ids,
        resolve_all_open=bool(payload.get("resolve_all_open", False)),
        resolution_note=str(payload.get("resolution_note") or "已人工复核处理")[:200],
    )
    return respond_backfill(LANE, "AlertResolveResponse", res, meta(quality_status="valid"))


@router.get(
    "/market-pulse",
    operation_id="getFullAMarketPulse",
    summary="全A 5,300+只股票实时大盘全景（主板/创业板/科创板/北交所分板统计 + 6大核心指数）",
    openapi_extra={"x-auth": "public"},
)
def full_a_market_pulse(conn=Depends(conn_dep)):
    from pulse.application import all_a_market_service as AAM

    cfg = config.load()
    lake = LakeStore(cfg.lake_root)
    snap = AAM.load_full_a_snapshot(cfg.lake_root)
    clock = LS.market_session_clock()
    futures_basis = LS.compute_live_futures_basis(LS.load_latest_ext_quotes(conn, lake))
    # If snapshot is missing or stale during trading, trigger non-blocking refresh + ensure live indices
    if snap is None:
        try:
            indices = AAM.fetch_major_indices_live()
        except Exception:
            indices = []
        AAM.trigger_full_a_refresh_async(cfg.lake_root, dsn=cfg.dsn)
        return respond_backfill(
            LANE,
            "FullAMarketPulseResponse",
            {
                "ready": False,
                "session_clock": clock,
                "indices": indices,
                "breadth": None,
                "boards": [],
                "histogram": [],
                "top_turnover": [],
                "top_gainers": [],
                "futures_basis": futures_basis,
                "recommend_scope_note": "全A大盘快照正在后台采集（预计约60秒）；推荐选股池默认按账户权限限定沪深主板。",
            },
            meta(quality_status="partial"),
        )
    return respond_backfill(
        LANE,
        "FullAMarketPulseResponse",
        {
            "ready": True,
            "session_clock": clock,
            **snap,
            "futures_basis": futures_basis,
            "recommend_scope_note": "大盘全景覆盖沪深京全A（主板+创业板+科创板+北交所）；推荐选股池按账户权限限定沪深主板可交易标的。",
        },
        meta(quality_status="valid", freshness_state="current"),
    )


@router.get(
    "/quant-radar",
    operation_id="getQuantContagionRadar",
    summary="量化龙头↔伴生股共振与防带崩预警雷达（想多一层：预判量化条件单动作）",
    openapi_extra={"x-auth": "public"},
)
def quant_contagion_radar(conn=Depends(conn_dep)):
    lake = LakeStore(config.load().lake_root)
    data = LS.get_quant_contagion_radar(conn, lake)
    return respond_backfill(
        LANE,
        "QuantContagionRadarResponse",
        data,
        meta(quality_status="partial" if data.get("error") else "valid", freshness_state="current"),
    )


@router.get(
    "/stock-deep-dive/{instrument_id}",
    operation_id="getStockDeepDiveAnalysis",
    summary="个股全维度大白话深度诊股（多策略逐项评分、短/波/长独立分、集中推荐挂单点、资金流、大游资次日与长期持仓、量化连坐与大模型研判）",
    openapi_extra={"x-auth": "public"},
)
def stock_deep_dive(instrument_id: UUID, conn=Depends(conn_dep)):
    lake = LakeStore(config.load().lake_root)
    data = LS.get_stock_deep_dive(conn, lake, instrument_id)
    if data is None:
        raise ApiError(404, "NOT_FOUND", "未找到该标的的深度诊股数据")
    return respond_backfill(
        LANE,
        "StockDeepDiveResponse",
        data,
        meta(quality_status="valid", freshness_state="current"),
    )


@router.get(
    "/evolution-diagnosis",
    operation_id="getEvolutionHorizonDiagnosis",
    summary="短线（5日）/ 波段（15日）/ 长线（40日）独立客观收益率打分、权重分配与策略/行情自动归因",
    openapi_extra={"x-auth": "public"},
)
def get_evolution_diagnosis():
    from pulse.application import strategy_evolution_engine as SEE

    cfg = config.load()
    doc = SEE.load_evolution_diagnosis(cfg.lake_root)
    if doc is None:
        return respond_backfill(
            LANE,
            "EvolutionDiagnosisResponse",
            {
                "ok": False,
                "ready": False,
                "message": "三周期独立收益诊断尚未执行，请点击「立即执行三周期诊断与自动调优」生成最新结果。",
                "horizons": {},
                "auto_optimization_log": [],
            },
            meta(quality_status="partial"),
        )
    return respond_backfill(
        LANE,
        "EvolutionDiagnosisResponse",
        {"ready": True, **doc},
        meta(quality_status="valid", freshness_state="current"),
    )


@router.post(
    "/evolution-diagnosis/run",
    operation_id="runEvolutionHorizonDiagnosis",
    summary="立即执行一次短线/波段/长线三周期独立回测、抗极值收益率打分、策略与行情归因及自动调权",
    openapi_extra={"x-auth": "operator"},
)
def run_evolution_diagnosis_now(request: Request, conn=Depends(conn_dep)):
    SA.require_admin(request)
    principal(request)
    from pulse.application import strategy_evolution_engine as SEE

    cfg = config.load()
    doc = SEE.run_evolution_diagnosis(conn, LakeStore(cfg.lake_root), sessions=180, max_stocks=150)
    return respond_backfill(
        LANE,
        "EvolutionDiagnosisResponse",
        {"ready": True, **doc},
        meta(quality_status="valid", freshness_state="current"),
    )


@router.get(
    "/llm-screener",
    operation_id="getLlmStockScreener",
    summary="查询受控大模型（gpt-6-luna / gemini-4-neon）最近一次前排候选股定性逻辑复核与排雷结果",
    openapi_extra={"x-auth": "public"},
)
def get_llm_screener():
    from pulse.adapters.models import llm_router, model_guard
    from pulse.application import llm_screener_service as LLMS

    from datetime import datetime as _dt

    cfg = config.load()
    snap = LLMS.load_latest_llm_screener(cfg.lake_root)
    today_cst = _dt.now(LLMS.CST).strftime("%Y-%m-%d")
    try:
        used_today = LLMS._calls_today(cfg.lake_root, today_cst)
        cap = LLMS._daily_cap()
    except LedgerError as exc:
        raise ApiError(503, "LLM_BUDGET_UNAVAILABLE", "无法核实大模型额度，请检查调用账本与限额配置。") from exc
    allowed = list(model_guard.allowed_models())
    configured = llm_router.configured_models()
    default_model = llm_router.resolve_default_model(
        env_var="PULSE_LLM_SCREENER_MODEL",
        fallback=LLMS.DEFAULT_LLM_MODEL,
        key_available=configured.__contains__,
    )
    if snap is None:
        return respond_backfill(
            LANE,
            "LlmScreenerResponse",
            {
                "ok": False,
                "ready": False,
                "model": default_model,
                "available_models": allowed,
                "configured_models": configured,
                "calls_used_today": used_today,
                "daily_cap": cap,
                "message": f"今日尚未执行大模型选股复核，点击按钮可用 {default_model} 对综合优选前10名发起一次低成本精研。",
                "evaluations": [],
            },
            meta(quality_status="partial"),
        )
    return respond_backfill(
        LANE,
        "LlmScreenerResponse",
        {
            "ready": True,
            **snap,
            "available_models": allowed,
            "configured_models": configured,
            "calls_used_today": used_today,
            "daily_cap": cap,
        },
        meta(quality_status="valid", freshness_state="current"),
    )


@router.post(
    "/llm-screener/run",
    operation_id="runLlmStockScreener",
    summary="触发受控大模型（gpt-6-luna / gemini-4-neon）对多策略优选前排股执行一次定性复核与排雷（严格每日限额保护）",
    openapi_extra={"x-auth": "operator"},
)
def run_llm_screener_now(
    request: Request,
    top_n: int = Query(10, ge=5, le=12, description="复核前排股票数量（5~12只）"),
    model: str | None = Query(None, description="大模型ID：gpt-6-luna 或 gemini-4-neon（默认自动选择已配置模型）"),
    conn=Depends(conn_dep),
):
    SA.require_admin(request)
    principal(request)
    from pulse.application import llm_screener_service as LLMS

    cfg = config.load()
    try:
        res = LLMS.run_llm_stock_screener(conn, LakeStore(cfg.lake_root), top_n=top_n, model=model)
    except LedgerError as exc:
        raise ApiError(503, "LLM_BUDGET_UNAVAILABLE", "无法核实大模型额度，请检查调用账本与限额配置。") from exc
    return respond_backfill(
        LANE,
        "LlmScreenerResponse",
        res,
        meta(quality_status="valid" if res.get("ok") else "partial"),
    )


@router.post(
    "/refresh-quotes",
    operation_id="refreshLiveQuotesNow",
    summary="按需即时刷新6大指数、推荐Top股、自选股与核心ETF实时行情（<1秒，15秒冷却防刷）",
    openapi_extra={"x-auth": "public"},
)
def refresh_live_quotes_now(
    request: Request,
    full_a: bool = Query(False, description="是否同时在后台触发全A 5,300+ 只大盘全景刷新"),
    conn=Depends(conn_dep),
):
    from pulse.application import all_a_market_service as AAM
    from pulse.domain.intelligence.etf_hardware_pulse import CORE_BROAD_ETFS

    cfg = config.load()
    lake = LakeStore(cfg.lake_root)
    # Gather priority symbols: top picks + caller's own watchlist + core broad-based ETFs
    codes: list[str] = list(CORE_BROAD_ETFS)
    try:
        pid = principal(request)
        wl_rows = conn.execute(
            "SELECT DISTINCT a.source_symbol FROM ui.watchlist_member m"
            " JOIN ui.watchlist w ON w.watchlist_id = m.watchlist_id"
            " JOIN core.instrument_alias a ON a.instrument_id = m.instrument_id"
            " WHERE w.principal_id = %s"
            "   AND a.source_id IN ('sina','tencent','eastmoney_ref','legacy_warehouse') LIMIT 50",
            (pid,),
        ).fetchall()
        for r in wl_rows:
            s = LS._normalize_a_code(r["source_symbol"])
            if len(s) == 6 and s.isdigit():
                codes.append(s)
    except Exception:
        pass
    try:
        sc = LS.get_live_screener(conn, lake, track="composite", preset="all", limit=50)
        for it in sc.get("items") or []:
            s = LS._normalize_a_code(it.get("symbol"))
            if len(s) == 6 and s.isdigit():
                codes.append(s)
    except Exception:
        pass

    fast_res = AAM.refresh_fast_live_overlay(codes)
    full_a_started = AAM.trigger_full_a_refresh_async(cfg.lake_root, dsn=cfg.dsn) if full_a else False
    return respond_backfill(
        LANE,
        "RefreshLiveQuotesResponse",
        {**fast_res, "full_a_refresh_started": full_a_started},
        meta(quality_status="valid"),
    )


@router.post(
    "/patrol/heal-now",
    operation_id="runPatrolHealNow",
    summary="立即执行一次闭环自愈巡检（回收僵死任务、补全规则/标签/缓存/全A大盘快照并记录巡检审计）",
    openapi_extra={"x-auth": "operator"},
)
def run_patrol_heal_now(request: Request, conn=Depends(conn_dep)):
    SA.require_admin(request)
    cfg = config.load()
    lake = LakeStore(cfg.lake_root)
    # Reuse latest host task snapshot if present so the patrol view stays complete
    host_json = Path(cfg.lake_root).parent / "patrol_host_latest.json"
    host_doc: dict = {}
    if host_json.exists():
        try:
            host_doc = json.loads(host_json.read_text(encoding="utf-8-sig"))
        except Exception:
            host_doc = {}
    res = AUTO.run_patrol(
        conn,
        lake,
        auto_heal=True,
        task_snapshot=host_doc.get("tasks"),
        host_metrics=host_doc.get("host"),
        external_actions=["已手动触发一键体检与自动修复"],
    )
    return respond_backfill(LANE, "PatrolHealResponse", res, meta(quality_status="valid"))


def _poll_live_watermarks_once() -> dict:
    with deps.pool().connection() as conn:
        return LS.get_live_watermarks(conn)


@router.get(
    "/stream",
    operation_id="streamLiveMarketPulse",
    summary="全站实时更新 SSE 推送流（行情快照、多源快讯、RAPTOR调节、盘口异动、发布更新）",
    openapi_extra={"x-auth": "public"},
)
async def live_pulse_stream(request: Request, max_seconds: float | None = None):
    """True async SSE stream that emits ``live_tick`` whenever live quotes, news, RAPTOR, tape, or release change."""
    env_dur = float(os.environ.get("PULSE_SSE_MAX_SECONDS", os.environ.get("PULSE_STREAM_MAX_SECONDS", "300")))
    duration = min(300.0, max(0.0, float(max_seconds))) if max_seconds is not None else min(300.0, max(0.0, env_dur))
    poll_interval = max(0.25, float(os.environ.get("PULSE_LIVE_POLL_SECONDS", "2.0")))
    keepalive_every = 15.0

    async def gen():
        yield "retry: 3000\n\n"
        started = time.monotonic()
        last_sent = started
        prev_sig: tuple | None = None
        consec_db_err = 0

        while True:
            if await request.is_disconnected():
                return
            try:
                wm = await asyncio.to_thread(_poll_live_watermarks_once)
                consec_db_err = 0
            except Exception:
                wm = None
                consec_db_err += 1
                if consec_db_err == 3:
                    yield f"event: stream_degraded\ndata: {json.dumps({'status': 'degraded', 'reason': 'watermark_poll_failed'}, ensure_ascii=False)}\n\n"
                    last_sent = time.monotonic()

            if wm is not None:
                sig = (
                    wm.get("release_id"),
                    wm.get("release_gen"),
                    wm.get("quote_manifest_ver"),
                    wm.get("ext_manifest_ver"),
                    wm.get("all_a_mtime_ns"),
                    wm.get("fast_overlay_at"),
                    wm.get("tape_count"),
                    wm.get("tape_at"),
                    wm.get("cluster_count"),
                    wm.get("cluster_at"),
                    wm.get("raptor_count"),
                    wm.get("raptor_at"),
                    wm.get("health_at"),
                    (wm.get("session_clock") or {}).get("phase"),
                    wm.get("evolution_mtime_ns"),
                    wm.get("llm_mtime_ns"),
                )
                if prev_sig is None or sig != prev_sig:
                    changed: list[str] = []
                    if prev_sig is None:
                        changed = ["init"]
                    else:
                        if sig[0:2] != prev_sig[0:2]:
                            changed.append("release")
                        if sig[2:6] != prev_sig[2:6]:
                            changed.append("quotes")
                        if sig[6:8] != prev_sig[6:8]:
                            changed.append("tape")
                        if sig[8:10] != prev_sig[8:10]:
                            changed.append("intel")
                        if sig[10:12] != prev_sig[10:12]:
                            changed.append("raptor")
                        if sig[12] != prev_sig[12]:
                            changed.append("health")
                        if sig[13] != prev_sig[13]:
                            changed.append("session")
                        if sig[14:16] != prev_sig[14:16]:
                            changed.append("evolution")
                    prev_sig = sig
                    payload = {**wm, "changed": changed}
                    yield f"event: live_tick\ndata: {json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n\n"
                    last_sent = time.monotonic()

            now_m = time.monotonic()
            if duration <= 0.0 or (now_m - started) >= duration:
                return
            if now_m - last_sent >= keepalive_every:
                yield ": keepalive\n\n"
                last_sent = now_m
            sleep_for = min(poll_interval, max(0.05, duration - (now_m - started)))
            await asyncio.sleep(sleep_for)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
