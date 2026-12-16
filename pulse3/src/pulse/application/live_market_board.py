"""Real-time market board snapshots, ext/ETF hardware pulse, live quote records & futures basis.

Extracted from ``live_screener_service`` as a leaf module (zero imports from ``live_screener_service`` or
``nexus_service``) so board/quote/basis readers stay cleanly decoupled from screener and deep-dive workflows.
"""
from __future__ import annotations

import csv
import math
import re
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Sequence
from uuid import UUID
from zoneinfo import ZoneInfo

import polars as pl
import psycopg

from pulse import contracts
from pulse.adapters.lake import LakeStore
from pulse.application import bindings as B
from pulse.domain.common import db_identity as _db_identity
from pulse.domain.common import normalize_a_code as _normalize_a_code
from pulse.domain.common import to_float as _to_float
from pulse.domain.intelligence.etf_hardware_pulse import (
    CORE_BROAD_ETFS,
    evaluate_etf_hardware_pulse,
    is_tech_hardware_sector,
)

UTC = timezone.utc
CST = ZoneInfo("Asia/Shanghai")
_LIVE_QUOTE_NS = uuid.uuid5(uuid.NAMESPACE_URL, "urn:pulse:live-quote-recording:v1")
QUOTE_POLICY_VERSION = "quote-observation-latest-v1"
LIVE_STALE_AFTER_SECONDS = 300
_EXCHANGE_PREFIX_RE = re.compile(r"^(?:sh|sz|bj)", re.IGNORECASE)
_ETF_SEED_PATH = Path(__file__).resolve().parents[1] / "fwdlog_data" / "etf_amount_seed.csv"

_BOARD_LOCK = threading.Lock()
_BOARD_CACHE: dict[tuple[str, str], "BoardSnapshot"] = {}
_EXT_LOCK = threading.Lock()
_EXT_CACHE: dict[tuple[str, str], "ExtSnapshot"] = {}
_META_LOCK = threading.Lock()
_META_CACHE: dict[str, tuple[float, "InstrumentMetaIndex"]] = {}
_META_TTL_SECONDS = 300.0
_PRIOR_ETF_LOCK = threading.Lock()
_PRIOR_ETF_CACHE: dict[tuple[str, str], tuple[float, list[float]]] = {}
_HS300_LOCK = threading.Lock()
_HS300_CACHE: dict[tuple[str, str], tuple[float, float | None]] = {}
_ETF_BASELINE_TTL_SECONDS = 4 * 3600.0


@dataclass(frozen=True)
class BoardSnapshot:
    snapshot_id: UUID
    dataset_id: str
    manifest_version: int
    content_hash: str
    session_date: str | None
    ready_at: datetime | None
    latest_quote_at: datetime | None
    latest_poll_at: datetime | None
    by_code: dict[str, dict[str, Any]]
    breadth: dict[str, Any]


@dataclass(frozen=True)
class ExtSnapshot:
    manifest_version: int
    content_hash: str
    session_date: str | None
    ready_at: datetime | None
    items: tuple[dict[str, Any], ...]
    etf_items: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class InstrumentMetaIndex:
    by_code: dict[str, dict[str, Any]]
    by_iid: dict[str, dict[str, Any]]


def _pos_dec_str(val: Any) -> str | None:
    f = _to_float(val)
    if f is None or f <= 0:
        return None
    try:
        d = Decimal(str(val))
        return contracts.decimal_str(d) if d.is_finite() and d > 0 else None
    except Exception:
        return f"{f:.4f}".rstrip("0").rstrip(".")


def _fmt_num(val: float | None, decimals: int = 2) -> str | None:
    if val is None or not math.isfinite(val):
        return None
    return f"{val:.{decimals}f}"


def _as_utc(dt: Any) -> datetime | None:
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    if isinstance(dt, str):
        try:
            parsed = datetime.fromisoformat(dt.replace("Z", "+00:00"))
            return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
        except ValueError:
            return None
    return None


def market_session_clock(now: datetime | None = None) -> dict[str, Any]:
    """Return current A-share trading session clock in Asia/Shanghai wall-clock time."""
    now_utc = (now or datetime.now(UTC)).astimezone(UTC)
    cst_now = now_utc.astimezone(CST)
    wd = cst_now.weekday()
    hhmm = cst_now.hour * 100 + cst_now.minute

    if wd >= 5:
        phase, label, is_trading, expected = "weekend_closed", "周末休市复盘", False, False
    elif hhmm < 915:
        phase, label, is_trading, expected = "pre_open", "盘前准备", False, False
    elif hhmm < 925:
        phase, label, is_trading, expected = "call_auction", "集合竞价", True, True
    elif hhmm < 930:
        phase, label, is_trading, expected = "pre_continuous", "竞价撮合", True, True
    elif hhmm <= 1130:
        phase, label, is_trading, expected = "morning_continuous", "早盘实时交易", True, True
    elif hhmm < 1300:
        phase, label, is_trading, expected = "midday_break", "午间休市", False, False
    elif hhmm <= 1500:
        phase, label, is_trading, expected = "afternoon_continuous", "尾盘实时交易", True, True
    elif hhmm <= 1530:
        phase, label, is_trading, expected = "post_close_settle", "盘后定盘整理", False, False
    else:
        phase, label, is_trading, expected = "after_hours", "盘后复盘", False, False

    return {
        "phase": phase,
        "label": label,
        "is_trading": is_trading,
        "is_live_quote_expected": expected,
        "as_of_cst": cst_now.strftime("%Y-%m-%d %H:%M:%S CST"),
    }


