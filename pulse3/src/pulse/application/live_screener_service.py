"""Real-time full-market stock-picking service, quant contagion radar & SSE watermark feed.

Modular structure:
* ``live_market_board``: cached 60s/20s quote snapshots, ext quotes, ETF hardware pulse, live quote records,
  CFFEX futures basis, and live intraday regime overlay.
* ``live_screener_service`` (this module): real-time multi-track screener, quant leader-companion radar,
  lightweight DB SSE watermarks, and full backward-compatible facade re-exports.
* ``live_deep_dive_service``: all-in-one plain-Chinese single-stock deep-dive workbench.
"""
from __future__ import annotations

import heapq
import math
import threading
import time
from collections.abc import Iterator
from datetime import datetime
from operator import itemgetter
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from pulse import contracts
from pulse.adapters.lake import LakeStore
from pulse.application import bindings as B
from pulse.application import nexus_service as N
from pulse.application.live_market_board import (
    UTC,
    CST,
    _LIVE_QUOTE_NS,
    QUOTE_POLICY_VERSION,
    LIVE_STALE_AFTER_SECONDS,
    _EXCHANGE_PREFIX_RE,
    _ETF_SEED_PATH,
    _BOARD_LOCK,
    _BOARD_CACHE,
    _EXT_LOCK,
    _EXT_CACHE,
    _META_LOCK,
    _META_CACHE,
    _META_TTL_SECONDS,
    _PRIOR_ETF_LOCK,
    _PRIOR_ETF_CACHE,
    _HS300_LOCK,
    _HS300_CACHE,
    _ETF_BASELINE_TTL_SECONDS,
    BoardSnapshot,
    ExtSnapshot,
    InstrumentMetaIndex,
    _pos_dec_str,
    _fmt_num,
    _as_utc,
    market_session_clock,
    _load_instrument_meta,
    _select_latest_part_paths,
    _classify_limit_status,
    load_latest_board,
    load_latest_ext_quotes,
    _load_prior_etf_totals,
    _load_hs300_ret20_pct,
    get_etf_hardware_pulse,
    _qrow_from_all_a,
    _apply_fast_quote,
    _resolve_stock_qrow,
    get_live_quote_record,
    get_live_quotes_batch,
    _fmt_utc_z,
    _entry_zone_eval,
    compute_live_futures_basis,
    apply_live_regime_overlay,
)
from pulse.application.live_deep_dive_service import (
    _UNIV_SIG_LOCK,
    _EXT_VOTER_LOCK,
    _EXT_VOTER_CACHE,
    _EXT_VOTER_TTL_SECONDS,
    _EXT_VOTER_MAX_ENTRIES,
    _UNIV_SIG_CACHE,
    _UNIV_SIG_TTL_SECONDS,
    _get_cached_universe_voters,
    _rating_cn_for_score,
    _fmt_cny_wan,
    get_stock_deep_dive,
)
from pulse.domain.common import db_identity as _db_identity
from pulse.domain.common import normalize_a_code as _normalize_a_code
from pulse.domain.common import to_float as _to_float
from pulse.domain.intelligence.etf_hardware_pulse import (
    CORE_BROAD_ETFS,
    evaluate_etf_hardware_pulse,
    is_tech_hardware_sector,
)

_QUANT_RADAR_LOCK = threading.Lock()
_QUANT_RADAR_CACHE: tuple[tuple[str, str, int, int], float, dict[str, Any]] | None = None
_QUANT_RADAR_TTL_SECONDS = 120.0


