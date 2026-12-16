"""Full-A (5,300+ stocks across Main, ChiNext, STAR & BSE) real-time market pulse & fast quote overlay.

Why:
* Pulse 3's tradable recommendation universe intentionally stays on Main Board (~3,191 stocks),
  while users inspecting overall market health ("大盘全貌") need ALL 5,300+ A-shares (沪深京全A)
  plus real-time major indices (<1 minute refresh on demand / during trading hours), never stuck
  on yesterday's post-close analysis release.
* Full-A breadth runs via Sina MoneyCenter (``vip.stock.finance.sina.com.cn``) at <= 1 req/s/host
  (isolated from Tencent ``qt.gtimg.cn`` used by ``Pulse3IntradayRecord``), while instant on-demand
  refreshes fetch the 6 major indices + top/watchlist stocks in 1-2 Tencent batch requests (<1s).
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

UTC = timezone.utc
CST = ZoneInfo("Asia/Shanghai")

SINA_HQ_URL = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
SINA_COUNT_URL = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeStockCount"
TENCENT_QT_URL = "https://qt.gtimg.cn/q="

MAJOR_INDICES: tuple[tuple[str, str, str], ...] = (
    ("sh000001", "000001", "上证指数"),
    ("sz399001", "399001", "深证成指"),
    ("sz399006", "399006", "创业板指"),
    ("sh000688", "000688", "科创50"),
    ("sh000300", "000300", "沪深300"),
    ("bj899050", "899050", "北证50"),
)

BOARD_ORDER: tuple[tuple[str, str], ...] = (
    ("main", "沪深主板"),
    ("chinext", "创业板"),
    ("star", "科创板"),
    ("bse", "北交所"),
)

HIST_EDGES: tuple[tuple[str, float, float], ...] = (
    ("跌停/-9%以下", -999.0, -9.0),
    ("-9%~-7%", -9.0, -7.0),
    ("-7%~-5%", -7.0, -5.0),
    ("-5%~-3%", -5.0, -3.0),
    ("-3%~-1%", -3.0, -1.0),
    ("-1%~+1%", -1.0, 1.0),
    ("+1%~+3%", 1.0, 3.0),
    ("+3%~+5%", 3.0, 5.0),
    ("+5%~+7%", 5.0, 7.0),
    ("+7%~+9%", 7.0, 9.0),
    ("+9%以上/涨停", 9.0, 999.0),
)

_LOCK = threading.Lock()
_SNAPSHOT_MEM: dict[str, Any] | None = None
_SNAPSHOT_SIG: tuple[Path, int, int] | None = None
_QUOTES_MEM: dict[str, dict[str, Any]] = {}
_QUOTES_SIG: tuple[Path, int, int] | None = None
_FAST_OVERLAY_QUOTES: dict[str, dict[str, Any]] = {}
_FAST_OVERLAY_INDICES: list[dict[str, Any]] = []
_FAST_OVERLAY_AT: float = 0.0
_FAST_OVERLAY_WALL_AT: float = 0.0
_FAST_OVERLAY_ISO: str | None = None
_FAST_COOLDOWN_SECONDS = 5.0
_FULL_A_REFRESH_LOCK = threading.Lock()
_FULL_A_LAST_TRIGGER: float = 0.0
_FULL_A_COOLDOWN_SECONDS = 180.0
_CODE_PREFIX_RE = re.compile(r"^(?:sh|sz|bj)", re.IGNORECASE)
_PACE_THREAD_LOCK = threading.Lock()


def _read_json_retry(path: Path) -> Any:
    """Read UTF-8 JSON with tiny retry loop to survive transient Windows os.replace PermissionError."""
    for attempt in range(3):
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except PermissionError:
            if attempt == 2:
                raise
            time.sleep(0.025 * (attempt + 1))
    return None


def pace_cross_process_host(lake_root: Path | str, host_key: str, min_interval: float = 1.15) -> None:
    """Coordinate <= 1 req/s/host across ALL OS processes sharing ``lake_root`` (reservation-slot lock).

    Holds the OS file lock for <1ms to reserve the next non-overlapping slot, then sleeps outside the lock,
    so concurrent workers (Pulse3AllAMarket, Pulse3Api, Pulse3NexusArena) never combine to rate-limit Sina.
    """
    if min_interval <= 0:
        return
    try:
        lock_dir = Path(lake_root).parent / "locks"
        lock_dir.mkdir(parents=True, exist_ok=True)
        pace_file = lock_dir / f"{host_key}.pace"
    except Exception:
        time.sleep(min_interval)
        return

    wait_sec = 0.0
    with _PACE_THREAD_LOCK:
        try:
            with open(pace_file, "a+", encoding="utf-8") as fh:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    fh.seek(0)
                    raw = fh.read().strip()
                    now = time.time()
                    try:
                        next_slot = float(raw) if raw else 0.0
                    except ValueError:
                        next_slot = 0.0
                    # Guard against clock jumps / stale future timestamps (>60s)
                    if next_slot > now + 60.0:
                        next_slot = now
                    my_slot = max(now, next_slot)
                    wait_sec = max(0.0, my_slot - now)
                    fh.seek(0)
                    fh.truncate()
                    fh.write(f"{my_slot + min_interval:.6f}")
                    fh.flush()
                finally:
                    if os.name == "nt":
                        import msvcrt
                        fh.seek(0)
                        try:
                            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                        except OSError:
                            pass
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            wait_sec = min_interval
    if wait_sec > 0:
        time.sleep(wait_sec)


def snapshot_file_path(lake_root: Path | str) -> Path:
    root = Path(lake_root)
    return root.parent / "all_a_market_snapshot.json"


def quotes_file_path(lake_root: Path | str) -> Path:
    root = Path(lake_root)
    return root.parent / "all_a_quotes_by_code.json"


def load_all_a_quotes_by_code(lake_root: Path | str) -> dict[str, dict[str, Any]]:
    """Load the persisted per-stock live quotes map for ALL 5,500+ A-shares (<2ms in memory)."""
    global _QUOTES_MEM, _QUOTES_SIG
    path = quotes_file_path(lake_root)
    if not path.exists():
        return {}
    try:
        st = path.stat()
        sig = (path.absolute(), st.st_mtime_ns, st.st_size)
        with _LOCK:
            if _QUOTES_MEM and sig == _QUOTES_SIG:
                return _QUOTES_MEM
            doc = _read_json_retry(path)
            by_code = doc.get("by_code") if isinstance(doc, dict) else {}
            if isinstance(by_code, dict):
                _QUOTES_MEM = by_code
                _QUOTES_SIG = sig
                return _QUOTES_MEM
    except Exception:
        pass
    return {}


def classify_a_board(code: str) -> str:
    c = _CODE_PREFIX_RE.sub("", str(code or "").strip())
    if c.startswith(("688", "689")):
        return "star"
    if c.startswith(("300", "301")):
        return "chinext"
    if c.startswith(("8", "43", "920")):
        return "bse"
    return "main"


from pulse.domain.common import atomic_write_json as _atomic_write_json
from pulse.domain.common import to_prefixed_symbol as to_tencent_symbol


def _limit_threshold_pct(code: str, name: str) -> float:
    nm = str(name or "").upper()
    if "ST" in nm or "*ST" in nm:
        return 4.75
    b = classify_a_board(code)
    if b in ("chinext", "star"):
        return 19.6
    if b == "bse":
        return 29.5
    return 9.75


def _safe_float(val: Any) -> float | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


class SourceBlockedError(RuntimeError):
    """Raised on HTTP 403/429/456/501 so callers stop immediately without retry storms."""


def _http_get_bytes(url: str, *, referer: str = "https://finance.sina.com.cn/", timeout: float = 10.0) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": referer,
            "Accept": "*/*",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status in (403, 429, 456, 501):
                raise SourceBlockedError(f"http_blocked_{resp.status}")
            return resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429, 456, 501):
            raise SourceBlockedError(f"http_blocked_{exc.code}") from exc
        raise


def parse_tencent_qt_payload(text: str) -> list[dict[str, Any]]:
    """Parse Tencent ``qt.gtimg.cn`` response lines into normalized live quotes."""
    out: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or '="' not in line:
            continue
        lhs, rhs = line.split('="', 1)
        payload = rhs.rstrip('";').strip()
        if not payload:
            continue
        parts = payload.split("~")
        if len(parts) < 38:
            continue
        prefixed = lhs.replace("v_", "").strip()
        name = parts[1].strip()
        code = parts[2].strip()
        price = _safe_float(parts[3])
        prev_close = _safe_float(parts[4])
        open_px = _safe_float(parts[5])
        vol = _safe_float(parts[6])
        ts_raw = parts[30].strip() if len(parts) > 30 else ""
        chg = _safe_float(parts[31])
        pct = _safe_float(parts[32])
        high_px = _safe_float(parts[33])
        low_px = _safe_float(parts[34])
        amt_wan = _safe_float(parts[37])
        turnover = _safe_float(parts[38]) if len(parts) > 38 else None
        pe_ttm = _safe_float(parts[39]) if len(parts) > 39 else None
        float_cap_yi = _safe_float(parts[44]) if len(parts) > 44 else None
        total_cap_yi = _safe_float(parts[45]) if len(parts) > 45 else None
        pb = _safe_float(parts[46]) if len(parts) > 46 else None
        # 5-level orderbook (parts[9..18] bids px/lots, parts[19..28] asks px/lots) & real-time 委比
        bids: list[dict[str, Any]] = []
        asks: list[dict[str, Any]] = []
        bid_lots_sum = 0.0
        ask_lots_sum = 0.0
        if len(parts) >= 29:
            for lvl in range(5):
                bpx = _safe_float(parts[9 + lvl * 2])
                blot = _safe_float(parts[10 + lvl * 2])
                if bpx is not None and bpx > 0 and blot is not None and blot >= 0:
                    bids.append({"level": lvl + 1, "price": round(bpx, 3), "lots": int(round(blot))})
                    bid_lots_sum += blot
                apx = _safe_float(parts[19 + lvl * 2])
                alot = _safe_float(parts[20 + lvl * 2])
                if apx is not None and apx > 0 and alot is not None and alot >= 0:
                    asks.append({"level": lvl + 1, "price": round(apx, 3), "lots": int(round(alot))})
                    ask_lots_sum += alot
        weibi_pct = (
            round(((bid_lots_sum - ask_lots_sum) / (bid_lots_sum + ask_lots_sum)) * 100.0, 2)
            if (bid_lots_sum + ask_lots_sum) > 0
            else None
        )
        quote_at_cst = None
        if len(ts_raw) >= 14 and ts_raw[:14].isdigit():
            quote_at_cst = f"{ts_raw[0:4]}-{ts_raw[4:6]}-{ts_raw[6:8]} {ts_raw[8:10]}:{ts_raw[10:12]}:{ts_raw[12:14]} CST"
        elif len(ts_raw) >= 8 and ts_raw[:8].isdigit():
            quote_at_cst = f"{ts_raw[0:4]}-{ts_raw[4:6]}-{ts_raw[6:8]}"
        if price is None or price <= 0:
            continue
        if pct is None and prev_close and prev_close > 0:
            pct = (price / prev_close - 1.0) * 100.0
        out.append({
            "prefixed": prefixed,
            "code": code,
            "name": name,
            "price": round(price, 3),
            "prev_close": round(prev_close, 3) if prev_close is not None else None,
            "open": round(open_px, 3) if open_px is not None else None,
            "high": round(high_px, 3) if high_px is not None else None,
            "low": round(low_px, 3) if low_px is not None else None,
            "change": round(chg, 3) if chg is not None else (round(price - prev_close, 3) if prev_close else None),
            "pct_chg": round(pct, 2) if pct is not None else None,
            "volume": vol,
            "amount_yuan": round(amt_wan * 10000.0, 2) if amt_wan is not None else None,
            "amount_yi": round(amt_wan / 10000.0, 2) if amt_wan is not None else None,
            "turnover_pct": round(turnover, 2) if turnover is not None else None,
            "pe_ttm": round(pe_ttm, 2) if (pe_ttm is not None and -9999 < pe_ttm < 99999) else None,
            "pb": round(pb, 2) if (pb is not None and -999 < pb < 9999) else None,
            "total_cap_yi": round(total_cap_yi, 2) if (total_cap_yi is not None and total_cap_yi > 0) else None,
            "float_cap_yi": round(float_cap_yi, 2) if (float_cap_yi is not None and float_cap_yi > 0) else None,
            "bids": bids,
            "asks": asks,
            "weibi_pct": weibi_pct,
            "quote_at_cst": quote_at_cst,
        })
    return out


def fetch_tencent_batch(prefixed_symbols: Sequence[str], *, chunk_size: int = 80, pause_sec: float = 1.05) -> list[dict[str, Any]]:
    """Fetch Tencent batch quotes respecting <= 1 req/s/host."""
    syms = list(dict.fromkeys(s.strip().lower() for s in prefixed_symbols if s and s.strip()))
    results: list[dict[str, Any]] = []
    for i in range(0, len(syms), chunk_size):
        if i > 0:
            time.sleep(pause_sec)
        chunk = syms[i : i + chunk_size]
        url = TENCENT_QT_URL + ",".join(chunk)
        raw = _http_get_bytes(url, referer="https://gu.qq.com/", timeout=10.0)
        text = raw.decode("gbk", errors="replace")
        results.extend(parse_tencent_qt_payload(text))
    return results


def fetch_major_indices_live() -> list[dict[str, Any]]:
    """Fetch all 6 major A-share indices in ONE single HTTP request (~150ms)."""
    prefixed = [x[0] for x in MAJOR_INDICES]
    label_by_pref = {x[0]: (x[1], x[2]) for x in MAJOR_INDICES}
    parsed = fetch_tencent_batch(prefixed, chunk_size=20)
    by_pref = {p["prefixed"].lower(): p for p in parsed}
    ordered: list[dict[str, Any]] = []
    for pref, code, label in MAJOR_INDICES:
        item = by_pref.get(pref.lower())
        if item:
            ordered.append({
                "symbol": pref,
                "code": code,
                "name": label,
                "price": f"{item['price']:.2f}",
                "change": f"{item['change']:+.2f}" if item.get("change") is not None else None,
                "pct_chg": f"{item['pct_chg']:+.2f}" if item.get("pct_chg") is not None else None,
                "amount_yi": f"{item['amount_yi']:.2f}" if item.get("amount_yi") is not None else None,
                "quote_at_cst": item.get("quote_at_cst"),
            })
        else:
            ordered.append({
                "symbol": pref,
                "code": code,
                "name": label,
                "price": None,
                "change": None,
                "pct_chg": None,
                "amount_yi": None,
                "quote_at_cst": None,
            })
    return ordered


def aggregate_full_a_rows(rows: Sequence[dict[str, Any]], *, indices: list[dict[str, Any]], fetched_at: datetime) -> dict[str, Any]:
    """Compute exact full-A breadth, board breakdown, 11-bin histogram, and leaders from raw rows."""
    dedup: dict[str, dict[str, Any]] = {}
    for r in rows:
        code = _CODE_PREFIX_RE.sub("", str(r.get("code") or r.get("symbol") or "").strip())
        if len(code) != 6 or not code.isdigit():
            continue
        dedup[code] = r

    total_listed = len(dedup)
    active = 0
    up = down = flat = limit_up = limit_down = 0
    total_amount = 0.0
    pcts: list[float] = []
    hist_counts = [0] * len(HIST_EDGES)

    board_acc: dict[str, dict[str, Any]] = {
        b: {"board": b, "label": lbl, "total": 0, "active": 0, "up": 0, "down": 0, "flat": 0, "limit_up": 0, "limit_down": 0, "amount_yuan": 0.0, "_pcts": []}
        for b, lbl in BOARD_ORDER
    }

    scored_rows: list[dict[str, Any]] = []
    for code, r in dedup.items():
        board = classify_a_board(code)
        ba = board_acc[board]
        ba["total"] += 1

        name = str(r.get("name") or code).strip()
        trade = _safe_float(r.get("trade") if "trade" in r else r.get("price"))
        prev = _safe_float(r.get("settlement") if "settlement" in r else r.get("prev_close"))
        pct = _safe_float(r.get("changepercent") if "changepercent" in r else r.get("pct_chg"))
        amt = _safe_float(r.get("amount"))
        vol = _safe_float(r.get("volume"))
        turn = _safe_float(r.get("turnoverratio") if "turnoverratio" in r else r.get("turnover_pct"))

        if trade is None or trade <= 0:
            continue
        if pct is None and prev and prev > 0:
            pct = (trade / prev - 1.0) * 100.0
        # Skip halted/untraded rows (zero volume & zero amount) from active breadth
        if (vol is not None and vol <= 0) and (amt is not None and amt <= 0):
            continue

        active += 1
        ba["active"] += 1
        if amt is not None and amt > 0:
            total_amount += amt
            ba["amount_yuan"] += amt

        if pct is not None:
            pcts.append(pct)
            ba["_pcts"].append(pct)
            if pct > 0.005:
                up += 1
                ba["up"] += 1
            elif pct < -0.005:
                down += 1
                ba["down"] += 1
            else:
                flat += 1
                ba["flat"] += 1

            lim = _limit_threshold_pct(code, name)
            if pct >= lim:
                limit_up += 1
                ba["limit_up"] += 1
            elif pct <= -lim:
                limit_down += 1
                ba["limit_down"] += 1

            for idx, (_, lo, hi) in enumerate(HIST_EDGES):
                if lo <= pct < hi:
                    hist_counts[idx] += 1
                    break

        scored_rows.append({
            "code": code,
            "name": name,
            "board": board,
            "board_label": ba["label"],
            "price": round(trade, 3),
            "pct_chg": round(pct, 2) if pct is not None else None,
            "amount_yi": round(amt / 1e8, 2) if amt is not None else None,
            "turnover_pct": round(turn, 2) if turn is not None else None,
        })

    pcts_sorted = sorted(pcts)
    med = pcts_sorted[len(pcts_sorted) // 2] if pcts_sorted else None
    avg = (sum(pcts) / len(pcts)) if pcts else None

    boards_out: list[dict[str, Any]] = []
    for b, _ in BOARD_ORDER:
        ba = board_acc[b]
        bp = ba.pop("_pcts")
        b_avg = (sum(bp) / len(bp)) if bp else None
        boards_out.append({
            "board": ba["board"],
            "label": ba["label"],
            "total": ba["total"],
            "active": ba["active"],
            "up": ba["up"],
            "down": ba["down"],
            "flat": ba["flat"],
            "limit_up": ba["limit_up"],
            "limit_down": ba["limit_down"],
            "amount_yi": f"{ba['amount_yuan'] / 1e8:.2f}",
            "avg_pct_chg": f"{b_avg:+.2f}" if b_avg is not None else None,
        })

    top_turnover = sorted(
        [x for x in scored_rows if x["amount_yi"] is not None],
        key=lambda x: x["amount_yi"],
        reverse=True,
    )[:12]
    top_gainers = sorted(
        [x for x in scored_rows if x["pct_chg"] is not None],
        key=lambda x: x["pct_chg"],
        reverse=True,
    )[:12]

    quote_ts = next((ix["quote_at_cst"] for ix in indices if ix.get("quote_at_cst")), None)
    fetched_cst = fetched_at.astimezone(CST).strftime("%Y-%m-%d %H:%M:%S CST")

    return {
        "schema_version": "all-a-market-pulse-v1",
        "fetched_at_utc": fetched_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "fetched_at_cst": fetched_cst,
        "quote_at_cst": quote_ts or fetched_cst,
        "source": "sina_all_a_market+tencent_indices",
        "indices": indices,
        "breadth": {
            "total_listed": total_listed,
            "active_traded": active,
            "up": up,
            "down": down,
            "flat": flat,
            "limit_up": limit_up,
            "limit_down": limit_down,
            "total_amount_yuan": f"{total_amount:.2f}",
            "total_amount_yi": f"{total_amount / 1e8:.2f}",
            "avg_pct_chg": f"{avg:+.2f}" if avg is not None else None,
            "median_pct_chg": f"{med:+.2f}" if med is not None else None,
        },
        "boards": boards_out,
        "histogram": [{"label": HIST_EDGES[i][0], "count": hist_counts[i]} for i in range(len(HIST_EDGES))],
        "top_turnover": top_turnover,
        "top_gainers": top_gainers,
    }


def refresh_full_a_snapshot(
    lake_root: Path | str,
    *,
    max_pages: int = 70,
    pause_sec: float = 1.05,
    conn=None,
) -> dict[str, Any]:
    """Fetch ALL 5,300+ A-share stocks via Sina MoneyCenter (<=1 req/s) + 6 Tencent indices, and persist atomically."""
    global _SNAPSHOT_MEM, _SNAPSHOT_SIG, _QUOTES_MEM, _QUOTES_SIG
    now = datetime.now(UTC)
    indices = fetch_major_indices_live()

    # Fetch total count first (1 req), paced across all processes sharing vip.stock.finance.sina.com.cn
    all_rows: list[dict[str, Any]] = []
    http_reqs = 0
    aborted_early = False
    sina_interval = max(pause_sec, 1.15) if pause_sec > 0 else 0.0
    try:
        pace_cross_process_host(lake_root, "sina_vip", sina_interval)
        cnt_raw = _http_get_bytes(f"{SINA_COUNT_URL}?node=hs_a", timeout=10.0)
        http_reqs += 1
        total_expected = int(re.sub(r"[^0-9]", "", cnt_raw.decode("utf-8", errors="replace")) or "5600")
    except SourceBlockedError:
        aborted_early = True
        total_expected = 0
    except Exception:
        total_expected = 5600
    pages_needed = 0 if aborted_early else min(max_pages, max(1, (total_expected + 99) // 100 + 1))

    for page in range(1, pages_needed + 1):
        pace_cross_process_host(lake_root, "sina_vip", sina_interval)
        url = f"{SINA_HQ_URL}?page={page}&num=100&sort=symbol&asc=1&node=hs_a&symbol=&_s_r_a=page"
        try:
            raw = _http_get_bytes(url, timeout=12.0)
            http_reqs += 1
        except RuntimeError:
            # Stop immediately on first block (403/429/456/501)
            aborted_early = True
            break
        except Exception:
            # Stop on transport error without retry storm
            aborted_early = True
            break
        txt = raw.decode("utf-8", errors="replace").strip()
        if not txt or txt == "null" or txt == "[]":
            if len(all_rows) < int(total_expected * 0.85):
                aborted_early = True
            break
        try:
            batch = json.loads(txt)
        except Exception:
            aborted_early = True
            break
        if not isinstance(batch, list) or not batch:
            if len(all_rows) < int(total_expected * 0.85):
                aborted_early = True
            break
        all_rows.extend(batch)
        if len(batch) < 100:
            break

    # Also ensure BSE stocks (hs_bjs) are included if hs_a didn't cover all of them (only when not blocked)
    seen_bse = sum(1 for r in all_rows if classify_a_board(str(r.get("code") or r.get("symbol") or "")) == "bse")
    if not aborted_early and seen_bse < 200:
        for page in range(1, 6):
            pace_cross_process_host(lake_root, "sina_vip", sina_interval)
            url = f"{SINA_HQ_URL}?page={page}&num=100&sort=symbol&asc=1&node=hs_bjs&symbol=&_s_r_a=page"
            try:
                raw = _http_get_bytes(url, timeout=12.0)
                http_reqs += 1
                batch = json.loads(raw.decode("utf-8", errors="replace").strip() or "[]")
            except Exception:
                break
            if not isinstance(batch, list) or not batch:
                break
            all_rows.extend(batch)
            if len(batch) < 100:
                break

    if not all_rows:
        if aborted_early:
            raise SourceBlockedError("http_blocked_during_full_a")
        raise RuntimeError("full_a_snapshot_empty")

    snap = aggregate_full_a_rows(all_rows, indices=indices, fetched_at=datetime.now(UTC))
    snap["http_requests"] = http_reqs

    # Build compact per-stock live quote index for ALL 5,500+ A-shares (zero extra HTTP requests!)
    fetched_iso = snap["fetched_at_utc"]
    by_code_out: dict[str, dict[str, Any]] = {}
    for row in all_rows:
        code = _CODE_PREFIX_RE.sub("", str(row.get("code") or row.get("symbol") or "").strip())
        if len(code) != 6 or not code.isdigit():
            continue
        trade = _safe_float(row.get("trade"))
        if trade is None or trade <= 0:
            continue
        prev_c = _safe_float(row.get("settlement"))
        pct = _safe_float(row.get("changepercent"))
        if pct is None and prev_c and prev_c > 0:
            pct = (trade / prev_c - 1.0) * 100.0
        amt = _safe_float(row.get("amount"))
        vol = _safe_float(row.get("volume"))
        turn = _safe_float(row.get("turnoverratio"))
        pe_val = _safe_float(row.get("per"))
        pb_val = _safe_float(row.get("pb"))
        mktcap_wan = _safe_float(row.get("mktcap"))
        nmc_wan = _safe_float(row.get("nmc"))
        bd = classify_a_board(code)
        lim = _limit_threshold_pct(code, str(row.get("name") or ""))
        lstat = "normal"
        if pct is not None:
            if pct >= lim:
                lstat = "limit_up"
            elif pct >= lim - 2.0:
                lstat = "near_limit_up"
            elif pct <= -lim:
                lstat = "limit_down"
        by_code_out[code] = {
            "code": code,
            "name": str(row.get("name") or code).strip(),
            "board": bd,
            "price": round(trade, 3),
            "prev_close": round(prev_c, 3) if prev_c else None,
            "open": _safe_float(row.get("open")),
            "high": _safe_float(row.get("high")),
            "low": _safe_float(row.get("low")),
            "pct_chg": round(pct, 2) if pct is not None else None,
            "amount_yuan": round(amt, 2) if amt is not None else None,
            "volume_shares": int(round(vol)) if vol is not None else None,
            "turnover": round(turn, 2) if turn is not None else None,
            "pe_ttm": round(pe_val, 2) if (pe_val is not None and pe_val != 0 and -9999 < pe_val < 99999) else None,
            "pb": round(pb_val, 2) if (pb_val is not None and pb_val != 0 and -999 < pb_val < 9999) else None,
            "total_cap_yi": round(mktcap_wan / 10000.0, 2) if (mktcap_wan is not None and mktcap_wan > 0) else None,
            "float_cap_yi": round(nmc_wan / 10000.0, 2) if (nmc_wan is not None and nmc_wan > 0) else None,
            "limit_status": lstat,
            "quote_at_utc": fetched_iso,
        }

    # Write atomically to disk so API workers & restarts share the exact latest full-A snapshot & per-stock quotes.
    # Guard against partial-fetch truncation: NEVER clobber a valid full-market snapshot (4,500+ stocks)
    # with an incomplete Sina pagination pass, and ALWAYS merge per-stock quotes onto existing disk entries.
    path = snapshot_file_path(lake_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    snap_to_write = snap
    min_full_count = max(4500, int(total_expected * 0.85)) if total_expected >= 4500 else 0
    new_total = int((snap.get("breadth") or {}).get("total_listed") or 0)
    if (aborted_early or (min_full_count > 0 and new_total < min_full_count)) and path.exists():
        try:
            prev_snap = json.loads(path.read_text(encoding="utf-8"))
            prev_total = int((prev_snap.get("breadth") or {}).get("total_listed") or 0)
            if prev_total > new_total and prev_total >= 4500:
                prev_snap["indices"] = indices
                prev_snap["indices_refreshed_at_utc"] = fetched_iso
                if snap.get("quote_at_cst"):
                    prev_snap["quote_at_cst"] = snap["quote_at_cst"]
                prev_snap["partial_refresh_preserved"] = True
                prev_snap["last_partial_rows"] = new_total
                snap_to_write = prev_snap
        except Exception:
            pass

    _atomic_write_json(path, snap_to_write)

    qpath = quotes_file_path(lake_root)
    merged_by_code: dict[str, dict[str, Any]] = {}
    if qpath.exists():
        try:
            prev_q = json.loads(qpath.read_text(encoding="utf-8"))
            if isinstance(prev_q, dict) and isinstance(prev_q.get("by_code"), dict):
                merged_by_code.update(prev_q["by_code"])
        except Exception:
            pass
    merged_by_code.update(by_code_out)
    _atomic_write_json(
        qpath,
        {"fetched_at_utc": fetched_iso, "count": len(merged_by_code), "by_code": merged_by_code},
    )

    st_p = path.stat()
    st_q = qpath.stat()
    with _LOCK:
        _SNAPSHOT_MEM = snap_to_write
        _SNAPSHOT_SIG = (path.absolute(), st_p.st_mtime_ns, st_p.st_size)
        _QUOTES_MEM = merged_by_code
        _QUOTES_SIG = (qpath.absolute(), st_q.st_mtime_ns, st_q.st_size)

    # Record canonical source health in PG via ingest_repo if connection supplied
    if conn is not None:
        try:
            from pulse.adapters.postgres import ingest_repo
            from pulse.adapters.sources import registry
            from pulse.domain.evidence.health import HealthState

            spec = registry.spec("sina_all_a_market", "hs_a_breadth")
            done_at = datetime.now(UTC)
            with conn.transaction():
                ingest_repo.bootstrap(conn, [spec], done_at)
                ingest_repo.save_health(
                    conn,
                    spec,
                    "global",
                    HealthState(
                        enabled=True,
                        configured=True,
                        runtime_state="healthy",
                        freshness_state="current",
                        last_attempt_at=done_at,
                        last_transport_ok_at=done_at,
                        last_new_record_at=done_at,
                        last_canonical_ready_at=done_at,
                        consecutive_failures=0,
                        last_error_code=None,
                    ),
                    done_at,
                )
        except Exception:
            pass

    return snap_to_write


def load_full_a_snapshot(lake_root: Path | str) -> dict[str, Any] | None:
    """Load the latest persisted full-A 5,300+ snapshot from memory/disk (<1ms)."""
    global _SNAPSHOT_MEM, _SNAPSHOT_SIG
    path = snapshot_file_path(lake_root)
    if not path.exists():
        return None
    try:
        st = path.stat()
        sig = (path.absolute(), st.st_mtime_ns, st.st_size)
        mt = st.st_mtime
        with _LOCK:
            if _SNAPSHOT_MEM is not None and sig == _SNAPSHOT_SIG:
                snap = dict(_SNAPSHOT_MEM)
            else:
                snap = _read_json_retry(path)
                _SNAPSHOT_MEM = snap
                _SNAPSHOT_SIG = sig
                snap = dict(snap)
            # Overlay fresher on-demand indices if available (compare Unix wall clock vs file mtime)
            if _FAST_OVERLAY_INDICES and _FAST_OVERLAY_WALL_AT > mt:
                snap["indices"] = list(_FAST_OVERLAY_INDICES)
                if _FAST_OVERLAY_ISO:
                    snap["indices_refreshed_at_utc"] = _FAST_OVERLAY_ISO
                    q_ts = next((x.get("quote_at_cst") for x in _FAST_OVERLAY_INDICES if x.get("quote_at_cst")), None)
                    if q_ts:
                        snap["quote_at_cst"] = q_ts
        return snap
    except Exception:
        return None


def refresh_fast_live_overlay(
    codes: Sequence[str],
    *,
    force: bool = False,
) -> dict[str, Any]:
    """On-demand <1s refresh of 6 major indices + up to 150 priority stock/ETF codes (15s shared cooldown)."""
    global _FAST_OVERLAY_QUOTES, _FAST_OVERLAY_INDICES, _FAST_OVERLAY_AT, _FAST_OVERLAY_WALL_AT, _FAST_OVERLAY_ISO
    now_mono = time.monotonic()
    with _LOCK:
        if not force and (now_mono - _FAST_OVERLAY_AT) < _FAST_COOLDOWN_SECONDS and _FAST_OVERLAY_INDICES:
            return {
                "refreshed": False,
                "cached": True,
                "cooldown_remaining_s": round(_FAST_COOLDOWN_SECONDS - (now_mono - _FAST_OVERLAY_AT), 1),
                "indices_count": len(_FAST_OVERLAY_INDICES),
                "quotes_count": len(_FAST_OVERLAY_QUOTES),
                "refreshed_at_utc": _FAST_OVERLAY_ISO,
            }

    idx_prefixed = [x[0] for x in MAJOR_INDICES]
    stock_prefixed = [to_tencent_symbol(c) for c in codes if c][:150]
    # Combine into at most 2 batch requests (80 symbols/req = ~1.1s max!)
    combined = list(dict.fromkeys(idx_prefixed + stock_prefixed))
    parsed = fetch_tencent_batch(combined, chunk_size=80, pause_sec=1.05)

    by_pref = {p["prefixed"].lower(): p for p in parsed}
    indices: list[dict[str, Any]] = []
    for pref, code, label in MAJOR_INDICES:
        item = by_pref.get(pref.lower())
        indices.append({
            "symbol": pref,
            "code": code,
            "name": label,
            "price": f"{item['price']:.2f}" if item else None,
            "change": f"{item['change']:+.2f}" if item and item.get("change") is not None else None,
            "pct_chg": f"{item['pct_chg']:+.2f}" if item and item.get("pct_chg") is not None else None,
            "amount_yi": f"{item['amount_yi']:.2f}" if item and item.get("amount_yi") is not None else None,
            "quote_at_cst": item.get("quote_at_cst") if item else None,
        })

    idx_set = {x[0].lower() for x in MAJOR_INDICES}
    q_map: dict[str, dict[str, Any]] = {}
    now_utc = datetime.now(UTC)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    for p in parsed:
        if p["prefixed"].lower() in idx_set:
            continue
        code = _CODE_PREFIX_RE.sub("", p["code"])
        if len(code) == 6:
            q_map[code] = {
                "price": p["price"],
                "prev_close": p["prev_close"],
                "open": p["open"],
                "high": p["high"],
                "low": p["low"],
                "pct_chg": p["pct_chg"],
                "volume": p.get("volume"),
                "amount_yuan": p["amount_yuan"],
                "turnover_pct": p["turnover_pct"],
                "pe_ttm": p.get("pe_ttm"),
                "pb": p.get("pb"),
                "total_cap_yi": p.get("total_cap_yi"),
                "float_cap_yi": p.get("float_cap_yi"),
                "bids": p.get("bids") or [],
                "asks": p.get("asks") or [],
                "weibi_pct": p.get("weibi_pct"),
                "quote_at_cst": p["quote_at_cst"],
                "refreshed_at_utc": now_iso,
            }

    with _LOCK:
        _FAST_OVERLAY_INDICES = indices
        _FAST_OVERLAY_QUOTES.update(q_map)
        _FAST_OVERLAY_AT = time.monotonic()
        _FAST_OVERLAY_WALL_AT = time.time()
        _FAST_OVERLAY_ISO = now_iso

    # Proactively invalidate live quant contagion cache so fast refresh immediately updates radar alerts
    try:
        from pulse.application import live_screener_service as _LS
        with _LS._QUANT_RADAR_LOCK:
            _LS._QUANT_RADAR_CACHE = None
    except Exception:
        pass

    return {
        "refreshed": True,
        "cached": False,
        "indices_count": len(indices),
        "quotes_count": len(q_map),
        "refreshed_at_utc": now_iso,
    }


def get_fast_quote_overlay() -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], str | None]:
    with _LOCK:
        return dict(_FAST_OVERLAY_QUOTES), list(_FAST_OVERLAY_INDICES), _FAST_OVERLAY_ISO


def trigger_full_a_refresh_async(lake_root: Path | str, dsn: str | None = None) -> bool:
    """Kick off a background full-A 5,400+ refresh with a 180s cooldown so concurrent callers never stack."""
    global _FULL_A_LAST_TRIGGER
    with _FULL_A_REFRESH_LOCK:
        if (time.monotonic() - _FULL_A_LAST_TRIGGER) < _FULL_A_COOLDOWN_SECONDS:
            return False
        _FULL_A_LAST_TRIGGER = time.monotonic()

    def _worker() -> None:
        conn = None
        try:
            if dsn:
                from pulse.adapters.postgres import db
                conn = db.connect(dsn, autocommit=True)
            refresh_full_a_snapshot(lake_root, conn=conn)
        except Exception:
            logger.warning("background full-A refresh failed", exc_info=True)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    t = threading.Thread(target=_worker, name="pulse-all-a-refresh", daemon=True)
    t.start()
    return True
