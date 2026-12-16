"""Nexus Unified Application Service: connects PostgreSQL <-> Pure Functional Domain <-> Contracts.

Modular architecture (all symbols remain re-exported here for 100% backward compatibility):
* ``nexus_data_loaders``: constants, seeding, PIT daily/adjusted bars, fund flow, LHB, Guba, news, slices,
  canonical source health, and hub watermark.
* ``nexus_regime_service``: Fusion NAV gate, live market regime detection, FOMC window, regime-adaptive
  voter weights, adaptive playbook champion, and 7-voter orthogonal signal computation.
* ``nexus_stock_pro_service``: Stock Pro Workbench (TV-26 ratings, VPVR, Intraday-T, Grid, LHB & Guba).
* ``nexus_sector_arena_service``: Sector deep-dive, Swiss-Glicko2 Arena overview, and integrity audit.
* ``nexus_service`` (this module): unified Hub Overview orchestration + facade re-exports.
"""
from __future__ import annotations

import json
import math
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import psycopg

from pulse import config, contracts
from pulse.application.nexus_data_loaders import (
    CST,
    DEFAULT_SEASON_ID,
    _ENSURE_SOURCES,
    _CRUMBLE_SCHEMA_MAP,
    _OUTBOX_PRODUCER_SPECS,
    _SURGE_COMPONENT_LABELS,
    _fmt_dec,
    _sanitize_execution_plan_enums,
    seed_nexus_tables,
    ensure_nexus_seeded,
    _resolve_release,
    _load_instrument_info,
    _load_daily_bars_pit,
    _lake_parquet_paths,
    _load_bars_with_adjustment,
    _load_float_cap_cny,
    _load_recent_fund_flow,
    _load_recent_lhb_for_stock,
    _load_recent_guba_for_stock,
    _merge_session_pulse_fallback,
    _stock_ref_tokens,
    _doc_matches_stock,
    _load_recent_docs,
    _load_stock_news_clusters,
    _classify_sector_role,
    _load_microstructure_flags,
    _build_slices_for_instruments,
    _load_universe_slices,
    _CANONICAL_SOURCE_IDS,
    _SOURCE_HEALTH_ALIAS,
    _load_canonical_source_health,
    _hub_watermark,
)
from pulse.application.nexus_regime_service import (
    _read_fusion_nav_gate,
    _REGIME_LOCK,
    _REGIME_CACHE,
    _REGIME_TTL,
    _detect_real_market_regime,
    _check_fomc_window,
    _TRACK_AFFINITY,
    _VOTER_TO_CATALOG_CODE,
    _VOTER_DISPLAY_NAMES,
    _VOTER_EXPLAIN_CN,
    _REGIME_VOTER_MULTIPLIER,
    _load_arena_voter_weights,
    get_regime_adaptation_breakdown,
    _active_promoted_playbook_code,
    _score_adaptive_playbook_champion,
    _compute_7_voter_signals,
    _compute_10_voter_signals,
    _slice_atr14,
)
from pulse.application.nexus_stock_pro_service import (
    get_stock_pro_analysis,
)
from pulse.application.nexus_sector_arena_service import (
    _SECTOR_LOCK,
    _SECTOR_CACHE,
    _SECTOR_TTL,
    _resolve_sector_taxonomy,
    _load_explanation_body,
    get_sector_deep_dive,
    get_arena_overview,
    _verify_outbox_producer_wired,
    get_integrity_audit,
)
from pulse.domain.arena import synthesize_orthogonal_ensemble
from pulse.domain.common import db_identity as _db_identity
from pulse.domain.common import dec_or_none as _dec_or_none
from pulse.domain.intelligence.macro_cross_verify import (
    build_ashare_macro_factor_matrix,
    cross_verify_documents,
)
from pulse.domain.intelligence.realtime_adjuster import build_realtime_news_strategy_adjustment
from pulse.domain.intelligence.source_normalizer import evaluate_polling_health

_HUB_LOCK = threading.Lock()
_HUB_CACHE: dict[tuple, tuple[float, dict[str, Any]]] = {}
_HUB_TTL = 90.0

