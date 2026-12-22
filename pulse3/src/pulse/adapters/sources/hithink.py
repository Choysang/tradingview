"""Tonghuashun (HiThink / Fuyao) official financial data API adapter.

Why: Tonghuashun open-sourced its official A-share data gateway (``https://fuyao.aicubes.cn``,
repo ``Hithink-Tech-Org/Financial-API``) covering:
* Full-market Parquet dumps (10y raw daily K with true CNY turnover, 10-trading-day incremental K,
  and full-history corporate action events) — turning ~3,200 daily Sina requests (~1 hour) into
  1–3 downloads (~5 seconds);
* Meta ticker directory (all SH/SZ/BJ A-shares, indices, ETFs, futures) & trading calendar;
* True PIT financial statements (verified ``report_date_ms`` != ``period_end_ms``) & daily valuation snapshots;
* Short-term A-share special data: limit-up/down/break pools, consecutive-board ladder & promotion stats,
  Dragon-Tiger list (all/org/hot-money + institution & department history), abnormal monitor list,
  anomaly analysis, hot/skyrocket lists (plus 1y history & rank trends), call-auction snapshots & opportunities;
* THS industry/concept index catalogs, current constituents & 5y index K-lines;
* Official 7x24 flashes, stock notices & stock timeline news, plus futures main-continuous basis.

Invariants:
* API key is loaded from ``PULSE_HITHINK_KEY_FILE`` (server ACL secret file), ``HITHINK_FINANCE_API_KEY`` env,
  or user-level ``hithink-finance/credentials.env`` — NEVER logged, printed, or embedded in Captures/errors.
* The signing response stays in memory. Export HTTP metadata without the temporary signed URL.
* All requests pace at <= 1 req/s via ``RateLimitedClient`` (sharing ``PULSE_HOST_PACING_DIR`` across processes)
  and open the circuit immediately on HTTP 429 or business ``code == 4001`` (never retry-storming).
* ``trust_env`` defaults to ``False`` (override with ``PULSE_HITHINK_TRUST_ENV=1``) because local dev proxies
  frequently hang ``fuyao.aicubes.cn`` while direct connections answer in ~50–100 ms.
* Null values from upstream are preserved as ``None`` (never zero-filled). Unit semantics verified empirically:
  ``daily-k`` / ``prices/snapshot`` ``volume`` is SHARES (股), ``turnover`` is CNY yuan;
  ``auction/snapshot`` ``auction_volume`` is LOTS (手, 1 lot = 100 shares) while ``auction_amount`` is CNY yuan.
* Out-of-scope / client-only endpoints (minute K, tick, Level-2, capital-flow, high-frequency, chip-shape,
  turnover-prediction, US/HK stock quotes, macro) are intentionally NOT exposed here.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urlencode

import httpx

from pulse.domain.evidence.announcements import NotData, SchemaChanged

from .http import BLOCK_STATUS, Capture, RateLimitedClient, SourceBlocked, TransportFailure

SOURCE_ID = "hithink_fuyao"
SCHEMA_VERSION = "hithink-fuyao-v1-20261216"
MAPPING_VERSION = "1.0.0"

DEFAULT_BASE_URL = "https://fuyao.aicubes.cn"
ENV_KEY_FILE = "PULSE_HITHINK_KEY_FILE"
ENV_API_KEY = "HITHINK_FINANCE_API_KEY"
ENV_BASE_URL = "PULSE_HITHINK_BASE_URL"
ENV_TRUST_ENV = "PULSE_HITHINK_TRUST_ENV"
ENV_SWITCH_OFF_FILE = "PULSE_HITHINK_OFF_FILE"

CST = timezone(timedelta(hours=8))

# Endpoint IDs (registered in hithink_reg.py)
EP_DUMP_DAILY_K = "market_dump_daily_k"
EP_DUMP_DAILY_K_10D = "market_dump_daily_k_10d"
EP_DUMP_ADJ_FACTORS = "market_dump_adjustment_factors"
EP_TICKERS_LIST = "tickers_list"
EP_TICKERS_SEARCH = "tickers_search"
EP_TRADING_DAYS = "calendar_trading_days"
EP_PRICES_SNAPSHOT = "prices_snapshot"
EP_PRICES_HISTORICAL = "prices_historical"
EP_PRICES_HISTORICAL_BATCH = "prices_historical_batch"
EP_CORP_ACTIONS = "corporate_actions"
EP_FINANCIALS_INCOME_BATCH = "financials_income_batch"
EP_FINANCIALS_BALANCE_BATCH = "financials_balance_batch"
EP_FINANCIALS_CASHFLOW_BATCH = "financials_cashflow_batch"
EP_FINANCIALS_INDICATORS = "financials_indicators"
EP_VALUATIONS_SNAPSHOT = "valuations_snapshot"
EP_IPO_CALENDAR = "ipo_calendar"
EP_LIMIT_UP_POOL = "limit_up_pool"
EP_LIMIT_DOWN_POOL = "limit_down_pool"
EP_LIMIT_BREAK_POOL = "limit_break_pool"
EP_LIMIT_UP_LADDER = "limit_up_ladder"
EP_LIMIT_UP_STATS = "limit_up_statistics"
EP_DRAGON_TIGER_LIST = "dragon_tiger_list"
EP_DRAGON_TIGER_INST = "dragon_tiger_stock_institution"
EP_DRAGON_TIGER_DEPT_CLASSIC = "dragon_tiger_department_classic"
EP_DRAGON_TIGER_DEPT_HIST = "dragon_tiger_department_history"
EP_ABNORMAL_MONITOR = "abnormal_monitor_list"
EP_ANOMALY_LIST = "anomaly_analysis_list"
EP_ANOMALY_STOCK = "anomaly_analysis_stock"
EP_HOT_STOCK_LIST = "hot_stock_list"
EP_SKYROCKET_LIST = "skyrocket_list"
EP_HOT_STOCK_HISTORY = "hot_stock_list_history"
EP_HOT_RANK_TREND = "hot_stock_rank_trend"
EP_AUCTION_SNAPSHOT = "auction_snapshot"
EP_AUCTION_BENCHMARK = "auction_short_term_benchmark"
EP_AUCTION_OPP_DATES = "auction_opportunity_dates"
EP_AUCTION_OPPORTUNITIES = "auction_stock_opportunities"
EP_INDEX_CATALOG = "ths_index_list"
EP_INDEX_CONSTITUENTS = "ths_index_constituents"
EP_INDEX_SNAPSHOT = "index_prices_snapshot"
EP_INDEX_HISTORICAL_BATCH = "index_prices_historical_batch"
EP_NEWS_FLASH_LIST = "news_flash_list"
EP_NEWS_FLASH_REFRESH = "news_flash_refresh"
EP_NEWS_NOTICE_LIST = "news_notice_list"
EP_NEWS_NOTICE_DETAIL = "news_notice_detail"
EP_NEWS_STOCK_TIMELINE = "news_stock_timeline"
EP_FUTURES_BASIS_LATEST = "futures_basis_latest"
EP_FUTURES_BASIS_HIST = "futures_basis_historical"

DUMP_ENDPOINTS: dict[str, tuple[str, str]] = {
    "daily-k": (EP_DUMP_DAILY_K, "/api/dump/market-dumps/daily-k/download-url"),
    "daily-k-10d": (EP_DUMP_DAILY_K_10D, "/api/dump/market-dumps/daily-k-10d/download-url"),
    "adjustment-factors": (EP_DUMP_ADJ_FACTORS, "/api/dump/market-dumps/adjustment-factors/download-url"),
}

FINANCIAL_STATEMENTS: dict[str, tuple[str, str]] = {
    "income-statements": (EP_FINANCIALS_INCOME_BATCH, "/api/a-share/financials/income-statements-batch"),
    "balance-sheets": (EP_FINANCIALS_BALANCE_BATCH, "/api/a-share/financials/balance-sheets-batch"),
    "cash-flow-statements": (EP_FINANCIALS_CASHFLOW_BATCH, "/api/a-share/financials/cash-flow-statements-batch"),
}

NEWS_FLASH_TAGS: dict[str, int] = {
    "a_share": 21103,
    "notice": 34843,
    "futures": 33775,
    "anomaly": 21111,
    "hk_share": 21105,
    "us_share": 21107,
}

INDEX_TAGS = frozenset({"cn_concept", "industry", "region", "tszs"})
ANOMALY_TAG_CODES = frozenset({"LIMIT_UP", "LIMIT_DOWN", "SHARP_RISE", "SHARP_FALL", "RAPID_RALLY", "RAPID_DECLINE"})


class HithinkKeyError(RuntimeError):
    """Missing or malformed Tonghuashun API key."""


class HithinkApiError(RuntimeError):
    """Structured business error from Tonghuashun API envelope (code != 0)."""

    def __init__(self, code: int, message: str, request_id: str | None = None):
        # Upstream free text and request ids can echo credentials. Keep them out of logs and reports.
        super().__init__(f"hithink code={code}")
        self.code = code
        self.api_message = message
        self.request_id = request_id


class HithinkAuthError(HithinkApiError):
    """Authentication or entitlement failure (codes 2001/2002/2003/2004). Never retry blindly."""


class HithinkRequestError(HithinkApiError):
    """Caller parameter or unknown ticker error (codes 1001..1004, 3001, 3004). Never retry."""


class HithinkDataNotReady(HithinkApiError):
    """Upstream data not yet prepared for the requested window (codes 3002, 4040)."""


def _default_credentials_env_path(env: Mapping[str, str] | None = None) -> Path | None:
    env = os.environ if env is None else env
    if sys.platform == "win32":
        appdata = env.get("APPDATA")
        return Path(appdata) / "hithink-finance" / "credentials.env" if appdata else None
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "hithink-finance" / "credentials.env"
    xdg = env.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "hithink-finance" / "credentials.env"


def _validate_key(raw: str) -> str:
    key = raw.strip()
    if not key:
        raise HithinkKeyError("no_key")
    if not key.isascii() or not key.isprintable() or any(ch.isspace() for ch in key):
        raise HithinkKeyError("bad_key")
    return key


def read_key(
    path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    *,
    allow_user_credentials: bool = True,
) -> str:
    """Resolve Tonghuashun API key without ever exposing its value in errors or logs.

    Lookup order:
    1. Explicit ``path`` argument (first non-empty line, UTF-8 with optional BOM).
    2. ``PULSE_HITHINK_KEY_FILE`` (server ACL secret file, e.g. ``C:\\pulse3\\secrets\\hithink.key``).
    3. ``HITHINK_FINANCE_API_KEY`` environment variable.
    4. User-level ``hithink-finance/credentials.env`` (``HITHINK_FINANCE_API_KEY=...``).
    """
    env_map = os.environ if env is None else env
    key_file = path or env_map.get(ENV_KEY_FILE)
    if key_file:
        try:
            lines = Path(key_file).read_text(encoding="utf-8-sig").splitlines()
        except (OSError, ValueError):
            raise HithinkKeyError("no_key_file") from None
        return _validate_key(next((line for line in lines if line.strip()), ""))

    direct = env_map.get(ENV_API_KEY)
    if direct and direct.strip():
        return _validate_key(direct)

    if allow_user_credentials:
        cred_path = _default_credentials_env_path(env_map)
        if cred_path and cred_path.is_file():
            try:
                for line in cred_path.read_text(encoding="utf-8").splitlines():
                    s = line.strip()
                    if not s or s.startswith("#") or "=" not in s:
                        continue
                    k, v = s.split("=", 1)
                    if k.strip() in (ENV_API_KEY, "FUYAO_TOKEN", "API_KEY") and v.strip():
                        return _validate_key(v.strip().strip('"').strip("'"))
            except (OSError, ValueError):
                raise HithinkKeyError("unreadable_credentials_env") from None

    raise HithinkKeyError("no_key")


def is_configured(env: Mapping[str, str] | None = None) -> bool:
    try:
        read_key(env=env)
        return True
    except HithinkKeyError:
        return False


def base_url(env: Mapping[str, str] | None = None) -> str:
    env_map = os.environ if env is None else env
    raw = (env_map.get(ENV_BASE_URL) or DEFAULT_BASE_URL).strip().rstrip("/")
    return raw or DEFAULT_BASE_URL


def trust_env_setting(env: Mapping[str, str] | None = None) -> bool:
    env_map = os.environ if env is None else env
    return str(env_map.get(ENV_TRUST_ENV, "")).strip().lower() in ("1", "true", "yes")


def to_thscode(code: str) -> str:
    """Normalize a bare 6-digit A-share code or existing thscode into canonical ``NNNNNN.{SH|SZ|BJ}``."""
    raw = code.strip().upper()
    if "." in raw:
        left, right = raw.split(".", 1)
        if len(left) == 6 and left.isdigit() and right in ("SH", "SZ", "BJ", "TI", "OF", "CFE", "SHF", "DCE", "CZC", "INE", "GFE"):
            return f"{left}.{right}"
        return raw
    if raw.startswith(("SH", "SZ", "BJ")) and len(raw) == 8 and raw[2:].isdigit():
        return f"{raw[2:]}.{raw[:2]}"
    if len(raw) == 6 and raw.isdigit():
        if raw.startswith(("6", "9", "5")):
            return f"{raw}.SH"
        if raw.startswith(("0", "2", "3", "1")):
            return f"{raw}.SZ"
        if raw.startswith(("4", "8")):
            return f"{raw}.BJ"
    raise ValueError(f"cannot infer thscode exchange suffix for {code!r}; pass explicit thscode")


def split_thscode(thscode: str) -> tuple[str, str]:
    raw = thscode.strip().upper()
    if "." not in raw:
        raise ValueError(f"invalid thscode without suffix: {thscode!r}")
    left, right = raw.split(".", 1)
    return left, right


def cst_day_start_ms(day: date | str) -> int:
    d = date.fromisoformat(day) if isinstance(day, str) else day
    dt = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=CST)
    return int(dt.timestamp() * 1000)


def cst_day_end_ms(day: date | str) -> int:
    d = date.fromisoformat(day) if isinstance(day, str) else day
    dt = datetime(d.year, d.month, d.day, 23, 59, 59, 999000, tzinfo=CST)
    return int(dt.timestamp() * 1000)


def ms_to_cst_date(ms: int | None) -> date | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=CST).date()


def ms_to_utc_iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat()


def _download_url(value: str) -> httpx.URL:
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, ValueError):
        raise TransportFailure("invalid market dump URL") from None
    host = url.host.lower().rstrip(".")
    if url.scheme != "https" or not host or url.userinfo or host == "localhost" or host.endswith(".localhost"):
        raise TransportFailure("unsafe market dump URL")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass  # DNS name
    else:
        if not address.is_global:
            raise TransportFailure("unsafe market dump address")
    return url.copy_with(fragment=None)


@dataclass(frozen=True)
class DumpDownload:
    kind: str
    sign_capture: Capture
    parquet_bytes: bytes = field(repr=False)
    expires_at: str | None
    sanitized_object_url: str


class BudgetedClient(RateLimitedClient):
    """Share the daily reservation count and first block across all scheduled HiThink workers."""

    def __init__(self, ledger: Path, *, daily_cap: int, off_file: Path, **kwargs):
        self.ledger, self.daily_cap, self.off_file = ledger, daily_cap, off_file
        ledger.parent.mkdir(parents=True, exist_ok=True)
        super().__init__(**kwargs)

    def _update(self, *, block: bool) -> None:
        day = self._now().astimezone(CST).date().isoformat()
        with closing(sqlite3.connect(self.ledger, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS usage(day TEXT PRIMARY KEY, calls INTEGER, blocked INTEGER)")
            db.execute("INSERT OR IGNORE INTO usage VALUES (?, 0, 0)", (day,))
            if block:
                db.execute("UPDATE usage SET blocked=1 WHERE day=?", (day,))
                return
            calls, stopped = db.execute("SELECT calls, blocked FROM usage WHERE day=?", (day,)).fetchone()
            if stopped or calls >= self.daily_cap or self.off_file.exists():
                reason = "blocked_today" if stopped else "daily_cap" if calls >= self.daily_cap else "switch_off"
                raise SourceBlocked(f"hithink_{reason}")
            db.execute("UPDATE usage SET calls=calls+1 WHERE day=?", (day,))

    def before_request(self, url: str) -> None:
        if self.circuit_open:
            raise SourceBlocked(f"circuit_open:{self.block_reason}")
        self._update(block=False)
        super().before_request(url)

    def trip_circuit(self, reason: str) -> None:
        super().trip_circuit(reason)
        self._update(block=True)


class HithinkAdapter:
    """Stateful, rate-limited adapter over ``https://fuyao.aicubes.cn``.

    All API requests pass through ``RateLimitedClient`` (<= 1 req/s + circuit breaker on first block).
    """

    def __init__(
        self,
        client: RateLimitedClient | None = None,
        *,
        api_key: str | None = None,
        key_file: str | Path | None = None,
        base: str | None = None,
        min_interval_seconds: float = 1.0,
        timeout: float = 25.0,
        dump_timeout: float = 180.0,
        trust_env: bool | None = None,
        transport: httpx.BaseTransport | None = None,
        dump_transport: httpx.BaseTransport | None = None,
        ledger: Path | None = None,
    ):
        self._api_key = _validate_key(api_key) if api_key is not None else read_key(path=key_file)
        self._base = (base or base_url()).rstrip("/")
        endpoint = httpx.URL(self._base)
        if endpoint.scheme != "https" or not endpoint.host or endpoint.userinfo or endpoint.query or endpoint.fragment:
            raise ValueError("HiThink API base must be an HTTPS URL without credentials, query or fragment")
        eff_trust_env = trust_env_setting() if trust_env is None else trust_env
        self._owns_client = client is None
        if client is None and ledger is not None:
            client = BudgetedClient(
                ledger, daily_cap=int(os.environ.get("PULSE_HITHINK_DAILY_CAP", "600")),
                off_file=Path(os.environ.get(ENV_SWITCH_OFF_FILE) or ledger.with_name("hithink.off")),
                min_interval_seconds=min_interval_seconds, transport=transport, timeout=timeout, trust_env=eff_trust_env,
            )
        self.client = client or RateLimitedClient(min_interval_seconds=min_interval_seconds, transport=transport,
                                                   timeout=timeout, trust_env=eff_trust_env)
        self._dump_client = httpx.Client(
            transport=dump_transport if dump_transport is not None else transport,
            timeout=dump_timeout,
            follow_redirects=False,
            trust_env=eff_trust_env,
            headers={"User-Agent": "pulse3-hithink/1.0"},
        )

    def close(self) -> None:
        if self._owns_client:
            self.client.close()
        self._dump_client.close()

    def __enter__(self) -> "HithinkAdapter":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _get_json(
        self,
        endpoint_id: str,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        request_key: str | None = None,
    ) -> tuple[Capture, Any, str | None]:
        clean_params = {k: str(v) for k, v in (params or {}).items() if v is not None}
        qs = urlencode(clean_params)
        url = f"{self._base}{path}?{qs}" if qs else f"{self._base}{path}"
        rkey = request_key or (f"{endpoint_id}:{qs}" if qs else endpoint_id)
        cap = self.client.request(
            source_id=SOURCE_ID,
            endpoint_id=endpoint_id,
            request_key=rkey,
            url=url,
            headers={"X-api-key": self._api_key, "Accept": "application/json"},
        )
        try:
            env = json.loads(cap.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise NotData(f"hithink {endpoint_id} non-JSON body: {exc}") from exc
        if not isinstance(env, dict) or "code" not in env:
            raise SchemaChanged(f"hithink {endpoint_id} missing ApiResponse envelope")
        code = int(env["code"])
        req_id = env.get("request_id")
        msg = str(env.get("message") or "")
        if code == 0:
            return cap, env.get("data"), req_id
        if code == 4001:
            self.client.trip_circuit("hithink_code_4001")
            raise SourceBlocked("hithink_rate_limited_4001", 429)
        if code in (2001, 2002, 2003, 2004):
            raise HithinkAuthError(code, msg, req_id)
        if code in (3002, 4040):
            raise HithinkDataNotReady(code, msg, req_id)
        if code in (1001, 1002, 1003, 1004, 3001, 3004):
            raise HithinkRequestError(code, msg, req_id)
        if code >= 5000:
            raise TransportFailure(f"hithink_{code}", 502)
        raise HithinkApiError(code, msg, req_id)

    # ── 1. Market Dumps (Full-Market Parquet) ───────────────────────────────
    def _download_parquet(self, url: httpx.URL) -> bytes:
        # httpx logs the complete URL at INFO. Redact only this request's URL argument.
        logger = logging.getLogger("httpx")
        seen: set[httpx.URL] = set()
        for _ in range(5):
            if url in seen:
                raise TransportFailure("repeated market dump redirect")
            seen.add(url)
            public_url = url.copy_with(query=None)
            self.client.before_request(str(public_url))

            def redact(record: logging.LogRecord) -> bool:
                if isinstance(record.args, tuple):
                    record.args = tuple(public_url if isinstance(arg, httpx.URL) and arg == url else arg for arg in record.args)
                return True

            logger.addFilter(redact)
            try:
                response = self._dump_client.get(url)
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                raise TransportFailure(f"dump download failed ({type(exc).__name__}) for {public_url}") from None
            finally:
                logger.removeFilter(redact)
            status = response.status_code
            if status in BLOCK_STATUS:
                self.client.trip_circuit(f"dump_http_{status}")
                raise SourceBlocked(f"dump http_{status} for {public_url}", status)
            if response.next_request is not None:
                url = _download_url(str(response.next_request.url))
                continue
            if not response.is_success:
                raise TransportFailure(f"dump http_{status} for {public_url}", status)
            return response.content
        raise TransportFailure("too many market dump redirects")

    def download_market_dump(self, kind: str) -> DumpDownload:
        """Download full-market Parquet dump (``daily-k``, ``daily-k-10d``, or ``adjustment-factors``).

        Presigned URL is held only in a local variable, never returned or logged.
        """
        if kind not in DUMP_ENDPOINTS:
            raise ValueError(f"unknown market dump kind {kind!r}; expected one of {sorted(DUMP_ENDPOINTS)}")
        ep_id, path = DUMP_ENDPOINTS[kind]
        cap, data, _ = self._get_json(ep_id, path, request_key=f"dump:{kind}")
        if not isinstance(data, dict) or not data.get("presigned_url"):
            raise SchemaChanged(f"hithink {ep_id} missing data.presigned_url")
        url = _download_url(str(data["presigned_url"]))
        expires_at = data.get("presigned_url_expires_at")
        payload = self._download_parquet(url)
        if len(payload) < 12 or not payload.startswith(b"PAR1") or not payload.endswith(b"PAR1"):
            raise NotData(f"hithink dump {kind} response is not a valid Parquet file (len={len(payload)})")
        return DumpDownload(
            kind=kind,
            # The signing response is a temporary credential. Retain HTTP metadata only.
            sign_capture=replace(cap, body=b""),
            parquet_bytes=payload,
            expires_at=str(expires_at) if expires_at is not None else None,
            sanitized_object_url=str(url.copy_with(query=None)),
        )

    # ── 2. Meta & Calendar ──────────────────────────────────────────────────
    def tickers_list(self, *, asset_type: str | None = "a-share", limit: int = 10000, offset: int = 0) -> tuple[Capture, dict]:
        if not (1 <= limit <= 10000):
            raise ValueError("tickers_list limit must be in 1..10000")
        cap, data, _ = self._get_json(
            EP_TICKERS_LIST,
            "/api/meta/tickers/list",
            {"asset_type": asset_type, "limit": limit, "offset": offset},
        )
        return cap, data or {}

    def tickers_list_all(self, *, asset_type: str | None = "a-share", page_size: int = 10000) -> tuple[list[Capture], list[dict], int | None]:
        caps: list[Capture] = []
        items: list[dict] = []
        offset = 0
        latest_ts: int | None = None
        while True:
            cap, data = self.tickers_list(asset_type=asset_type, limit=page_size, offset=offset)
            caps.append(cap)
            if isinstance(data.get("timestamp"), int):
                latest_ts = data["timestamp"]
            batch = data.get("item") or []
            items.extend(batch)
            if len(batch) < page_size:
                break
            offset += page_size
        return caps, items, latest_ts

    def tickers_search(self, q: str, *, limit: int = 10) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(EP_TICKERS_SEARCH, "/api/meta/tickers/search", {"q": q, "limit": limit})
        return cap, data or {}

    def trading_days(self) -> tuple[Capture, dict]:
        """Return rolling 1-year A-share trading calendar ``[today - 1y, today]``."""
        cap, data, _ = self._get_json(EP_TRADING_DAYS, "/api/a-share/calendar/trading-days")
        return cap, data or {}

    # ── 3. A-Share Prices, Corporate Actions, IPO ───────────────────────────
    def prices_snapshot(
        self,
        *,
        thscodes: Sequence[str] | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[Capture, dict]:
        params: dict[str, Any] = {}
        if thscodes is not None:
            norm = [to_thscode(c) for c in thscodes]
            params["thscodes"] = ",".join(norm)
        else:
            params["limit"] = limit
            params["offset"] = offset
        cap, data, _ = self._get_json(EP_PRICES_SNAPSHOT, "/api/a-share/prices/snapshot", params)
        return cap, data or {}

    def prices_historical(
        self,
        thscode: str,
        *,
        start_ms: int,
        end_ms: int,
        interval: str = "1d",
        adjust: str = "none",
    ) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(
            EP_PRICES_HISTORICAL,
            "/api/a-share/prices/historical",
            {"thscode": to_thscode(thscode), "interval": interval, "start": start_ms, "end": end_ms, "adjust": adjust},
        )
        return cap, data or {}

    def prices_historical_batch(
        self,
        thscodes: Sequence[str],
        *,
        start_ms: int,
        end_ms: int,
        interval: str = "1d",
        adjust: str = "none",
    ) -> tuple[Capture, dict]:
        norm = [to_thscode(c) for c in thscodes]
        if not (1 <= len(norm) <= 10):
            raise ValueError("prices_historical_batch accepts 1..10 thscodes")
        cap, data, _ = self._get_json(
            EP_PRICES_HISTORICAL_BATCH,
            "/api/a-share/prices/historical-batch",
            {"thscodes": ",".join(norm), "interval": interval, "start": start_ms, "end": end_ms, "adjust": adjust},
        )
        return cap, data or {}

    def corporate_actions(
        self,
        thscode: str,
        *,
        from_date: str | None = None,
        to_date: str | None = None,
    ) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(
            EP_CORP_ACTIONS,
            "/api/a-share/corporate-actions/adjustment-factors",
            {"thscode": to_thscode(thscode), "from": from_date, "to": to_date},
        )
        return cap, data or {}

    def ipo_calendar_list(self, *, market: str = "sh_sz", status: str = "awaiting_listing") -> tuple[Capture, dict]:
        if market not in ("sh_sz", "bj"):
            raise ValueError("ipo_calendar_list market must be sh_sz or bj")
        if status not in ("upcoming", "subscribable", "awaiting_listing"):
            raise ValueError("ipo_calendar_list status must be upcoming|subscribable|awaiting_listing")
        cap, data, _ = self._get_json(EP_IPO_CALENDAR, "/api/a-share/ipo/calendar-list", {"market": market, "status": status})
        return cap, data or {}

    # ── 4. PIT Financials & Valuations ──────────────────────────────────────
    def financials_batch(
        self,
        statement: str,
        thscodes: Sequence[str],
        *,
        period: str = "quarterly",
        limit: int | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ) -> tuple[Capture, dict]:
        """Fetch consolidated financial statements in batches of up to 10 codes.

        Verified live: ``report_date_ms`` is the true PIT filing/disclosure date distinct from ``period_end_ms``.
        """
        if statement not in FINANCIAL_STATEMENTS:
            raise ValueError(f"unknown financial statement {statement!r}; expected {sorted(FINANCIAL_STATEMENTS)}")
        if period not in ("annual", "quarterly"):
            raise ValueError("period must be annual or quarterly")
        norm = [to_thscode(c) for c in thscodes]
        if not (1 <= len(norm) <= 10):
            raise ValueError("financials_batch accepts 1..10 thscodes")
        use_window = start_ms is not None or end_ms is not None
        if use_window and limit is not None:
            raise ValueError("limit is mutually exclusive with start_ms/end_ms")
        if use_window and (start_ms is None or end_ms is None):
            raise ValueError("start_ms and end_ms must be provided together")
        params: dict[str, Any] = {"thscodes": ",".join(norm), "period": period}
        if use_window:
            params["start"] = start_ms
            params["end"] = end_ms
        elif limit is not None:
            if not (1 <= limit <= 20):
                raise ValueError("financials limit must be in 1..20")
            params["limit"] = limit
        ep_id, path = FINANCIAL_STATEMENTS[statement]
        cap, data, _ = self._get_json(ep_id, path, params)
        return cap, data or {}

    def financials_indicators(self, thscode: str, *, report: str) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(
            EP_FINANCIALS_INDICATORS,
            "/api/a-share/financials/indicators",
            {"thscode": to_thscode(thscode), "report": report},
        )
        return cap, data or {}

    def valuations_snapshot(self, thscodes: Sequence[str]) -> tuple[Capture, dict]:
        """Fetch current PE(TTM/MRQ), PB(MRQ), PS(TTM), PCF(TTM) for up to 100 A-shares."""
        norm = [to_thscode(c) for c in thscodes]
        if not (1 <= len(norm) <= 100):
            raise ValueError("valuations_snapshot accepts 1..100 thscodes")
        cap, data, _ = self._get_json(
            EP_VALUATIONS_SNAPSHOT,
            "/api/a-share/valuations/snapshot",
            {"thscodes": ",".join(norm)},
        )
        return cap, data or {}

    # ── 5. A-Share Short-Term Special Data ──────────────────────────────────
    def _paged_pool(
        self,
        endpoint_id: str,
        path: str,
        *,
        date_ms: int | None = None,
        size: int = 200,
        sort_field: str | None = None,
        sort_dir: str = "desc",
    ) -> tuple[list[Capture], list[dict], int | None]:
        caps: list[Capture] = []
        items: list[dict] = []
        page = 1
        ts: int | None = None
        while True:
            cap, data, _ = self._get_json(
                endpoint_id,
                path,
                {"date_ms": date_ms, "page": page, "size": size, "sort_field": sort_field, "sort_dir": sort_dir},
            )
            caps.append(cap)
            if isinstance(data, dict):
                if isinstance(data.get("timestamp"), int):
                    ts = data["timestamp"]
                batch = data.get("item") or []
                items.extend(batch)
                pag = data.get("pagination") or {}
                total_pages = int(pag.get("pages") or 1)
                if page >= total_pages or not batch:
                    break
            else:
                break
            page += 1
        return caps, items, ts

    def limit_up_pool(self, *, session_date: date | str | None = None, size: int = 200) -> tuple[list[Capture], list[dict], int | None]:
        dms = cst_day_start_ms(session_date) if session_date is not None else None
        return self._paged_pool(
            EP_LIMIT_UP_POOL,
            "/api/a-share/special-data/limit-up-pool",
            date_ms=dms,
            size=size,
            sort_field="limit_up_time",
            sort_dir="asc",
        )

    def limit_down_pool(self, *, session_date: date | str | None = None, size: int = 200) -> tuple[list[Capture], list[dict], int | None]:
        dms = cst_day_start_ms(session_date) if session_date is not None else None
        return self._paged_pool(
            EP_LIMIT_DOWN_POOL,
            "/api/a-share/special-data/limit-down-pool",
            date_ms=dms,
            size=size,
            sort_field="last_limit_time",
            sort_dir="desc",
        )

    def limit_break_pool(self, *, session_date: date | str | None = None, size: int = 200) -> tuple[list[Capture], list[dict], int | None]:
        dms = cst_day_start_ms(session_date) if session_date is not None else None
        return self._paged_pool(
            EP_LIMIT_BREAK_POOL,
            "/api/a-share/special-data/limit-break-pool",
            date_ms=dms,
            size=size,
            sort_field="open_times",
            sort_dir="desc",
        )

    def limit_up_ladder(self) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(EP_LIMIT_UP_LADDER, "/api/a-share/special-data/limit-up-ladder")
        return cap, data or {}

    def limit_up_statistics(self, *, session_date: date | str | None = None) -> tuple[Capture, dict]:
        ds = session_date.isoformat() if isinstance(session_date, date) else session_date
        cap, data, _ = self._get_json(EP_LIMIT_UP_STATS, "/api/a-share/special-data/limit-up-statistics", {"date": ds})
        return cap, data or {}

    def dragon_tiger_list(self, *, board_type: str = "all", session_date: date | str | None = None) -> tuple[Capture, dict]:
        if board_type not in ("all", "org", "hot_money"):
            raise ValueError("board_type must be all|org|hot_money")
        ds = session_date.isoformat() if isinstance(session_date, date) else session_date
        cap, data, _ = self._get_json(
            EP_DRAGON_TIGER_LIST,
            "/api/a-share/special-data/dragon-tiger-list",
            {"board_type": board_type, "date": ds},
        )
        return cap, data or {}

    def dragon_tiger_stock_institution(
        self,
        thscode: str,
        *,
        session_date: date | str | None = None,
        range_days: int | None = None,
    ) -> tuple[Capture, dict]:
        ds = session_date.isoformat() if isinstance(session_date, date) else session_date
        cap, data, _ = self._get_json(
            EP_DRAGON_TIGER_INST,
            "/api/a-share/special-data/dragon-tiger-stock-institution",
            {"thscode": to_thscode(thscode), "date": ds, "range_days": range_days},
        )
        return cap, data or {}

    def dragon_tiger_department_history(
        self,
        department_id: str,
        *,
        page: int = 1,
        size: int = 30,
        min_net_buy_amount: int | None = None,
    ) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(
            EP_DRAGON_TIGER_DEPT_HIST,
            "/api/a-share/special-data/dragon-tiger-department-history",
            {"department_id": department_id, "page": page, "size": size, "min_net_buy_amount": min_net_buy_amount},
        )
        return cap, data or {}

    def abnormal_monitor_list(self, *, state: str = "current", max_pages: int = 20) -> tuple[list[Capture], list[dict]]:
        if state not in ("current", "history"):
            raise ValueError("state must be current or history")
        caps: list[Capture] = []
        items: list[dict] = []
        for page in range(1, max_pages + 1):
            cap, data, _ = self._get_json(
                EP_ABNORMAL_MONITOR,
                "/api/a-share/special-data/abnormal-monitor-list",
                {"state": state, "page": page, "size": 30},
            )
            caps.append(cap)
            batch = (data or {}).get("item") or []
            items.extend(batch)
            pag = (data or {}).get("pagination") or {}
            if not pag.get("has_next") or not batch:
                break
        return caps, items

    def anomaly_analysis_list(self, *, tag_codes: Sequence[str] | None = None) -> tuple[Capture, dict]:
        tc: str | None = None
        if tag_codes:
            norm = [t.strip().upper() for t in tag_codes]
            bad = set(norm) - ANOMALY_TAG_CODES
            if bad:
                raise ValueError(f"unknown anomaly tag_codes: {sorted(bad)}")
            tc = ",".join(norm)
        cap, data, _ = self._get_json(EP_ANOMALY_LIST, "/api/a-share/special-data/anomaly-analysis-list", {"tag_codes": tc})
        return cap, data or {}

    def anomaly_analysis_stock(self, thscodes: Sequence[str]) -> tuple[Capture, dict]:
        norm = [to_thscode(c) for c in thscodes]
        if not (1 <= len(norm) <= 50):
            raise ValueError("anomaly_analysis_stock accepts 1..50 thscodes")
        cap, data, _ = self._get_json(
            EP_ANOMALY_STOCK,
            "/api/a-share/special-data/anomaly-analysis-stock",
            {"thscodes": ",".join(norm)},
        )
        return cap, data or {}

    def hot_stock_list(self, *, period: str = "day", limit: int = 100) -> tuple[Capture, dict]:
        if period not in ("day", "hour"):
            raise ValueError("period must be day or hour")
        cap, data, _ = self._get_json(
            EP_HOT_STOCK_LIST,
            "/api/a-share/special-data/hot-stock-list",
            {"period": period, "limit": limit},
        )
        return cap, data or {}

    def skyrocket_list(self, *, period: str = "day", limit: int = 100) -> tuple[Capture, dict]:
        if period not in ("day", "hour"):
            raise ValueError("period must be day or hour")
        cap, data, _ = self._get_json(
            EP_SKYROCKET_LIST,
            "/api/a-share/special-data/skyrocket-list",
            {"period": period, "limit": limit},
        )
        return cap, data or {}

    def hot_stock_list_history(self, session_date: date | str) -> tuple[Capture, dict]:
        ds = session_date.isoformat() if isinstance(session_date, date) else session_date
        cap, data, _ = self._get_json(EP_HOT_STOCK_HISTORY, "/api/a-share/special-data/hot-stock-list-history", {"date": ds})
        return cap, data or {}

    def hot_stock_rank_trend(self, thscode: str, *, start_date: str, end_date: str) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(
            EP_HOT_RANK_TREND,
            "/api/a-share/special-data/hot-stock-rank-trend",
            {"thscode": to_thscode(thscode), "start_date": start_date, "end_date": end_date},
        )
        return cap, data or {}

    def auction_snapshot(self, thscodes: Sequence[str], *, stage: str = "final") -> tuple[Capture, dict]:
        """Fetch call-auction snapshot (up to 100 codes).

        Empirically verified unit: ``auction_volume`` is LOTS (手, x100 = shares); ``auction_amount`` is CNY yuan.
        """
        if stage not in ("live", "final"):
            raise ValueError("stage must be live or final")
        norm = [to_thscode(c) for c in thscodes]
        if not (1 <= len(norm) <= 100):
            raise ValueError("auction_snapshot accepts 1..100 thscodes")
        cap, data, _ = self._get_json(
            EP_AUCTION_SNAPSHOT,
            "/api/a-share/auction/snapshot",
            {"thscodes": ",".join(norm), "stage": stage},
        )
        return cap, data or {}

    def auction_short_term_benchmark(self, *, session_date: date | str | None = None) -> tuple[Capture, dict]:
        ds = session_date.isoformat() if isinstance(session_date, date) else session_date
        cap, data, _ = self._get_json(EP_AUCTION_BENCHMARK, "/api/a-share/auction/short-term-benchmark", {"date": ds})
        return cap, data or {}

    def auction_opportunity_dates(self) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(EP_AUCTION_OPP_DATES, "/api/a-share/special-data/auction-opportunity-dates")
        return cap, data or {}

    def auction_stock_opportunities(
        self,
        *,
        session_date: date | str | None = None,
        market: str = "a_share",
        exclude_st: bool = False,
        max_pages: int = 10,
    ) -> tuple[list[Capture], list[dict], str | None]:
        ds = session_date.isoformat() if isinstance(session_date, date) else session_date
        caps: list[Capture] = []
        items: list[dict] = []
        trade_date: str | None = ds
        for page in range(1, max_pages + 1):
            cap, data, _ = self._get_json(
                EP_AUCTION_OPPORTUNITIES,
                "/api/a-share/special-data/auction-stock-opportunities",
                {
                    "date": ds,
                    "market": market,
                    "exclude_st": "true" if exclude_st else "false",
                    "page": page,
                    "size": 20,
                },
            )
            caps.append(cap)
            if isinstance(data, dict):
                trade_date = data.get("trade_date") or trade_date
                batch = data.get("item") or []
                items.extend(batch)
                pag = data.get("pagination") or {}
                if not pag.get("has_next") or not batch:
                    break
            else:
                break
        return caps, items, trade_date

    # ── 6. Indices & Sectors ────────────────────────────────────────────────
    def ths_index_list(self, *, tag: str = "cn_concept") -> tuple[Capture, dict]:
        t = tag.strip().lower()
        if t not in INDEX_TAGS:
            raise ValueError(f"index tag must be one of {sorted(INDEX_TAGS)}")
        cap, data, _ = self._get_json(EP_INDEX_CATALOG, "/api/a-share-index/catalog/ths-index-list", {"tag": t})
        return cap, data or {}

    def ths_index_constituents(self, thscode: str) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(
            EP_INDEX_CONSTITUENTS,
            "/api/a-share-index/constituents/ths-stock-list",
            {"thscode": thscode.strip().upper()},
        )
        return cap, data or {}

    def index_prices_snapshot(self, thscodes: Sequence[str]) -> tuple[Capture, dict]:
        norm = [c.strip().upper() for c in thscodes if c.strip()]
        if not norm:
            raise ValueError("index_prices_snapshot requires at least one thscode")
        cap, data, _ = self._get_json(EP_INDEX_SNAPSHOT, "/api/a-share-index/prices/snapshot", {"thscodes": ",".join(norm)})
        return cap, data or {}

    def index_prices_historical_batch(
        self,
        thscodes: Sequence[str],
        *,
        start_ms: int,
        end_ms: int,
    ) -> tuple[Capture, dict]:
        norm = [c.strip().upper() for c in thscodes if c.strip()]
        if not (1 <= len(norm) <= 10):
            raise ValueError("index_prices_historical_batch accepts 1..10 thscodes")
        cap, data, _ = self._get_json(
            EP_INDEX_HISTORICAL_BATCH,
            "/api/a-share-index/prices/historical-batch",
            {"thscodes": ",".join(norm), "interval": "1d", "start": start_ms, "end": end_ms},
        )
        return cap, data or {}

    # ── 7. Official News, Notices & Futures Basis ───────────────────────────
    def news_flash_list(self, *, tag_id: int = 21103, seq: str = "0") -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(EP_NEWS_FLASH_LIST, "/api/news/flash/list", {"tag_id": tag_id, "seq": str(seq)})
        return cap, data or {}

    def news_flash_refresh(self, *, tag_id: int = 21103, seq: str, create_time_ms: int) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(
            EP_NEWS_FLASH_REFRESH,
            "/api/news/flash/refresh",
            {"tag_id": tag_id, "seq": str(seq), "create_time_ms": create_time_ms},
        )
        return cap, data or {}

    def news_notice_list(
        self,
        thscode: str,
        *,
        ctime: str = "0",
        limit: int = 20,
        classify: str = "all",
    ) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(
            EP_NEWS_NOTICE_LIST,
            "/api/news/notice/list",
            {"thscode": to_thscode(thscode), "ctime": str(ctime), "limit": limit, "classify": classify},
        )
        return cap, data or {}

    def news_notice_detail(self, seq: str) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(EP_NEWS_NOTICE_DETAIL, "/api/news/notice/detail", {"seq": str(seq)})
        return cap, data or {}

    def news_stock_timeline(self, thscode: str, *, offset: str = "first", size: int = 20) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(
            EP_NEWS_STOCK_TIMELINE,
            "/api/news/stock/timeline-list",
            {"thscode": to_thscode(thscode), "offset": offset, "size": size},
        )
        return cap, data or {}

    def futures_basis_main_continuous_latest(self) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(EP_FUTURES_BASIS_LATEST, "/api/futures/basis/main-continuous-latest")
        return cap, data or {}

    def futures_basis_historical(self, thscode: str) -> tuple[Capture, dict]:
        cap, data, _ = self._get_json(
            EP_FUTURES_BASIS_HIST,
            "/api/futures/basis/historical",
            {"thscode": thscode.strip().upper()},
        )
        return cap, data or {}