def get_quant_contagion_radar(
    conn: psycopg.Connection,
    lake: LakeStore,
    *,
    max_stocks: int = 120,
    max_pairs: int = 14,
) -> dict[str, Any]:
    """Cached real-time Leader <-> Companion quant contagion & crash-warning radar."""
    global _QUANT_RADAR_CACHE
    cache_key = (_db_identity(conn), str(lake.root.absolute()), max_stocks, max_pairs)
    now_m = time.monotonic()
    with _QUANT_RADAR_LOCK:
        if _QUANT_RADAR_CACHE is not None:
            key, saved_at, data = _QUANT_RADAR_CACHE
            if key == cache_key and now_m - saved_at < _QUANT_RADAR_TTL_SECONDS:
                return data

    from pulse.application import all_a_market_service as AAM
    from pulse.domain.arena.top_papers_2026 import DailyStockBarSlice
    from pulse.domain.intelligence.quant_contagion import detect_leader_companion_pairs

    now_utc = datetime.now(UTC)
    try:
        d_rows = conn.execute(
            "SELECT DISTINCT trade_date FROM market.bar_projection"
            " WHERE timeframe='1d' AND available_at <= %s ORDER BY trade_date DESC LIMIT 25",
            (now_utc,),
        ).fetchall()
        if len(d_rows) < 10:
            res = {"pairs": [], "high_risk_count": 0, "elevated_count": 0, "opportunity_count": 0,
                   "summary_cn": "历史日线样本不足，暂未识别出量化联动对。", "stock_flags": {},
                   "as_of_date": None, "generated_at": contracts.utc_z(now_utc)}
            return res
        d_max, d_min = d_rows[0]["trade_date"], d_rows[-1]["trade_date"]
        inst_rows = conn.execute(
            "WITH liq AS ("
            "  SELECT instrument_id, AVG(close_price_raw::float8 * COALESCE(volume_shares, 0)::float8) AS avg_turn"
            "  FROM market.bar_projection"
            "  WHERE timeframe='1d' AND trade_date BETWEEN %s AND %s AND available_at <= %s AND close_price_raw >= 2.0"
            "  GROUP BY instrument_id HAVING COUNT(DISTINCT trade_date) >= 15"
            "  ORDER BY avg_turn DESC NULLS LAST LIMIT %s"
            ")"
            " SELECT l.instrument_id,"
            "  (SELECT st.display_name FROM core.instrument_state st WHERE st.instrument_id=l.instrument_id ORDER BY st.effective_from DESC, st.state_version DESC LIMIT 1) AS nm,"
            "  (SELECT a.source_symbol FROM core.instrument_alias a WHERE a.instrument_id=l.instrument_id ORDER BY a.effective_from DESC LIMIT 1) AS sym,"
            "  (SELECT t.node_id FROM core.instrument_tag t WHERE t.instrument_id=l.instrument_id ORDER BY t.available_at DESC, t.effective_from DESC LIMIT 1) AS sec"
            " FROM liq l",
            (d_min, d_max, now_utc, max_stocks),
        ).fetchall()
        uids = [r["instrument_id"] for r in inst_rows]
        if not uids:
            return {"pairs": [], "high_risk_count": 0, "elevated_count": 0, "opportunity_count": 0,
                    "summary_cn": "暂未扫描到活跃标的。", "stock_flags": {},
                    "as_of_date": str(d_max), "generated_at": contracts.utc_z(now_utc)}

        sec_map = {
            str(r["node_id"]): str(r["display_name"] or r["node_id"])
            for r in conn.execute("SELECT DISTINCT node_id, display_name FROM core.taxonomy_node").fetchall()
        }
        name_map = {str(r["instrument_id"]): str(r["nm"] or _normalize_a_code(r["sym"])) for r in inst_rows}
        meta_by_id = {str(r["instrument_id"]): r for r in inst_rows}

        bar_rows = conn.execute(
            "SELECT DISTINCT ON (instrument_id, trade_date)"
            " instrument_id, trade_date, open_price_raw o, high_price_raw h, low_price_raw l, close_price_raw c, volume_shares v"
            " FROM market.bar_projection"
            " WHERE instrument_id = ANY(%s) AND timeframe='1d' AND trade_date BETWEEN %s AND %s AND available_at <= %s"
            "   AND open_price_raw IS NOT NULL AND close_price_raw IS NOT NULL AND close_price_raw > 0"
            " ORDER BY instrument_id, trade_date ASC, available_at DESC",
            (uids, d_min, d_max, now_utc),
        ).fetchall()
        by_iid: dict[str, list[dict[str, Any]]] = {}
        for br in bar_rows:
            by_iid.setdefault(str(br["instrument_id"]), []).append(br)

        slices: list[DailyStockBarSlice] = []
        for iid_s, blist in by_iid.items():
            if len(blist) < 15:
                continue
            m = meta_by_id[iid_s]
            slices.append(DailyStockBarSlice(
                instrument_id=iid_s,
                symbol=_normalize_a_code(m["sym"]),
                sector_node=m["sec"],
                opens=tuple(float(b["o"]) for b in blist),
                highs=tuple(float(b["h"] or b["c"]) for b in blist),
                lows=tuple(float(b["l"] or b["c"]) for b in blist),
                closes=tuple(float(b["c"]) for b in blist),
                volumes=tuple(float(b["v"] or 0.0) for b in blist),
            ))

        fast_quotes, _, _ = AAM.get_fast_quote_overlay()
        res = detect_leader_companion_pairs(
            slices,
            name_by_iid=name_map,
            sector_name_by_node=sec_map,
            live_quotes_by_symbol=fast_quotes,
            window=min(20, max(12, len(d_rows) - 2)),
            max_pairs=max_pairs,
        )
        res["as_of_date"] = str(d_max)
        res["generated_at"] = contracts.utc_z(now_utc)
        res["stocks_scanned"] = len(slices)
        with _QUANT_RADAR_LOCK:
            _QUANT_RADAR_CACHE = (cache_key, now_m, res)
        return res
    except Exception as exc:
        return {"pairs": [], "high_risk_count": None, "elevated_count": None, "opportunity_count": None,
                "error": True, "error_type": type(exc).__name__,
                "summary_cn": "量化联动扫描暂时异常，数据缺失（非 0 风险），请稍后刷新。", "stock_flags": {},
                "as_of_date": None, "generated_at": contracts.utc_z(now_utc)}