def _load_instrument_meta(conn: psycopg.Connection) -> InstrumentMetaIndex:
    db_id = _db_identity(conn)
    now_m = time.monotonic()
    with _META_LOCK:
        hit = _META_CACHE.get(db_id)
        if hit is not None and now_m - hit[0] <= _META_TTL_SECONDS:
            return hit[1]

    inst_rows = conn.execute(
        "SELECT i.instrument_id, s.display_name, s.board_code, COALESCE(s.is_risk_warning, false) AS is_risk_warning"
        " FROM core.instrument i"
        " LEFT JOIN ("
        "   SELECT DISTINCT ON (instrument_id) instrument_id, display_name, board_code, is_risk_warning"
        "   FROM core.instrument_state"
        "   ORDER BY instrument_id, effective_from DESC, state_version DESC"
        " ) s ON s.instrument_id = i.instrument_id"
        " WHERE i.instrument_type = 'equity'"
    ).fetchall()

    alias_rows = conn.execute(
        "SELECT DISTINCT ON (instrument_id) instrument_id, source_symbol"
        " FROM core.instrument_alias"
        " ORDER BY instrument_id, CASE WHEN source_symbol ~ '^[0-9]{6}$' THEN 0 ELSE 1 END, effective_from DESC"
    ).fetchall()
    code_by_iid = {str(r["instrument_id"]): _normalize_a_code(r["source_symbol"]) for r in alias_rows}

    tag_rows = conn.execute(
        "SELECT DISTINCT ON (instrument_id) instrument_id, node_id"
        " FROM core.instrument_tag"
        " WHERE effective_to IS NULL OR effective_to > now()"
        " ORDER BY instrument_id, CASE WHEN taxonomy_id = 'sw1_industry' THEN 0 WHEN taxonomy_id = %s THEN 1 ELSE 2 END, effective_from DESC, available_at DESC",
        (B.TAXONOMY_ID,),
    ).fetchall()
    sec_by_iid = {str(r["instrument_id"]): r["node_id"] for r in tag_rows}

    node_name_by_id: dict[str, str] = {}
    try:
        tn_rows = conn.execute(
            "SELECT DISTINCT ON (node_id) node_id, display_name"
            " FROM core.taxonomy_node"
            " ORDER BY node_id, CASE WHEN taxonomy_id = 'sw1_industry' THEN 0 WHEN taxonomy_id = %s THEN 1 ELSE 2 END, taxonomy_version DESC",
            (B.TAXONOMY_ID,),
        ).fetchall()
        node_name_by_id = {
            str(r["node_id"]): str(r["display_name"] or r["node_id"])
            for r in tn_rows
            if r.get("node_id")
        }
    except Exception:
        node_name_by_id = {}

    by_code: dict[str, dict[str, Any]] = {}
    by_iid: dict[str, dict[str, Any]] = {}
    hydrated_sectors: dict[str, tuple[str, str]] = {}
    try:
        from pulse import config as _cfg
        from pulse.application import stock_hydrator_service as _SH

        hydrated_sectors = _SH.load_hydrated_sector_map(_cfg.load().lake_root)
    except Exception:
        hydrated_sectors = {}

    for r in inst_rows:
        iid_s = str(r["instrument_id"])
        code = code_by_iid.get(iid_s) or _normalize_a_code(r.get("code"))
        bd_code = r["board_code"] or "main"
        sec_node = sec_by_iid.get(iid_s) or r.get("sector_node")
        sec_node_s = str(sec_node) if sec_node else None
        sec_disp = node_name_by_id.get(sec_node_s, sec_node_s) if sec_node_s else None
        if not sec_node_s and code and bd_code != "index" and code in hydrated_sectors:
            sec_node_s, sec_disp = hydrated_sectors[code]
        info = {
            "instrument_id": iid_s,
            "symbol": code or iid_s[:8],
            "display_name": str(r["display_name"] or code or iid_s[:8]),
            "board_code": bd_code,
            "is_risk_warning": bool(r["is_risk_warning"]),
            "sector_node": sec_node_s,
            "sector_display": sec_disp,
        }
        by_iid[iid_s] = info
        if code and bd_code != "index":
            by_code[code] = info

    idx = InstrumentMetaIndex(by_code=by_code, by_iid=by_iid)
    with _META_LOCK:
        if len(_META_CACHE) > 8:
            _META_CACHE.clear()
        _META_CACHE[db_id] = (now_m, idx)
    return idx


def _select_latest_part_paths(lake: LakeStore, manifest_sha: str, coverage_doc: dict[str, Any] | None) -> list[Path]:
    """Select only the newest full-board ``quotes`` part(s) and newer ``hot`` part(s) from a manifest.

    Avoids scanning 1M+ historical rows of an entire trading day when we only need the latest
    snapshot per symbol (~3,191 rows).
    """
    mref = lake.read_manifest(manifest_sha)
    path_by_sha = {m["sha256"]: lake.root / m["path"] for m in mref.members if m.get("sha256") and m.get("path")}
    parts_meta = (coverage_doc or {}).get("parts") or {}

    selected: list[Path] = []
    if isinstance(parts_meta, dict) and parts_meta:
        quote_parts = sorted(
            (name, info)
            for name, info in parts_meta.items()
            if isinstance(info, dict) and info.get("stream") == "quotes" and int(info.get("rows") or 0) > 0
        )
        hot_parts = sorted(
            (name, info)
            for name, info in parts_meta.items()
            if isinstance(info, dict) and info.get("stream") == "hot" and int(info.get("rows") or 0) > 0
        )
        chosen_shas: list[str] = []
        # Last 2 quote parts (guarantees full board coverage even if last part is a partial flush)
        for _, info in quote_parts[-2:]:
            sha = info.get("object_sha256")
            if sha and sha not in chosen_shas:
                chosen_shas.append(sha)
        # Last 3 hot parts (freshest 20s hot-stock updates)
        for _, info in hot_parts[-3:]:
            sha = info.get("object_sha256")
            if sha and sha not in chosen_shas:
                chosen_shas.append(sha)
        for sha in chosen_shas:
            p = path_by_sha.get(sha)
            if p is not None and p.exists():
                selected.append(p)

    if not selected:
        # Fallback: take the last 2 manifest members (covers compacted single-file manifests or tests)
        for m in mref.members[-2:]:
            p = lake.root / m["path"]
            if p.exists():
                selected.append(p)
    return selected


def _classify_limit_status(price: float | None, prev_close: float | None, limit_up: float | None, limit_down: float | None) -> str:
    if price is None or price <= 0:
        return "unknown"
    if limit_up is not None and limit_up > 0:
        if price >= limit_up - 0.005:
            return "limit_up"
        if price >= limit_up * 0.985:
            return "near_limit_up"
    if limit_down is not None and limit_down > 0 and price <= limit_down + 0.005:
        return "limit_down"
    if prev_close is not None and prev_close > 0:
        pct = (price / prev_close - 1.0) * 100.0
        if pct >= 9.85:
            return "near_limit_up"
        if pct <= -9.85:
            return "limit_down"
    return "normal"


