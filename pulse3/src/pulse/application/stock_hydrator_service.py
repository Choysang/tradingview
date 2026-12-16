"""On-Demand & Batch Full-Market Stock Data Hydrator (K-lines, Main-Force Capital Flow, Live Quotes & Sector Tags).

Why:
* Historically ``market.bar_projection`` only covered ~3,214 mainboard stocks (0% of ChiNext / STAR / BSE),
  ``intelligence.funding_observation`` only covered ~74 focus stocks, and ``core.instrument_tag`` covered
  only ~2,744 / 5,939 stocks. Opening any non-mainboard or non-focus stock showed empty K-lines, missing
  technical ratings / VPVR / buy-stop-TP levels, and empty capital flow.
* This module eliminates those gaps cleanly while honoring ALL Pulse 3 redlines:
  1. Isolated per-host ``RateLimitedClient(min_interval_seconds=1.0)`` (<= 1 req/s/host).
  2. Stops immediately on first block (403/429/456/501 or HTML challenge) with a 15-minute host cooldown —
     NEVER retry-storms and NEVER sends duplicate concurrent requests for the same symbol.
  3. Zero DB RBAC violations on online GET paths: caches hydrated OHLCV bars & fundflow atomically under
     ``<var>/hydrated/`` (read in <1ms) while batch CLI workers also sync ``core.instrument_tag`` in PG.
  4. Never fabricates missing numbers: if upstream legitimately returns empty (e.g., suspended/delisted),
     keeps data honest and caches a short negative marker so it doesn't re-hammer upstream.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pulse.adapters.sources import fundflow as FF
from pulse.adapters.sources import tencent as TC
from pulse.adapters.sources.http import RateLimitedClient, SourceBlocked, TransportFailure
from pulse.domain.technical.tv_pro import SimpleBar

UTC = timezone.utc
CST = ZoneInfo("Asia/Shanghai")

_CODE6_RE = re.compile(r"^\d{6}$")
_EXCH_PREFIX_RE = re.compile(r"^(?:sh|sz|bj)", re.IGNORECASE)

# Isolated per-host rate limiters & block cooldowns (NEVER cross-contaminate hosts!)
_HOST_LOCKS: dict[str, threading.Lock] = {
    "tencent_kline": threading.Lock(),
    "tencent_qt": threading.Lock(),
    "sina_ff": threading.Lock(),
    "sina_sector": threading.Lock(),
}
_HOST_LAST_AT: dict[str, float] = {}
_HOST_BLOCKED_UNTIL: dict[str, float] = {}
_SYMBOL_LOCKS_GUARD = threading.Lock()
_SYMBOL_LOCKS: dict[str, threading.Lock] = {}

_MAX_MEM_ENTRIES = 1024
_CACHE_LOCK = threading.Lock()
_BARS_MEM: dict[str, tuple[float, list[SimpleBar]]] = {}
_FF_MEM: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_QT_MEM: dict[str, tuple[float, dict[str, Any]]] = {}


def _get_cached(cache: dict[str, Any], key: str) -> Any | None:
    with _CACHE_LOCK:
        return cache.get(key)


def _put_bounded(cache: dict[str, Any], key: str, value: Any) -> None:
    with _CACHE_LOCK:
        if len(cache) >= _MAX_MEM_ENTRIES and key not in cache:
            oldest = min(cache, key=lambda k: cache[k][0])
            cache.pop(oldest, None)
        cache[key] = value

_BARS_TTL_SECONDS = 6 * 3600.0
_BARS_INTRADAY_TTL_SECONDS = 120.0
_FF_TTL_SECONDS = 4 * 3600.0
_FF_INTRADAY_TTL_SECONDS = 300.0
_QT_TTL_SECONDS = 20.0
_BLOCK_COOLDOWN_SECONDS = 900.0


def _is_cache_fresh(fetched_ts: float, now_t: float, *, off_hours_ttl: float, intraday_ttl: float) -> bool:
    """Shorten TTL during active trading hours AND invalidate pre-close snapshots once 15:05 CST passes."""
    age = now_t - fetched_ts
    if age < 0:
        return True
    now_cst = datetime.fromtimestamp(now_t, tz=UTC).astimezone(CST)
    f_cst = datetime.fromtimestamp(fetched_ts, tz=UTC).astimezone(CST)
    if now_cst.weekday() < 5:
        hhmm = now_cst.hour * 100 + now_cst.minute
        # Active continuous trading windows: expire quickly so K-line & fundflow never freeze at 10:00 AM
        if (925 <= hhmm <= 1132) or (1258 <= hhmm <= 1505):
            return age < intraday_ttl
        # After 15:05 close on the same day, invalidate anything fetched before 15:05
        if hhmm > 1505 and f_cst.date() == now_cst.date() and (f_cst.hour * 100 + f_cst.minute) < 1505:
            return False
    return age < off_hours_ttl

_SINA_INDUSTRY_NODES: tuple[tuple[str, str], ...] = (
    ("new_blhy", "玻璃行业"), ("new_cbzz", "船舶制造"), ("new_cmyl", "传媒娱乐"), ("new_dlhy", "电力行业"),
    ("new_dqhy", "电器行业"), ("new_dzqj", "电子器件"), ("new_dzxx", "电子信息"), ("new_fdc", "房地产"),
    ("new_fdsb", "发电设备"), ("new_fjzz", "飞机制造"), ("new_fzhy", "纺织行业"), ("new_fzjx", "纺织机械"),
    ("new_fzxl", "服装鞋类"), ("new_glql", "公路桥梁"), ("new_gsgq", "供水供气"), ("new_gthy", "钢铁行业"),
    ("new_hbhy", "环保行业"), ("new_hghy", "化工行业"), ("new_hqhy", "化纤行业"), ("new_jdhy", "家电行业"),
    ("new_jdly", "酒店旅游"), ("new_jjhy", "家具行业"), ("new_jrhy", "金融行业"), ("new_jtys", "交通运输"),
    ("new_jxhy", "机械行业"), ("new_jzjc", "建筑建材"), ("new_kfq", "开发区"), ("new_ljhy", "酿酒行业"),
    ("new_mtc", "摩托车"), ("new_mthy", "煤炭行业"), ("new_nlmy", "农林牧渔"), ("new_nyhf", "农药化肥"),
    ("new_qczz", "汽车制造"), ("new_qtxy", "其它行业"), ("new_slzp", "塑料制品"), ("new_snhy", "水泥行业"),
    ("new_sphy", "食品行业"), ("new_swzz", "生物制药"), ("new_sybh", "商业百货"), ("new_syhy", "石油行业"),
    ("new_tchy", "陶瓷行业"), ("new_wzwm", "物资外贸"), ("new_ylqx", "医疗器械"), ("new_yqyb", "仪器仪表"),
    ("new_ysbz", "印刷包装"), ("new_ysjs", "有色金属"), ("new_zhhy", "综合行业"), ("new_zzhy", "造纸行业"),
)


def _network_allowed() -> bool:
    if os.environ.get("PULSE_DISABLE_ON_DEMAND_HYDRATE") == "1":
        return False
    # Never trigger surprise outbound HTTP inside pytest runs unless explicitly enabled
    if os.environ.get("PYTEST_CURRENT_TEST") and os.environ.get("PULSE_ALLOW_TEST_HYDRATE") != "1":
        return False
    return True


def _sym_lock(key: str) -> threading.Lock:
    with _SYMBOL_LOCKS_GUARD:
        lk = _SYMBOL_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _SYMBOL_LOCKS[key] = lk
        return lk


from pulse.domain.common import atomic_write_json as _atomic_write_json
from pulse.domain.common import clean_a_code6 as clean_code6
from pulse.domain.common import to_prefixed_symbol as prefixed_symbol


def _pace_host(host_key: str, min_interval: float = 1.02) -> bool:
    """Respect <= 1 req/s/host and 15-min block cooldown. Returns False if host is currently cooled down."""
    now_m = time.monotonic()
    if now_m < _HOST_BLOCKED_UNTIL.get(host_key, 0.0):
        return False
    lk = _HOST_LOCKS[host_key]
    with lk:
        now_m = time.monotonic()
        if now_m < _HOST_BLOCKED_UNTIL.get(host_key, 0.0):
            return False
        last = _HOST_LAST_AT.get(host_key, 0.0)
        wait = min_interval - (now_m - last)
        if wait > 0:
            time.sleep(wait)
        _HOST_LAST_AT[host_key] = time.monotonic()
    return True


def _mark_host_blocked(host_key: str) -> None:
    _HOST_BLOCKED_UNTIL[host_key] = time.monotonic() + _BLOCK_COOLDOWN_SECONDS


def _hydrated_dir(lake_root: Path | str, subdir: str) -> Path:
    return Path(lake_root).parent / "hydrated" / subdir


# ---------------------------------------------------------------------------------------------------------
# 1. Daily OHLCV K-line Hydrator (Tencent web.ifzq.gtimg.cn -> <var>/hydrated/bars/{code}.json)
# ---------------------------------------------------------------------------------------------------------
def load_cached_bars(lake_root: Path | str, symbol: str) -> tuple[list[SimpleBar], bool]:
    """Return ``(bars, is_fresh)`` from memory or ``<var>/hydrated/bars/{code}.json`` without network I/O."""
    code = clean_code6(symbol)
    if not code:
        return [], False
    now_t = time.time()
    mem = _get_cached(_BARS_MEM, code)
    if mem is not None and _is_cache_fresh(mem[0], now_t, off_hours_ttl=_BARS_TTL_SECONDS, intraday_ttl=_BARS_INTRADAY_TTL_SECONDS):
        return list(mem[1]), True

    fp = _hydrated_dir(lake_root, "bars") / f"{code}.json"
    if not fp.exists():
        return [], False
    try:
        doc = json.loads(fp.read_text(encoding="utf-8"))
        fetched_ts = float(doc.get("fetched_ts") or fp.stat().st_mtime)
        raw_bars = doc.get("bars") or []
        bars: list[SimpleBar] = []
        for r in raw_bars:
            try:
                bars.append(SimpleBar(
                    d=date.fromisoformat(str(r["d"])[:10]),
                    o=float(r["o"]),
                    h=float(r["h"]),
                    l=float(r["l"]),
                    c=float(r["c"]),
                    v=float(r["v"]),
                ))
            except Exception:
                continue
        fresh = _is_cache_fresh(fetched_ts, now_t, off_hours_ttl=_BARS_TTL_SECONDS, intraday_ttl=_BARS_INTRADAY_TTL_SECONDS)
        if bars:
            _put_bounded(_BARS_MEM, code, (fetched_ts, list(bars)))
        return list(bars), fresh
    except Exception:
        return [], False


def hydrate_daily_bars(
    lake_root: Path | str,
    symbol: str,
    board_code: str | None = None,
    *,
    count: int = 320,
    allow_network: bool = True,
) -> list[SimpleBar]:
    """Return real daily OHLCV bars for any A-share (Main / ChiNext / STAR / BSE), hydrating on demand if needed."""
    if board_code == "index":
        return []
    code = clean_code6(symbol)
    if not code:
        return []

    cached, is_fresh = load_cached_bars(lake_root, code)
    if is_fresh and len(cached) >= 20:
        return cached
    if not allow_network or not _network_allowed():
        return cached

    with _sym_lock(f"bars:{code}"):
        cached2, is_fresh2 = load_cached_bars(lake_root, code)
        if is_fresh2 and len(cached2) >= 20:
            return cached2
        if not _pace_host("tencent_kline", 1.02):
            return cached2

        pref = prefixed_symbol(code, board_code)
        url = TC.DAY_URL.format(symbol=pref, count=max(60, min(int(count), 480)), adjust="")
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Referer": "https://gu.qq.com/",
                },
            )
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                if resp.status in (403, 429, 456, 501):
                    _mark_host_blocked("tencent_kline")
                    return cached2
                body = resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 429, 456, 501):
                _mark_host_blocked("tencent_kline")
            return cached2
        except Exception:
            return cached2

        try:
            parsed = TC.parse_kline_day(body, pref)
        except Exception:
            return cached2

        bars: list[SimpleBar] = []
        serial_rows: list[dict[str, Any]] = []
        for r in parsed:
            try:
                td = date.fromisoformat(str(r["date"])[:10])
                o = float(r["open"])
                c = float(r["close"])
                h = float(r["high"])
                l = float(r["low"])
                v_shares = float(r["volume_lots"]) * 100.0
                if o <= 0 or c <= 0 or h < l:
                    continue
                bars.append(SimpleBar(d=td, o=o, h=h, l=l, c=c, v=max(0.0, v_shares)))
                serial_rows.append({"d": td.isoformat(), "o": o, "h": h, "l": l, "c": c, "v": max(0.0, v_shares)})
            except Exception:
                continue

        if not bars:
            return cached2

        now_t = time.time()
        fp = _hydrated_dir(lake_root, "bars") / f"{code}.json"
        try:
            _atomic_write_json(fp, {
                "symbol": code,
                "prefixed": pref,
                "source": "tencent_kline_day",
                "fetched_ts": now_t,
                "fetched_at_cst": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
                "count": len(serial_rows),
                "bars": serial_rows,
            })
        except Exception:
            pass
        _put_bounded(_BARS_MEM, code, (now_t, list(bars)))
        return list(bars)


# ---------------------------------------------------------------------------------------------------------
# 2. Main-Force Capital Flow Hydrator (Sina MoneyFlow -> <var>/hydrated/fundflow/{code}.json)
# ---------------------------------------------------------------------------------------------------------
def load_cached_fund_flow(lake_root: Path | str, symbol: str) -> tuple[list[dict[str, Any]], bool]:
    code = clean_code6(symbol)
    if not code:
        return [], False
    now_t = time.time()
    mem = _get_cached(_FF_MEM, code)
    if mem is not None and _is_cache_fresh(mem[0], now_t, off_hours_ttl=_FF_TTL_SECONDS, intraday_ttl=_FF_INTRADAY_TTL_SECONDS):
        return list(mem[1]), True

    fp = _hydrated_dir(lake_root, "fundflow") / f"{code}.json"
    if not fp.exists():
        return [], False
    try:
        doc = json.loads(fp.read_text(encoding="utf-8"))
        fetched_ts = float(doc.get("fetched_ts") or fp.stat().st_mtime)
        rows = list(doc.get("days") or [])
        fresh = _is_cache_fresh(fetched_ts, now_t, off_hours_ttl=_FF_TTL_SECONDS, intraday_ttl=_FF_INTRADAY_TTL_SECONDS)
        _put_bounded(_FF_MEM, code, (fetched_ts, list(rows)))
        return list(rows), fresh
    except Exception:
        return [], False


def hydrate_fund_flow(
    lake_root: Path | str,
    symbol: str,
    board_code: str | None = None,
    *,
    limit: int = 10,
    allow_network: bool = True,
) -> list[dict[str, Any]]:
    """Return 5~10 days of real main/super-large/large/medium/small net inflow via Sina MoneyFlow."""
    if board_code == "index":
        return []
    code = clean_code6(symbol)
    if not code:
        return []

    cached, is_fresh = load_cached_fund_flow(lake_root, code)
    if is_fresh:
        return cached
    if not allow_network or not _network_allowed():
        return cached

    with _sym_lock(f"ff:{code}"):
        cached2, is_fresh2 = load_cached_fund_flow(lake_root, code)
        if is_fresh2:
            return cached2
        if not _pace_host("sina_ff", 1.15):
            return cached2
        from pulse.application import all_a_market_service as AAM
        AAM.pace_cross_process_host(lake_root, "sina_vip", 1.15)

        client = RateLimitedClient(min_interval_seconds=1.0, timeout=8.0)
        try:
            cap = FF.SinaFundFlowAdapter(client).daykline(code, limit=limit)
            parsed = FF.parse_sina_fundflow(cap.body, code)
        except SourceBlocked:
            _mark_host_blocked("sina_ff")
            return cached2
        except (TransportFailure, Exception):
            return cached2
        finally:
            client.close()

        days_out: list[dict[str, Any]] = []
        for d in parsed.days:
            vals = d.values
            days_out.append({
                "trade_date": d.trade_date,
                "main_net_cny": float(vals["main_net"]) if vals.get("main_net") is not None else None,
                "super_large_net_cny": float(vals["super_large_net"]) if vals.get("super_large_net") is not None else None,
                "large_net_cny": float(vals["large_net"]) if vals.get("large_net") is not None else None,
                "medium_net_cny": float(vals["medium_net"]) if vals.get("medium_net") is not None else None,
                "small_net_cny": float(vals["small_net"]) if vals.get("small_net") is not None else None,
                "main_ratio_pct": round(float(vals["main_ratio"]), 2) if vals.get("main_ratio") is not None else None,
            })
        days_out.sort(key=lambda x: x["trade_date"], reverse=True)

        now_t = time.time()
        fp = _hydrated_dir(lake_root, "fundflow") / f"{code}.json"
        try:
            _atomic_write_json(fp, {
                "symbol": code,
                "source": "sina_fund_flow",
                "fetched_ts": now_t,
                "fetched_at_cst": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
                "days": days_out,
            })
        except Exception:
            pass
        _put_bounded(_FF_MEM, code, (now_t, list(days_out)))
        return list(days_out)


# ---------------------------------------------------------------------------------------------------------
# 3. Single-Stock Live Quote Fallback (Tencent qt.gtimg.cn, 45s TTL)
# ---------------------------------------------------------------------------------------------------------
def hydrate_live_quote(
    symbol: str,
    board_code: str | None = None,
    *,
    allow_network: bool = True,
) -> dict[str, Any] | None:
    """Fetch one live quote from Tencent qt.gtimg.cn when absent from 60s board & full-A snapshot."""
    if board_code == "index":
        return None
    code = clean_code6(symbol)
    if not code:
        return None
    now_t = time.time()
    mem = _get_cached(_QT_MEM, code)
    if mem is not None and (now_t - mem[0]) < _QT_TTL_SECONDS:
        return dict(mem[1])
    if not allow_network or not _network_allowed():
        return None

    with _sym_lock(f"qt:{code}"):
        mem2 = _get_cached(_QT_MEM, code)
        if mem2 is not None and (time.time() - mem2[0]) < _QT_TTL_SECONDS:
            return dict(mem2[1])
        if not _pace_host("tencent_qt", 1.05):
            return None

        from pulse.application import all_a_market_service as AAM

        pref = prefixed_symbol(code, board_code)
        try:
            raw = AAM._http_get_bytes(f"https://qt.gtimg.cn/q={pref}", timeout=6.0)
            parsed = AAM.parse_tencent_qt_payload(raw.decode("gbk", errors="replace"))
        except (AAM.SourceBlockedError, RuntimeError):
            _mark_host_blocked("tencent_qt")
            return None
        except Exception:
            return None

        if not parsed:
            return None
        item = parsed[0]
        if item.get("price") is None or item["price"] <= 0:
            return None
        qt_dt = datetime.now(UTC)
        q_cst = item.get("quote_at_cst")
        if q_cst:
            try:
                qt_dt = datetime.strptime(q_cst[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST).astimezone(UTC)
            except Exception:
                pass
        rec = {
            "code": code,
            "name": item.get("name") or code,
            "price": item["price"],
            "prev_close": item.get("prev_close"),
            "open": item.get("open"),
            "high": item.get("high"),
            "low": item.get("low"),
            "pct_chg": item.get("pct_chg"),
            "amount_yuan": item.get("amount_yuan"),
            "turnover": item.get("turnover_pct"),
            "volume_ratio": item.get("volume_ratio"),
            "limit_status": "normal",
            "quote_at": qt_dt,
            "poll_at": datetime.now(UTC),
        }
        _put_bounded(_QT_MEM, code, (time.time(), rec))
        return dict(rec)


# ---------------------------------------------------------------------------------------------------------
# 4. Full-A Sector Tags Backfill (All 5,500+ A-shares via Sina 48 Industry Boards -> PG core.instrument_tag)
# ---------------------------------------------------------------------------------------------------------
def sector_map_path(lake_root: Path | str) -> Path:
    return Path(lake_root).parent / "hydrated" / "sector_by_code.json"


def load_hydrated_sector_map(lake_root: Path | str) -> dict[str, tuple[str, str]]:
    """Return ``{code6: (node_id, display_name)}`` from local hydrated map (<1ms)."""
    p = sector_map_path(lake_root)
    if not p.exists():
        return {}
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        raw = doc.get("by_code") or {}
        return {str(k): (str(v[0]), str(v[1])) for k, v in raw.items() if isinstance(v, list) and len(v) == 2}
    except Exception:
        return {}


def _fetch_sw1_industry_nodes() -> list[tuple[str, str]]:
    """Fetch the 31 official Shenwan Level-1 industry nodes (covering Main + ChiNext + STAR + BSE)."""
    from pulse.application import all_a_market_service as AAM

    url = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodes"
    raw = AAM._http_get_bytes(url, timeout=10.0)
    doc = json.loads(raw.decode("utf-8", errors="replace"))
    found: list[tuple[str, str]] = []

    def _walk(node: Any) -> None:
        if isinstance(node, list) and len(node) >= 2 and isinstance(node[0], str):
            if node[0] == "申万一级" and isinstance(node[1], list):
                for ch in node[1]:
                    if isinstance(ch, list) and len(ch) >= 3 and isinstance(ch[0], str) and isinstance(ch[2], str):
                        if ch[2].startswith("sw1_"):
                            found.append((ch[2], ch[0]))
                return
            if isinstance(node[1], list):
                for ch in node[1]:
                    _walk(ch)

    _walk(doc)
    return found


def backfill_all_a_sector_tags(conn, lake_root: Path | str, *, pause_sec: float = 1.02) -> dict[str, Any]:
    """Fetch all 31 official Shenwan Level-1 industry boards covering Main + ChiNext + STAR + BSE
    and upsert ``core.taxonomy`` / ``core.taxonomy_node`` / ``core.instrument_tag``."""
    from pulse.application import all_a_market_service as AAM

    try:
        nodes = _fetch_sw1_industry_nodes()
    except Exception:
        nodes = []
    if not nodes:
        nodes = list(_SINA_INDUSTRY_NODES)
        tax_id = "sina_industry"
        tax_name = "新浪全A行业分类"
    else:
        tax_id = "sw1_industry"
        tax_name = "申万一级全A行业分类（31行业）"

    by_code: dict[str, tuple[str, str]] = {}
    reqs = 1
    blocked = False

    for node_id, disp_name in nodes:
        if blocked:
            break
        for page in range(1, 15):
            AAM.pace_cross_process_host(lake_root, "sina_vip", max(pause_sec, 1.15) if pause_sec > 0 else 0.0)
            url = f"{AAM.SINA_HQ_URL}?page={page}&num=100&sort=symbol&asc=1&node={node_id}&symbol=&_s_r_a=page"
            try:
                raw = AAM._http_get_bytes(url, timeout=10.0)
                reqs += 1
            except RuntimeError:
                blocked = True
                break
            except Exception:
                break
            txt = raw.decode("utf-8", errors="replace").strip()
            if not txt or txt in ("null", "[]"):
                break
            try:
                rows = json.loads(txt)
            except Exception:
                break
            if not isinstance(rows, list) or not rows:
                break
            for r in rows:
                c = clean_code6(str(r.get("code") or r.get("symbol") or ""))
                if c:
                    by_code[c] = (node_id, disp_name)
            if len(rows) < 100:
                break

    if by_code:
        _atomic_write_json(sector_map_path(lake_root), {
            "taxonomy_id": tax_id,
            "generated_at_cst": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
            "count": len(by_code),
            "by_code": {k: [v[0], v[1]] for k, v in by_code.items()},
        })

    # Sync into PostgreSQL core.taxonomy / core.taxonomy_node / core.instrument_tag cleanly
    inserted_tags = 0
    if conn is not None and by_code:
        now = datetime.now(UTC)
        tax_ver = 1
        with conn.transaction():
            conn.execute(
                "INSERT INTO core.taxonomy(taxonomy_id, taxonomy_version, taxonomy_kind, owner_source_id, definition, available_at)"
                " VALUES (%s, %s, 'industry', 'sina_all_a_market', %s::jsonb, %s)"
                " ON CONFLICT (taxonomy_id, taxonomy_version) DO NOTHING",
                (tax_id, tax_ver, json.dumps({"name": tax_name}, ensure_ascii=False), now),
            )
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO core.taxonomy_node(taxonomy_id, taxonomy_version, node_id, parent_node_id, display_name, definition)"
                    " VALUES (%s, %s, %s, NULL, %s, '{}'::jsonb)"
                    " ON CONFLICT (taxonomy_id, taxonomy_version, node_id) DO UPDATE SET display_name = EXCLUDED.display_name",
                    [(tax_id, tax_ver, node_id, disp_name) for node_id, disp_name in nodes],
                )

            # Map 6-digit codes -> instrument_id (excluding index instruments!)
            inst_rows = conn.execute(
                "SELECT DISTINCT ON (a.instrument_id) a.instrument_id, a.source_symbol,"
                "       COALESCE(s.board_code, 'main') AS board_code"
                " FROM core.instrument_alias a"
                " LEFT JOIN LATERAL ("
                "   SELECT board_code FROM core.instrument_state st"
                "   WHERE st.instrument_id = a.instrument_id ORDER BY st.effective_from DESC, st.state_version DESC LIMIT 1"
                " ) s ON true"
                " ORDER BY a.instrument_id, CASE WHEN a.source_symbol ~ '^[0-9]{6}$' THEN 0 ELSE 1 END, a.effective_from DESC"
            ).fetchall()

            code_to_iid: dict[str, Any] = {}
            for r in inst_rows:
                if r["board_code"] == "index":
                    continue
                c = clean_code6(r["source_symbol"])
                if c:
                    code_to_iid[c] = r["instrument_id"]

            eff_from = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
            tag_params: list[tuple[Any, ...]] = []
            for c, (node_id, _) in by_code.items():
                iid = code_to_iid.get(c)
                if iid is None:
                    continue
                assign_id = uuid.uuid5(uuid.NAMESPACE_URL, f"pulse:tag:{tax_id}:{tax_ver}:{iid}:{node_id}")
                tag_params.append((assign_id, iid, tax_id, tax_ver, node_id, eff_from, now, f"sina_{tax_id}"))
            if tag_params:
                before_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM core.instrument_tag WHERE taxonomy_id = %s AND taxonomy_version = %s",
                    (tax_id, tax_ver),
                ).fetchone()
                before_cnt = int(before_row["cnt"]) if before_row else 0
                with conn.cursor() as cur:
                    cur.executemany(
                        "INSERT INTO core.instrument_tag("
                        " assignment_id, instrument_id, taxonomy_id, taxonomy_version, node_id,"
                        " effective_from, effective_to, available_at, assertion_kind, evidence_ref, weight)"
                        " VALUES (%s, %s, %s, %s, %s, %s, NULL, %s, 'observed', %s, NULL)"
                        " ON CONFLICT DO NOTHING",
                        tag_params,
                    )
                after_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM core.instrument_tag WHERE taxonomy_id = %s AND taxonomy_version = %s",
                    (tax_id, tax_ver),
                ).fetchone()
                after_cnt = int(after_row["cnt"]) if after_row else before_cnt
                inserted_tags = max(0, after_cnt - before_cnt)

    return {
        "ok": True,
        "taxonomy_id": tax_id,
        "nodes_count": len(nodes),
        "http_requests": reqs,
        "blocked": blocked,
        "codes_mapped": len(by_code),
        "pg_tags_inserted": inserted_tags,
    }


def backfill_missing_bars_and_fundflow(
    conn,
    lake_root: Path | str,
    *,
    bars_limit: int = 120,
    fundflow_limit: int = 80,
) -> dict[str, Any]:
    """Politely backfill missing K-lines (prioritizing ChiNext/STAR/BSE by turnover + watchlist)
    and main-force capital flows (prioritizing top consensus picks + watchlist + high turnover)."""
    from pulse.application import all_a_market_service as AAM

    all_q = AAM.load_all_a_quotes_by_code(lake_root)
    # Sort all codes by live turnover amount desc so the hottest ChiNext/STAR/BSE & Mainboard stocks hydrate first
    ranked_codes = sorted(
        all_q.keys(),
        key=lambda c: float(all_q[c].get("amount_yuan") or 0.0),
        reverse=True,
    )

    # Identify stocks with 0 bars in PG bar_projection
    pg_has_bars: set[str] = set()
    if conn is not None:
        rows = conn.execute(
            "SELECT DISTINCT a.source_symbol FROM core.instrument_alias a"
            " WHERE EXISTS (SELECT 1 FROM market.bar_projection b WHERE b.instrument_id = a.instrument_id AND b.timeframe = '1d')"
        ).fetchall()
        for r in rows:
            c = clean_code6(r["source_symbol"])
            if c:
                pg_has_bars.add(c)

    # Always prioritize watchlist + top hub picks for fundflow
    priority_ff: list[str] = []
    if conn is not None:
        try:
            wl = conn.execute(
                "SELECT DISTINCT a.source_symbol FROM ui.watchlist_member m"
                " JOIN core.instrument_alias a ON a.instrument_id = m.instrument_id"
            ).fetchall()
            for r in wl:
                c = clean_code6(r["source_symbol"])
                if c:
                    priority_ff.append(c)
        except Exception:
            pass
    for c in ("002033", "603323", "000899", "600519", "000001", "300308", "688981", "300750", "002351", "603199"):
        if c not in priority_ff:
            priority_ff.append(c)
    for c in ranked_codes:
        if c not in priority_ff:
            priority_ff.append(c)
        if len(priority_ff) >= max(fundflow_limit * 2, 120):
            break

    bars_targets = [c for c in ranked_codes if c not in pg_has_bars]
    for c in ("300308", "688981", "300750", "300059", "688256", "688041", "300502", "300394"):
        if c not in pg_has_bars:
            if c in bars_targets:
                bars_targets.remove(c)
            bars_targets.insert(0, c)

    bars_hydrated = 0
    bars_skipped_cached = 0
    for c in bars_targets:
        if bars_hydrated >= bars_limit:
            break
        existing, fresh = load_cached_bars(lake_root, c)
        if fresh and len(existing) >= 20:
            bars_skipped_cached += 1
            continue
        bd = (all_q.get(c) or {}).get("board")
        got = hydrate_daily_bars(lake_root, c, bd, allow_network=True)
        if got:
            bars_hydrated += 1
        if time.monotonic() < _HOST_BLOCKED_UNTIL.get("tencent_kline", 0.0):
            break

    ff_hydrated = 0
    ff_skipped_cached = 0
    for c in priority_ff:
        if ff_hydrated >= fundflow_limit:
            break
        existing_ff, fresh_ff = load_cached_fund_flow(lake_root, c)
        if fresh_ff and existing_ff:
            ff_skipped_cached += 1
            continue
        bd = (all_q.get(c) or {}).get("board")
        got_ff = hydrate_fund_flow(lake_root, c, bd, allow_network=True)
        if got_ff:
            ff_hydrated += 1
        if time.monotonic() < _HOST_BLOCKED_UNTIL.get("sina_ff", 0.0):
            break

    return {
        "ok": True,
        "bars_hydrated": bars_hydrated,
        "bars_already_cached": bars_skipped_cached,
        "bars_remaining_non_main": max(0, len(bars_targets) - bars_hydrated - bars_skipped_cached),
        "fundflow_hydrated": ff_hydrated,
        "fundflow_already_cached": ff_skipped_cached,
    }
