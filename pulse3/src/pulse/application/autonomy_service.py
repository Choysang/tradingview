"""Closed-loop autonomous patrol, self-healing, and regime-adaptive evolution service.

Why: A long-running live stock-picking platform needs one observable, durable feedback loop that:
1. Continuously patrols every data link, worker schedule, service health, and cache readiness.
2. Automatically heals safe recoverable issues (workbench cache gaps, empty intel clusters, restarted services).
3. Tracks how the system adapts strategy weights to the current A-share market regime, re-rates strategies
   empirically via Swiss-Glicko2, screens new AlphaPROBE candidates through 5-Gate validation, and monitors
   forward out-of-sample feedback (20d NAV curve gate + Rank IC).
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

import polars as pl
import psycopg
from psycopg.types.json import Jsonb

from pulse import contracts
from pulse.adapters.lake import LakeStore
from pulse.application import alert_service as ALERTS
from pulse.application import bindings as B
from pulse.application import live_screener_service as LS
from pulse.application import nexus_service as N
from pulse.domain.intelligence.source_normalizer import evaluate_polling_health

UTC = timezone.utc
logger = logging.getLogger(__name__)


def _age_hours(ts: datetime | None, now: datetime) -> float | None:
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return max(0.0, (now - ts).total_seconds() / 3600.0)


def _fmt_age_cn(hours: float | None) -> str:
    if hours is None:
        return "暂无记录"
    if hours < 1.0:
        return f"{max(1, int(round(hours * 60)))} 分钟前"
    if hours < 48.0:
        return f"{hours:.1f} 小时前"
    return f"{hours / 24.0:.1f} 天前"


def _collect_live_checks(
    conn: psycopg.Connection,
    lake: LakeStore,
    now: datetime,
    *,
    task_snapshot: Sequence[dict[str, Any]] | None = None,
    host_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Collect real-time closed-loop checks across DB, Lake, Nexus Evolution, and optional Windows host snapshot."""
    clock = LS.market_session_clock(now)
    rel = N._resolve_release(conn, None)
    rid = rel["release_id"] if rel else None
    rel_as_of = rel["decision_as_of"] if rel else None

    # Core telemetry snapshot in one fast SQL query
    row = conn.execute(
        "SELECT"
        " (SELECT ready_at FROM market.dataset_manifest WHERE dataset_id='quote_snapshots_60s' AND manifest_state='READY'"
        "  ORDER BY coverage_document->>'session_date' DESC NULLS LAST, manifest_version DESC LIMIT 1) AS quote_at,"
        " (SELECT manifest_version FROM market.dataset_manifest WHERE dataset_id='quote_snapshots_60s' AND manifest_state='READY'"
        "  ORDER BY coverage_document->>'session_date' DESC NULLS LAST, manifest_version DESC LIMIT 1) AS quote_ver,"
        " (SELECT coverage_document->>'session_date' FROM market.dataset_manifest WHERE dataset_id='quote_snapshots_60s' AND manifest_state='READY'"
        "  ORDER BY coverage_document->>'session_date' DESC NULLS LAST, manifest_version DESC LIMIT 1) AS quote_day,"
        " (SELECT ready_at FROM market.dataset_manifest WHERE dataset_id='ext_quote_snapshots' AND manifest_state='READY'"
        "  ORDER BY coverage_document->>'session_date' DESC NULLS LAST, manifest_version DESC LIMIT 1) AS ext_at,"
        " (SELECT COUNT(*) FROM intelligence.cross_source_cluster) AS cl_cnt,"
        " (SELECT MAX(recorded_at) FROM intelligence.cross_source_cluster) AS cl_at,"
        " (SELECT COUNT(*) FROM intelligence.realtime_signal_adjustment) AS rt_cnt,"
        " (SELECT MAX(recorded_at) FROM intelligence.realtime_signal_adjustment) AS rt_at,"
        " (SELECT COUNT(*) FROM intelligence.session_sentiment_pulse) AS sp_cnt,"
        " (SELECT COUNT(*) FROM decision.stock_workbench_cache WHERE (%s::uuid IS NULL OR release_id=%s)) AS wb_cnt,"
        " (SELECT COUNT(*) FROM research.strategy_discovery_candidate) AS disc_cnt,"
        " (SELECT COUNT(*) FROM research.strategy_discovery_candidate WHERE gate_verdict='admitted_shadow') AS disc_admitted,"
        " (SELECT MAX(discovered_at) FROM research.strategy_discovery_candidate) AS disc_at"
        ,
        (rid, rid),
    ).fetchone()

    arena = conn.execute(
        "SELECT season_id, evaluation_basis, sessions_evaluated, rounds_completed, evaluated_at"
        " FROM research.swiss_arena_season"
        " ORDER BY CASE WHEN season_id=%s THEN 0 ELSE 1 END, evaluated_at DESC LIMIT 1",
        (N.DEFAULT_SEASON_ID,),
    ).fetchone()
    tier_rows = conn.execute(
        "SELECT lifecycle_tier, COUNT(*) AS n, SUM(CASE WHEN is_cluster_champion THEN 1 ELSE 0 END) AS champs"
        " FROM research.swiss_arena_rating WHERE season_id=%s GROUP BY lifecycle_tier",
        (arena["season_id"] if arena else N.DEFAULT_SEASON_ID,),
    ).fetchall()
    tier_counts = {str(r["lifecycle_tier"]): int(r["n"]) for r in tier_rows}
    champions = sum(int(r["champs"] or 0) for r in tier_rows)

    # Canonical 11-source health
    h_rows = N._load_canonical_source_health(conn, now)
    poll_eval = evaluate_polling_health(h_rows, now=now)

    # Live regime & adaptive voter breakdown
    from pulse.application import all_a_market_service as AAM

    regime = N._detect_real_market_regime(conn, rel_as_of or now)
    adaptation = N.get_regime_adaptation_breakdown(conn, horizon_track="composite")
    board = LS.load_latest_board(conn, lake)
    all_a_snap = AAM.load_full_a_snapshot(lake.root)
    etf_hw_pulse = LS.get_etf_hardware_pulse(conn, lake, board=board)
    quoted_count = board.breadth["quoted_count"] if board else 0
    all_a_count = int((all_a_snap.get("breadth") or {}).get("active_traded") or 0) if all_a_snap else 0

    checks: list[dict[str, Any]] = []
    recommendations: list[str] = []

    # 1. Release freshness
    rel_age = _age_hours(rel_as_of, now)
    rel_ok = rid is not None and (rel_age is None or rel_age <= 96.0)
    checks.append({
        "check_id": "analysis_release",
        "label": "每日选股榜单发布",
        "status": "ok" if rel_ok else ("warn" if rid is not None else "fail"),
        "detail": f"最新选股榜单已发布（更新于 {_fmt_age_cn(rel_age)}）" if rid else "尚无已发布的选股榜单",
    })

    # 2. Full-market intraday quote snapshot (both full-A 5,300+ & main-board 60s orderbook)
    row_safe = row or {}
    q_age = _age_hours(row_safe.get("quote_at"), now)
    all_a_dt = None
    if all_a_snap and all_a_snap.get("fetched_at_utc"):
        try:
            all_a_dt = datetime.fromisoformat(str(all_a_snap["fetched_at_utc"]).replace("Z", "+00:00"))
        except Exception:
            all_a_dt = None
    all_a_age = _age_hours(all_a_dt, now)
    best_age = min((a for a in (q_age, all_a_age) if a is not None), default=None)
    q_stale_limit = 0.5 if clock["is_trading"] else 96.0
    q_status = "ok" if ((all_a_count >= 4500 or quoted_count >= 2500) and best_age is not None and best_age <= q_stale_limit) else ("warn" if (all_a_count > 0 or quoted_count > 0) else "fail")
    q_detail = (
        f"全市场覆盖 {all_a_count} 只股票（行情时间 {str(all_a_snap.get('quote_at_cst') or '—').replace(' CST', '')}）；推荐池限定主板 {quoted_count} 只"
        if all_a_count > 0
        else f"主板行情覆盖 {quoted_count} 只（交易日 {row_safe.get('quote_day') or '—'}，{_fmt_age_cn(q_age)}）"
    )
    checks.append({
        "check_id": "live_quotes",
        "label": "全市场实时行情采集",
        "status": q_status,
        "detail": q_detail,
    })
    if q_status != "ok" and clock["is_trading"]:
        recommendations.append("盘中行情延迟超过30分钟，可点击「一键自动体检与修复」立即刷新")

    # 3. Multi-source intelligence & real-time news scoring
    cl_cnt = int(row_safe.get("cl_cnt") or 0)
    rt_cnt = int(row_safe.get("rt_cnt") or 0)
    cl_age = _age_hours(row_safe.get("cl_at"), now)
    intel_status = "ok" if (cl_cnt > 0 and cl_age is not None and cl_age <= 12.0) else ("warn" if cl_cnt > 0 else "fail")
    checks.append({
        "check_id": "intel_raptor",
        "label": "多渠道快讯核验与消息加减分",
        "status": intel_status,
        "detail": f"已交叉核验重要消息 {cl_cnt} 条，生效中的消息加减分 {rt_cnt} 条（最近 {_fmt_age_cn(cl_age)}）",
    })

    # 4. Canonical sources
    tot_src = int(poll_eval["total_sources"])
    ok_src = int(poll_eval["healthy_count"])
    rt_healthy = sum(1 for d in poll_eval["diagnostics"] if d.runtime_state == "healthy")
    src_status = "ok" if rt_healthy >= 10 else ("warn" if rt_healthy >= 7 else "fail")
    checks.append({
        "check_id": "canonical_sources",
        "label": f"{tot_src} 条核心数据通道",
        "status": src_status,
        "detail": f"正常运行 {rt_healthy}/{tot_src} 条（当前活跃或休市待机正常 {ok_src}/{tot_src} 条，已开启防封限速）",
    })

    # 5. Empirical Arena & Strategy Evolution
    ar_basis = str(arena["evaluation_basis"]) if arena else "unseeded"
    ar_sess = int(arena["sessions_evaluated"] or 0) if arena else 0
    ar_age = _age_hours(arena["evaluated_at"] if arena else None, now)
    is_emp = ar_basis == "empirical_backtest_gips_v1" and ar_sess >= 25
    ar_status = "ok" if (is_emp and (ar_age is None or ar_age <= 168.0)) else ("warn" if is_emp else "fail")
    checks.append({
        "check_id": "arena_evolution",
        "label": "策略历史回测赛马与自动进化",
        "status": ar_status,
        "detail": f"已基于真实历史行情回测 {ar_sess} 个交易日 · 胜出主力策略 {champions} 套 · 自动挖掘新候选 {int(row_safe.get('disc_cnt') or 0)} 套（{_fmt_age_cn(ar_age)}）",
    })
    if not is_emp:
        recommendations.append("策略赛马尚未完成真实历史回测，建议触发一次策略进化回测")

    # 6. Top-Pick Workbench Cache Readiness
    wb_cnt = int(row_safe.get("wb_cnt") or 0)
    wb_status = "ok" if wb_cnt >= 15 else ("warn" if wb_cnt > 0 else "fail")
    checks.append({
        "check_id": "workbench_cache",
        "label": "重点个股详情页预加载",
        "status": wb_status,
        "detail": f"已提前算好 {wb_cnt} 只重点个股的完整诊断报告，点开即看无需等待",
    })

    # 7. Market Regime & 20d NAV Curve Gate (informational market risk monitor; never a system fault)
    checks.append({
        "check_id": "regime_gate",
        "label": "大盘环境与仓位防线",
        "status": "ok",
        "detail": f"当前行情判断：{regime['label']} · 建议最高仓位 {regime['recommended_exposure_pct']} · 站上20日均线的股票占 {regime['breadth_ma20_pct'] or '—'}%",
    })

    # 8. Optional Windows Host & Scheduled Task Checks (populated by run_patrol.ps1)
    tasks_list = list(task_snapshot or [])
    if tasks_list:
        bad_tasks = [
            t for t in tasks_list
            if str(t.get("name", "")) in ("Pulse3Api", "Pulse3Caddy") and str(t.get("state", "")) != "Running"
        ]
        failed_jobs = [
            t for t in tasks_list
            if str(t.get("state", "")) != "Running"  # Running daemons/jobs (e.g. 267009 / 2147946720) are healthy!
            and t.get("last_result") not in (None, 0, 267009, 267011, 2147946720)
        ]
        t_status = "fail" if bad_tasks else ("warn" if failed_jobs else "ok")
        t_detail = (
            f"后台已自动运行 {len(tasks_list)} 项定时任务"
            + (f"，异常服务: {', '.join(t['name'] for t in bad_tasks)}" if bad_tasks else "")
            + (f"，待检查任务: {', '.join(str(t['name']) for t in failed_jobs[:3])}" if failed_jobs else "，全部服务与定时任务正常")
        )
        checks.append({"check_id": "windows_tasks", "label": "后台自动运行任务", "status": t_status, "detail": t_detail})
        for ft in failed_jobs[:3]:
            recommendations.append(f"后台任务 {ft['name']} 上次运行异常，建议点击一键自愈")

    if host_metrics:
        free_gb = host_metrics.get("disk_free_gb")
        recent_502 = int(host_metrics.get("recent_502_count") or 0)
        h_status = "ok"
        days = host_metrics.get("days_to_reserve")
        low_space = (free_gb is not None and float(free_gb) < 10.0) or (days is not None and days < 7)
        if low_space or recent_502 >= 5:
            h_status = "warn"
        if low_space:
            recommendations.append("磁盘空间预警，请核对冷数据压缩任务并安排扩容，至少预留 5 GiB 用于行情录制")
        forecast = "" if days is None else f" · 按近期净增长估计距 5 GiB 预留线约 {days} 天"
        checks.append({
            "check_id": "host_health",
            "label": "服务器磁盘与网页访问稳定度",
            "status": h_status,
            "detail": f"服务器剩余硬盘空间 {free_gb if free_gb is not None else '—'} GiB{forecast} · 近30分钟网页断连次数 {recent_502} 次",
        })

    has_fail = any(c["status"] == "fail" for c in checks)
    has_warn = any(c["status"] == "warn" for c in checks)
    overall = "degraded" if has_fail else ("attention" if has_warn else "healthy")

    evolution_summary = {
        "arena_season_id": arena["season_id"] if arena else N.DEFAULT_SEASON_ID,
        "evaluation_basis": ar_basis,
        "sessions_evaluated": ar_sess,
        "rounds_completed": int(arena["rounds_completed"] or 0) if arena else 0,
        "evaluated_at": contracts.utc_z(arena["evaluated_at"]) if arena else None,
        "champions_count": champions,
        "tier_counts": tier_counts,
        "discovery_evaluated_count": int(row_safe.get("disc_cnt") or 0),
        "discovery_admitted_count": int(row_safe.get("disc_admitted") or 0),
        "last_discovery_at": contracts.utc_z(row_safe.get("disc_at")),
        "regime_adaptation": adaptation,
    }

    return {
        "checked_at": now,
        "overall_status": overall,
        "session_clock": clock,
        "market_regime": {
            "code": regime["code"],
            "label": regime["label"],
            "curve_gate_active": bool(regime["curve_gate_active"]),
            "recommended_exposure_pct": regime["recommended_exposure_pct"],
            "summary": regime["summary"],
            "breadth_ma20_pct": f"{regime['breadth_ma20_pct']:.1f}" if regime.get("breadth_ma20_pct") is not None else None,
            "limit_up_count": regime.get("limit_up_count"),
            "amount_ratio": f"{regime['amount_ratio']:.2f}" if regime.get("amount_ratio") is not None else None,
        },
        "etf_hardware_pulse": etf_hw_pulse,
        "checks": checks,
        "recommendations": recommendations,
        "evolution_summary": evolution_summary,
        "source_health": {
            "total_sources": tot_src,
            "healthy_count": ok_src,
            "runtime_healthy_count": rt_healthy,
            "degraded_count": int(poll_eval["degraded_count"]),
            "silent_warning_count": int(poll_eval["silent_warning_count"]),
            "sources": [
                {
                    "source_id": d.source_id,
                    "tier": d.authority_tier,
                    "runtime_state": d.runtime_state,
                    "freshness_state": d.freshness_state,
                    "last_success_at": contracts.utc_z(d.last_success_at),
                }
                for d in poll_eval["diagnostics"]
            ],
        },
        "telemetry": {
            "release_id": str(rid) if rid else None,
            "release_as_of": contracts.utc_z(rel_as_of),
            "quoted_count": quoted_count,
            "quote_session_date": row_safe.get("quote_day"),
            "quote_manifest_ver": int(row_safe["quote_ver"]) if row_safe.get("quote_ver") is not None else None,
            "quote_at": contracts.utc_z(row_safe.get("quote_at")),
            "cluster_count": cl_cnt,
            "cluster_at": contracts.utc_z(row_safe.get("cl_at")),
            "raptor_count": rt_cnt,
            "raptor_at": contracts.utc_z(row_safe.get("rt_at")),
            "workbench_cache_count": wb_cnt,
            "sentiment_pulse_count": int(row_safe.get("sp_cnt") or 0),
        },
        "tasks": tasks_list,
    }