def load_latest_board(conn: psycopg.Connection, lake: LakeStore) -> BoardSnapshot | None:
    """Load the latest ``quote_snapshots_60s`` full-market board snapshot, cached by manifest hash."""
    man = conn.execute(
        "SELECT snapshot_id, dataset_id, manifest_version, content_hash, ready_at, coverage_document"
        " FROM market.dataset_manifest"
        " WHERE dataset_id = 'quote_snapshots_60s' AND manifest_state = 'READY'"
        " ORDER BY coverage_document->>'session_date' DESC NULLS LAST, manifest_version DESC LIMIT 1"
    ).fetchone()
    if not man or not man["content_hash"]:
        return None

    chash = str(man["content_hash"])
    ckey = (str(lake.root.resolve()), chash)
    with _BOARD_LOCK:
        hit = _BOARD_CACHE.get(ckey)
        if hit is not None:
            return hit

    try:
        paths = _select_latest_part_paths(lake, chash, man["coverage_document"])
        if not paths:
            return None
        frames = [pl.read_parquet(p) for p in paths]
        df = pl.concat(frames, how="diagonal_relaxed") if len(frames) > 1 else frames[0]
        if df.height == 0 or "code" not in df.columns:
            return None

        sort_cols = [c for c in ("poll_at", "quote_at") if c in df.columns]
        if sort_cols:
            df = df.sort(sort_cols).group_by("code", maintain_order=False).last()
        else:
            df = df.unique(subset=["code"], keep="last")
    except Exception:
        return None

    by_code: dict[str, dict[str, Any]] = {}
    up_cnt = down_cnt = flat_cnt = lu_cnt = ld_cnt = 0
    total_amt = 0.0
    pct_sum = 0.0
    pct_n = 0
    latest_q: datetime | None = None
    latest_p: datetime | None = None

    for row in df.iter_rows(named=True):
        code = str(row.get("code") or "").strip()
        if not code:
            continue
        price = _to_float(row.get("price"))
        prev_close = _to_float(row.get("prev_close"))
        bid1 = _to_float(row.get("bid1_px"))
        ask1 = _to_float(row.get("ask1_px"))
        if (price is None or price <= 0) and (bid1 is None or bid1 <= 0) and (ask1 is None or ask1 <= 0):
            continue

        lu = _to_float(row.get("limit_up"))
        ld = _to_float(row.get("limit_down"))
        amt = _to_float(row.get("amount_yuan"))
        pct = ((price / prev_close - 1.0) * 100.0) if (price and prev_close and prev_close > 0) else None
        lstat = _classify_limit_status(price, prev_close, lu, ld)

        if pct is not None:
            pct_sum += pct
            pct_n += 1
            if pct > 0.005:
                up_cnt += 1
            elif pct < -0.005:
                down_cnt += 1
            else:
                flat_cnt += 1
        if lstat == "limit_up":
            lu_cnt += 1
        elif lstat == "limit_down":
            ld_cnt += 1
        if amt is not None and amt > 0:
            total_amt += amt

        q_at = _as_utc(row.get("quote_at"))
        p_at = _as_utc(row.get("poll_at"))
        if q_at is not None and (latest_q is None or q_at > latest_q):
            latest_q = q_at
        if p_at is not None and (latest_p is None or p_at > latest_p):
            latest_p = p_at

        bids_5: list[dict[str, Any]] = []
        asks_5: list[dict[str, Any]] = []
        b_lots_tot = 0.0
        a_lots_tot = 0.0
        for lvl in range(1, 6):
            bpx_v = _to_float(row.get(f"bid{lvl}_px"))
            blot_v = _to_float(row.get(f"bid{lvl}_lots"))
            if bpx_v is not None and bpx_v > 0 and blot_v is not None and blot_v >= 0:
                bids_5.append({"level": lvl, "price": round(bpx_v, 3), "lots": int(round(blot_v))})
                b_lots_tot += blot_v
            apx_v = _to_float(row.get(f"ask{lvl}_px"))
            alot_v = _to_float(row.get(f"ask{lvl}_lots"))
            if apx_v is not None and apx_v > 0 and alot_v is not None and alot_v >= 0:
                asks_5.append({"level": lvl, "price": round(apx_v, 3), "lots": int(round(alot_v))})
                a_lots_tot += alot_v
        weibi_v = (
            round(((b_lots_tot - a_lots_tot) / (b_lots_tot + a_lots_tot)) * 100.0, 2)
            if (b_lots_tot + a_lots_tot) > 0
            else None
        )
        v_lots = _to_float(row.get("volume_lots"))
        by_code[code] = {
            "code": code,
            "name": row.get("name"),
            "session_date": str(row.get("session_date") or (man["coverage_document"] or {}).get("session_date") or ""),
            "price": price,
            "price_raw": row.get("price"),
            "prev_close": prev_close,
            "pct_chg": pct,
            "open": _to_float(row.get("open")),
            "high": _to_float(row.get("high")),
            "low": _to_float(row.get("low")),
            "vwap": _to_float(row.get("vwap")),
            "limit_up": lu,
            "limit_down": ld,
            "limit_status": lstat,
            "bid1_px": bid1,
            "bid1_raw": row.get("bid1_px"),
            "ask1_px": ask1,
            "ask1_raw": row.get("ask1_px"),
            "bid1_lots": _to_float(row.get("bid1_lots")),
            "ask1_lots": _to_float(row.get("ask1_lots")),
            "bids": bids_5,
            "asks": asks_5,
            "weibi_pct": weibi_v,
            "amount_yuan": amt,
            "float_cap": _to_float(row.get("float_cap")),
            "total_cap": _to_float(row.get("total_cap")),
            "turnover": _to_float(row.get("turnover")),
            "volume_ratio": _to_float(row.get("volume_ratio")),
            "volume_lots": v_lots,
            "volume_shares": int(round(v_lots * 100.0)) if (v_lots is not None and v_lots >= 0) else None,
            "poll_at": p_at,
            "quote_at": q_at,
            "source_stream": str(row.get("source_stream") or "quotes"),
        }

    session_date = (man["coverage_document"] or {}).get("session_date")
    snap = BoardSnapshot(
        snapshot_id=man["snapshot_id"],
        dataset_id=str(man["dataset_id"]),
        manifest_version=int(man["manifest_version"]),
        content_hash=chash,
        session_date=str(session_date) if session_date else None,
        ready_at=_as_utc(man["ready_at"]),
        latest_quote_at=latest_q,
        latest_poll_at=latest_p,
        by_code=by_code,
        breadth={
            "quoted_count": len(by_code),
            "up_count": up_cnt,
            "down_count": down_cnt,
            "flat_count": flat_cnt,
            "limit_up_count": lu_cnt,
            "limit_down_count": ld_cnt,
            "total_amount_yuan": _fmt_num(total_amt, 2) if total_amt > 0 else None,
            "avg_pct_chg": _fmt_num(pct_sum / pct_n, 2) if pct_n > 0 else None,
            "quote_session_date": str(session_date) if session_date else None,
            "latest_quote_at": contracts.utc_z(latest_q or latest_p),
            "manifest_version": int(man["manifest_version"]),
        },
    )
    with _BOARD_LOCK:
        if len(_BOARD_CACHE) > 4:
            _BOARD_CACHE.clear()
        _BOARD_CACHE[ckey] = snap
    return snap