def _screener_candidates(
    conn: psycopg.Connection, lake: LakeStore, board: BoardSnapshot | None, meta_idx: InstrumentMetaIndex,
    picks: list[dict], pool_by_iid: dict[str, dict], *, preset: str, track: str, search: str,
    principal_id: UUID | None,
) -> Iterator[dict[str, Any]]:
    """Stream each universe in tie-break order. A watchlist must always be scoped to its principal."""
    picks_by_iid = {str(p["instrument_id"]): p for p in picks}
    if preset == "watchlist":
        if principal_id is None:
            return
        rows = conn.execute(
            "SELECT DISTINCT m.instrument_id FROM ui.watchlist_member m "
            "JOIN ui.watchlist w ON w.watchlist_id = m.watchlist_id "
            "WHERE w.principal_id = %s ORDER BY m.instrument_id", (principal_id,),
        )
        for row in rows.fetchall():
            if not row.get("instrument_id"):
                continue
            iid = str(row["instrument_id"])
            info = meta_idx.by_iid.get(iid) or {}
            pick = picks_by_iid.get(iid) or {}
            code = _normalize_a_code(info.get("symbol") or pick.get("symbol") or "")
            sector = pick.get("sector_node") or info.get("sector_node")
            yield {
                "instrument_id": iid, "symbol": code or iid[:8],
                "display_name": info.get("display_name") or pick.get("display_name") or code or iid[:8],
                "is_risk_warning": bool(info.get("is_risk_warning")),
                "sector_node": sector, "sector_display": info.get("sector_display") or sector,
                "qrow": _resolve_stock_qrow(lake, board, code, info.get("board_code", "main"), allow_network=False),
                "pick": pick, "pool": pool_by_iid.get(iid),
            }
        return

    if board is not None and (track == "all_market" or preset == "tech_hardware" or search):
        from pulse.application import all_a_market_service as AAM

        def quotes():
            yield from board.by_code.items()
            for code, raw in AAM.load_all_a_quotes_by_code(lake.root).items():
                if code not in board.by_code:
                    yield code, _qrow_from_all_a(raw)

        for code, qrow in quotes():
            info = meta_idx.by_code.get(code)
            if not info or not info.get("instrument_id"):
                continue
            iid = info["instrument_id"]
            pick = picks_by_iid.get(iid)
            sector = (pick.get("sector_node") if pick else None) or info.get("sector_node")
            display = info.get("sector_display") or sector
            if preset == "tech_hardware" and track != "all_market" and not is_tech_hardware_sector(sector, display):
                continue
            yield {
                "instrument_id": iid, "symbol": code, "display_name": info["display_name"],
                "is_risk_warning": bool(info["is_risk_warning"]),
                "sector_node": sector, "sector_display": display, "qrow": qrow,
                "pick": pick, "pool": pool_by_iid.get(iid),
            }
        return

    # Keep the hub's pick order, then append only those pool members not already represented.
    extra = [w for iid, w in pool_by_iid.items() if iid not in picks_by_iid]
    for row in [*picks, *extra]:
        iid = str(row["instrument_id"])
        pick = row if iid in picks_by_iid else None
        info = meta_idx.by_iid.get(iid) or {}
        code = _normalize_a_code(row.get("symbol") or info.get("symbol") or "")
        sector = row.get("sector_node") or info.get("sector_node")
        yield {
            "instrument_id": iid, "symbol": code,
            "display_name": str(row.get("display_name") or info.get("display_name") or code),
            "is_risk_warning": bool(info["is_risk_warning"]) if info else bool(pick and "ST风险警示" in (pick.get("risk_flags") or [])),
            "sector_node": sector, "sector_display": info.get("sector_display") or sector,
            "qrow": board.by_code.get(code) if board and code else None,
            "pick": pick, "pool": pool_by_iid.get(iid),
        }