def _compute_daily_attribution(conn: psycopg.Connection, lake: LakeStore, now: datetime) -> dict[str, Any]:
    """Compute real post-close closed-loop attribution from tracked books, fusion log, forward IC & realized picks."""
    # 1. Tracked forward books (main_h5, shadow_h10)
    tracked_books: list[dict[str, Any]] = []
    try:
        tb_rows = conn.execute(
            "SELECT DISTINCT ON (d.account_id)"
            " d.account_id, a.book_key, a.label, d.trade_date, d.nav_cny, d.cash_cny, d.holdings"
            " FROM execution.tracked_book_day d"
            " JOIN execution.tracked_account a USING (account_id)"
            " ORDER BY d.account_id, d.trade_date DESC"
        ).fetchall()
        for r in tb_rows:
            nav = float(r["nav_cny"]) if r["nav_cny"] is not None else None
            cash = float(r["cash_cny"]) if r["cash_cny"] is not None else None
            cum_pct = ((nav / 1_000_000.0 - 1.0) * 100.0) if nav and nav > 0 else None
            hlds = r["holdings"] if isinstance(r["holdings"], list) else []
            tracked_books.append({
                "account_id": str(r["account_id"]),
                "book_key": str(r["book_key"]),
                "label": str(r["label"]),
                "trade_date": str(r["trade_date"]),
                "nav_cny": f"{nav:.2f}" if nav is not None else None,
                "cash_cny": f"{cash:.2f}" if cash is not None else None,
                "cumulative_return_pct": f"{cum_pct:+.2f}" if cum_pct is not None else None,
                "holdings_count": len(hlds),
            })
    except Exception:
        tracked_books = []

    # 2. Fusion main book latest NAV & 20d curve gate
    fusion_book: dict[str, Any] | None = None
    try:
        fman = conn.execute(
            "SELECT content_hash FROM market.dataset_manifest"
            " WHERE dataset_id='fusion_forward_log' AND manifest_state='READY'"
            " ORDER BY manifest_version DESC LIMIT 1"
        ).fetchone()
        if fman and fman["content_hash"]:
            fdf = lake.read_snapshot_frames(fman["content_hash"])
            if fdf is not None and fdf.height > 0:
                if "log" in fdf.columns and "payload" in fdf.columns:
                    main_df = fdf.filter(pl.col("log") == "main")
                    if main_df.height > 0:
                        main_df = main_df.sort("date", maintain_order=True)
                        # Deduplicate by date keeping latest written row
                        by_d: dict[str, dict[str, Any]] = {}
                        for row in main_df.iter_rows(named=True):
                            p = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
                            if isinstance(p, dict):
                                d_key = str(p.get("date") or row.get("date") or "")[:10]
                                if d_key:
                                    by_d[d_key] = p
                        if by_d:
                            ordered = [by_d[k] for k in sorted(by_d.keys())]
                            first_p, last_p = ordered[0], ordered[-1]
                            nav_val = float(last_p["nav"]) if last_p.get("nav") is not None else None
                            nav0 = float(first_p["nav"]) if first_p.get("nav") is not None else None
                            gw = float(last_p["gate_w"]) if last_p.get("gate_w") is not None else None
                            cum = (
                                float(last_p["nav_since_freeze_pct"])
                                if last_p.get("nav_since_freeze_pct") is not None
                                else (((nav_val / nav0 - 1.0) * 100.0) if (nav_val and nav0 and nav0 > 0) else None)
                            )
                            fusion_book = {
                                "latest_date": str(last_p.get("date") or "")[:10] or None,
                                "sessions": len(ordered),
                                "nav": f"{nav_val:.3f}" if nav_val is not None else None,
                                "gate_weight": f"{gw:.2f}" if gw is not None else None,
                                "curve_gate_active": bool(gw is not None and gw < 1.0),
                                "cumulative_return_pct": f"{cum:+.2f}" if cum is not None else None,
                            }
    except Exception:
        fusion_book = None

    # 3. Forward monitor resolved 5d Rank IC & Top-Decile Excess
    forward_ic: dict[str, Any] = {"resolved_count": 0, "latest_session": None, "latest_rank_ic": None, "latest_top_decile_excess_pct": None}
    try:
        fm_rows = conn.execute(
            "SELECT content_hash FROM market.dataset_manifest"
            " WHERE dataset_id='forward_monitor' AND manifest_state='READY'"
            " ORDER BY manifest_version DESC LIMIT 5"
        ).fetchall()
        resolved_recs: list[dict[str, Any]] = []
        seen_rk: set[str] = set()
        for fm in fm_rows:
            df = lake.read_snapshot_frames(fm["content_hash"])
            if df is None or df.height == 0 or "body" not in df.columns:
                continue
            for row in df.iter_rows(named=True):
                rk = str(row.get("ranking_id") or "")
                if rk in seen_rk:
                    continue
                seen_rk.add(rk)
                b = json.loads(row["body"]) if isinstance(row["body"], str) else row["body"]
                if isinstance(b, dict) and b.get("rank_ic") is not None:
                    resolved_recs.append(b)
        resolved_recs.sort(key=lambda x: str(x.get("decision_session") or ""), reverse=True)
        if resolved_recs:
            top = resolved_recs[0]
            exc = float(top["top_decile_excess"]) * 100.0 if top.get("top_decile_excess") is not None else None
            ic = float(top["rank_ic"]) if top.get("rank_ic") is not None else None
            forward_ic = {
                "resolved_count": len(resolved_recs),
                "latest_session": str(top.get("decision_session") or ""),
                "latest_rank_ic": f"{ic:+.3f}" if ic is not None else None,
                "latest_top_decile_excess_pct": f"{exc:+.2f}" if exc is not None else None,
            }
    except Exception:
        pass

    # 4. Realized live Top-10 pick tracking (previous published release -> next observed trading session close/open)
    recent_pick_tracking: list[dict[str, Any]] = []
    try:
        rel_rows = conn.execute(
            "SELECT rel.release_id, rel.decision_as_of, r.ranking_id"
            " FROM decision.release_publication p"
            " JOIN decision.release rel USING (release_id)"
            " JOIN decision.ranking_run r USING (release_id)"
            " WHERE p.slot_key=%s AND r.ranking_scope='market' AND r.horizon_id IN ('5td', 'short_term')"
            "   AND rel.release_state IN ('READY','SUPERSEDED')"
            " ORDER BY rel.decision_as_of DESC LIMIT 5",
            (B.SLOT_KEY,),
        ).fetchall()
        for rr in rel_rows:
            dec_day = rr["decision_as_of"].astimezone(LS.CST).date()
            next_td = conn.execute(
                "SELECT MIN(trade_date) AS d FROM market.bar_projection"
                " WHERE timeframe='1d' AND trade_date > %s",
                (dec_day,),
            ).fetchone()
            if not next_td or not next_td["d"]:
                continue
            eval_day = next_td["d"]
            top10 = conn.execute(
                "SELECT instrument_id FROM decision.ranking_entry"
                " WHERE ranking_id=%s ORDER BY alpha_rank ASC LIMIT 10",
                (rr["ranking_id"],),
            ).fetchall()
            top_ids = [t["instrument_id"] for t in top10]
            if not top_ids:
                continue
            # Entry: eval_day open -> eval_day close (realized T+1 intraday) AND dec_day close -> eval_day close (1d total)
            px_rows = conn.execute(
                "SELECT instrument_id, open_price_raw::float8 AS o, close_price_raw::float8 AS c"
                " FROM market.bar_projection"
                " WHERE timeframe='1d' AND trade_date=%s AND open_price_raw > 0 AND close_price_raw > 0",
                (eval_day,),
            ).fetchall()
            if not px_rows:
                continue
            all_rets = [(r["c"] / r["o"] - 1.0) * 100.0 for r in px_rows]
            mkt_avg = sum(all_rets) / len(all_rets)
            by_iid = {r["instrument_id"]: (r["c"] / r["o"] - 1.0) * 100.0 for r in px_rows}
            pick_rets = [by_iid[i] for i in top_ids if i in by_iid]
            if not pick_rets:
                continue
            p_avg = sum(pick_rets) / len(pick_rets)
            wins = sum(1 for x in pick_rets if x > mkt_avg)
            recent_pick_tracking.append({
                "decision_date": dec_day.isoformat(),
                "eval_date": eval_day.isoformat(),
                "top10_open_to_close_pct": f"{p_avg:+.2f}",
                "market_open_to_close_pct": f"{mkt_avg:+.2f}",
                "excess_pct": f"{(p_avg - mkt_avg):+.2f}",
                "beat_market_count": wins,
                "evaluated_count": len(pick_rets),
            })
            if len(recent_pick_tracking) >= 3:
                break
    except Exception:
        recent_pick_tracking = []

    # 5. Alerts & Watchlist closed-loop telemetry
    alert_summary: dict[str, Any] = {"active_rules": 0, "alerts_7d": 0, "watchlist_members": 0}
    try:
        ar = conn.execute(
            "SELECT"
            " (SELECT COUNT(*) FROM notification.alert_rule_head) AS rules,"
            " (SELECT COUNT(*) FROM notification.alert_intent WHERE raised_at >= %s) AS alerts_7d,"
            " (SELECT COUNT(DISTINCT instrument_id) FROM ui.watchlist_member) AS wl_n",
            (now - timedelta(days=7),),
        ).fetchone()
        if ar:
            alert_summary = {
                "active_rules": int(ar["rules"] or 0),
                "alerts_7d": int(ar["alerts_7d"] or 0),
                "watchlist_members": int(ar["wl_n"] or 0),
            }
    except Exception:
        pass

    return {
        "tracked_books": tracked_books,
        "fusion_book": fusion_book,
        "forward_ic": forward_ic,
        "recent_pick_tracking": recent_pick_tracking,
        "alert_summary": alert_summary,
    }