def load_latest_ext_quotes(conn: psycopg.Connection, lake: LakeStore) -> ExtSnapshot | None:
    """Load latest ``ext_quote_snapshots`` (index futures, gold, oil, CNH, A50), cached by hash."""
    man = conn.execute(
        "SELECT manifest_version, content_hash, ready_at, coverage_document"
        " FROM market.dataset_manifest"
        " WHERE dataset_id = 'ext_quote_snapshots' AND manifest_state = 'READY'"
        " ORDER BY coverage_document->>'session_date' DESC NULLS LAST, manifest_version DESC LIMIT 1"
    ).fetchone()
    if not man or not man["content_hash"]:
        return None

    chash = str(man["content_hash"])
    ckey = (str(lake.root.resolve()), chash)
    with _EXT_LOCK:
        hit = _EXT_CACHE.get(ckey)
        if hit is not None:
            return hit

    try:
        mref = lake.read_manifest(chash)
        paths = [lake.root / m["path"] for m in mref.members[-2:] if (lake.root / m["path"]).exists()]
        if not paths:
            return None
        frames = [pl.read_parquet(p) for p in paths]
        df = pl.concat(frames, how="diagonal_relaxed") if len(frames) > 1 else frames[0]
        if df.height == 0 or "symbol" not in df.columns:
            return None
        sort_cols = [c for c in ("poll_at", "quote_at") if c in df.columns]
        if sort_cols:
            df = df.sort(sort_cols).group_by("symbol", maintain_order=False).last()
        else:
            df = df.unique(subset=["symbol"], keep="last")
    except Exception:
        return None

    items: list[dict[str, Any]] = []
    etf_by_sym: dict[str, dict[str, Any]] = {}
    core_etf_set = set(CORE_BROAD_ETFS)
    for row in df.iter_rows(named=True):
        sym = str(row.get("symbol") or "").strip()
        px = _to_float(row.get("price"))
        prev = _to_float(row.get("prev_close"))
        if not sym or px is None or px <= 0:
            continue
        pct = ((px / prev - 1.0) * 100.0) if (prev and prev > 0) else None
        q_at = _as_utc(row.get("quote_at")) or _as_utc(row.get("poll_at"))
        amt = _to_float(row.get("amount"))
        if amt is None:
            amt = _to_float(row.get("amount_yuan"))
        items.append({
            "symbol": sym,
            "name": str(row.get("name") or sym),
            "asset": str(row.get("asset") or ""),
            "price": _fmt_num(px, 2),
            "prev_close": _fmt_num(prev, 2),
            "pct_chg": _fmt_num(pct, 2),
            "quote_at": _fmt_utc_z(q_at),
        })
        if sym in core_etf_set:
            etf_by_sym[sym] = {
                "symbol": sym,
                "name": str(row.get("name") or sym),
                "price": px,
                "prev_close": prev,
                "pct_chg": pct,
                "amount_yuan": amt,
            }
    items.sort(key=lambda x: (x["asset"], x["symbol"]))
    etf_items = tuple(etf_by_sym[s] for s in CORE_BROAD_ETFS if s in etf_by_sym)
    sess = (man["coverage_document"] or {}).get("session_date")
    snap = ExtSnapshot(
        manifest_version=int(man["manifest_version"]),
        content_hash=chash,
        session_date=str(sess) if sess else None,
        ready_at=_as_utc(man["ready_at"]),
        items=tuple(items),
        etf_items=etf_items,
    )
    with _EXT_LOCK:
        if len(_EXT_CACHE) > 4:
            _EXT_CACHE.clear()
        _EXT_CACHE[ckey] = snap
    return snap


