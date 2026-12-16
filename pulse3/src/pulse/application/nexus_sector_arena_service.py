"""Nexus Sector Deep-Dive, Swiss-Glicko2 Arena Overview & System Integrity Audit.

Extracted from ``nexus_service``; depends only on ``nexus_data_loaders`` and ``nexus_regime_service``.
"""
from __future__ import annotations

import importlib
import json
import math
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import polars as pl
import psycopg

from pulse import config, contracts
from pulse.adapters.lake import LakeStore
from pulse.application import bindings as B
from pulse.application.nexus_data_loaders import (
    DEFAULT_SEASON_ID,
    _OUTBOX_PRODUCER_SPECS,
    _SURGE_COMPONENT_LABELS,
    _build_slices_for_instruments,
    _classify_sector_role,
    _fmt_dec,
    _lake_parquet_paths,
    _load_instrument_info,
    _load_recent_docs,
    _resolve_release,
)
from pulse.application.nexus_regime_service import (
    _compute_7_voter_signals,
    _detect_real_market_regime,
    _load_arena_voter_weights,
    _slice_atr14,
)
from pulse.domain.arena import (
    build_full_taxonomy_catalog,
    paper_specs_wire,
    run_swiss_glicko_season,
    synthesize_orthogonal_ensemble,
)
from pulse.domain.benchmark import DEFAULT_STANDARD, audit_entrypoints
from pulse.domain.common import db_identity as _db_identity
from pulse.domain.common import dec_or_none as _dec_or_none
from pulse.domain.intelligence.macro_cross_verify import cross_verify_documents
from pulse.domain.intelligence.source_normalizer import CANONICAL_MATRIX

_SECTOR_LOCK = threading.Lock()
_SECTOR_CACHE: dict[tuple, tuple[float, dict[str, Any]]] = {}
_SECTOR_TTL = 120.0

# ---------------------------------------------------------------------------------------------------------
# 4. Sector Deep Dive: Real Auto-Resolved Taxonomy, Real Ensemble Ranking & Real Surge Breakdown
# ---------------------------------------------------------------------------------------------------------
def _resolve_sector_taxonomy(
    conn: psycopg.Connection,
    *,
    release_id: UUID,
    node_id: str,
    requested_taxonomy: str | None,
    as_of: datetime,
) -> tuple[str, str, str]:
    """Return ``(resolved_taxonomy_id, resolved_node_id, node_display_name)``."""
    tax_candidates: list[str] = []
    if requested_taxonomy:
        tax_candidates.append(requested_taxonomy)

    # Check if requested taxonomy matches node_id directly
    if requested_taxonomy:
        has_run = conn.execute(
            "SELECT 1 FROM decision.ranking_run WHERE release_id=%s AND taxonomy_id=%s AND node_id=%s LIMIT 1",
            (release_id, requested_taxonomy, node_id),
        ).fetchone()
        has_tag = conn.execute(
            "SELECT 1 FROM core.instrument_tag WHERE taxonomy_id=%s AND node_id=%s AND available_at <= %s LIMIT 1",
            (requested_taxonomy, node_id, as_of),
        ).fetchone()
        if has_run or has_tag:
            tn = conn.execute(
                "SELECT display_name FROM core.taxonomy_node WHERE taxonomy_id=%s AND node_id=%s ORDER BY taxonomy_version DESC LIMIT 1",
                (requested_taxonomy, node_id),
            ).fetchone()
            return requested_taxonomy, node_id, (tn["display_name"] if tn else node_id)

    # Auto-detect real taxonomy in DB for this release / node_id
    run_tax = conn.execute(
        "SELECT taxonomy_id FROM decision.ranking_run"
        " WHERE release_id=%s AND node_id=%s AND taxonomy_id IS NOT NULL LIMIT 1",
        (release_id, node_id),
    ).fetchone()
    if run_tax:
        tax = run_tax["taxonomy_id"]
        tn = conn.execute(
            "SELECT display_name FROM core.taxonomy_node WHERE taxonomy_id=%s AND node_id=%s ORDER BY taxonomy_version DESC LIMIT 1",
            (tax, node_id),
        ).fetchone()
        return tax, node_id, (tn["display_name"] if tn else node_id)

    sec_tax = conn.execute(
        "SELECT e.taxonomy_id FROM decision.sector_rank_entry e JOIN decision.ranking_run r USING (ranking_id)"
        " WHERE r.release_id=%s AND e.node_id=%s LIMIT 1",
        (release_id, node_id),
    ).fetchone()
    if sec_tax:
        tax = sec_tax["taxonomy_id"]
        tn = conn.execute(
            "SELECT display_name FROM core.taxonomy_node WHERE taxonomy_id=%s AND node_id=%s ORDER BY taxonomy_version DESC LIMIT 1",
            (tax, node_id),
        ).fetchone()
        return tax, node_id, (tn["display_name"] if tn else node_id)

    tag_tax = conn.execute(
        "SELECT taxonomy_id FROM core.instrument_tag WHERE node_id=%s AND available_at <= %s"
        " ORDER BY available_at DESC LIMIT 1",
        (node_id, as_of),
    ).fetchone()
    if tag_tax:
        tax = tag_tax["taxonomy_id"]
        tn = conn.execute(
            "SELECT display_name FROM core.taxonomy_node WHERE taxonomy_id=%s AND node_id=%s ORDER BY taxonomy_version DESC LIMIT 1",
            (tax, node_id),
        ).fetchone()
        return tax, node_id, (tn["display_name"] if tn else node_id)

    # Try matching node_id by display_name inside core.taxonomy_node (e.g. "半导体" -> real node_id)
    by_name = conn.execute(
        "SELECT taxonomy_id, node_id, display_name FROM core.taxonomy_node"
        " WHERE display_name=%s OR node_id=%s ORDER BY CASE WHEN taxonomy_id=%s THEN 0 ELSE 1 END, taxonomy_version DESC LIMIT 1",
        (node_id, node_id, B.TAXONOMY_ID),
    ).fetchone()
    if by_name:
        return by_name["taxonomy_id"], by_name["node_id"], by_name["display_name"]

    fallback_tax = requested_taxonomy or B.TAXONOMY_ID
    any_run = conn.execute(
        "SELECT taxonomy_id FROM decision.ranking_run WHERE release_id=%s AND taxonomy_id IS NOT NULL LIMIT 1",
        (release_id,),
    ).fetchone()
    return (any_run["taxonomy_id"] if any_run else fallback_tax), node_id, node_id