# ---------------------------------------------------------------------------------------------------------
# 3. Hub Overview: Orthogonal Recommendations + Rapidly Rising Sectors + Macro & Realtime RAPTOR Views
# ---------------------------------------------------------------------------------------------------------
def get_hub_overview(
    conn: psycopg.Connection,
    *,
    horizon_track: str = "composite",
    limit: int = 20,
    release_id: UUID | None = None,
) -> dict[str, Any]:
    if horizon_track not in ("composite", "short", "swing", "long"):
        horizon_track = "composite"
    now = datetime.now(timezone.utc)
    rel = _resolve_release(conn, release_id)
    wm = _hub_watermark(conn)
    _ev_mt = 0
    _llm_mt = 0
    try:
        _vdir = config.load().lake_root.parent
        _ev_p = _vdir / "evolution_diagnosis_latest.json"
        if _ev_p.exists():
            _ev_mt = _ev_p.stat().st_mtime_ns
        _llm_p = _vdir / "llm_screener_latest.json"
        if _llm_p.exists():
            _llm_mt = _llm_p.stat().st_mtime_ns
    except Exception:
        pass
    ckey = (
        _db_identity(conn),
        str(rel["release_id"]) if rel else None,
        horizon_track,
        int(limit),
        wm,
        _ev_mt,
        _llm_mt,
    )
    now_m = time.monotonic()
    with _HUB_LOCK:
        hit = _HUB_CACHE.get(ckey)
        if hit is not None and now_m - hit[0] <= _HUB_TTL:
            return hit[1]

    h_rows = _load_canonical_source_health(conn, now)
    poll_eval = evaluate_polling_health(h_rows, now=now)
    poll_wire = {
        "total_sources": poll_eval["total_sources"],
        "healthy_count": poll_eval["healthy_count"],
        "degraded_count": poll_eval["degraded_count"],
        "silent_warning_count": poll_eval["silent_warning_count"],
        "host_rate_limit_rps": poll_eval["host_rate_limit_rps"],
        "sources": [
            {
                "source_id": d.source_id,
                "tier": d.authority_tier,
                "runtime_state": d.runtime_state,
                "freshness_state": d.freshness_state,
                "last_success_at": contracts.utc_z(d.last_success_at),
                "fallback_group": d.fallback_group,
            }
            for d in poll_eval["diagnostics"][:20]
        ],
    }

    if rel is None:
        voter_weights, arena_weight_source = _load_arena_voter_weights(conn, horizon_track)
        return contracts.to_wire({
            "release_id": None,
            "decision_as_of": None,
            "horizon_track": horizon_track,
            "normalization_rule": "All-Voter Weight Normalization (unpicked=0, validated-voter gate active)",
            "arena_weight_source": arena_weight_source,
            "market_regime": {
                "code": "awaiting_release",
                "label": "等待首次分析发布",
                "curve_gate_active": False,
                "recommended_exposure_pct": "0%",
                "summary": "当前数据库尚无已发布的分析快照；运行 analysis daily 后自动生成全量推荐榜与升温备选池。",
            },
            "macro_factor_matrix": build_ashare_macro_factor_matrix(),
            "source_polling_status": poll_wire,
            "cross_verified_flashes": [],
            "active_realtime_adjustments": [],
            "picks": [],
            "rapid_rising_sectors": [],
            "candidate_watch_pool": [],
        })

    rid: UUID = rel["release_id"]
    as_of: datetime = rel["decision_as_of"]

    # Real Market Regime + FOMC + ETF + Funding + Guba counts
    regime_info = _detect_real_market_regime(conn, as_of)
    voter_weights, arena_weight_source = _load_arena_voter_weights(
        conn,
        horizon_track,
        market_regime_code=regime_info["code"],
        curve_gate_active=bool(regime_info["curve_gate_active"]),
    )
    intel_cutoff = max(as_of, now) if release_id is None else as_of
    fomc_active = _check_fomc_window(conn, intel_cutoff)

    # Cross-verify recent multi-source documents (merge DB clusters + doc_revisions)
    db_flash_rows = conn.execute(
        "SELECT cluster_id, fingerprint_hash, headline, highest_tier, verification_state,"
        " corroboration_count, confidence_score, polarity, sources_json, instrument_ids_json,"
        " sector_nodes_json, first_published_at, available_at"
        " FROM intelligence.cross_source_cluster"
        " WHERE available_at <= %s ORDER BY available_at DESC LIMIT 40",
        (intel_cutoff,),
    ).fetchall()
    docs = _load_recent_docs(conn, intel_cutoff, limit=80)
    doc_flashes = cross_verify_documents(docs, as_of=intel_cutoff)

    flashes: list[dict[str, Any]] = []
    seen_fp: set[str] = set()
    for c in db_flash_rows:
        seen_fp.add(str(c["fingerprint_hash"]))
        flashes.append({
            "cluster_id": c["cluster_id"],
            "headline": c["headline"],
            "verification_state": c["verification_state"],
            "corroboration_count": int(c["corroboration_count"]),
            "confidence_score": f"{float(c['confidence_score']):.2f}",
            "sources": list(c["sources_json"] or []),
            "polarity": c["polarity"],
            "affected_sectors": list(c["sector_nodes_json"] or []),
            "instrument_ids": list(c["instrument_ids_json"] or []),
            "published_at": contracts.utc_z(c["first_published_at"] or c["available_at"]),
        })
    for cl in doc_flashes:
        if cl["fingerprint_hash"] not in seen_fp:
            seen_fp.add(cl["fingerprint_hash"])
            flashes.append({
                "cluster_id": cl["cluster_id"],
                "headline": cl["headline"],
                "verification_state": cl["verification_state"],
                "corroboration_count": cl["corroboration_count"],
                "confidence_score": cl["confidence_score"],
                "sources": cl["sources"],
                "polarity": cl["polarity"],
                "affected_sectors": cl["affected_sectors"],
                "instrument_ids": cl["instrument_ids"],
                "published_at": cl["published_at"],
            })

    # Load active realtime RAPTOR adjustments (last 10 visible up to intel_cutoff)
    rt_rows = conn.execute(
        "SELECT adjustment_id, target_scope, target_key, tilt_bps, action_directive, llm_model_used, llm_summary, available_at"
        " FROM intelligence.realtime_signal_adjustment"
        " WHERE available_at <= %s ORDER BY available_at DESC LIMIT 10",
        (intel_cutoff,),
    ).fetchall()
    active_realtime_adjustments = [
        {
            "adjustment_id": r["adjustment_id"],
            "target_scope": r["target_scope"],
            "target_key": r["target_key"],
            "tilt_bps": f"{float(r['tilt_bps']):.1f}",
            "action_directive": r["action_directive"],
            "llm_model_used": r["llm_model_used"],
            "summary": str(r["llm_summary"] or f"{r['action_directive']} ({float(r['tilt_bps']):+.1f}bps)"),
            "available_at": contracts.utc_z(r["available_at"]),
        }
        for r in rt_rows
    ]

    # Load universe slices & run ALL 10 orthogonal quantitative voters
    slices, info_map, baseline_pct = _load_universe_slices(conn, rid, as_of, max_stocks=260)
    slice_by_id = {s.instrument_id: s for s in slices}
    voter_signals = _compute_7_voter_signals(slices, baseline_pct, market_regime_code=regime_info["code"])

    # Map active_realtime_adjustments + controlled gpt-6-luna qualitative verdicts -> bounded BL views per instrument_id
    raptor_views: dict[str, float] = {}
    sym_to_iid = {inf["symbol"]: iid_s for iid_s, inf in info_map.items()}
    for r in rt_rows:
        view_val = max(-1.0, min(1.0, float(r["tilt_bps"]) / 150.0))
        scope = r["target_scope"]
        key = str(r["target_key"])
        if scope == "instrument":
            tgt_iid = key if key in slice_by_id else sym_to_iid.get(key)
            if tgt_iid:
                raptor_views[tgt_iid] = max(-1.0, min(1.0, raptor_views.get(tgt_iid, 0.0) + view_val))
        elif scope == "sector":
            for iid_s, inf in info_map.items():
                if inf.get("sector_node") == key:
                    raptor_views[iid_s] = max(-1.0, min(1.0, raptor_views.get(iid_s, 0.0) + 0.6 * view_val))

    llm_verdicts_by_sym: dict[str, dict[str, Any]] = {}
    try:
        from pulse.application import llm_screener_service as LLMS

        llm_verdicts_by_sym = LLMS.get_llm_verdict_by_symbol(config.load().lake_root)
        _llm_bl_map = {"strong_buy": 0.85, "buy": 0.40, "neutral": 0.0, "caution": -0.55, "avoid": -1.00}
        for sym, ev in llm_verdicts_by_sym.items():
            tgt_iid = sym_to_iid.get(sym)
            if tgt_iid and tgt_iid in slice_by_id:
                v_delta = -1.0 if ev.get("risk_veto") else _llm_bl_map.get(str(ev.get("verdict") or "neutral"), 0.0)
                if v_delta != 0.0:
                    raptor_views[tgt_iid] = max(-1.0, min(1.0, raptor_views.get(tgt_iid, 0.0) + v_delta))
    except Exception:
        llm_verdicts_by_sym = {}

    validated = set(voter_signals.keys())
    ens_scores, supporters, n_voters = synthesize_orthogonal_ensemble(
        voter_signals,
        voter_weights,
        validated_voters=validated,
        raptor_views=raptor_views or None,
    )

    horizon_labels = {
        "composite": "5~15交易日（多周期多战法共振）",
        "short": "3~5交易日（短线独立收益优选）",
        "swing": "10~20交易日（波段独立收益优选）",
        "long": "20~60交易日（长线独立收益优选）",
    }
    track_cn_tag = {
        "composite": "综合优选",
        "short": "短线",
        "swing": "波段",
        "long": "长线",
    }.get(horizon_track, "综合优选")

    sorted_picks = sorted(ens_scores.items(), key=lambda kv: (-kv[1], kv[0]))[: max(1, min(limit, 50))]
    picks_wire: list[dict[str, Any]] = []
    for rk, (iid_s, sc) in enumerate(sorted_picks, start=1):
        inf = info_map.get(iid_s, {"symbol": iid_s[:8], "display_name": iid_s[:8], "sector_node": None, "is_risk_warning": False})
        sl = slice_by_id.get(iid_s)
        if sl and len(sl.closes) >= 2:
            c_last = sl.closes[-1]
            ret5 = (sl.closes[-1] / sl.closes[-6] - 1.0) if len(sl.closes) >= 6 and sl.closes[-6] > 0 else 0.0
            atr_p = _slice_atr14(sl) or (c_last * 0.025)
            e_lo = f"{max(0.01, c_last - 0.5 * atr_p):.2f}"
            e_hi = f"{c_last + 0.15 * atr_p:.2f}"
            stop = f"{max(0.01, c_last - 1.8 * atr_p):.2f}"
            tp = f"{c_last + 2.5 * atr_p:.2f}"
            avg_v = sum(sl.volumes[-5:]) / max(1, len(sl.volumes[-5:]))
            role = _classify_sector_role(rk, ret5, avg_v, avg_v)
        else:
            e_lo = e_hi = stop = tp = None
            role = "member"

        sup_all = supporters.get(iid_s, [])
        # Genuine high-conviction consensus: voters ranking this stock in top 35% (>= 65分)
        strong_sup = [v for v in sup_all if voter_signals.get(v, {}).get(iid_s, 0.0) >= 0.65]
        sup = strong_sup if strong_sup else sup_all[:3]
        sup_cn_names = [_VOTER_DISPLAY_NAMES.get(v, v) for v in sup]

        tags = [track_cn_tag, f"{len(sup)}/{n_voters}战法看好"]
        if inf.get("sector_node"):
            tags.append(str(inf["sector_node"]))
        if sl and sl.lhasa_flag:
            tags.append("拉萨散户拥挤")
        r_flags = ["风险警示股"] if inf.get("is_risk_warning") else []
        if sl and sl.one_day_raider_flag:
            r_flags.append("一日游席位预警")

        llm_ev = llm_verdicts_by_sym.get(str(inf["symbol"]))
        if llm_ev:
            if llm_ev.get("risk_veto") or llm_ev.get("verdict") in ("avoid", "caution"):
                r_flags.append("大模型排雷警示")
            elif llm_ev.get("verdict") in ("strong_buy", "buy"):
                tags.append("大模型看好")

        cat_sum = f"由 {'、'.join(sup_cn_names[:2])} 等 {len(sup)}/{n_voters} 套战法同时给出高分（按{track_cn_tag}独立真实收益分权合成）"
        if llm_ev and llm_ev.get("catalyst_thesis"):
            cat_sum = f"{cat_sum}；大模型复核：{llm_ev['catalyst_thesis'][:60]}"

        picks_wire.append({
            "rank": rk,
            "instrument_id": iid_s,
            "symbol": inf["symbol"],
            "display_name": inf["display_name"],
            "sector_node": inf.get("sector_node"),
            "sector_role": role,
            "ensemble_score": f"{sc * 100.0:.2f}",
            "voter_support_count": len(sup),
            "total_active_voters": n_voters,
            "entry_low": e_lo,
            "entry_high": e_hi,
            "stop_loss": stop,
            "target_price": tp,
            "holding_horizon": horizon_labels[horizon_track],
            "tags": tags,
            "supporting_strategies": sup_cn_names[:4],
            "risk_flags": r_flags,
            "catalyst_summary": cat_sum,
        })

    # Rapidly Rising Sectors & Candidate Watch Pool
    rising_rows = conn.execute(
        "SELECT e.taxonomy_id, e.node_id, e.rank, e.score, e.member_count, e.explanation_ref"
        " FROM decision.sector_rank_entry e JOIN decision.ranking_run r USING (ranking_id)"
        " WHERE r.release_id=%s AND e.rank_kind='sector_rising_rank' ORDER BY e.rank ASC LIMIT 8",
        (rid,),
    ).fetchall()
    pool_rows = conn.execute(
        "SELECT DISTINCT ON (instrument_id) instrument_id, taxonomy_id, node_id, current_state, trigger_code, trigger_payload"
        " FROM decision.candidate_pool_event WHERE release_id=%s ORDER BY instrument_id, event_sequence DESC",
        (rid,),
    ).fetchall()

    pool_by_node: dict[str, list[dict[str, Any]]] = {}
    watch_pool_wire: list[dict[str, Any]] = []
    for pr in pool_rows:
        p_iid = str(pr["instrument_id"])
        p_inf = info_map.get(p_iid) or _load_instrument_info(conn, pr["instrument_id"]) or {"symbol": p_iid[:8], "display_name": p_iid[:8]}
        t_pay = pr["trigger_payload"] or {}
        sc_val = str(t_pay.get("score")) if t_pay.get("score") is not None else None
        cand_obj = {
            "instrument_id": p_iid,
            "symbol": p_inf["symbol"],
            "display_name": p_inf["display_name"],
            "role": "pioneer" if pr["current_state"] == "actionable" else "catchup",
            "pool_state": pr["current_state"],
            "score": sc_val,
        }
        pool_by_node.setdefault(pr["node_id"], []).append(cand_obj)
        watch_pool_wire.append({
            "instrument_id": p_iid,
            "symbol": p_inf["symbol"],
            "display_name": p_inf["display_name"],
            "sector_node": pr["node_id"],
            "pool_state": pr["current_state"],
            "trigger_code": pr["trigger_code"],
            "entry_hint": "已通过升温驻留与交易计划校验，可进入工作台执行低吸" if pr["current_state"] == "actionable" else "板块火速晋升早期锁定，纳入重点观察备选池",
        })

    heating_cards: list[dict[str, Any]] = []
    for rr in rising_rows:
        nid = rr["node_id"]
        sc_f = float(rr["score"])
        vel = "rapid_promotion" if rr["rank"] <= 3 else ("steady_warming" if sc_f > 0 else "observing")
        heating_cards.append({
            "rank": int(rr["rank"]),
            "taxonomy_id": rr["taxonomy_id"],
            "node_id": nid,
            "surge_score": f"{sc_f:.3f}",
            "velocity_label": vel,
            "member_count": int(rr["member_count"]),
            "present_components": ["relative_strength_change", "turnover_acceleration", "breadth", "leader_confirmation"],
            "missing_components": ["news_novelty", "community_growth", "fund_proxy"] if not flashes else [],
            "watch_candidates": pool_by_node.get(nid, [])[:4],
        })

    lhb_cnt = conn.execute("SELECT count(*) AS n FROM intelligence.seat_report WHERE available_at <= %s", (as_of,)).fetchone()["n"]
    guba_cnt = conn.execute(
        "SELECT count(*) AS n FROM intelligence.community_observation WHERE available_at BETWEEN %s AND %s",
        (as_of - timedelta(days=7), as_of),
    ).fetchone()["n"]
    ff_sum_row = conn.execute(
        "WITH latest AS ("
        "   SELECT DISTINCT ON (instrument_id) instrument_id, canonical_value, observation_window_end::date AS w_d"
        "   FROM intelligence.funding_observation"
        "   WHERE metric_name='main_net_inflow' AND available_at <= %s AND observation_window_end >= %s"
        "   ORDER BY instrument_id, observation_window_end DESC, revision DESC"
        ")"
        " SELECT SUM(canonical_value)::float8 AS net_cny, COUNT(*) AS cnt FROM latest",
        (as_of, as_of - timedelta(days=7)),
    ).fetchone()
    ff_net_cny = float(ff_sum_row["net_cny"]) if (ff_sum_row and ff_sum_row["cnt"] and ff_sum_row["net_cny"] is not None) else None

    out = contracts.to_wire({
        "release_id": str(rid),
        "decision_as_of": contracts.utc_z(as_of),
        "horizon_track": horizon_track,
        "normalization_rule": "All-Voter Weight Normalization: sum(w_v * pct_v) / sum_{all active voters}(w_v); unpicked=0",
        "arena_weight_source": arena_weight_source,
        "market_regime": {
            "code": regime_info["code"],
            "label": regime_info["label"],
            "curve_gate_active": regime_info["curve_gate_active"],
            "recommended_exposure_pct": regime_info["recommended_exposure_pct"],
            "summary": regime_info["summary"],
        },
        "macro_factor_matrix": build_ashare_macro_factor_matrix(
            market_regime_code=regime_info["code"],
            regime_label=regime_info["label"],
            breadth_ma20_pct=regime_info["breadth_ma20_pct"],
            limit_up_count=regime_info["limit_up_count"],
            amount_ratio=regime_info["amount_ratio"],
            etf_surge_active=regime_info["etf_surge_active"],
            fomc_window_active=fomc_active,
            verified_cluster_count=len(flashes),
            lhb_seat_rows_count=int(lhb_cnt),
            guba_post_count=int(guba_cnt) if guba_cnt and int(guba_cnt) > 0 else None,
            fund_flow_net_cny=ff_net_cny,
        ),
        "source_polling_status": poll_wire,
        "cross_verified_flashes": [
            {
                "cluster_id": c["cluster_id"],
                "headline": c["headline"],
                "verification_state": c["verification_state"],
                "corroboration_count": c["corroboration_count"],
                "confidence_score": c["confidence_score"],
                "sources": c["sources"],
                "polarity": c["polarity"],
                "affected_sectors": c["affected_sectors"],
                "published_at": c["published_at"],
            }
            for c in flashes[:10]
        ],
        "active_realtime_adjustments": active_realtime_adjustments,
        "picks": picks_wire,
        "rapid_rising_sectors": heating_cards,
        "candidate_watch_pool": watch_pool_wire[:20],
    })
    with _HUB_LOCK:
        if len(_HUB_CACHE) > 24:
            _HUB_CACHE.clear()
        _HUB_CACHE[ckey] = (now_m, out)
    return out