def _load_prior_etf_totals(
    conn: psycopg.Connection,
    lake: LakeStore,
    current_session_date: str | None,
) -> list[float]:
    """Load up to 20 strictly prior sessions' 7-ETF daily total turnover (CNY) for volume-surge baseline."""
    ckey = (str(lake.root.resolve()), current_session_date or "latest")
    now_m = time.monotonic()
    with _PRIOR_ETF_LOCK:
        hit = _PRIOR_ETF_CACHE.get(ckey)
        if hit is not None and now_m - hit[0] <= _ETF_BASELINE_TTL_SECONDS:
            return list(hit[1])

    by_date: dict[str, float] = {}
    # 1) Optional frozen seed (2026-09-29..2026-11-09 from fwdlog_data/etf_amount_seed.csv)
    try:
        if _ETF_SEED_PATH.exists():
            with _ETF_SEED_PATH.open("r", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    d_str = str(row.get("date") or "").strip()[:10]
                    amt = _to_float(row.get("amount"))
                    if d_str and amt is not None and amt > 0:
                        if not current_session_date or d_str < current_session_date:
                            by_date[d_str] = amt
    except Exception:
        pass

    # 2) Recorded prior ext_quote_snapshots sessions (overwrite seed on matching date)
    try:
        if current_session_date:
            mans = conn.execute(
                "SELECT DISTINCT ON (coverage_document->>'session_date')"
                " coverage_document->>'session_date' AS sdate, content_hash"
                " FROM market.dataset_manifest"
                " WHERE dataset_id = 'ext_quote_snapshots' AND manifest_state = 'READY'"
                "   AND coverage_document->>'session_date' IS NOT NULL"
                "   AND coverage_document->>'session_date' < %s"
                " ORDER BY coverage_document->>'session_date' DESC, manifest_version DESC"
                " LIMIT 25",
                (current_session_date,),
            ).fetchall()
        else:
            mans = conn.execute(
                "SELECT DISTINCT ON (coverage_document->>'session_date')"
                " coverage_document->>'session_date' AS sdate, content_hash"
                " FROM market.dataset_manifest"
                " WHERE dataset_id = 'ext_quote_snapshots' AND manifest_state = 'READY'"
                "   AND coverage_document->>'session_date' IS NOT NULL"
                " ORDER BY coverage_document->>'session_date' DESC, manifest_version DESC"
                " LIMIT 25"
            ).fetchall()

        core_list = list(CORE_BROAD_ETFS)
        for m in mans:
            sdate = str(m.get("sdate") or "").strip()[:10]
            chash = str(m.get("content_hash") or "")
            if not sdate or not chash:
                continue
            try:
                mref = lake.read_manifest(chash)
                cand_paths = [lake.root / mm["path"] for mm in mref.members[-2:] if (lake.root / mm["path"]).exists()]
                if not cand_paths:
                    continue
                frames = [pl.read_parquet(p) for p in cand_paths]
                df = pl.concat(frames, how="diagonal_relaxed") if len(frames) > 1 else frames[0]
                if df.height == 0 or "symbol" not in df.columns:
                    continue
                amt_col = "amount" if "amount" in df.columns else ("amount_yuan" if "amount_yuan" in df.columns else None)
                if not amt_col:
                    continue
                etf_df = df.filter(pl.col("symbol").is_in(core_list))
                if etf_df.height == 0:
                    continue
                sort_cols = [c for c in ("poll_at", "quote_at") if c in etf_df.columns]
                if sort_cols:
                    etf_df = etf_df.sort(sort_cols).group_by("symbol", maintain_order=False).last()
                else:
                    etf_df = etf_df.unique(subset=["symbol"], keep="last")
                tot = 0.0
                for val in etf_df[amt_col].to_list():
                    fv = _to_float(val)
                    if fv is not None and fv > 0:
                        tot += fv
                if tot > 0:
                    by_date[sdate] = tot
            except Exception:
                continue
    except Exception:
        pass

    ordered = [by_date[k] for k in sorted(by_date.keys())][-20:]
    with _PRIOR_ETF_LOCK:
        if len(_PRIOR_ETF_CACHE) > 8:
            _PRIOR_ETF_CACHE.clear()
        _PRIOR_ETF_CACHE[ckey] = (now_m, ordered)
    return list(ordered)


def _load_hs300_ret20_pct(
    conn: psycopg.Connection,
    lake: LakeStore,
    current_session_date: str | None,
) -> float | None:
    """Compute prior 20-trading-day HS300 return (%) before ``current_session_date`` (strict PIT)."""
    ckey = (str(lake.root.resolve()), current_session_date or "latest")
    now_m = time.monotonic()
    with _HS300_LOCK:
        hit = _HS300_CACHE.get(ckey)
        if hit is not None and now_m - hit[0] <= _ETF_BASELINE_TTL_SECONDS:
            return hit[1]

    ret20: float | None = None
    try:
        mans = conn.execute(
            "SELECT dataset_id, content_hash FROM market.dataset_manifest"
            " WHERE dataset_id IN ('index_bars_native_1d', 'index_bars_legacy_1d') AND manifest_state = 'READY'"
            " ORDER BY CASE WHEN dataset_id = 'index_bars_native_1d' THEN 0 ELSE 1 END,"
            "   ready_at DESC NULLS LAST, manifest_version DESC"
            " LIMIT 2"
        ).fetchall()
        for m in mans:
            chash = str(m.get("content_hash") or "")
            if not chash:
                continue
            try:
                mref = lake.read_manifest(chash)
                paths = [lake.root / mm["path"] for mm in mref.members if str(mm.get("path", "")).endswith(".parquet") and (lake.root / mm["path"]).exists()]
                if not paths:
                    continue
                lf = pl.scan_parquet(paths)
                cols = lf.collect_schema().names()
                date_col = "date" if "date" in cols else ("trade_date" if "trade_date" in cols else None)
                close_col = "close" if "close" in cols else ("close_price" if "close_price" in cols else None)
                if not date_col or not close_col or "symbol" not in cols:
                    continue
                df = (
                    lf.filter(pl.col("symbol").is_in(["000300", "sh000300"]))
                    .select([pl.col(date_col).alias("d"), pl.col(close_col).cast(pl.Float64).alias("c")])
                    .drop_nulls()
                    .sort("d")
                    .unique(subset=["d"], keep="last")
                    .sort("d")
                    .collect()
                )
                if df.height < 21:
                    continue
                if current_session_date:
                    try:
                        cur_d = date.fromisoformat(current_session_date[:10])
                        pre_df = df.filter(pl.col("d") < cur_d)
                        if pre_df.height >= 21:
                            df = pre_df
                    except ValueError:
                        pass
                closes = df["c"].to_list()
                if len(closes) >= 21 and closes[-21] and closes[-21] > 0:
                    ret20 = (float(closes[-1]) / float(closes[-21]) - 1.0) * 100.0
                    break
            except Exception:
                continue
    except Exception:
        ret20 = None

    with _HS300_LOCK:
        if len(_HS300_CACHE) > 8:
            _HS300_CACHE.clear()
        _HS300_CACHE[ckey] = (now_m, ret20)
    return ret20


def get_etf_hardware_pulse(
    conn: psycopg.Connection,
    lake: LakeStore,
    *,
    board: BoardSnapshot | None = None,
    ext_snap: ExtSnapshot | None = None,
    meta_idx: InstrumentMetaIndex | None = None,
) -> dict[str, Any]:
    """Compute live Broad-Based ETF volume surge & Tech Hardware resonance pulse."""
    b = board if board is not None else load_latest_board(conn, lake)
    ext = ext_snap if ext_snap is not None else load_latest_ext_quotes(conn, lake)
    meta = meta_idx if meta_idx is not None else _load_instrument_meta(conn)

    sess_date = (ext.session_date if ext else None) or (b.session_date if b else None)
    prior_totals = _load_prior_etf_totals(conn, lake, sess_date)
    hs300_r20 = _load_hs300_ret20_pct(conn, lake, sess_date)
    mkt_avg = _to_float((b.breadth or {}).get("avg_pct_chg")) if b else None

    hw_rows: list[tuple[float, float, dict[str, Any]]] = []
    hw_up = 0
    hw_pct_sum = 0.0
    hw_pct_n = 0
    if b is not None:
        for code, qrow in b.by_code.items():
            info = meta.by_code.get(code)
            if not info or info.get("is_risk_warning"):
                continue
            if not is_tech_hardware_sector(info.get("sector_node"), info.get("sector_display")):
                continue
            pct = _to_float(qrow.get("pct_chg"))
            px = _to_float(qrow.get("price"))
            amt = _to_float(qrow.get("amount_yuan")) or 0.0
            if pct is not None:
                hw_pct_sum += pct
                hw_pct_n += 1
                if pct > 0.005:
                    hw_up += 1
                hw_rows.append((
                    pct,
                    amt,
                    {
                        "instrument_id": info["instrument_id"],
                        "symbol": code,
                        "display_name": info["display_name"],
                        "price": _fmt_num(px, 2),
                        "pct_chg": _fmt_num(pct, 2),
                    },
                ))
    hw_rows.sort(key=lambda x: (-x[0], -x[1]))
    hw_stats = {
        "count": hw_pct_n,
        "up_ratio_pct": (100.0 * hw_up / hw_pct_n) if hw_pct_n > 0 else None,
        "avg_pct_chg": (hw_pct_sum / hw_pct_n) if hw_pct_n > 0 else None,
        "leaders": [r[2] for r in hw_rows[:5]],
    }
    res = evaluate_etf_hardware_pulse(
        etf_items=ext.etf_items if ext else (),
        prior_daily_totals_yuan=prior_totals,
        market_avg_pct=mkt_avg,
        hs300_ret20_pct=hs300_r20,
        tech_hw_stats=hw_stats,
    )
    res["session_date"] = sess_date
    return res


def _qrow_from_all_a(raw_q: dict[str, Any]) -> dict[str, Any]:
    """Normalize a compact ``all_a_quotes_by_code.json`` entry into the same dict layout as ``board.by_code``."""
    qt_dt = None
    q_iso = raw_q.get("quote_at_utc")
    if q_iso:
        try:
            qt_dt = datetime.fromisoformat(str(q_iso).replace("Z", "+00:00"))
        except Exception:
            qt_dt = None
    px = _to_float(raw_q.get("price"))
    return {
        "code": raw_q.get("code"),
        "name": raw_q.get("name"),
        "price": px,
        "price_raw": f"{px:.3f}" if px is not None else None,
        "prev_close": _to_float(raw_q.get("prev_close")),
        "open": _to_float(raw_q.get("open")),
        "high": _to_float(raw_q.get("high")),
        "low": _to_float(raw_q.get("low")),
        "pct_chg": _to_float(raw_q.get("pct_chg")),
        "amount_yuan": _to_float(raw_q.get("amount_yuan")),
        "volume_shares": raw_q.get("volume_shares"),
        "turnover": _to_float(raw_q.get("turnover")),
        "volume_ratio": _to_float(raw_q.get("volume_ratio")),
        "pe_ttm": _to_float(raw_q.get("pe_ttm")),
        "pb": _to_float(raw_q.get("pb")),
        "total_cap_yi": _to_float(raw_q.get("total_cap_yi")),
        "float_cap_yi": _to_float(raw_q.get("float_cap_yi")),
        "limit_status": raw_q.get("limit_status") or "normal",
        "quote_at": qt_dt,
        "poll_at": qt_dt,
        "session_date": qt_dt.astimezone(CST).strftime("%Y-%m-%d") if qt_dt else None,
        "_source": "all_a_market",
    }


def _apply_fast_quote(
    base: dict[str, Any] | None, code: str, fast_ov: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Merge a current overlay without mutating a shared snapshot or replacing a dated quote with an older one."""
    if not fast_ov:
        return base
    px = _to_float(fast_ov.get("price"))
    if px is None or px <= 0:
        return base
    ov_dt = _as_utc(fast_ov.get("refreshed_at_utc"))
    base_dt = _as_utc(base.get("quote_at") or base.get("poll_at")) if base else None
    if base_dt is not None and (ov_dt is None or ov_dt < base_dt):
        return base
    merged = dict(base) if base else {"code": code, "_source": "fast_overlay"}
    merged["price"] = px
    merged["price_raw"] = f"{px:.3f}"
    for src_k, dst_k in (
        ("prev_close", "prev_close"),
        ("open", "open"),
        ("high", "high"),
        ("low", "low"),
        ("pct_chg", "pct_chg"),
        ("amount_yuan", "amount_yuan"),
        ("turnover_pct", "turnover"),
        ("pe_ttm", "pe_ttm"),
        ("pb", "pb"),
        ("total_cap_yi", "total_cap_yi"),
        ("float_cap_yi", "float_cap_yi"),
        ("weibi_pct", "weibi_pct"),
    ):
        if fast_ov.get(src_k) is not None:
            merged[dst_k] = fast_ov[src_k]
    if fast_ov.get("volume") is not None:
        v_lots = _to_float(fast_ov.get("volume"))
        if v_lots is not None and v_lots >= 0:
            merged["volume_lots"] = v_lots
            merged["volume_shares"] = int(round(v_lots * 100.0))
    if fast_ov.get("bids"):
        merged["bids"] = fast_ov["bids"]
        merged["bid1_px"] = fast_ov["bids"][0]["price"]
        merged["bid1_raw"] = f"{fast_ov['bids'][0]['price']:.3f}"
        merged["bid1_lots"] = fast_ov["bids"][0]["lots"]
    if fast_ov.get("asks"):
        merged["asks"] = fast_ov["asks"]
        merged["ask1_px"] = fast_ov["asks"][0]["price"]
        merged["ask1_raw"] = f"{fast_ov['asks'][0]['price']:.3f}"
        merged["ask1_lots"] = fast_ov["asks"][0]["lots"]
    if ov_dt is not None:
        merged["quote_at"] = ov_dt
        merged["poll_at"] = ov_dt
        merged["session_date"] = ov_dt.astimezone(CST).strftime("%Y-%m-%d")
    return merged


def _resolve_stock_qrow(
    lake: LakeStore,
    board: BoardSnapshot | None,
    code: str | None,
    board_code: str | None = None,
    *,
    allow_network: bool = False,
) -> dict[str, Any] | None:
    """Resolve live quote across fast 5s overlay -> 60s board -> full-A 5,579 snapshot -> single-stock Tencent qt."""
    if not code or board_code == "index":
        return None
    base: dict[str, Any] | None = None
    if board and code in board.by_code:
        base = dict(board.by_code[code])

    all_a_row: dict[str, Any] | None = None
    fast_ov: dict[str, Any] | None = None
    try:
        from pulse.application import all_a_market_service as AAM

        fast_quotes, _, _ = AAM.get_fast_quote_overlay()
        fast_ov = fast_quotes.get(code)
        all_a = AAM.load_all_a_quotes_by_code(lake.root)
        raw_q = all_a.get(code)
        if raw_q:
            all_a_row = _qrow_from_all_a(raw_q)
    except Exception:
        all_a_row = None
        fast_ov = None

    if base is None and all_a_row is not None:
        base = dict(all_a_row)
    elif base is not None and all_a_row is not None:
        # Enrich board row with FREE Sina valuation (PE/PB/market caps) when missing from 60s parquet
        for k in ("pe_ttm", "pb", "total_cap_yi", "float_cap_yi"):
            if base.get(k) is None and all_a_row.get(k) is not None:
                base[k] = all_a_row[k]

    base = _apply_fast_quote(base, code, fast_ov)
    if base is not None:
        return base

    if allow_network:
        try:
            from pulse.application import stock_hydrator_service as SH

            hq = SH.hydrate_live_quote(code, board_code, allow_network=True)
            if hq:
                px = _to_float(hq.get("price"))
                hq["price_raw"] = f"{px:.3f}" if px is not None else None
                return hq
        except Exception:
            pass
    return None


def get_live_quote_record(
    conn: psycopg.Connection,
    lake: LakeStore,
    instrument_id: UUID,
    now: datetime,
) -> tuple[dict[str, Any], str, list[dict[str, Any]], list[dict[str, Any]]] | None:
    """Build a strict ``QuoteSnapshot`` from ``quote_snapshots_60s`` / full-A 5,574 snapshot / Tencent qt.

    NEVER substitutes daily close prices; returns ``None`` if no genuine intraday quote exists.
    """
    board = load_latest_board(conn, lake)
    meta_idx = _load_instrument_meta(conn)
    info = meta_idx.by_iid.get(str(instrument_id))
    board_code = info.get("board_code") if info else None
    if board_code == "index":
        return None
    code = _normalize_a_code(info["symbol"]) if info else None
    if not code:
        st_row = conn.execute(
            "SELECT board_code FROM core.instrument_state WHERE instrument_id=%s"
            " ORDER BY effective_from DESC, state_version DESC LIMIT 1",
            (instrument_id,),
        ).fetchone()
        if st_row and st_row["board_code"] == "index":
            return None
        board_code = st_row["board_code"] if st_row else None
        alias = conn.execute(
            "SELECT source_symbol FROM core.instrument_alias WHERE instrument_id=%s"
            " ORDER BY CASE WHEN source_symbol ~ '^[0-9]{6}$' THEN 0 ELSE 1 END, effective_from DESC LIMIT 1",
            (instrument_id,),
        ).fetchone()
        code = _normalize_a_code(alias["source_symbol"]) if alias and alias["source_symbol"] else None
    if not code:
        return None

    qrow = _resolve_stock_qrow(lake, board, code, board_code, allow_network=True)
    if qrow is None:
        return None

    last_px = _pos_dec_str(qrow.get("price_raw") or qrow.get("price"))
    bid_px = _pos_dec_str(qrow.get("bid1_raw"))
    ask_px = _pos_dec_str(qrow.get("ask1_raw"))
    if last_px is None and bid_px is None and ask_px is None:
        return None

    bid_lots = qrow.get("bid1_lots")
    ask_lots = qrow.get("ask1_lots")
    bid_vol = int(round(bid_lots * 100)) if (bid_lots is not None and bid_lots >= 0) else None
    ask_vol = int(round(ask_lots * 100)) if (ask_lots is not None and ask_lots >= 0) else None

    event_time = qrow.get("quote_at") or qrow.get("poll_at")
    board_ready = board.ready_at if board else None
    first_seen = qrow.get("poll_at") or event_time or board_ready or now
    avail_at = board_ready or first_seen
    if avail_at < first_seen:
        first_seen = avail_at

    td_str = qrow.get("session_date") or (board.session_date if board else None)
    td_val: date | None = None
    if td_str:
        try:
            td_val = date.fromisoformat(str(td_str)[:10])
        except ValueError:
            td_val = None

    ref_time = event_time or first_seen
    if ref_time is None:
        fresh = "unknown"
    else:
        fresh = "current" if (now - ref_time).total_seconds() <= LIVE_STALE_AFTER_SECONDS else "stale"

    def _fq_entry(present: bool) -> dict[str, Any]:
        return {
            "status": "observed" if present else "missing",
            "value_origin": "alternate_source" if present else "not_available",
            "reason": None if present else "not_present_in_intraday_snapshot",
            "raw_object_id": None,
        }

    fq = {
        "last_price_raw": _fq_entry(last_px is not None),
        "bid_price_raw": _fq_entry(bid_px is not None),
        "ask_price_raw": _fq_entry(ask_px is not None),
        "bid_volume_shares": _fq_entry(bid_vol is not None),
        "ask_volume_shares": _fq_entry(ask_vol is not None),
    }
    quality = "valid" if (last_px and (bid_px or ask_px)) else "partial"
    snap_id = board.snapshot_id if board else uuid.uuid5(_LIVE_QUOTE_NS, f"all_a:{code}")
    man_ver = max(1, board.manifest_version) if board else 1
    obs_id = uuid.uuid5(_LIVE_QUOTE_NS, f"{snap_id}:{code}:{ref_time.isoformat() if ref_time else 'none'}")

    is_all_a = qrow.get("_source") == "all_a_market"
    q = {
        "instrument_id": instrument_id,
        "source_id": "sina_all_a_market" if is_all_a else "pulse_intraday_recorder",
        "endpoint_id": "hs_a_breadth" if is_all_a else "quote_snapshots_60s",
        "source_schema_version": "1.0.0",
        "mapping_version": "1.0.0",
        "observation_id": obs_id,
        "live_quote_version": man_ver,
        "trade_date": td_val,
        "source_event_time": event_time,
        "first_seen_at": first_seen,
        "available_at": avail_at,
        "currency": "CNY",
        "adjustment_mode": "raw",
        "last_price_raw": last_px,
        "bid_price_raw": bid_px,
        "ask_price_raw": ask_px,
        "bid_volume_shares": bid_vol,
        "ask_volume_shares": ask_vol,
        "quality_status": quality,
        "field_quality": fq,
    }
    snap = {
        "quote_snapshot_id": snap_id,
        "quote_policy_version": QUOTE_POLICY_VERSION,
        "quote": q,
        "freshness_state": fresh,
        "freshness_evaluated_at": now,
    }
    warnings = [{
        "code": "QUOTE_FROM_INTRADAY_RECORDING",
        "message": "报价取自全A实时行情快照（非逐笔成交）" if is_all_a else "报价取自全市场盘中60秒快照录制集（quote_snapshots_60s），非逐笔行情",
        "affected_component": "quote",
        "evidence_ref": str(snap_id),
    }]
    refs = [{
        "snapshot_id": snap_id,
        "dataset_id": "sina_all_a_market" if is_all_a else (board.dataset_id if board else "quote_snapshots_60s"),
        "manifest_version": man_ver,
        "content_hash": board.content_hash if board else "all_a_live",
    }]
    return snap, fresh, warnings, refs


def get_live_quotes_batch(
    conn: psycopg.Connection,
    lake: LakeStore,
    instrument_ids: Sequence[UUID],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Lightweight batch real-time quote lookup for frontend watchlists & Nexus Hub cards."""
    now_utc = (now or datetime.now(UTC)).astimezone(UTC)
    clock = market_session_clock(now_utc)
    board = load_latest_board(conn, lake)
    meta_idx = _load_instrument_meta(conn)

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for iid in instrument_ids[:120]:
        iid_s = str(iid)
        if iid_s in seen:
            continue
        seen.add(iid_s)
        info = meta_idx.by_iid.get(iid_s)
        bd_code = info.get("board_code") if info else None
        if bd_code == "index":
            continue
        code = info["symbol"] if info else None
        qrow = _resolve_stock_qrow(lake, board, code, bd_code, allow_network=(len(instrument_ids) <= 3))
        if qrow is None:
            continue
        ref_t = qrow.get("quote_at") or qrow.get("poll_at")
        fresh = "unknown" if ref_t is None else ("current" if (now_utc - ref_t).total_seconds() <= LIVE_STALE_AFTER_SECONDS else "stale")
        items.append({
            "instrument_id": iid_s,
            "symbol": code,
            "display_name": info["display_name"] if info else (qrow.get("name") or code),
            "price": _fmt_num(qrow.get("price"), 2),
            "prev_close": _fmt_num(qrow.get("prev_close"), 2),
            "pct_chg": _fmt_num(qrow.get("pct_chg"), 2),
            "open": _fmt_num(qrow.get("open"), 2),
            "high": _fmt_num(qrow.get("high"), 2),
            "low": _fmt_num(qrow.get("low"), 2),
            "amount_yuan": _fmt_num(qrow.get("amount_yuan"), 2),
            "turnover_pct": _fmt_num(qrow.get("turnover"), 2),
            "volume_ratio": _fmt_num(qrow.get("volume_ratio"), 2),
            "limit_status": qrow.get("limit_status") or "unknown",
            "quote_at": contracts.utc_z(ref_t),
            "freshness_state": fresh,
        })

    return contracts.to_wire({
        "session_clock": clock,
        "quote_session_date": board.session_date if board else None,
        "latest_quote_at": contracts.utc_z((board.latest_quote_at or board.latest_poll_at) if board else None),
        "manifest_version": board.manifest_version if board else None,
        "items": items,
    })


def _fmt_utc_z(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, str):
        return v
    return contracts.utc_z(v)


def _entry_zone_eval(
    price: float | None,
    e_lo: float | None,
    e_hi: float | None,
    stop: float | None,
    target: float | None,
) -> tuple[str, float | None]:
    if price is None or price <= 0 or (e_lo is None and e_hi is None):
        return "none", None
    lo = e_lo if e_lo is not None else e_hi
    hi = e_hi if e_hi is not None else e_lo
    assert lo is not None and hi is not None
    mid = 0.5 * (lo + hi)
    dist_pct = ((price - mid) / mid) * 100.0 if mid > 0 else None
    if stop is not None and price <= stop:
        return "below_stop", dist_pct
    if target is not None and price >= target:
        return "above_target", dist_pct
    if lo * 0.995 <= price <= hi * 1.005:
        return "in_zone", dist_pct
    if lo * 0.97 <= price <= hi * 1.03:
        return "near_zone", dist_pct
    return ("below_zone" if price < lo else "above_zone"), dist_pct


def compute_live_futures_basis(ext_snap: ExtSnapshot | None) -> dict[str, Any]:
    """Compute real-time CFFEX index futures basis (IF/IH/IC/IM 贴水/升水率) & global macro from ext_quote_snapshots (0 extra HTTP)."""
    if ext_snap is None or not ext_snap.items:
        return {"ready": False, "futures": [], "global_macro": [], "summary_cn": "暂无股指期货与外盘快照"}
    by_sym = {str(it.get("symbol") or ""): it for it in ext_snap.items}

    # Match front-month contract (lowest YYYYMM suffix) for each CFFEX family against its exact spot index
    specs = (
        ("IH", "上证50期指", "sh000016", "上证50"),
        ("IF", "沪深300期指", "sh000300", "沪深300"),
        ("IC", "中证500期指", "sh000905", "中证500"),
        ("IM", "中证1000期指", "sh000852", "中证1000"),
    )
    fut_rows: list[dict[str, Any]] = []
    im_basis_pct: float | None = None
    im_pct_chg: float | None = None
    for prefix, label, spot_sym, spot_label in specs:
        cands = sorted(s for s in by_sym if s.startswith(prefix) and len(s) == 6 and s[2:].isdigit())
        if not cands:
            continue
        front = by_sym[cands[0]]
        spot = by_sym.get(spot_sym)
        f_px = _to_float(front.get("price"))
        s_px = _to_float((spot or {}).get("price"))
        f_pct = _to_float(front.get("pct_chg"))
        basis_pts = round(f_px - s_px, 2) if (f_px and s_px and s_px > 0) else None
        basis_pct = round(((f_px - s_px) / s_px) * 100.0, 2) if (f_px and s_px and s_px > 0) else None
        if prefix == "IM":
            im_basis_pct = basis_pct
            im_pct_chg = f_pct
        state_cn = "平水"
        if basis_pct is not None:
            if basis_pct <= -0.60:
                state_cn = "深度贴水（空头对冲重）"
            elif basis_pct <= -0.15:
                state_cn = "贴水"
            elif basis_pct >= 0.15:
                state_cn = "升水（多头情绪强）"
        fut_rows.append({
            "contract": cands[0],
            "label": label,
            "spot_label": spot_label,
            "price": _fmt_num(f_px, 2),
            "pct_chg": _fmt_num(f_pct, 2),
            "spot_price": _fmt_num(s_px, 2),
            "basis_points": _fmt_num(basis_pts, 2),
            "basis_pct": _fmt_num(basis_pct, 2),
            "state_cn": state_cn,
            "quote_at": front.get("quote_at"),
        })

    macro_specs = (
        ("hf_HSI", "恒生指数期货"),
        ("hf_GC", "纽约黄金"),
        ("hf_CL", "纽约原油"),
        ("em_CN00Y", "富时中国A50"),
        ("em_USDCNH", "离岸人民币"),
    )
    macro_rows: list[dict[str, Any]] = []
    for sym, label in macro_specs:
        it = by_sym.get(sym)
        if not it:
            continue
        macro_rows.append({
            "symbol": sym,
            "label": label,
            "price": it.get("price"),
            "pct_chg": it.get("pct_chg"),
            "quote_at": it.get("quote_at"),
        })

    if im_basis_pct is not None and (im_basis_pct <= -0.60 or (im_pct_chg is not None and im_pct_chg <= -1.8)):
        summary_cn = (
            f"中证1000期指贴水 {im_basis_pct:+.2f}%（日内 {im_pct_chg:+.2f}%），"
            "小微盘量化空头对冲压力显著，严防中小盘跟风杀跌。"
            if im_pct_chg is not None
            else f"中证1000期指贴水 {im_basis_pct:+.2f}%，小微盘对冲情绪偏谨慎。"
        )
    elif fut_rows:
        summary_cn = "四大股指期货升贴水处于常规区间，对冲端未见极端单边抛压。"
    else:
        summary_cn = "暂无股指期货实时基差快照。"

    return {
        "ready": bool(fut_rows or macro_rows),
        "session_date": ext_snap.session_date,
        "futures": fut_rows,
        "global_macro": macro_rows,
        "im_basis_pct": im_basis_pct,
        "im_pct_chg": im_pct_chg,
        "summary_cn": summary_cn,
    }


def apply_live_regime_overlay(
    base_regime: dict[str, Any] | None,
    all_a_market: dict[str, Any] | None,
    futures_basis: dict[str, Any] | None,
    now_utc: datetime,
) -> tuple[dict[str, Any], bool]:
    """Fuse TODAY'S live full-A breadth + CFFEX IM pressure + Friday overnight guard onto market_regime.

    Returns ``(updated_regime, is_live_panic)``.
    """
    reg = dict(base_regime or {})
    now_cst = now_utc.astimezone(CST)
    is_friday = (now_cst.weekday() == 4)
    b = (all_a_market or {}).get("breadth") or {}
    active = int(b.get("active_traded") or 0)
    up = int(b.get("up") or 0)
    down = int(b.get("down") or 0)
    ld = int(b.get("limit_down") or 0)
    med = _to_float(b.get("median_pct_chg"))
    up_ratio = (up / active * 100.0) if active >= 1000 else None
    im_pct = _to_float((futures_basis or {}).get("im_pct_chg"))
    im_basis = _to_float((futures_basis or {}).get("im_basis_pct"))

    is_live_panic = bool(
        up_ratio is not None
        and (
            (up_ratio < 20.0 and (ld >= 18 or (med is not None and med <= -1.5)))
            or (up_ratio < 15.0 and down >= 4200)
        )
    )
    if up_ratio is not None:
        reg["live_up_ratio_pct"] = f"{up_ratio:.1f}"
        reg["live_limit_down"] = ld
        reg["live_median_pct_chg"] = f"{med:+.2f}" if med is not None else None
    reg["friday_overnight_guard"] = is_friday

    if is_live_panic:
        reg["live_intraday_override"] = True
        reg["code"] = "defensive_bear"
        reg["curve_gate_active"] = True
        reg["recommended_exposure_pct"] = "15%"
        fri_note = " · 周五严防隔夜跳空" if is_friday else ""
        reg["label"] = f"极端普跌防守 · 控仓避险{fri_note}"
        im_note = f"，中证1000期指 {im_pct:+.2f}%（贴水 {im_basis:+.2f}%）" if (im_pct is not None and im_basis is not None) else ""
        reg["summary"] = (
            f"今日实盘全A仅 {up}/{active} 家上涨（占比 {up_ratio:.1f}%）、跌停 {ld} 家、中位数 {med:+.2f}%{im_note}；"
            "已实时触发盘中防守闸门，总仓位建议压降至 15% 以内，禁追高、只留低波抗跌核心或轻仓等待冰点企稳。"
            + ("（实证统计周五主板高换手股隔夜胜率最低，尾盘切忌盲目博弈隔夜。）" if is_friday else "")
        )
    elif is_friday and now_cst.hour >= 11:
        reg["live_intraday_override"] = False
        old_sum = str(reg.get("summary") or "")
        if "周五" not in old_sum:
            reg["summary"] = (old_sum + "（提示：今日周五，历史实证主板高换手股隔夜胜率偏弱，下午切忌追高博隔夜。）").strip()
    return reg, is_live_panic
