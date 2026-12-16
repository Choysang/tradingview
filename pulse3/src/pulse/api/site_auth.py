"""Site login gate & multi-user RBAC (Admin + Member Sub-Accounts) behind HTTPS reverse proxy (Caddy on 443 -> 127.0.0.1:8200).

Why:
- Public HTTPS access requires login before every page and every ``/v1`` call.
- Supports BOTH legacy single-password mode (``PULSE_SITE_PASSWORD_FILE`` alone) and multi-user RBAC
  (``site_users.json`` in the same ACL-restricted secrets directory):
  * ``admin``: full permissions, including User Management, paid LLM triggers (``gpt-6-luna``),
    heavy multi-horizon backtest/evolution runs, patrol auto-heal, alert rule sync, and sync jobs.
  * ``member`` (sub-accounts): full read access to all market, screener, stock
    deep-dive, evolution, and book views, plus on-demand quote refresh, personal watchlist/notes,
    and self-service password change — strictly blocked (403) from admin/paid/ops actions.
- Only scrypt password hashes are stored (NEVER plaintext). Per-user session cookies ``pulse_site``
  are HMAC-signed and bound to that user's password hash, so resetting/disabling a sub-account
  immediately revokes ONLY that account's sessions while keeping other users signed in.
- Direct loopback requests (SSH tunnel, server scripts, unit tests) pass as local ``admin`` unless
  ``PULSE_SITE_AUTH=on`` for non-loopback peers.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

COOKIE = "pulse_site"
SESSION_SECONDS = 30 * 24 * 3600
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1
SCRYPT_MAXMEM = 128 * 1024 * 1024
MIN_PASSWORD_LEN = 12
MAX_BODY = 4096
LOCK_WINDOW = 15 * 60
LOCK_PER_CLIENT = 5
JSON_PREFIXES = ("/v1", "/mcp", "/healthz", "/app-config.json")
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,31}$")
VALID_ROLES = ("admin", "member")

# Paths strictly restricted to role == "admin" (middleware-enforced defense-in-depth)
ADMIN_ONLY_PREFIXES = (
    "/v1/x/bf/live/admin",
)
ADMIN_ONLY_POST_PATHS = (
    "/v1/x/bf/live/llm-screener/run",
    "/v1/x/bf/live/evolution-diagnosis/run",
    "/v1/x/bf/live/patrol/heal-now",
    "/v1/x/bf/live/alerts/sync-smart",
    "/v1/x/bf/live/alerts/resolve",
)
ADMIN_ONLY_WRITE_PREFIXES = (
    "/v1/jobs",
    "/v1/x/bf/sync",
)

_USERS_LOCK = threading.Lock()


# ---------------------------------------------------------------- password hash & generator

def hash_password(password: str, *, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, maxmem=SCRYPT_MAXMEM)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, want = stored.strip().split("$")
        if kind != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), maxmem=SCRYPT_MAXMEM)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk.hex(), want)


def generate_secure_password(length: int = 16) -> str:
    """Generate a high-entropy ASCII password (no ambiguous chars 0/O/1/l/I, safe across all keyboards)."""
    length = max(MIN_PASSWORD_LEN, min(32, int(length)))
    uppers = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    lowers = "abcdefghijkmnopqrstuvwxyz"
    digits = "23456789"
    symbols = "!@#$%^&*"
    pool = uppers + lowers + digits + symbols
    chars = [
        secrets.choice(uppers),
        secrets.choice(uppers),
        secrets.choice(lowers),
        secrets.choice(lowers),
        secrets.choice(digits),
        secrets.choice(digits),
        secrets.choice(symbols),
        secrets.choice(symbols),
    ]
    while len(chars) < length:
        chars.append(secrets.choice(pool))
    # Fisher-Yates shuffle with CSPRNG
    for i in range(len(chars) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        chars[i], chars[j] = chars[j], chars[i]
    return "".join(chars)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


from pulse.domain.common import atomic_write_text as _atomic_write


def _read(env: str) -> str | None:
    path = os.environ.get(env)
    if not path:
        return None
    try:
        text = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def users_file_path() -> Path | None:
    explicit = os.environ.get("PULSE_SITE_USERS_FILE")
    if explicit:
        return Path(explicit)
    pw_path = os.environ.get("PULSE_SITE_PASSWORD_FILE")
    if pw_path:
        return Path(pw_path).with_name("site_users.json")
    return None


def credentials() -> tuple[str, bytes] | None:
    """(legacy admin password hash, HMAC key) or None when the gate is not configured."""
    stored, key = _read("PULSE_SITE_PASSWORD_FILE"), _read("PULSE_SITE_SECRET_FILE")
    if not stored or not key:
        return None
    try:
        return stored, bytes.fromhex(key)
    except ValueError:
        return None


def _default_admin_record(stored_hash: str) -> dict[str, Any]:
    now = _now_iso()
    return {
        "username": "admin",
        "display_name": "系统管理员",
        "role": "admin",
        "password_hash": stored_hash,
        "enabled": True,
        "created_at": now,
        "updated_at": now,
        "last_login_at": None,
    }


logger = logging.getLogger(__name__)


def load_users_map(*, fallback_admin_hash: str | None = None, strict: bool = False) -> dict[str, dict[str, Any]]:
    """Load users from ``site_users.json`` (secrets folder), falling back cleanly to legacy admin hash."""
    p = users_file_path()
    if p is not None and p.exists():
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            raw_users = doc.get("users") if isinstance(doc, dict) else None
            if isinstance(raw_users, dict) and raw_users:
                clean: dict[str, dict[str, Any]] = {}
                for uname, rec in raw_users.items():
                    if isinstance(rec, dict) and rec.get("password_hash"):
                        u = str(rec.get("username") or uname)
                        clean[u] = {
                            "username": u,
                            "display_name": str(rec.get("display_name") or u),
                            "role": rec.get("role") if rec.get("role") in VALID_ROLES else "member",
                            "password_hash": str(rec["password_hash"]),
                            "enabled": bool(rec.get("enabled", True)),
                            "created_at": rec.get("created_at"),
                            "updated_at": rec.get("updated_at"),
                            "last_login_at": rec.get("last_login_at"),
                        }
                if clean:
                    return clean
        except Exception as exc:
            if strict:
                raise RuntimeError(f"账号配置文件 {p} 读取或解析失败，拒绝覆盖以防丢失子账号: {exc}") from exc
            logger.warning("site_users.json parse failed (%s); falling back read-only to admin", exc)
    if fallback_admin_hash:
        return {"admin": _default_admin_record(fallback_admin_hash)}
    creds = credentials()
    if creds:
        return {"admin": _default_admin_record(creds[0])}
    return {}


def _save_users_map(users: dict[str, dict[str, Any]]) -> None:
    p = users_file_path()
    if p is None:
        raise RuntimeError("未配置 PULSE_SITE_USERS_FILE 或 PULSE_SITE_PASSWORD_FILE，无法持久化账号")
    doc = {"version": 1, "updated_at": _now_iso(), "users": users}
    _atomic_write(p, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    # Keep legacy site_password.txt synchronized with admin hash when admin exists
    pw_path = os.environ.get("PULSE_SITE_PASSWORD_FILE")
    admin_rec = users.get("admin")
    if pw_path and admin_rec and admin_rec.get("password_hash"):
        _atomic_write(Path(pw_path), str(admin_rec["password_hash"]).strip() + "\n")


def find_user(users: dict[str, dict[str, Any]], username: str) -> dict[str, Any] | None:
    target = (username or "").strip()
    if not target:
        return None
    if target in users:
        return users[target]
    low = target.lower()
    for uname, rec in users.items():
        if uname.lower() == low:
            return rec
    return None


def public_user_view(rec: dict[str, Any]) -> dict[str, Any]:
    role = rec.get("role") if rec.get("role") in VALID_ROLES else "member"
    return {
        "username": rec["username"],
        "display_name": rec.get("display_name") or rec["username"],
        "role": role,
        "role_label_cn": "管理员（全部权限）" if role == "admin" else "普通子账号（浏览与自选）",
        "is_admin": role == "admin",
        "enabled": bool(rec.get("enabled", True)),
        "created_at": rec.get("created_at"),
        "updated_at": rec.get("updated_at"),
        "last_login_at": rec.get("last_login_at"),
    }


def list_users_public() -> list[dict[str, Any]]:
    users = load_users_map()
    out = [public_user_view(rec) for rec in users.values()]
    out.sort(key=lambda x: (0 if x["role"] == "admin" else 1, x["username"].lower()))
    return out


def bootstrap_users_store() -> dict[str, dict[str, Any]]:
    """Ensure ``site_users.json`` exists and contains the migrated admin account from ``site_password.txt``."""
    with _USERS_LOCK:
        users = load_users_map()
        p = users_file_path()
        if p is not None and not p.exists() and users:
            _save_users_map(users)
        return users


def create_site_user(
    *,
    username: str,
    display_name: str | None = None,
    role: str = "member",
    password: str | None = None,
    generate_password: bool = False,
) -> tuple[dict[str, Any], str | None]:
    uname = (username or "").strip()
    if not USERNAME_RE.match(uname):
        raise ValueError("账号名需为 2~32 位字母/数字，可含 . _ - 且须以字母或数字开头")
    if role not in VALID_ROLES:
        raise ValueError("角色只能是 admin（管理员）或 member（普通子账号）")

    generated_plain: str | None = None
    if generate_password or not password:
        raw_pw = generate_secure_password(16)
        generated_plain = raw_pw
    else:
        raw_pw = password
        if len(raw_pw) < MIN_PASSWORD_LEN:
            raise ValueError(f"密码长度不能少于 {MIN_PASSWORD_LEN} 位")

    with _USERS_LOCK:
        users = load_users_map(strict=True)
        if find_user(users, uname) is not None:
            raise ValueError(f"账号「{uname}」已存在，请换一个账号名")
        now = _now_iso()
        rec = {
            "username": uname,
            "display_name": (display_name or uname).strip()[:40] or uname,
            "role": role,
            "password_hash": hash_password(raw_pw),
            "enabled": True,
            "created_at": now,
            "updated_at": now,
            "last_login_at": None,
        }
        users[uname] = rec
        _save_users_map(users)
        return public_user_view(rec), generated_plain


def reset_site_user_password(
    username: str,
    *,
    new_password: str | None = None,
    generate_password: bool = False,
) -> tuple[dict[str, Any], str | None]:
    generated_plain: str | None = None
    if generate_password or not new_password:
        raw_pw = generate_secure_password(16)
        generated_plain = raw_pw
    else:
        raw_pw = new_password
        if len(raw_pw) < MIN_PASSWORD_LEN:
            raise ValueError(f"新密码长度不能少于 {MIN_PASSWORD_LEN} 位")

    with _USERS_LOCK:
        users = load_users_map(strict=True)
        rec = find_user(users, username)
        if rec is None:
            raise KeyError(f"未找到账号「{username}」")
        rec["password_hash"] = hash_password(raw_pw)
        rec["updated_at"] = _now_iso()
        users[rec["username"]] = rec
        _save_users_map(users)
        return public_user_view(rec), generated_plain


def set_site_user_status(username: str, *, enabled: bool, actor_username: str) -> dict[str, Any]:
    with _USERS_LOCK:
        users = load_users_map(strict=True)
        rec = find_user(users, username)
        if rec is None:
            raise KeyError(f"未找到账号「{username}」")
        if not enabled and rec["username"].lower() == actor_username.lower():
            raise ValueError("不能停用当前正在使用的管理员账号")
        if not enabled and rec.get("role") == "admin":
            other_admins = [
                u for u in users.values()
                if u["username"] != rec["username"] and u.get("role") == "admin" and u.get("enabled", True)
            ]
            if not other_admins:
                raise ValueError("系统必须至少保留一个启用的管理员账号")
        rec["enabled"] = bool(enabled)
        rec["updated_at"] = _now_iso()
        users[rec["username"]] = rec
        _save_users_map(users)
        return public_user_view(rec)


def delete_site_user(username: str, *, actor_username: str) -> dict[str, Any]:
    with _USERS_LOCK:
        users = load_users_map(strict=True)
        rec = find_user(users, username)
        if rec is None:
            raise KeyError(f"未找到账号「{username}」")
        if rec["username"].lower() == actor_username.lower():
            raise ValueError("不能删除当前正在登录的管理员账号")
        if rec.get("role") == "admin":
            other_admins = [
                u for u in users.values()
                if u["username"] != rec["username"] and u.get("role") == "admin" and u.get("enabled", True)
            ]
            if not other_admins:
                raise ValueError("系统必须至少保留一个启用的管理员账号")
        removed = users.pop(rec["username"])
        _save_users_map(users)
        return public_user_view(removed)


def change_own_password(username: str, *, current_password: str, new_password: str) -> tuple[dict[str, Any], str]:
    if len(new_password or "") < MIN_PASSWORD_LEN:
        raise ValueError(f"新密码长度不能少于 {MIN_PASSWORD_LEN} 位")
    with _USERS_LOCK:
        users = load_users_map(strict=True)
        rec = find_user(users, username)
        if rec is None or not rec.get("enabled", True):
            raise KeyError("当前账号不存在或已停用")
        if not verify_password(current_password or "", rec["password_hash"]):
            raise PermissionError("原密码不正确")
        new_hash = hash_password(new_password)
        rec["password_hash"] = new_hash
        rec["updated_at"] = _now_iso()
        users[rec["username"]] = rec
        _save_users_map(users)
        return public_user_view(rec), new_hash


def _record_last_login(username: str) -> None:
    p = users_file_path()
    if p is None or not p.exists():
        return
    try:
        with _USERS_LOCK:
            users = load_users_map(strict=True)
            rec = find_user(users, username)
            if rec is not None:
                rec["last_login_at"] = _now_iso()
                users[rec["username"]] = rec
                _save_users_map(users)
    except Exception:
        pass


# ---------------------------------------------------------------- session cookie

def _b64u_encode(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def _b64u_decode(token: str) -> str | None:
    try:
        pad = "=" * (-len(token) % 4)
        return base64.urlsafe_b64decode((token + pad).encode("ascii")).decode("utf-8")
    except Exception:
        return None


def _sign(key: bytes, stored: str, body: str) -> str:
    bound = hashlib.sha256(stored.encode("utf-8")).hexdigest()
    return hmac.new(key, f"{body}|{bound}".encode("utf-8"), hashlib.sha256).hexdigest()


def issue(key: bytes, stored: str, *, now: float | None = None) -> str:
    """Legacy v1 single-password session token (preserved 100% for backward compatibility)."""
    exp = int((now if now is not None else time.time()) + SESSION_SECONDS)
    body = f"v1.{exp}.{secrets.token_hex(8)}"
    return f"{body}.{_sign(key, stored, body)}"


def issue_for_user(key: bytes, user: dict[str, Any], *, now: float | None = None) -> str:
    """Per-user v2 signed token bound to that user's scrypt password hash."""
    exp = int((now if now is not None else time.time()) + SESSION_SECONDS)
    u_enc = _b64u_encode(user["username"])
    role = user.get("role") if user.get("role") in VALID_ROLES else "member"
    body = f"v2.{u_enc}.{role}.{exp}.{secrets.token_hex(8)}"
    return f"{body}.{_sign(key, user['password_hash'], body)}"