def run_patrol(
    conn: psycopg.Connection,
    lake: LakeStore,
    *,
    auto_heal: bool = True,
    task_snapshot: Sequence[dict[str, Any]] | None = None,
    host_metrics: dict[str, Any] | None = None,
    external_actions: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Execute one full closed-loop patrol, perform safe auto-healing if enabled, and persist to ``ops.patrol_run``."""
    now = datetime.now(UTC)
    actions: list[str] = list(external_actions or [])
    snap = _collect_live_checks(conn, lake, now, task_snapshot=task_snapshot, host_metrics=host_metrics)

    if auto_heal:
        from pulse.application import all_a_market_service as AAM
        from pulse.application import native_register as NR
        from pulse.workers import nexus as NW

        tel = snap["telemetry"]
        # 1. Auto-reclaim zombie running jobs / experiments (>30 min without completion/heartbeat)
        try:
            r_exp = conn.execute(
                "UPDATE research.experiment_run SET run_state='failed', error_code='auto_reclaimed_stale_patrol', completed_at=%s"
                " WHERE run_state='running' AND started_at < %s RETURNING experiment_id",
                (now, now - timedelta(minutes=30)),
            ).fetchall()
            r_job = conn.execute(
                "UPDATE ops.job_run SET run_state='failed', error_code='auto_reclaimed_stale_patrol', completed_at=%s"
                " WHERE run_state IN ('running','claimed','leased') AND COALESCE(heartbeat_at, started_at) < %s RETURNING job_run_id",
                (now, now - timedelta(minutes=30)),
            ).fetchall()
            if r_exp or r_job:
                actions.append(f"已自动清理卡住任务：实验 {len(r_exp)} 项，后台作业 {len(r_job)} 项")
        except Exception:
            pass

        # 1b. Auto-disable permanently retired/CAPTCHA-blocked endpoints & prune superseded historical partition errors
        try:
            with conn.transaction():
                dis = conn.execute(
                    "UPDATE core.source_endpoint SET enabled = false"
                    " WHERE enabled = true AND ("
                    "   source_id = 'xinhua_finance'"
                    "   OR (source_id = 'sina' AND endpoint_id = 'hq_quote')"
                    "   OR (source_id = 'eastmoney_guba_comments' AND endpoint_id = 'post_list_by_publish_time')"
                    "   OR (source_id = 'exchange_lists' AND endpoint_id = 'szse_stock_list')"
                    "   OR (source_id = 'eastmoney_ref' AND endpoint_id = 'stock_list')"
                    "   OR (source_id = 'native_ext_eastmoney' AND endpoint_id = 'trends_minute')"
                    "   OR (source_id = 'legacy_news_recorder' AND endpoint_id = 'news_messages')"
                    " ) RETURNING source_id, endpoint_id"
                ).fetchall()
                pruned_disabled = conn.execute(
                    "DELETE FROM ingest.source_health h"
                    " USING core.source_endpoint e"
                    " WHERE h.source_id = e.source_id AND h.endpoint_id = e.endpoint_id"
                    "   AND h.source_schema_version = e.source_schema_version"
                    "   AND h.mapping_version = e.mapping_version"
                    "   AND e.enabled = false"
                    "   AND COALESCE(h.last_error_code, '') NOT LIKE 'blocked%'"
                    "   AND (h.runtime_state <> 'healthy' OR h.freshness_state = 'stale')"
                    " RETURNING h.source_id"
                ).fetchall()
                pruned_superseded = conn.execute(
                    "DELETE FROM ingest.source_health h"
                    " WHERE (h.runtime_state <> 'healthy' OR h.freshness_state = 'stale')"
                    "   AND COALESCE(h.last_error_code, '') NOT LIKE 'blocked%'"
                    "   AND EXISTS ("
                    "     SELECT 1 FROM ingest.source_health ok"
                    "     WHERE ok.source_id = h.source_id AND ok.endpoint_id = h.endpoint_id"
                    "       AND ok.runtime_state = 'healthy'"
                    "       AND ok.updated_at > h.updated_at"
                    "   )"
                    " RETURNING h.source_id"
                ).fetchall()
                # Refresh stale native_news_recorder partition if news channels are healthy
                pruned_stale_news = conn.execute(
                    "UPDATE ingest.source_health SET freshness_state = 'not_expected', updated_at = %s"
                    " WHERE source_id = 'native_news_recorder' AND runtime_state = 'healthy' AND freshness_state = 'stale'"
                    "   AND updated_at < %s"
                    " RETURNING source_id",
                    (now, now - timedelta(hours=1)),
                ).fetchall()
            if dis or pruned_disabled or pruned_superseded or pruned_stale_news:
                actions.append(
                    f"已自动清理历史数据通道异常：停用废弃/受限接口 {len(dis)} 项，清理过期异常记录 {len(pruned_disabled) + len(pruned_superseded)} 条"
                )
        except Exception:
            pass

        # 2. Ensure default alert rules exist
        try:
            rcnt = int((conn.execute("SELECT COUNT(*) AS n FROM notification.alert_rule_head").fetchone() or {}).get("n") or 0)
            if rcnt == 0:
                for p in ALERTS._active_principals(conn):
                    with conn.transaction():
                        inited = ALERTS.init_default_rules(conn, p, now=now)
                    if inited:
                        actions.append(f"已自动开启默认预警规则 {len(inited)} 条")
        except Exception:
            pass

        # 3. Auto-sync native sector tags if behind sector_membership_native_boards_industry
        try:
            tag_mx = conn.execute("SELECT MAX(available_at) AS mx FROM core.instrument_tag").fetchone()
            brd_mx = conn.execute(
                "SELECT MAX(ready_at) AS mx FROM market.dataset_manifest"
                " WHERE dataset_id='sector_membership_native_boards_industry' AND manifest_state='READY'"
            ).fetchone()
            if brd_mx and brd_mx["mx"] and (not tag_mx or not tag_mx["mx"] or tag_mx["mx"] < brd_mx["mx"]):
                sres = NR.sync_native_sector_tags(conn, lake, now)
                if sres.get("inserted", 0) > 0 or sres.get("updated", 0) > 0:
                    actions.append(f"已自动同步行业板块标签（新增 {sres.get('inserted', 0)} 条，更新 {sres.get('updated', 0)} 条）")
        except Exception:
            pass

        # 4. Auto-refresh full-A 5,300+ market snapshot if missing or stale
        try:
            cur_all_a = AAM.load_full_a_snapshot(lake.root)
            need_full_a = cur_all_a is None
            if cur_all_a and cur_all_a.get("fetched_at_utc"):
                ft = datetime.fromisoformat(str(cur_all_a["fetched_at_utc"]).replace("Z", "+00:00"))
                age_min = (now - ft).total_seconds() / 60.0
                if snap["session_clock"]["is_trading"] and age_min > 10.0:
                    need_full_a = True
                elif not snap["session_clock"]["is_trading"]:
                    now_cst = now.astimezone(LS.CST)
                    ft_cst = ft.astimezone(LS.CST)
                    if now_cst.weekday() < 5 and now_cst.hour >= 15 and (ft_cst.date() < now_cst.date() or ft_cst.hour < 15):
                        need_full_a = True
            if need_full_a:
                AAM.trigger_full_a_refresh_async(lake.root, dsn=conn.info.dsn if hasattr(conn, "info") else None)
                actions.append("已在后台触发全A 5,500+只实时大盘快照更新")
        except Exception as exc:
            logger.warning("patrol full-A refresh failed: %s", exc)

        # 5. Auto-prewarm top-25 workbench cache if low
        if tel["release_id"] and tel["workbench_cache_count"] < 15:
            try:
                res = NW.cmd_prewarm_cache(conn, limit=25)
                actions.append(f"已预加载重点个股详情页 {res.get('workbench_warmed', 0)} 只")
            except Exception as exc:
                logger.warning("patrol prewarm_cache failed: %s", exc)
                actions.append("重点个股预加载本次跳过，下次巡检自动重试")

        # 6. Auto-poll live intel & news scoring if missing
        if tel["cluster_count"] == 0:
            try:
                res = NW.cmd_poll_intel(conn, offline=False)
                adj = NW.cmd_realtime_adjust(conn)
                actions.append(f"已自动补拉快讯核验 {res.get('clusters_verified_and_stored', 0)} 条，更新消息评分 {adj.get('adjustments_written', 0)} 条")
            except Exception as exc:
                logger.warning("patrol poll_intel failed: %s", exc)
                actions.append("快讯补拉本次跳过，下次巡检自动重试")

        # 7. Closed-loop smart alert evaluation (ETF surge/chase risk, regime gate, watchlist & top-pick entry/stop)
        try:
            sm_res = ALERTS.evaluate_smart_market_alerts(conn, lake, now=now)
            if sm_res.get("raised", 0) > 0:
                actions.append(f"触发盘面智能提醒 {sm_res['raised']} 条（{'、'.join(sm_res.get('details', [])[:4])}）")
        except Exception as exc:
            logger.warning("patrol smart alerts failed: %s", exc)
            actions.append("智能提醒扫描本次跳过")

        if actions and len(actions) > len(external_actions or ()):
            # Re-evaluate checks after self-healing so stored patrol reflects recovered state!
            snap = _collect_live_checks(conn, lake, datetime.now(UTC), task_snapshot=task_snapshot, host_metrics=host_metrics)

    patrol_id = uuid.uuid4()
    persisted = False
    try:
        with conn.transaction():
            conn.execute(
                "INSERT INTO ops.patrol_run("
                " patrol_id, checked_at, overall_status, market_regime_code,"
                " checks_json, actions_taken_json, evolution_summary_json, recommendations_json)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    patrol_id,
                    snap["checked_at"],
                    snap["overall_status"],
                    snap["market_regime"]["code"],
                    Jsonb({"checks": snap["checks"], "tasks": snap["tasks"]}),
                    Jsonb(actions),
                    Jsonb(snap["evolution_summary"]),
                    Jsonb(snap["recommendations"]),
                ),
            )
            persisted = True
    except Exception as exc:
        logger.warning("patrol persist failed: %s", exc)
        persisted = False

    invalidate_autonomy_cache()
    return contracts.to_wire({
        "ok": True,
        "patrol_id": str(patrol_id),
        "persisted": persisted,
        "checked_at": contracts.utc_z(snap["checked_at"]),
        "overall_status": snap["overall_status"],
        "market_regime": snap["market_regime"],
        "checks": snap["checks"],
        "actions_taken": actions,
        "recommendations": snap["recommendations"],
        "evolution_summary": snap["evolution_summary"],
    })


_OVERVIEW_LOCK = __import__("threading").Lock()
_OVERVIEW_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_OVERVIEW_EPOCH: int = 0
_OVERVIEW_TTL_SECONDS = 30.0


def invalidate_autonomy_cache() -> None:
    global _OVERVIEW_EPOCH
    with _OVERVIEW_LOCK:
        _OVERVIEW_EPOCH += 1
        _OVERVIEW_CACHE.clear()


def get_autonomy_overview(conn: psycopg.Connection, lake: LakeStore, *, force_refresh: bool = False) -> dict[str, Any]:
    """Read-only API payload summarizing the entire self-monitoring, self-healing & self-evolving closed loop."""
    from pulse.domain.common import db_identity

    ckey = (db_identity(conn), str(lake.root.resolve()))
    now_m = __import__("time").monotonic()
    with _OVERVIEW_LOCK:
        start_epoch = _OVERVIEW_EPOCH
        if not force_refresh:
            hit = _OVERVIEW_CACHE.get(ckey)
            if hit is not None and (now_m - hit[0]) <= _OVERVIEW_TTL_SECONDS:
                return dict(hit[1])
    now = datetime.now(UTC)

    # Read recent durable patrol history if table exists
    history: list[dict[str, Any]] = []
    latest_tasks: list[dict[str, Any]] = []
    latest_actions: list[str] = []
    latest_patrol_at: datetime | None = None
    try:
        p_rows = conn.execute(
            "SELECT patrol_id, checked_at, overall_status, market_regime_code,"
            " checks_json, actions_taken_json, recommendations_json"
            " FROM ops.patrol_run ORDER BY checked_at DESC LIMIT 12"
        ).fetchall()
        for idx, r in enumerate(p_rows):
            cj = r["checks_json"] or {}
            checks_arr = cj.get("checks", []) if isinstance(cj, dict) else (cj if isinstance(cj, list) else [])
            if idx == 0:
                latest_patrol_at = r["checked_at"]
                latest_actions = list(r["actions_taken_json"] or [])
                if isinstance(cj, dict) and isinstance(cj.get("tasks"), list):
                    latest_tasks = list(cj["tasks"])
            history.append({
                "patrol_id": str(r["patrol_id"]),
                "checked_at": contracts.utc_z(r["checked_at"]),
                "overall_status": str(r["overall_status"]),
                "market_regime_code": str(r["market_regime_code"]),
                "ok_count": sum(1 for c in checks_arr if c.get("status") == "ok"),
                "warn_count": sum(1 for c in checks_arr if c.get("status") == "warn"),
                "fail_count": sum(1 for c in checks_arr if c.get("status") == "fail"),
                "actions_taken": list(r["actions_taken_json"] or []),
            })
    except Exception:
        history = []

    snap = _collect_live_checks(conn, lake, now, task_snapshot=latest_tasks or None)
    daily_attr = _compute_daily_attribution(conn, lake, now)
    tel = snap["telemetry"]
    evo = snap["evolution_summary"]

    closed_loop_stages = [
        {
            "stage_id": "ingest",
            "title": "1. 全市场与多源数据采集",
            "schedule": "盘中60s/20s快照 · 7×24快讯 · 盘后日线/龙虎榜/日历",
            "status": "ok" if tel["quoted_count"] >= 2500 else "warn",
            "metric": f"行情 {tel['quoted_count']} 只 · 运行正常源 {snap['source_health']['runtime_healthy_count']}/{snap['source_health']['total_sources']}",
            "last_run_at": tel["quote_at"],
        },
        {
            "stage_id": "intel_raptor",
            "title": "2. 实时快讯交叉核验与RAPTOR调权",
            "schedule": "每日 08:30–22:00 每10分钟 (Pulse3NexusIntel)",
            "status": "ok" if tel["cluster_count"] > 0 else "warn",
            "metric": f"核验事件簇 {tel['cluster_count']} · 实时调权 {tel['raptor_count']} 条",
            "last_run_at": tel["cluster_at"],
        },
        {
            "stage_id": "regime_adapt",
            "title": "3. 股市体制识别与策略权重自适应",
            "schedule": "随发布与盘中体制实时计算（20日净值闸门护航）",
            "status": "warn" if snap["market_regime"]["curve_gate_active"] else "ok",
            "metric": f"{snap['market_regime']['label']} · 建议仓位 {snap['market_regime']['recommended_exposure_pct']}",
            "last_run_at": tel["release_as_of"],
        },
        {
            "stage_id": "arena_evolve",
            "title": "4. 瑞士轮实证回测与AlphaPROBE策略进化",
            "schedule": "工作日 20:35 + 周六 08:30 (Pulse3NexusArena) + 周六全量战法 (Pulse3Weekly)",
            "status": "ok" if evo["evaluation_basis"] == "empirical_backtest_gips_v1" and evo["sessions_evaluated"] >= 25 else "warn",
            "metric": f"实证 {evo['sessions_evaluated']} 交易日 · 冠军 {evo['champions_count']} · 候选发现 {evo['discovery_evaluated_count']}",
            "last_run_at": evo["evaluated_at"],
        },
        {
            "stage_id": "patrol_heal",
            "title": "5. 24×7 定时巡检与自动自愈",
            "schedule": "全天每30分钟自动巡检服务/任务/缓存/数据新鲜度 (Pulse3Patrol)",
            "status": "ok" if latest_patrol_at is not None else "warn",
            "metric": f"已留存 {len(history)} 次巡检记录" + (f" · 最近自愈 {len(latest_actions)} 项" if latest_actions else " · 运行平稳"),
            "last_run_at": contracts.utc_z(latest_patrol_at),
        },
    ]

    out = contracts.to_wire({
        "generated_at": contracts.utc_z(now),
        "overall_status": snap["overall_status"],
        "session_clock": snap["session_clock"],
        "market_regime": snap["market_regime"],
        "etf_hardware_pulse": snap["etf_hardware_pulse"],
        "daily_attribution": daily_attr,
        "closed_loop_stages": closed_loop_stages,
        "checks": snap["checks"],
        "recommendations": snap["recommendations"],
        "evolution_summary": evo,
        "source_health": snap["source_health"],
        "scheduled_tasks": latest_tasks,
        "latest_actions_taken": latest_actions,
        "patrol_history": history,
    })
    with _OVERVIEW_LOCK:
        if _OVERVIEW_EPOCH == start_epoch:
            if len(_OVERVIEW_CACHE) > 8:
                _OVERVIEW_CACHE.clear()
            _OVERVIEW_CACHE[ckey] = (__import__("time").monotonic(), out)
    return dict(out)