def get_live_screener(
    conn: psycopg.Connection,
    lake: LakeStore,
    *,
    track: str = "composite",
    preset: str = "all",
    sector: str | None = None,
    q: str | None = None,
    exclude_st: bool = True,
    min_pct: float | None = None,
    max_pct: float | None = None,
    min_volume_ratio: float | None = None,
    min_turnover: float | None = None,
    sort_by: str | None = None,
    sort_dir: str = "desc",
    limit: int = 80,
    now: datetime | None = None,
    principal_id: UUID | None = None,
) -> dict[str, Any]:
    """Real-time stock-picking screener fusing all ~3,191 live quotes with Nexus ensemble picks & RAPTOR."""
    now_utc = (now or datetime.now(UTC)).astimezone(UTC)
    if track not in ("composite", "short", "swing", "long", "all_market"):
        track = "composite"
    if preset not in ("all", "in_entry_zone", "limit_up_strong", "volume_surge", "raptor_catalyst", "watch_pool", "tech_hardware", "watchlist"):
        preset = "all"
    limit = max(1, min(int(limit), 200))

    clock = market_session_clock(now_utc)
    board = load_latest_board(conn, lake)
    ext_snap = load_latest_ext_quotes(conn, lake)
    meta_idx = _load_instrument_meta(conn)
    etf_hw_pulse = get_etf_hardware_pulse(conn, lake, board=board, ext_snap=ext_snap, meta_idx=meta_idx)

    hub_track = "composite" if track == "all_market" else track
    hub = N.get_hub_overview(conn, horizon_track=hub_track, limit=60)
    pool_by_iid = {str(w["instrument_id"]): w for w in (hub.get("candidate_watch_pool") or [])}

    # Latest active RAPTOR adjustments indexed by instrument_id and symbol
    rt_rows = conn.execute(
        "SELECT DISTINCT ON (target_key) adjustment_id, target_scope, target_key, tilt_bps,"
        " action_directive, available_at"
        " FROM intelligence.realtime_signal_adjustment"
        " WHERE available_at <= %s"
        " ORDER BY target_key, available_at DESC",
        (now_utc,),
    ).fetchall()
    raptor_by_key: dict[str, dict[str, Any]] = {}
    for r in rt_rows:
        raptor_by_key[str(r["target_key"])] = {
            "tilt_bps": _to_float(r["tilt_bps"]),
            "directive": str(r["action_directive"] or ""),
        }

    # Latest market tape events from ops.outbox
    tape_rows = conn.execute(
        "SELECT event_id, recorded_at, payload"
        " FROM ops.outbox"
        " WHERE event_type = 'market.tape.event'"
        " ORDER BY recorded_at DESC LIMIT 12"
    ).fetchall()
    tape_events: list[dict[str, Any]] = []
    for tr in tape_rows:
        pay = tr["payload"] or {}
        tape_events.append({
            "event_id": str(tr["event_id"]),
            "recorded_at": contracts.utc_z(tr["recorded_at"]),
            "kind": str(pay.get("kind") or pay.get("event_kind") or "tape"),
            "symbol": str(pay.get("symbol") or pay.get("code") or ""),
            "summary": str(pay.get("summary") or pay.get("message") or pay.get("title") or pay.get("kind") or "盘口事件"),
        })

    from pulse.application import all_a_market_service as AAM

    fast_quotes, _, _ = AAM.get_fast_quote_overlay()
    all_a_market = AAM.load_full_a_snapshot(lake.root)
    futures_basis = compute_live_futures_basis(ext_snap)
    if isinstance(all_a_market, dict):
        all_a_market = dict(all_a_market)
        all_a_market["futures_basis"] = futures_basis
    live_regime, is_live_panic = apply_live_regime_overlay(
        hub.get("market_regime"), all_a_market, futures_basis, now_utc
    )
    quant_flags: dict[str, dict[str, Any]] = {}
    try:
        quant_flags = (get_quant_contagion_radar(conn, lake).get("stock_flags") or {})
    except Exception:
        quant_flags = {}

    sector_counts: dict[str, int] = {}
    q_norm = (q or "").strip().lower()
    sec_norm = (sector or "").strip()

    eff_sort = sort_by or ("pct_chg" if track == "all_market" else "ensemble_score")
    if eff_sort not in ("ensemble_score", "pct_chg", "amount_yuan", "volume_ratio", "turnover_pct", "entry_distance_pct"):
        eff_sort = "ensemble_score"
    reverse = (sort_dir.lower() != "asc")

    candidates = _screener_candidates(
        conn, lake, board, meta_idx, hub.get("picks") or [], pool_by_iid,
        preset=preset, track=track, search=q_norm, principal_id=principal_id,
    )
    total_matched = 0

    def matches():
        nonlocal total_matched
        for c in candidates:
            sec_val = c.get("sector_node")
            sec_disp = c.get("sector_display") or sec_val
            if sec_val:
                sector_counts[str(sec_val)] = sector_counts.get(str(sec_val), 0) + 1

            if exclude_st and (c["is_risk_warning"] or "ST" in c["display_name"].upper()):
                continue
            if sec_norm and str(sec_val or "") != sec_norm and str(sec_disp or "") != sec_norm:
                continue
            if q_norm:
                hay = f"{c['symbol']} {c['display_name']} {sec_val or ''} {sec_disp or ''}".lower()
                if q_norm not in hay:
                    continue

            qrow = c["qrow"]
            if preset != "watchlist":  # Watchlist rows already use the full single-stock resolver.
                qrow = _apply_fast_quote(qrow, c["symbol"], fast_quotes.get(c["symbol"]))
            qrow = qrow or {}
            pick = c.get("pick") or {}
            pool = c.get("pool") or {}

            live_px = _to_float(qrow.get("price"))
            pct_chg = _to_float(qrow.get("pct_chg"))
            amt = _to_float(qrow.get("amount_yuan"))
            turn = _to_float(qrow.get("turnover"))
            vrat = _to_float(qrow.get("volume_ratio"))
            lstat = str(qrow.get("limit_status") or "unknown")

            e_lo = _to_float(pick.get("entry_low"))
            e_hi = _to_float(pick.get("entry_high"))
            stop = _to_float(pick.get("stop_loss"))
            tp = _to_float(pick.get("target_price"))
            ez_status, ez_dist = _entry_zone_eval(live_px, e_lo, e_hi, stop, tp)

            ens_score = _to_float(pick.get("ensemble_score"))
            # Intraday dynamic risk adaptation under extreme broad selloff: penalize crashing/stop-broken picks
            # and reward resilient multi-strategy stocks holding green above support
            if is_live_panic and ens_score is not None:
                if ez_status == "below_stop" or (pct_chg is not None and pct_chg <= -3.0):
                    ens_score = max(10.0, ens_score - 8.5)
                elif pct_chg is not None and pct_chg >= 0.0 and int(pick.get("voter_support_count") or 0) >= 4:
                    ens_score = min(99.0, ens_score + 3.5)
            rap = raptor_by_key.get(c["instrument_id"]) or raptor_by_key.get(c["symbol"]) or raptor_by_key.get(str(sec_val or ""))
            rap_tilt = rap["tilt_bps"] if rap else None

            if min_pct is not None and (pct_chg is None or pct_chg < min_pct):
                continue
            if max_pct is not None and (pct_chg is None or pct_chg > max_pct):
                continue
            if min_volume_ratio is not None and (vrat is None or vrat < min_volume_ratio):
                continue
            if min_turnover is not None and (turn is None or turn < min_turnover):
                continue

            if preset == "in_entry_zone" and ez_status not in ("in_zone", "near_zone"):
                continue
            elif preset == "limit_up_strong" and not (lstat in ("limit_up", "near_limit_up") or (pct_chg is not None and pct_chg >= 5.0)):
                continue
            elif preset == "volume_surge" and not ((vrat is not None and vrat >= 1.5) and (pct_chg is None or pct_chg > 0)):
                continue
            elif preset == "raptor_catalyst" and not (rap_tilt is not None and abs(rap_tilt) > 0):
                continue
            elif preset == "watch_pool" and not pool:
                continue
            elif preset == "tech_hardware" and not is_tech_hardware_sector(str(sec_val or ""), str(sec_disp or "")):
                continue

            sort_metrics = {
                "ensemble_score": ens_score,
                "pct_chg": pct_chg,
                "amount_yuan": amt,
                "volume_ratio": vrat,
                "turnover_pct": turn,
                "entry_distance_pct": abs(ez_dist) if ez_dist is not None else None,
            }
            value = sort_metrics[eff_sort]
            tie_pct = -pct_chg if pct_chg is not None else 999.0
            if value is None:
                key = (1, tie_pct, 0.0, c["symbol"])
            else:
                key = (0, -value if reverse else value, tie_pct, c["symbol"])
            total_matched += 1
            yield key, c, qrow, ens_score, ez_status, ez_dist, rap

    # Keep only the requested page. Formatting prices, timestamps and tags dominates full-market scans.
    page_items = []
    best = heapq.nsmallest(limit, matches(), key=itemgetter(0))
    for rank, (_, c, qrow, ens_score, ez_status, ez_dist, rap) in enumerate(best, start=1):
        sec_val = c["sector_node"]
        sec_disp = c["sector_display"] or sec_val
        pick = c["pick"] or {}
        pool = c["pool"] or {}
        lstat = str(qrow.get("limit_status") or "unknown")
        pct_chg = _to_float(qrow.get("pct_chg"))
        rap_tilt = rap["tilt_bps"] if rap else None
        rap_dir = rap["directive"] if rap else None

        tags: list[str] = list(pick.get("tags") or [])
        if is_tech_hardware_sector(str(sec_val or ""), str(sec_disp or "")) and "科技硬件" not in tags:
            tags.append("科技硬件")
        if lstat == "limit_up" and "涨停" not in tags:
            tags.insert(0, "涨停")
        elif lstat == "near_limit_up" and "冲板" not in tags:
            tags.insert(0, "冲板")
        if ez_status == "in_zone" and "低吸区间内" not in tags:
            tags.append("低吸区间内")
        if pool and pool.get("pool_state"):
            lbl = "可执行池" if pool["pool_state"] == "actionable" else "观察备选池"
            if lbl not in tags:
                tags.append(lbl)

        risk_flags: list[str] = list(pick.get("risk_flags") or [])
        if c["is_risk_warning"] and "ST风险警示" not in risk_flags:
            risk_flags.append("ST风险警示")
        if ez_status == "below_stop":
            risk_flags.append("跌破风控止损线")
        qflag = quant_flags.get(c["symbol"])
        if qflag:
            qtag = str(qflag.get("tag") or "")
            if qflag.get("risk_level") in ("high", "elevated") and qtag and qtag not in risk_flags:
                risk_flags.insert(0, qtag)
            elif qtag and qtag not in tags:
                tags.append(qtag)

        if is_live_panic and pct_chg is not None:
            if pct_chg >= 0.0 and "逆势抗跌" not in tags:
                tags.insert(0, "逆势抗跌")
            elif (pct_chg <= -3.0 or ez_status == "below_stop") and "盘中走弱预警" not in risk_flags:
                risk_flags.insert(0, "盘中走弱预警")

        item = {
            "rank": rank,
            "instrument_id": c["instrument_id"],
            "symbol": c["symbol"],
            "display_name": c["display_name"],
            "sector_node": str(sec_val) if sec_val else None,
            "sector_name": str(sec_disp) if sec_disp else None,
            "sector_role": str(pick.get("sector_role") or ("pioneer" if pool and pool.get("pool_state") == "actionable" else "member")),
            "pool_state": str(pool.get("pool_state")) if pool and pool.get("pool_state") else None,
            "live_price": _fmt_num(_to_float(qrow.get("price")), 2),
            "prev_close": _fmt_num(_to_float(qrow.get("prev_close")), 2),
            "pct_chg": _fmt_num(pct_chg, 2),
            "open_price": _fmt_num(_to_float(qrow.get("open")), 2),
            "high_price": _fmt_num(_to_float(qrow.get("high")), 2),
            "low_price": _fmt_num(_to_float(qrow.get("low")), 2),
            "limit_status": lstat,
            "amount_yuan": _fmt_num(_to_float(qrow.get("amount_yuan")), 2),
            "float_cap": _fmt_num(_to_float(qrow.get("float_cap")), 2),
            "turnover_pct": _fmt_num(_to_float(qrow.get("turnover")), 2),
            "volume_ratio": _fmt_num(_to_float(qrow.get("volume_ratio")), 2),
            "quote_at": _fmt_utc_z(qrow.get("quote_at") or qrow.get("poll_at")),
            "ensemble_score": _fmt_num(ens_score, 2),
            "voter_support_count": int(pick.get("voter_support_count") or 0),
            "total_active_voters": int(pick.get("total_active_voters") or 0),
            "entry_low": _fmt_num(_to_float(pick.get("entry_low")), 2),
            "entry_high": _fmt_num(_to_float(pick.get("entry_high")), 2),
            "stop_loss": _fmt_num(_to_float(pick.get("stop_loss")), 2),
            "target_price": _fmt_num(_to_float(pick.get("target_price")), 2),
            "entry_zone_status": ez_status,
            "entry_distance_pct": _fmt_num(ez_dist, 2),
            "raptor_tilt_bps": _fmt_num(rap_tilt, 1),
            "raptor_directive": rap_dir,
            "tags": tags[:6],
            "risk_flags": risk_flags[:4],
            "catalyst_summary": str(pick.get("catalyst_summary") or pool.get("entry_hint") or ""),
        }
        page_items.append(item)

    top_sectors = [sec for sec, _ in sorted(sector_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:40]]

    breadth = board.breadth if board else {
        "quoted_count": 0,
        "up_count": 0,
        "down_count": 0,
        "flat_count": 0,
        "limit_up_count": 0,
        "limit_down_count": 0,
        "total_amount_yuan": None,
        "avg_pct_chg": None,
        "quote_session_date": None,
        "latest_quote_at": None,
        "manifest_version": None,
    }

    poll_st = hub.get("source_polling_status") or {}
    return contracts.to_wire({
        "generated_at": contracts.utc_z(now_utc),
        "release_id": hub.get("release_id"),
        "decision_as_of": hub.get("decision_as_of"),
        "track": track,
        "preset": preset,
        "session_clock": clock,
        "market_regime": live_regime,
        "etf_hardware_pulse": etf_hw_pulse,
        "all_a_market": all_a_market,
        "breadth": breadth,
        "source_health_summary": {
            "total_sources": int(poll_st.get("total_sources") or 0),
            "healthy_count": int(poll_st.get("healthy_count") or 0),
            "degraded_count": int(poll_st.get("degraded_count") or 0),
            "silent_warning_count": int(poll_st.get("silent_warning_count") or 0),
        },
        "ext_quotes": list(ext_snap.items[:10]) if ext_snap else [],
        "available_sectors": top_sectors,
        "total_matched": total_matched,
        "items": page_items,
        "latest_flashes": (hub.get("cross_verified_flashes") or [])[:8],
        "active_adjustments": (hub.get("active_realtime_adjustments") or [])[:8],
        "recent_tape_events": tape_events,
    })