def valid(token: str | None, key: bytes, stored: str, *, now: float | None = None) -> bool:
    """Validate either a legacy v1 token against ``stored`` or a v2 token against ``admin``."""
    if not token:
        return False
    parts = token.split(".")
    if len(parts) == 4 and parts[0] == "v1":
        body, sig = ".".join(parts[:3]), parts[3]
        if len(sig) != 64 or any(c not in "0123456789abcdef" for c in sig):
            return False
        if not hmac.compare_digest(sig.encode("ascii"), _sign(key, stored, body).encode("ascii")):
            return False
        try:
            return int(parts[1]) > (now if now is not None else time.time())
        except ValueError:
            return False
    return resolve_session_user(token, key, stored, now=now) is not None


def resolve_session_user(
    token: str | None,
    key: bytes,
    fallback_stored: str,
    *,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Verify cookie signature, expiry, user existence, enabled flag, and password-hash binding."""
    if not token:
        return None
    now_t = now if now is not None else time.time()
    parts = token.split(".")
    users = load_users_map(fallback_admin_hash=fallback_stored)

    # Legacy v1 token -> maps to admin account
    if len(parts) == 4 and parts[0] == "v1":
        admin_rec = find_user(users, "admin")
        if not admin_rec or not admin_rec.get("enabled", True):
            return None
        body, sig = ".".join(parts[:3]), parts[3]
        if len(sig) != 64 or any(c not in "0123456789abcdef" for c in sig):
            return None
        if not hmac.compare_digest(sig.encode("ascii"), _sign(key, admin_rec["password_hash"], body).encode("ascii")):
            return None
        try:
            if int(parts[1]) <= now_t:
                return None
        except ValueError:
            return None
        return admin_rec

    # Multi-user v2 token -> v2.<u_b64>.<role>.<exp>.<nonce>.<sig>
    if len(parts) == 6 and parts[0] == "v2":
        uname = _b64u_decode(parts[1])
        if not uname:
            return None
        rec = find_user(users, uname)
        if not rec or not rec.get("enabled", True):
            return None
        body, sig = ".".join(parts[:5]), parts[5]
        if len(sig) != 64 or any(c not in "0123456789abcdef" for c in sig):
            return None
        if not hmac.compare_digest(sig.encode("ascii"), _sign(key, rec["password_hash"], body).encode("ascii")):
            return None
        try:
            if int(parts[3]) <= now_t:
                return None
        except ValueError:
            return None
        return rec

    return None


def current_site_user(request: Request) -> dict[str, Any]:
    """Return the authenticated site user attached by middleware (loopback defaults to local admin)."""
    u = getattr(request.state, "site_user", None)
    if isinstance(u, dict) and u.get("username"):
        return u
    return {
        "username": "admin",
        "display_name": "系统管理员（本地通道）",
        "role": "admin",
        "role_label_cn": "管理员（全部权限）",
        "is_admin": True,
        "enabled": True,
        "created_at": None,
        "updated_at": None,
        "last_login_at": None,
    }


def require_admin(request: Request) -> dict[str, Any]:
    """Raise 403 ApiError when current user is not an administrator."""
    from pulse.api.envelope import ApiError

    u = current_site_user(request)
    if not u.get("is_admin") or u.get("role") != "admin":
        raise ApiError(403, "ADMIN_REQUIRED", "该操作仅限管理员账号执行，当前子账号无此权限")
    return u


# ---------------------------------------------------------------- failed-login limit

class Limiter:
    def __init__(self) -> None:
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        for k in list(self._fails):
            kept = [t for t in self._fails[k] if now - t < LOCK_WINDOW]
            if kept:
                self._fails[k] = kept
            else:
                del self._fails[k]

    def locked(self, client: str, now: float | None = None) -> bool:
        now = now if now is not None else time.time()
        with self._lock:
            self._prune(now)
            return len(self._fails.get(client, [])) >= LOCK_PER_CLIENT

    def fail(self, client: str, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        with self._lock:
            if len(self._fails) >= 4096 and client not in self._fails:
                self._prune(now)
                if len(self._fails) >= 4096:
                    oldest = min(self._fails, key=lambda k: self._fails[k][-1])
                    self._fails.pop(oldest, None)
            self._fails.setdefault(client, []).append(now)

    def clear(self, client: str) -> None:
        with self._lock:
            self._fails.pop(client, None)


LIMITER = Limiter()


# ---------------------------------------------------------------- request helpers

def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def proxied(request: Request) -> bool:
    return "x-forwarded-for" in request.headers or "forwarded" in request.headers


def gated(request: Request) -> bool:
    if proxied(request):
        return True
    return os.environ.get("PULSE_SITE_AUTH") == "on" and not _is_loopback(request.client.host if request.client else None)


def _is_trusted_proxy_peer(host: str | None) -> bool:
    return _is_loopback(host) or host == "testclient"


def _forwarded_for_from_header(forwarded: str) -> str | None:
    for part in reversed(forwarded.split(",")):
        for kv in part.split(";"):
            k, _, v = kv.partition("=")
            if k.strip().lower() == "for":
                cand = v.strip().strip('"').strip("[]")
                if cand:
                    return cand
    return None


def client_id(request: Request) -> str:
    """The address the trusted reverse proxy saw, else the direct socket peer."""
    peer = request.client.host if request.client else None
    if _is_trusted_proxy_peer(peer):
        xff = request.headers.get("x-forwarded-for")
        if xff:
            return xff.split(",")[-1].strip() or "unknown"
        fwd = request.headers.get("forwarded")
        if fwd:
            parsed = _forwarded_for_from_header(fwd)
            if parsed:
                return parsed
    return peer or "unknown"


def _https(request: Request) -> bool:
    return request.headers.get("x-forwarded-proto", request.url.scheme) == "https"


def safe_next(value: str | None) -> str:
    """Only a same-site path: starts with one '/', no scheme, no backslash."""
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value or "\n" in value or "\r" in value:
        return "/"
    return value


def _wants_json(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") or path.startswith(p + "?") for p in JSON_PREFIXES)


def _is_admin_only_request(path: str, method: str) -> bool:
    for pref in ADMIN_ONLY_PREFIXES:
        if path == pref or path.startswith(pref + "/"):
            return True
    if method not in ("GET", "HEAD", "OPTIONS"):
        if path in ADMIN_ONLY_POST_PATHS:
            return True
        for pref in ADMIN_ONLY_WRITE_PREFIXES:
            if path == pref or path.startswith(pref + "/"):
                return True
    return False


# ---------------------------------------------------------------- pages

_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark"><title>登录 · Pulse 智能选股工作台</title>
<style>
:root{{--bg:#f6f7f9;--card:#fff;--fg:#1d2330;--muted:#6b7280;--line:#d7dbe2;--accent:#2563eb;--err:#b91c1c}}
@media (prefers-color-scheme:dark){{:root{{--bg:#111418;--card:#1a1f26;--fg:#e5e7eb;--muted:#9ca3af;--line:#2d343e;--accent:#60a5fa;--err:#f87171}}}}
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--fg);
font:15px/1.5 system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;padding:16px}}
form{{width:100%;max-width:360px;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:28px 24px}}
h1{{font-size:18px;margin:0 0 4px}}p{{margin:0 0 18px;color:var(--muted);font-size:13px}}
label{{display:block;font-size:13px;margin:10px 0 6px}}
input{{width:100%;padding:10px 12px;border:1px solid var(--line);border-radius:6px;background:transparent;color:var(--fg);font-size:15px}}
input:focus{{outline:2px solid var(--accent);outline-offset:1px}}
button{{margin-top:18px;width:100%;padding:10px;border:0;border-radius:6px;background:var(--accent);color:#fff;font-size:15px;cursor:pointer}}
.err{{color:var(--err);font-size:13px;margin:12px 0 0}}
.hint{{color:var(--muted);font-size:12px;margin-top:10px}}
</style></head><body>
<form method="post" action="/login">
<h1>Pulse 智能选股工作台</h1><p>请输入账号与密码登录</p>
<label for="un">账号名</label>
<input id="un" name="username" type="text" value="{username}" placeholder="管理员填 admin，子账号填分配账号名" autocomplete="username" autofocus>
<label for="pw">密码</label>
<input id="pw" name="password" type="password" autocomplete="current-password" required>
<input type="hidden" name="next" value="{next}">
<button type="submit">登录</button>
{error}
<div class="hint">管理员拥有全站及用户管理权限；子账号由管理员在系统内分配。</div>
</form></body></html>"""


def login_page(next_path: str, error: str | None = None, status: int = 200, username: str = "") -> HTMLResponse:
    err = f'<p class="err" role="alert">{html.escape(error)}</p>' if error else ""
    resp = HTMLResponse(
        _PAGE.format(
            next=html.escape(safe_next(next_path), quote=True),
            username=html.escape(username, quote=True),
            error=err,
        ),
        status_code=status,
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _unauthorized(request: Request, message: str = "需要登录", status: int = 401) -> Response:
    path = request.url.path
    if _wants_json(path) or request.method not in ("GET", "HEAD"):
        return JSONResponse({"error": {"code": "SITE_LOGIN_REQUIRED", "message": message}}, status_code=status)
    target = path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/login?next={quote(target, safe='/')}", status_code=303)


async def _bounded_body(request: Request) -> bytes | None:
    """The request body, or None once it exceeds MAX_BODY (read in chunks, so a huge or chunked body is never buffered)."""
    try:
        if int(request.headers.get("content-length", "0")) > MAX_BODY:
            return None
    except ValueError:
        return None
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > MAX_BODY:
            return None
    return bytes(buf)


async def _login_post(request: Request, creds: tuple[str, bytes]) -> Response:
    stored, key = creds
    who = client_id(request)
    raw = await _bounded_body(request)
    if raw is None:
        return JSONResponse({"error": {"code": "PAYLOAD_TOO_LARGE", "message": "请求过大"}}, status_code=413)
    form = parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
    nxt = safe_next((form.get("next") or ["/"])[0])
    raw_user = (form.get("username") or [""])[0].strip()
    if LIMITER.locked(who):
        return login_page(nxt, "尝试次数过多，请 15 分钟后再试", status=429, username=raw_user)
    password = (form.get("password") or [""])[0]
    LIMITER.fail(who)                      # counted before the slow check, so concurrent attempts cannot pass the limit

    users = load_users_map(fallback_admin_hash=stored)
    user_rec = find_user(users, raw_user or "admin")
    if user_rec is None or not user_rec.get("enabled", True):
        # Perform dummy scrypt check to avoid timing oracle on non-existent usernames
        await asyncio.to_thread(verify_password, password, stored)
        msg = "该账号已被管理员停用" if (user_rec is not None and not user_rec.get("enabled", True)) else "账号或密码不正确"
        return login_page(nxt, msg, status=401, username=raw_user)

    ok_pw = await asyncio.to_thread(verify_password, password, user_rec["password_hash"])
    if not ok_pw:
        return login_page(nxt, "账号或密码不正确", status=401, username=raw_user)

    LIMITER.clear(who)
    await asyncio.to_thread(_record_last_login, user_rec["username"])
    resp = RedirectResponse(nxt, status_code=303)
    token = issue_for_user(key, user_rec)
    resp.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, secure=_https(request), samesite="lax", path="/")
    return resp


async def gate(request: Request, call_next):
    """HTTP middleware: pass ungated loopback requests as local admin; enforce login + RBAC on proxied requests."""
    if not gated(request):
        request.state.site_user = {
            "username": "admin",
            "display_name": "系统管理员（本地通道）",
            "role": "admin",
            "role_label_cn": "管理员（全部权限）",
            "is_admin": True,
            "enabled": True,
            "created_at": None,
            "updated_at": None,
            "last_login_at": None,
        }
        return await call_next(request)
    creds = credentials()
    path = request.url.path
    if creds is None:
        return JSONResponse({"error": {"code": "SITE_LOGIN_NOT_CONFIGURED", "message": "网站登录未配置"}}, status_code=503)
    stored, key = creds
    if path == "/logout":
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(COOKIE, path="/")
        return resp
    if path == "/login":
        if request.method == "POST":
            return await _login_post(request, creds)
        if resolve_session_user(request.cookies.get(COOKIE), key, stored) is not None:
            return RedirectResponse(safe_next(request.query_params.get("next")), status_code=303)
        return login_page(request.query_params.get("next") or "/")

    user_rec = resolve_session_user(request.cookies.get(COOKIE), key, stored)
    if user_rec is None:
        return _unauthorized(request)

    if request.method not in ("GET", "HEAD", "OPTIONS") and not same_origin(request):
        return JSONResponse({"error": {"code": "CROSS_ORIGIN", "message": "跨站请求被拒绝"}}, status_code=403)

    user_view = public_user_view(user_rec)
    request.state.site_user = user_view

    if _is_admin_only_request(path, request.method) and user_view["role"] != "admin":
        return JSONResponse(
            {"error": {"code": "ADMIN_REQUIRED", "message": "该操作仅限管理员账号执行，当前子账号无此权限"}},
            status_code=403,
        )

    return await call_next(request)


def same_origin(request: Request) -> bool:
    """A state-changing request must not come from another site: Origin (when sent) must name this host,
    and Sec-Fetch-Site (when sent) must be same-origin or none. Non-browser clients send neither and pass."""
    site = request.headers.get("sec-fetch-site")
    if site and site not in ("same-origin", "none"):
        return False
    origin = request.headers.get("origin")
    if not origin:
        return True
    peer = request.client.host if request.client else None
    trusted_proxy = _is_trusted_proxy_peer(peer)
    host = (request.headers.get("x-forwarded-host") if trusted_proxy else None) or request.headers.get("host") or ""
    return origin.split("://", 1)[-1].rstrip("/") == host
