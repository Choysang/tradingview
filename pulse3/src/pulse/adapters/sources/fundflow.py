"""Eastmoney platform-computed fund-flow adapter (``fflow/daykline``), spec FINAL §5 / sources §7.

Why: provider-derived fund-flow observations. Eastmoney's own FAQ says these flows are computed by
its software (order-size classification); they are a PROVIDER METHOD, not an exchange fact, and are
stored under their own metric namespace and methodology version (never merged with another provider).

Invariants: only builds requests; raw JSON stored first by the caller. The ``push2his`` host answers
plain ``http`` but its TLS handshake timed out from the development host; the scheme is part of the
registered endpoint policy, not a silent downgrade of a credentialed call (no credentials are sent).
Not covered: intraday flow, northbound/southbound exchange statistics, ETF share changes.
"""
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from pulse.domain.evidence.announcements import NotData, SchemaChanged
from pulse.domain.intelligence.feeds import FundFlowDay, ParsedFundFlow

from .http import Capture, RateLimitedClient
from .registry import EndpointSpec

SOURCE_ID = "eastmoney_fund_flow"  # id from source_catalog_v3
ENDPOINT_ID = "fflow_daykline"
URL = "http://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
SCHEMA_VERSION = "eastmoney-fflow-daykline-recorded-20261111"
MAPPING_VERSION = "1.0.0"
HEADERS = {"Referer": "https://data.eastmoney.com/zjlx/"}
FIELDS2 = "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65"
UT = "b2884a393a59ad64002292a3e90d46a5"  # public web-client constant of the site, not a credential

SINA_SOURCE_ID = "sina_fund_flow"
SINA_ENDPOINT_ID = "moneyflow_day"
SINA_URL = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_qsfx_lscjfb"
SINA_SCHEMA_VERSION = "sina-moneyflow-day-20261128"
SINA_MAPPING_VERSION = "1.0.0"
SINA_HEADERS = {"Referer": "https://finance.sina.com.cn/"}

SOURCE_ROWS = {
    SOURCE_ID: ("Eastmoney fund flow (provider-computed)", "https://data.eastmoney.com/zjlx/"),
    SINA_SOURCE_ID: ("Sina Finance money flow order-tier (provider-computed)", "https://vip.stock.finance.sina.com.cn/moneyflow/"),
}

POLICY = {
    "timezone": "Asia/Shanghai", "calendar_id": "exchange_sessions", "entitlement_status": "public_read_candidate_unconfirmed",
    "scheme": "http (https handshake timed out from the dev host)", "measurement_class": "provider_derived",
    "methodology_note": "vendor FAQ: computed by the software from order and trade information; thresholds undisclosed",
    "rate_limit": "<=1 request/second, stop on 403/429/456/501",
}
SINA_POLICY = {
    "timezone": "Asia/Shanghai", "calendar_id": "exchange_sessions", "entitlement_status": "public_unauthenticated_endpoint",
    "measurement_class": "provider_derived",
    "methodology_note": "Sina MoneyFlow order-tier net inflow (r0 super-large, r1 large, r2 medium, r3 small, netamount); distinct series from Eastmoney",
    "rate_limit": "<=1 request/second, stop on 403/429/456/501",
}
SPEC = EndpointSpec(SOURCE_ID, ENDPOINT_ID, SCHEMA_VERSION, MAPPING_VERSION, "FundFlowObservation", "poll", 86400, 3600, None, POLICY, True, None)
SINA_SPEC = EndpointSpec(SINA_SOURCE_ID, SINA_ENDPOINT_ID, SINA_SCHEMA_VERSION, SINA_MAPPING_VERSION, "FundFlowObservation", "poll", 86400, 3600, None, SINA_POLICY, True, None)


def secid(code: str) -> str:
    return ("1." if code.startswith("6") else "0.") + code


def sina_daima(code: str) -> str:
    c = str(code).strip()
    if c.startswith(("6", "9")):
        return f"sh{c}"
    if c.startswith(("4", "8")):
        return f"bj{c}"
    return f"sz{c}"


def _dec(val: object) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).strip()
    if not s or s in ("-", "--", "null", "None"):
        return None
    try:
        d = Decimal(s)
        return d if d.is_finite() else None
    except InvalidOperation:
        return None


def parse_sina_fundflow(body: bytes, code: str) -> ParsedFundFlow:
    """Parse Sina MoneyFlow JSON array into ``ParsedFundFlow`` (missing stays None, never 0)."""
    text = body.decode("utf-8", errors="replace").strip()
    if not text or text == "null":
        return ParsedFundFlow(code=code, name=None, days=(), empty_success=True)
    if text.startswith("<"):
        raise NotData("sina_moneyflow_html_page")
    try:
        rows = json.loads(text)
    except json.JSONDecodeError as exc:
        raise NotData(f"sina_moneyflow_invalid_json:{exc}") from exc
    if not isinstance(rows, list):
        raise SchemaChanged("sina_moneyflow_not_list")
    days: list[FundFlowDay] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        td = str(r.get("opendate") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", td):
            continue
        ratio_raw = _dec(r.get("ratioamount"))
        ratio_pct = (ratio_raw * Decimal("100")) if ratio_raw is not None else None
        vals: dict[str, Decimal | None] = {
            "main_net": _dec(r.get("netamount")),
            "small_net": _dec(r.get("r3_net")),
            "medium_net": _dec(r.get("r2_net")),
            "large_net": _dec(r.get("r1_net")),
            "super_large_net": _dec(r.get("r0_net")),
            "main_ratio": ratio_pct,
            "small_ratio": None,
            "medium_ratio": None,
            "large_ratio": None,
            "super_large_ratio": None,
        }
        days.append(FundFlowDay(code=code, trade_date=td, values=vals))
    return ParsedFundFlow(code=code, name=None, days=tuple(days), empty_success=(len(days) == 0))


class FundFlowAdapter:
    def __init__(self, client: RateLimitedClient):
        self.client = client

    def daykline(self, code: str, limit: int = 10) -> Capture:
        q = urlencode({"lmt": limit, "klt": 101, "secid": secid(code), "fields1": "f1,f2,f3,f7", "fields2": FIELDS2, "ut": UT}, safe=",")
        return self.client.request(source_id=SOURCE_ID, endpoint_id=ENDPOINT_ID, request_key=f"daykline:{code}:{limit}", url=f"{URL}?{q}", headers=HEADERS)


class SinaFundFlowAdapter:
    def __init__(self, client: RateLimitedClient):
        self.client = client

    def daykline(self, code: str, limit: int = 10) -> Capture:
        daima = sina_daima(code)
        q = urlencode({"page": 1, "num": max(1, min(int(limit), 30)), "sort": "opendate", "asc": 0, "daima": daima})
        return self.client.request(
            source_id=SINA_SOURCE_ID,
            endpoint_id=SINA_ENDPOINT_ID,
            request_key=f"moneyflow:{code}:{limit}",
            url=f"{SINA_URL}?{q}",
            headers=SINA_HEADERS,
        )