def _load_explanation_body(conn: psycopg.Connection, release_id: UUID, explanation_ref: str | None) -> dict[str, Any] | None:
    if not explanation_ref:
        return None
    comp = conn.execute(
        "SELECT snapshot_id FROM decision.release_component"
        " WHERE release_id=%s AND component_key='explanations' AND component_state='READY' LIMIT 1",
        (release_id,),
    ).fetchone()
    if not comp or not comp["snapshot_id"]:
        return None
    man = conn.execute(
        "SELECT content_hash FROM market.dataset_manifest WHERE snapshot_id=%s AND manifest_state='READY' LIMIT 1",
        (comp["snapshot_id"],),
    ).fetchone()
    if not man:
        return None
    try:
        paths = _lake_parquet_paths(man["content_hash"])
        if not paths:
            return None
        df = pl.scan_parquet(paths).filter(pl.col("ref") == explanation_ref).collect()
        if df.height == 0:
            return None
        raw_body = df["body"][0]
        return json.loads(raw_body) if isinstance(raw_body, str) else raw_body
    except Exception:
        return None


def get_sector_deep_dive(
    conn: psycopg.Connection,
    *,
    node_id: str,
    taxonomy_id: str | None = None,
    horizon_id: str = "5td",
    release_id: UUID | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    rel = _resolve_release(conn, release_id)
    if rel is None:
        return None, None
    rid: UUID = rel["release_id"]
    as_of: datetime = rel["decision_as_of"]

    eff_tax, eff_node_id, node_display = _resolve_sector_taxonomy(
        conn, release_id=rid, node_id=node_id, requested_taxonomy=taxonomy_id, as_of=as_of
    )
    sec_wm = conn.execute(
        "SELECT (SELECT MAX(recorded_at) FROM intelligence.cross_source_cluster) AS cl_ts,"
        "       (SELECT COUNT(*) FROM intelligence.cross_source_cluster) AS cl_n,"
        "       (SELECT MAX(available_at) FROM intelligence.document_revision) AS doc_ts"
    ).fetchone()
    sec_ckey = (
        _db_identity(conn),
        str(rid),
        eff_tax,
        eff_node_id,
        horizon_id,
        sec_wm["cl_ts"] if sec_wm else None,
        int(sec_wm["cl_n"]) if sec_wm else 0,
        sec_wm["doc_ts"] if sec_wm else None,
    )
    sec_now_m = time.monotonic()
    with _SECTOR_LOCK:
        sec_hit = _SECTOR_CACHE.get(sec_ckey)
        if sec_hit is not None and sec_now_m - sec_hit[0] <= _SECTOR_TTL:
            return sec_hit[1], rel

    rising = conn.execute(
        "SELECT e.rank, e.score, e.explanation_ref FROM decision.sector_rank_entry e JOIN decision.ranking_run r USING (ranking_id)"
        " WHERE r.release_id=%s AND e.node_id=%s AND e.rank_kind='sector_rising_rank'"
        " ORDER BY CASE WHEN e.taxonomy_id=%s THEN 0 ELSE 1 END, e.rank ASC LIMIT 1",
        (rid, eff_node_id, eff_tax),
    ).fetchone()
    is_rising = bool(rising and int(rising["rank"]) <= 5)
    surge_sc = f"{float(rising['score']):.3f}" if rising else None

    # Fetch in-sector ranked entries, then supplement with PIT tagged instruments so synthesis runs on full sector
    sec_entries = conn.execute(
        "SELECT e.instrument_id, e.alpha_rank, e.relative_rank_score, p.plan_payload"
        " FROM decision.ranking_run r"
        " JOIN decision.ranking_entry e USING (ranking_id)"
        " LEFT JOIN decision.trade_plan p ON p.plan_id=e.plan_id AND p.plan_version=e.plan_version"
        " WHERE r.release_id=%s AND r.ranking_scope='sector' AND r.node_id=%s AND r.horizon_id=%s"
        " ORDER BY e.alpha_rank ASC LIMIT 40",
        (rid, eff_node_id, horizon_id),
    ).fetchall()
    if not sec_entries:
        sec_entries = conn.execute(
            "SELECT DISTINCT ON (e.instrument_id) e.instrument_id, e.alpha_rank, e.relative_rank_score, p.plan_payload"
            " FROM decision.ranking_run r"
            " JOIN decision.ranking_entry e USING (ranking_id)"
            " JOIN core.instrument_tag t ON t.instrument_id=e.instrument_id AND t.node_id=%s AND t.taxonomy_id=%s"
            " LEFT JOIN decision.trade_plan p ON p.plan_id=e.plan_id AND p.plan_version=e.plan_version"
            " WHERE r.release_id=%s AND r.ranking_scope='market'"
            " ORDER BY e.instrument_id, e.alpha_rank ASC LIMIT 40",
            (eff_node_id, eff_tax, rid),
        ).fetchall()
        sec_entries.sort(key=lambda x: int(x["alpha_rank"]))
    if not sec_entries:
        tagged_rows = conn.execute(
            "SELECT DISTINCT instrument_id FROM core.instrument_tag"
            " WHERE taxonomy_id=%s AND node_id=%s AND available_at <= %s AND (effective_to IS NULL OR effective_to > %s)"
            " LIMIT 40",
            (eff_tax, eff_node_id, as_of, as_of),
        ).fetchall()
        sec_entries = [
            {"instrument_id": tr["instrument_id"], "alpha_rank": idx, "relative_rank_score": None, "plan_payload": None}
            for idx, tr in enumerate(tagged_rows, start=1)
        ]

    uids = [r["instrument_id"] for r in sec_entries]
    slices, info_map = _build_slices_for_instruments(conn, uids, as_of, taxonomy_id=eff_tax, lookback_days=95)
    slice_by_id = {s.instrument_id: s for s in slices}
    plan_by_id = {str(r["instrument_id"]): (r["plan_payload"] or {}) for r in sec_entries}

    # Baseline rank within sector
    n_sec = max(1, len(sec_entries))
    baseline_pct = {
        str(r["instrument_id"]): (n_sec - idx) / n_sec
        for idx, r in enumerate(sorted(sec_entries, key=lambda x: (int(x["alpha_rank"]), str(x["instrument_id"]))))
    }

    regime_info = _detect_real_market_regime(conn, as_of)
    voter_weights, _ = _load_arena_voter_weights(
        conn,
        "composite",
        market_regime_code=regime_info["code"],
        curve_gate_active=bool(regime_info["curve_gate_active"]),
    )
    voter_signals = _compute_7_voter_signals(slices, baseline_pct, market_regime_code=regime_info["code"])
    ens_scores, supporters, n_voters = synthesize_orthogonal_ensemble(
        voter_signals, voter_weights, validated_voters=set(voter_signals.keys())
    )

    # Real 5d return & volume statistics across sector members
    bar_stats: dict[str, tuple[float, float, float, float | None]] = {}
    for iid_s, sl in slice_by_id.items():
        if not sl.closes:
            continue
        c_now = sl.closes[-1]
        r5 = (c_now / sl.closes[-6] - 1.0) if len(sl.closes) >= 6 and sl.closes[-6] > 0 else 0.0
        av = sum(sl.volumes[-5:]) / max(1, len(sl.volumes[-5:]))
        atr_p = _slice_atr14(sl)
        bar_stats[iid_s] = (c_now, r5, av, atr_p)

    vols_sorted = sorted(v[2] for v in bar_stats.values() if v[2] > 0)
    med_vol = vols_sorted[len(vols_sorted) // 2] if vols_sorted else 1.0

    # Rank sector picks by real orthogonal ensemble score DESC (no fake linear decay!)
    ranked_iids = sorted(
        [str(r["instrument_id"]) for r in sec_entries],
        key=lambda iid_s: (-(ens_scores.get(iid_s, 0.0) if ens_scores else baseline_pct.get(iid_s, 0.0)), iid_s),
    )

    top_picks: list[dict[str, Any]] = []
    for idx, iid_s in enumerate(ranked_iids[:12], start=1):
        inf = info_map.get(iid_s) or _load_instrument_info(conn, UUID(iid_s)) or {"symbol": iid_s[:8], "display_name": iid_s[:8], "is_risk_warning": False}
        st = bar_stats.get(iid_s)
        plan_p = plan_by_id.get(iid_s, {})
        zone = plan_p.get("entry_price_zone") or {}
        if st:
            c_now, r5, av, atr_p = st
            atr_eff = atr_p or (c_now * 0.025)
            role = _classify_sector_role(idx, r5, av, med_vol)
            e_lo = zone.get("lower_price_raw") or f"{max(0.01, c_now - 0.5 * atr_eff):.2f}"
            e_hi = zone.get("upper_price_raw") or f"{c_now + 0.15 * atr_eff:.2f}"
            stop = f"{max(0.01, c_now - 1.8 * atr_eff):.2f}"
            tp = f"{c_now + 2.5 * atr_eff:.2f}"
        else:
            role = "member"
            e_lo = zone.get("lower_price_raw")
            e_hi = zone.get("upper_price_raw")
            stop = tp = None

        sc_pct = ens_scores.get(iid_s, baseline_pct.get(iid_s, 0.0)) * 100.0
        sup = supporters.get(iid_s, ["fusion_static40_safe"])
        eff_n_voters = max(n_voters, len(sup), 1)
        role_cn = {
            "leader_1": "板块龙一",
            "leader_2": "板块龙二",
            "core_capacity": "容量中军",
            "pioneer": "异动先锋",
            "catchup": "低位补涨",
            "member": "核心成分",
        }[role]
        sl = slice_by_id.get(iid_s)
        r_flags = ["ST风险警示"] if inf.get("is_risk_warning") else []
        if sl and sl.lhasa_flag:
            r_flags.append("拉萨散户接盘预警")
        if sl and sl.one_day_raider_flag:
            r_flags.append("一日游砸盘席位警示")

        top_picks.append({
            "rank": idx,
            "instrument_id": iid_s,
            "symbol": inf["symbol"],
            "display_name": inf["display_name"],
            "sector_node": eff_node_id,
            "sector_role": role,
            "ensemble_score": f"{sc_pct:.2f}",
            "voter_support_count": len(sup),
            "total_active_voters": eff_n_voters,
            "entry_low": str(e_lo) if e_lo is not None else None,
            "entry_high": str(e_hi) if e_hi is not None else None,
            "stop_loss": stop,
            "target_price": tp,
            "holding_horizon": f"{horizon_id}（板块{role_cn}策略）",
            "tags": [role_cn, node_display],
            "supporting_strategies": sup[:4],
            "risk_flags": r_flags,
            "catalyst_summary": f"{node_display}板块第{idx}顺位（身位：{role_cn}），由 {', '.join(sup[:2])} 等 {len(sup)}/{eff_n_voters} 算子合成",
        })

    # Watch pool members in this sector
    pool_rows = conn.execute(
        "SELECT DISTINCT ON (instrument_id) instrument_id, current_state, trigger_code, plan_id"
        " FROM decision.candidate_pool_event WHERE release_id=%s AND node_id=%s"
        " ORDER BY instrument_id, event_sequence DESC",
        (rid, eff_node_id),
    ).fetchall()
    watch_members = []
    for pr in pool_rows:
        inf = _load_instrument_info(conn, pr["instrument_id"]) or {"symbol": str(pr["instrument_id"])[:8], "display_name": str(pr["instrument_id"])[:8]}
        watch_members.append({
            "instrument_id": str(pr["instrument_id"]),
            "symbol": inf["symbol"],
            "display_name": inf["display_name"],
            "pool_state": pr["current_state"],
            "role": "actionable_leader" if pr["current_state"] == "actionable" else "early_watch",
            "trigger_code": pr["trigger_code"],
            "plan_ready": pr["plan_id"] is not None,
        })

    # Real sector news from cross_source_cluster + document_revision matching node_id or node_display
    intel_cutoff = max(as_of, datetime.now(timezone.utc)) if release_id is None else as_of
    cl_sec = conn.execute(
        "SELECT headline FROM intelligence.cross_source_cluster"
        " WHERE available_at <= %s"
        "   AND (sector_nodes_json ? %s OR sector_nodes_json ? %s OR headline LIKE %s OR headline LIKE %s)"
        " ORDER BY available_at DESC LIMIT 8",
        (intel_cutoff, eff_node_id, node_display, f"%{eff_node_id}%", f"%{node_display}%"),
    ).fetchall()
    sec_news: list[str] = [r["headline"] for r in cl_sec if r["headline"]]
    if len(sec_news) < 6:
        docs = _load_recent_docs(conn, intel_cutoff, limit=60)
        for d in docs:
            t = d["title"]
            if t and t not in sec_news and (
                eff_node_id in t
                or node_display in t
                or eff_node_id in d.get("sector_nodes", [])
                or node_display in d.get("sector_nodes", [])
            ):
                sec_news.append(t)
                if len(sec_news) >= 6:
                    break

    # Real surge_components from release explanations artifact + OHLCV + DB intel/guba/fundflow
    expl_body = _load_explanation_body(conn, rid, rising["explanation_ref"] if rising else None)
    expl_raw: dict[str, Any] = {}
    if isinstance(expl_body, dict):
        expl_raw = expl_body.get("contributions") or expl_body.get("raw") or expl_body.get("components") or {}

    comp_vals: dict[str, float | None] = {k: None for k, _ in _SURGE_COMPONENT_LABELS}
    for k, _ in _SURGE_COMPONENT_LABELS:
        if k in expl_raw and expl_raw[k] is not None:
            try:
                comp_vals[k] = float(expl_raw[k])
            except (TypeError, ValueError):
                pass

    # Compute genuine PIT OHLCV sector sub-metrics if explanation body didn't populate them
    if bar_stats:
        r5_list = [v[1] for v in bar_stats.values()]
        if comp_vals["relative_strength_change"] is None:
            comp_vals["relative_strength_change"] = round(sum(r5_list) / len(r5_list) * 100.0, 2)
        if comp_vals["breadth"] is None:
            comp_vals["breadth"] = round(sum(1 for r in r5_list if r > 0) / len(r5_list) * 100.0, 1)
        if comp_vals["leader_confirmation"] is None:
            comp_vals["leader_confirmation"] = round(max(r5_list) * 100.0, 2)
        if comp_vals["turnover_acceleration"] is None:
            acc_vals: list[float] = []
            for sl in slice_by_id.values():
                if len(sl.volumes) >= 10:
                    v5 = sum(sl.volumes[-5:]) / 5.0
                    v20 = sum(sl.volumes[-20:]) / min(20, len(sl.volumes))
                    if v20 > 0:
                        acc_vals.append(v5 / v20)
            if acc_vals:
                acc_vals.sort()
                comp_vals["turnover_acceleration"] = round(acc_vals[len(acc_vals) // 2], 3)

    if comp_vals["news_novelty"] is None and sec_news:
        comp_vals["news_novelty"] = float(len(sec_news))

    if uids:
        sec_guba_cnt = conn.execute(
            "SELECT count(*) AS n FROM intelligence.community_observation"
            " WHERE available_at BETWEEN %s AND %s AND analysis_payload->>'instrument_id' = ANY(%s)",
            (as_of - timedelta(days=7), as_of, [str(u) for u in uids]),
        ).fetchone()["n"]
        if comp_vals["community_growth"] is None and sec_guba_cnt and int(sec_guba_cnt) > 0:
            comp_vals["community_growth"] = float(sec_guba_cnt)

        sec_ff = conn.execute(
            "WITH latest AS ("
            "   SELECT DISTINCT ON (instrument_id) instrument_id, canonical_value"
            "   FROM intelligence.funding_observation"
            "   WHERE instrument_id = ANY(%s) AND metric_name='main_net_inflow'"
            "     AND available_at <= %s AND observation_window_end >= %s"
            "   ORDER BY instrument_id, observation_window_end DESC, revision DESC"
            ")"
            " SELECT SUM(canonical_value)::float8 AS net_cny, COUNT(*) AS cnt FROM latest",
            (uids, as_of, as_of - timedelta(days=7)),
        ).fetchone()
        if comp_vals["fund_proxy"] is None and sec_ff and sec_ff["cnt"] and sec_ff["net_cny"] is not None:
            comp_vals["fund_proxy"] = round(float(sec_ff["net_cny"]) / 1e8, 3)

    surge_comps = [
        {
            "key": k,
            "label": lbl,
            "value": f"{comp_vals[k]:.3f}" if comp_vals[k] is not None else None,
            "status": "ready" if comp_vals[k] is not None else "missing",
        }
        for k, lbl in _SURGE_COMPONENT_LABELS
    ]

    sec_out = contracts.to_wire({
        "release_id": str(rid),
        "taxonomy_id": eff_tax,
        "node_id": eff_node_id,
        "horizon_id": horizon_id,
        "is_rapidly_rising": is_rising,
        "surge_score": surge_sc,
        "surge_components": surge_comps,
        "top_picks": top_picks,
        "watch_pool_members": watch_members,
        "sector_news": sec_news,
    })
    with _SECTOR_LOCK:
        if len(_SECTOR_CACHE) > 48:
            _SECTOR_CACHE.clear()
        _SECTOR_CACHE[sec_ckey] = (sec_now_m, sec_out)
    return sec_out, rel


# ---------------------------------------------------------------------------------------------------------
# 5. Strategy Taxonomy Router & Swiss-Glicko2 Arena Overview (Read-Only + In-Memory Fallback)
# ---------------------------------------------------------------------------------------------------------
def get_arena_overview(
    conn: psycopg.Connection,
    *,
    layer: str | None = None,
    horizon_bucket: str | None = None,
    paradigm: str | None = None,
    role: str | None = None,
) -> dict[str, Any]:
    season_row = conn.execute(
        "SELECT season_id, rounds_completed, evaluation_basis, sessions_evaluated, pairings_json"
        " FROM research.swiss_arena_season"
        " ORDER BY CASE WHEN season_id=%s THEN 0 ELSE 1 END, evaluated_at DESC LIMIT 1",
        (DEFAULT_SEASON_ID,),
    ).fetchone()

    rows = []
    if season_row:
        rows = conn.execute(
            "SELECT c.*, r.glicko_mu, r.glicko_phi, r.glicko_sigma, r.conservative_score,"
            " r.swiss_wins, r.swiss_draws, r.swiss_losses, r.net_return_pct, r.excess_return_pct,"
            " r.sharpe_ratio, r.max_drawdown_pct, r.nw_t_stat, r.worst_cvar_pct,"
            " r.rre_stability, r.pfs_robustness, r.evaluation_source, r.is_cluster_champion,"
            " r.lifecycle_tier, r.ensemble_weight, r.ram_floor_weight"
            " FROM strategy.taxonomy_catalog c"
            " JOIN research.swiss_arena_rating r ON r.strategy_code=c.strategy_code AND r.season_id=%s"
            " ORDER BY r.conservative_score DESC, c.strategy_code ASC",
            (season_row["season_id"],),
        ).fetchall()

    if not rows:
        # Pure read-only fallback when DB is unseeded (zero writes, safe for pulse_api!)
        cards = build_full_taxonomy_catalog()
        season = run_swiss_glicko_season(cards, rounds=5, season_id=DEFAULT_SEASON_ID)
        all_entries = [
            {
                **st,
                "evaluation_source": "in_memory_prior_unseeded",
            }
            for st in season["strategies"]
        ]
        eff_season_id = season["season_id"]
        eff_basis = "in_memory_prior_unseeded"
        eff_sessions = int(season["sessions_evaluated"])
        eff_rounds = int(season["rounds_completed"])
        recent_pairings = season["recent_pairings"]
    else:
        all_entries = [
            {
                "strategy_code": r["strategy_code"],
                "display_name": r["display_name"],
                "layer": r["layer"],
                "horizon_bucket": r["horizon_bucket"],
                "paradigm": r["paradigm"],
                "regime_fit": list(r["regime_fit_json"] or []),
                "portfolio_role": r["portfolio_role"],
                "cluster_id": r["cluster_id"],
                "is_cluster_champion": bool(r["is_cluster_champion"]),
                "glicko_mu": _fmt_dec(r["glicko_mu"], 2) or "1500.00",
                "glicko_phi": _fmt_dec(r["glicko_phi"], 2) or "80.00",
                "glicko_sigma": _fmt_dec(r.get("glicko_sigma"), 5) or "0.06000",
                "conservative_score": _fmt_dec(r["conservative_score"], 2) or "1340.00",
                "swiss_wins": int(r.get("swiss_wins") or 0),
                "swiss_draws": int(r.get("swiss_draws") or 0),
                "swiss_losses": int(r.get("swiss_losses") or 0),
                "net_return_pct": _fmt_dec(r.get("net_return_pct"), 4),
                "excess_return_pct": _fmt_dec(r.get("excess_return_pct"), 4),
                "sharpe_ratio": _fmt_dec(r.get("sharpe_ratio"), 4),
                "max_drawdown_pct": _fmt_dec(r.get("max_drawdown_pct"), 4),
                "nw_t_stat": _fmt_dec(r.get("nw_t_stat"), 4),
                "worst_cvar_pct": _fmt_dec(r.get("worst_cvar_pct"), 4),
                "rre_stability": _fmt_dec(r.get("rre_stability"), 3),
                "pfs_robustness": _fmt_dec(r.get("pfs_robustness"), 3),
                "evaluation_source": str(r.get("evaluation_source") or "ledger_calibrated_prior"),
                "lifecycle_tier": r["lifecycle_tier"],
                "ensemble_weight": _fmt_dec(r["ensemble_weight"], 4) or "0.0000",
                "ram_floor_weight": _fmt_dec(r.get("ram_floor_weight"), 4) or "0.0000",
                "paper_citation": r["paper_citation"],
                "summary": r["summary"],
            }
            for r in rows
        ]
        eff_season_id = season_row["season_id"]
        eff_basis = str(season_row.get("evaluation_basis") or "empirical_backtest_gips_v1")
        eff_sessions = int(season_row.get("sessions_evaluated") or 0)
        eff_rounds = int(season_row["rounds_completed"])
        recent_pairings = list(season_row["pairings_json"] or [])

    all_clusters = {r["cluster_id"] for r in all_entries}
    filtered = [
        r
        for r in all_entries
        if (not layer or r["layer"] == layer)
        and (not horizon_bucket or r["horizon_bucket"] == horizon_bucket)
        and (not paradigm or r["paradigm"] == paradigm)
        and (not role or r["portfolio_role"] == role)
    ]

    disc_rows = conn.execute(
        "SELECT candidate_id, parent_code, dag_depth, display_name, max_corr_existing,"
        " rre_stability, pfs_robustness, net_sharpe, nw_t_stat, gate_verdict"
        " FROM research.strategy_discovery_candidate"
        " ORDER BY CASE WHEN gate_verdict='admitted_shadow' THEN 0 ELSE 1 END, net_sharpe DESC NULLS LAST, candidate_id ASC LIMIT 30"
    ).fetchall()
    discovered_candidates = [
        {
            "candidate_id": d["candidate_id"],
            "parent_code": d["parent_code"],
            "dag_depth": int(d["dag_depth"]),
            "display_name": d["display_name"],
            "max_corr_existing": _fmt_dec(d["max_corr_existing"], 4),
            "rre_stability": _fmt_dec(d["rre_stability"], 4),
            "pfs_robustness": _fmt_dec(d["pfs_robustness"], 4),
            "net_sharpe": _fmt_dec(d["net_sharpe"], 4),
            "nw_t_stat": _fmt_dec(d["nw_t_stat"], 4),
            "gate_verdict": d["gate_verdict"],
        }
        for d in disc_rows
    ]

    return contracts.to_wire({
        "benchmark_standard": DEFAULT_STANDARD.wire_spec(),
        "season_id": eff_season_id,
        "evaluation_basis": eff_basis,
        "sessions_evaluated": eff_sessions,
        "rounds_completed": eff_rounds,
        "total_strategies": len(filtered),
        "orthogonal_clusters": len(all_clusters),
        "taxonomy_facets": {
            "layers": ["stock_selection", "sector_rotation", "regime_timing", "intraday_execution"],
            "horizons": ["intraday_t0", "ultra_short_1_3d", "short_5d", "swing_10_20d", "position_60d"],
            "paradigms": [
                "top_paper_2026", "multi_factor_fusion", "classic_factor",
                "technical_pattern", "sentiment_microstructure", "hot_money_seat",
                "grid_intraday_t", "rl_distributional", "llm_hybrid",
            ],
            "roles": ["core_alpha", "defensive_shield", "risk_veto", "cost_reducer", "exploratory_shadow"],
        },
        "strategies": filtered,
        "recent_pairings": recent_pairings,
        "top_papers_2026": paper_specs_wire(),
        "discovered_candidates": discovered_candidates,
    })


# ---------------------------------------------------------------------------------------------------------
# 6. Cross-Module Integrity, Dynamic Producer Verification & Database Health Audit
# ---------------------------------------------------------------------------------------------------------
def _verify_outbox_producer_wired(mod_path: str, symbol: str, method: str | None) -> bool:
    try:
        mod = importlib.import_module(mod_path)
        obj = getattr(mod, symbol, None)
        if obj is None:
            return False
        return hasattr(obj, method) if method else callable(obj)
    except Exception:
        return False


def get_integrity_audit(conn: psycopg.Connection) -> dict[str, Any]:
    outbox_stats = {
        r["event_type"]: (int(r["n"]), r["last_at"])
        for r in conn.execute(
            "SELECT event_type, count(*) AS n, max(recorded_at) AS last_at FROM ops.outbox GROUP BY event_type"
        ).fetchall()
    }
    channels = []
    for ev_type, mod_path, sym, method in _OUTBOX_PRODUCER_SPECS:
        cnt, last_at = outbox_stats.get(ev_type, (0, None))
        channels.append({
            "event_type": ev_type,
            "producer_wired": _verify_outbox_producer_wired(mod_path, sym, method),
            "total_emitted": cnt,
            "last_emitted_at": contracts.utc_z(last_at),
        })

    req_tables = (
        "ingest.source_field_mapping",
        "intelligence.cross_source_cluster",
        "intelligence.realtime_signal_adjustment",
        "intelligence.session_sentiment_pulse",
        "intelligence.seat_battle_profile",
        "strategy.taxonomy_catalog",
        "research.swiss_arena_season",
        "research.swiss_arena_rating",
        "research.strategy_discovery_candidate",
        "decision.stock_workbench_cache",
    )
    tbl_chk = conn.execute(
        "SELECT COUNT(*) AS n FROM unnest(%s::text[]) AS t(name) WHERE to_regclass(t.name) IS NOT NULL",
        (list(req_tables),),
    ).fetchone()["n"]
    tables_ready = int(tbl_chk) == len(req_tables)

    wb_cnt = conn.execute("SELECT count(*) AS n FROM decision.stock_workbench_cache").fetchone()["n"]
    cl_cnt = conn.execute("SELECT count(*) AS n FROM intelligence.cross_source_cluster").fetchone()["n"]
    rt_cnt = conn.execute("SELECT count(*) AS n FROM intelligence.realtime_signal_adjustment").fetchone()["n"]
    ar_cnt = conn.execute("SELECT count(*) AS n FROM research.swiss_arena_rating").fetchone()["n"]
    dc_cnt = conn.execute("SELECT count(*) AS n FROM research.strategy_discovery_candidate").fetchone()["n"]
    idx_cnt = conn.execute(
        "SELECT count(*) AS n FROM pg_indexes WHERE indexname IN"
        " ('community_obs_avail_idx','community_obs_payload_gin','ext_artifact_contract_idx',"
        "  'ranking_run_release_scope_idx','bar_proj_snapshot_inst_idx')"
    ).fetchone()["n"]

    norm_rows = [
        {
            "source_id": m.source_id,
            "domain": m.domain_kind,
            "raw_fields": ", ".join(m.raw_fields),
            "canonical_fields": ", ".join(m.canonical_fields),
            "missing_value_policy": m.missing_policy,
            "unit_guard": m.unit_guard_policy,
        }
        for m in CANONICAL_MATRIX
    ]

    ep_audit = audit_entrypoints()
    all_producers_ok = all(c["producer_wired"] for c in channels)
    overall = (
        "healthy"
        if tables_ready and int(idx_cnt) >= 5 and int(ar_cnt) >= 60 and all_producers_ok
        else ("degraded" if not tables_ready else "warnings_present")
    )

    return contracts.to_wire({
        "audit_version": "nexus-integrity-2.0.0",
        "overall_status": overall,
        "benchmark_standard": DEFAULT_STANDARD.wire_spec(),
        "entrypoint_accounting_parity": ep_audit,
        "source_normalization_matrix": norm_rows,
        "outbox_event_channels": channels,
        "database_health": {
            "nexus_tables_ready": tables_ready,
            "workbench_cache_rows": int(wb_cnt),
            "cross_verified_clusters": int(cl_cnt),
            "realtime_adjustments_rows": int(rt_cnt),
            "arena_ratings_rows": int(ar_cnt),
            "discovered_candidates_rows": int(dc_cnt),
            "performance_indexes_ready": int(idx_cnt) >= 5,
        },
    })
