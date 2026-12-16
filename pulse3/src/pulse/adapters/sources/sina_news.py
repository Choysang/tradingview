"""Sina Finance 7x24 live telegraph adapter (public JSON feed, verified reachable from cloud servers).

Why: Multi-source news cross-verification needs reliable, non-blocked 7x24 financial feeds
alongside CLS, Eastmoney, and Tonghuashun. Sina Finance zhibo_id=152 provides live 24x7
macro & A-share dispatches with structured timestamps and stock links.
Invariants:
* Strictly uses ``RateLimitedClient`` (<= 1 req/s/host, stop immediately on 403/429/456/501).
* Cursor traversal uses ``skip`` (never ``break``) so pinned items never starve newer items.
* Missing fields remain None/empty, never guessed.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .http import Capture, RateLimitedClient

CST = ZoneInfo("Asia/Shanghai")
SOURCE_ID = "sina_finance_724"
ENDPOINT_ID = "zhibo_152"
URL = "https://zhibo.sina.com.cn/api/zhibo/feed?page=1&page_size=25&zhibo_id=152&type=0"
SCHEMA_VERSION = "sina-zhibo-152-20261128"
MAPPING_VERSION = "1.0.0"
HEADERS = {"Referer": "https://finance.sina.com.cn/"}
SOURCE_ROWS = {
    SOURCE_ID: ("Sina Finance 7x24 live telegraph (zhibo 152)", "https://finance.sina.com.cn/7x24/")
}

POLICY = {
    "timezone": "Asia/Shanghai",
    "calendar_id": "news_24x7",
    "authority_tier": "tier2_financial_press",
    "empty_result": "success_empty is not an error",
    "cursor_semantics": "skip seen ids (never break on pinned top items)",
    "rate_limit": "<=1 request/second per host, stop on 403/429/456/501",
}

_CODE_RE = re.compile(r"(?<!\d)((?:60[0135]\d{3}|00[0123]\d{3}|30[01]\d{3}|68[89]\d{3}))(?!\d)")
_BRACKET_RE = re.compile(r"【([^】]{3,90})】")
_DT_RE = re.compile(r"(\d{4})[-/](\d{2})[-/](\d{2})[\sT]+(\d{2}):(\d{2})(?::(\d{2}))?")


def register(add, endpoint_spec_cls, sources: dict) -> None:
    """Register Sina Finance 7x24 live feed into the central source registry."""
    sources.update(SOURCE_ROWS)
    add(endpoint_spec_cls(
        SOURCE_ID, ENDPOINT_ID, SCHEMA_VERSION, MAPPING_VERSION,
        "EvidenceDocument", "poll", 1800, 300, None, POLICY, True, None,
    ))


def _parse_cst(text: str | None) -> datetime | None:
    if not text or not isinstance(text, str):
        return None
    m = _DT_RE.search(text.strip())
    if not m:
        return None
    yr, mo, dy, hh, mm, ss = (
        int(m.group(1)), int(m.group(2)), int(m.group(3)),
        int(m.group(4)), int(m.group(5)), int(m.group(6) or 0),
    )
    return datetime(yr, mo, dy, hh, mm, ss, tzinfo=CST).astimezone(timezone.utc)


class SinaNewsAdapter:
    """Rate-limited adapter for Sina Finance 7x24 JSON telegraph."""

    def __init__(self, client: RateLimitedClient):
        self.client = client

    def page(self, page_size: int = 25) -> Capture:
        url = f"https://zhibo.sina.com.cn/api/zhibo/feed?page=1&page_size={max(1, min(int(page_size), 50))}&zhibo_id=152&type=0"
        return self.client.request(
            source_id=SOURCE_ID,
            endpoint_id=ENDPOINT_ID,
            request_key=f"zhibo152:p1:{page_size}",
            url=url,
            headers=HEADERS,
        )


def recorder_items(body: bytes, seen_ids: set[str] | None = None) -> tuple[list[dict], int]:
    """Parse Sina 7x24 JSON into canonical news recorder items using skip cursor semantics."""
    from .news_items import BadAnswer, bare_codes

    try:
        doc = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BadAnswer(f"sina_724 invalid json: {type(exc).__name__}") from exc
    if not isinstance(doc, dict):
        raise BadAnswer("sina_724 root is not a JSON object")
    rows = (((doc.get("result") or {}).get("data") or {}).get("feed") or {}).get("list")
    if not isinstance(rows, list):
        raise BadAnswer("sina_724 missing result.data.feed.list")

    seen = seen_ids or set()
    items: list[dict] = []
    skipped = 0
    for r in rows:
        if not isinstance(r, dict):
            continue
        raw_id = str(r.get("id") or "").strip()
        text = str(r.get("rich_text") or "").strip()
        if not text:
            continue
        if not raw_id:
            raw_id = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        if raw_id in seen:
            skipped += 1
            continue  # REDLINE: skip, never break!

        m_br = _BRACKET_RE.search(text)
        title = m_br.group(1).strip() if m_br else text[:72].strip()
        pub_at = _parse_cst(str(r.get("create_time") or ""))
        mod_at = _parse_cst(str(r.get("update_time") or ""))

        found_codes: list[str] = _CODE_RE.findall(text)
        ext_raw = r.get("ext")
        if isinstance(ext_raw, str) and ext_raw.startswith("{"):
            try:
                ext_doc = json.loads(ext_raw)
                for st in ext_doc.get("stocks") or []:
                    if isinstance(st, dict) and str(st.get("market") or "").lower() == "cn":
                        sym = re.sub(r"^(?:sh|sz|bj)", "", str(st.get("symbol") or ""), flags=re.IGNORECASE)
                        if re.fullmatch(r"\d{6}", sym):
                            found_codes.append(sym)
            except Exception:
                pass

        items.append({
            "item_id": raw_id,
            "title": title,
            "body": text,
            "url": r.get("docurl") or None,
            "source_published_at": pub_at,
            "source_modified_at": mod_at if mod_at != pub_at else None,
            "codes": bare_codes(found_codes),
            "comments": None,
            "level": "focus" if str(r.get("is_focus") or "0") == "1" else "normal",
        })
    return items, skipped