_WATERMARK_LOCK = threading.Lock()
_WATERMARK_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_WATERMARK_TTL_SECONDS = 2.0


def get_live_watermarks(conn: psycopg.Connection, lake_root: Path | str | None = None) -> dict[str, Any]:
    """Single lightweight DB + disk-mtime query capturing live freshness watermarks for SSE push ticks.

    Shared 2.0s in-process TTL cache prevents N concurrent SSE clients from multiplying full-table queries.
    """
    from pulse import config as _cfg

    resolved_root = str((Path(lake_root) if lake_root is not None else _cfg.load().lake_root).resolve())
    ckey = (_db_identity(conn), resolved_root)
    now_m = time.monotonic()
    with _WATERMARK_LOCK:
        hit = _WATERMARK_CACHE.get(ckey)
        if hit is not None and (now_m - hit[0]) <= _WATERMARK_TTL_SECONDS:
            return dict(hit[1])
    row = conn.execute(
        "SELECT"
        " (SELECT current_release_id::text FROM decision.release_slot WHERE slot_key = %s LIMIT 1) AS release_id,"
        " (SELECT pointer_generation FROM decision.release_slot WHERE slot_key = %s LIMIT 1) AS release_gen,"
        " (SELECT manifest_version FROM market.dataset_manifest"
        "  WHERE dataset_id='quote_snapshots_60s' AND manifest_state='READY'"
        "  ORDER BY coverage_document->>'session_date' DESC NULLS LAST, manifest_version DESC LIMIT 1) AS quote_ver,"
        " (SELECT ready_at FROM market.dataset_manifest"
        "  WHERE dataset_id='quote_snapshots_60s' AND manifest_state='READY'"
        "  ORDER BY coverage_document->>'session_date' DESC NULLS LAST, manifest_version DESC LIMIT 1) AS quote_at,"
        " (SELECT manifest_version FROM market.dataset_manifest"
        "  WHERE dataset_id='ext_quote_snapshots' AND manifest_state='READY'"
        "  ORDER BY coverage_document->>'session_date' DESC NULLS LAST, manifest_version DESC LIMIT 1) AS ext_ver,"
        " (SELECT MAX(recorded_at) FROM ops.outbox WHERE event_type='market.tape.event') AS tape_at,"
        " (SELECT COUNT(*) FROM ops.outbox WHERE event_type='market.tape.event') AS tape_n,"
        " (SELECT MAX(recorded_at) FROM intelligence.cross_source_cluster) AS cluster_at,"
        " (SELECT COUNT(*) FROM intelligence.cross_source_cluster) AS cluster_n,"
        " (SELECT MAX(recorded_at) FROM intelligence.realtime_signal_adjustment) AS raptor_at,"
        " (SELECT COUNT(*) FROM intelligence.realtime_signal_adjustment) AS raptor_n,"
        " (SELECT MAX(updated_at) FROM ingest.source_health) AS health_at",
        (B.SLOT_KEY, B.SLOT_KEY),
    ).fetchone()
    now_utc = datetime.now(UTC)
    clock = market_session_clock(now_utc)

    # Track file/memory watermarks that live outside PostgreSQL so SSE pushes immediately on fast refresh / all-A / evolution!
    all_a_mtime_ns = 0
    fast_overlay_at = None
    evolution_mtime_ns = 0
    llm_mtime_ns = 0
    try:
        from pulse import config as _cfg
        from pulse.application import all_a_market_service as _AAM

        _, _, fast_overlay_at = _AAM.get_fast_quote_overlay()
        _lr = Path(lake_root) if lake_root is not None else _cfg.load().lake_root
        _vdir = _lr.parent
        _ap = _vdir / "all_a_market_snapshot.json"
        if _ap.exists():
            all_a_mtime_ns = _ap.stat().st_mtime_ns
        _ep = _vdir / "evolution_diagnosis_latest.json"
        if _ep.exists():
            evolution_mtime_ns = _ep.stat().st_mtime_ns
        _lp = _vdir / "llm_screener_latest.json"
        if _lp.exists():
            llm_mtime_ns = _lp.stat().st_mtime_ns
    except Exception:
        pass

    if not row:
        out = {
            "server_time": contracts.utc_z(now_utc),
            "session_clock": clock,
            "release_id": None,
            "release_gen": 0,
            "quote_manifest_ver": None,
            "quote_ready_at": None,
            "ext_manifest_ver": None,
            "all_a_mtime_ns": all_a_mtime_ns,
            "fast_overlay_at": fast_overlay_at,
            "evolution_mtime_ns": evolution_mtime_ns,
            "llm_mtime_ns": llm_mtime_ns,
            "tape_count": 0,
            "tape_at": None,
            "cluster_count": 0,
            "cluster_at": None,
            "raptor_count": 0,
            "raptor_at": None,
            "health_at": None,
        }
    else:
        out = {
            "server_time": contracts.utc_z(now_utc),
            "session_clock": clock,
            "release_id": row["release_id"],
            "release_gen": int(row["release_gen"] or 0),
            "quote_manifest_ver": int(row["quote_ver"]) if row["quote_ver"] is not None else None,
            "quote_ready_at": contracts.utc_z(row["quote_at"]),
            "ext_manifest_ver": int(row["ext_ver"]) if row["ext_ver"] is not None else None,
            "all_a_mtime_ns": all_a_mtime_ns,
            "fast_overlay_at": fast_overlay_at,
            "evolution_mtime_ns": evolution_mtime_ns,
            "llm_mtime_ns": llm_mtime_ns,
            "tape_count": int(row["tape_n"] or 0),
            "tape_at": contracts.utc_z(row["tape_at"]),
            "cluster_count": int(row["cluster_n"] or 0),
            "cluster_at": contracts.utc_z(row["cluster_at"]),
            "raptor_count": int(row["raptor_n"] or 0),
            "raptor_at": contracts.utc_z(row["raptor_at"]),
            "health_at": contracts.utc_z(row["health_at"]),
        }
    with _WATERMARK_LOCK:
        if len(_WATERMARK_CACHE) > 16:
            _WATERMARK_CACHE.clear()
        _WATERMARK_CACHE[ckey] = (time.monotonic(), out)
    return dict(out)
