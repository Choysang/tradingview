"""Bounded Windows cold storage for immutable lake text. Default to a read-only inventory."""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pulse import config

MIB = 1024**2
DAY = 86400
# Skip readonly, hidden, system, sparse, reparse, encrypted and offline files.
UNSAFE = 0x5607
POLICY = 2


class Wof:
    """Use LZX through the same Windows provider as compact.exe /EXE:LZX."""

    def __init__(self):
        from ctypes import wintypes as w

        self._set = ctypes.WinDLL("WofUtil.dll", use_last_error=True).WofSetFileDataLocation
        self._set.argtypes = [w.HANDLE, w.DWORD, w.LPVOID, w.DWORD]
        self._set.restype = ctypes.c_long
        self._size = ctypes.WinDLL("kernel32", use_last_error=True).GetCompressedFileSizeW
        self._size.argtypes = [w.LPCWSTR, ctypes.POINTER(w.DWORD)]
        self._size.restype = w.DWORD
        self._external = ctypes.WinDLL("WofUtil.dll", use_last_error=True).WofIsExternalFile
        self._external.argtypes = [w.LPCWSTR, ctypes.POINTER(w.BOOL), w.LPVOID, w.LPVOID, w.LPVOID]
        self._external.restype = ctypes.c_long

    def external(self, path: Path) -> bool:
        from ctypes import wintypes as w

        flag = w.BOOL()
        result = self._external(str(path), ctypes.byref(flag), None, None, None)
        if result:
            raise ctypes.WinError(result & 65535)
        return bool(flag.value)

    def size(self, path: Path) -> int:
        size = self._size(str(path), None)
        if size == 0xFFFFFFFF:
            raise ctypes.WinError(ctypes.get_last_error())
        return size

    def compress(self, file) -> None:
        import msvcrt

        options = (ctypes.c_ulong * 2)(1, 0)
        result = self._set(msvcrt.get_osfhandle(file.fileno()), 2, ctypes.byref(options), ctypes.sizeof(options))
        if result:
            raise ctypes.WinError(result & 65535)


def _identity(s):
    return s.st_dev, s.st_ino, s.st_nlink, s.st_size, s.st_mtime_ns, getattr(s, "st_birthtime_ns", 0)


def compact_one(root: Path, row, cutoff: float, provider: Wof | None) -> int | None:
    sha, rel, length = row
    match = re.fullmatch(r"raw/([0-9a-f]{2})/([0-9a-f]{2})/([0-9a-f]{64})\.(html|json|txt|jsonl)", rel)
    if not match or match[3] != sha or match[1] + match[2] != sha[:4] or not 16384 <= length <= MIB:
        return None
    path = root / rel
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or not before.st_ino
            or before.st_size != length or getattr(before, "st_file_attributes", 0) & UNSAFE
            or max(before.st_mtime, getattr(before, "st_birthtime", 0)) > cutoff):
        return None
    if path.resolve(strict=True) != path or provider is None:
        return None
    current = provider.size(path)
    # WOF can retain the NTFS compression attribute. Never recompress external data
    # or count savings from pre-existing compression a second time.
    if current * 2 < length or provider.external(path):
        return None
    identity = _identity(before)
    with path.open("r+b", buffering=0) as handle:
        if _identity(os.fstat(handle.fileno())) != identity or hashlib.file_digest(handle, "sha256").hexdigest() != sha:
            raise ValueError(f"raw object failed pre-check: {sha}")
        provider.compress(handle)
    with path.open("rb") as handle:
        if (_identity(os.fstat(handle.fileno())) != identity or hashlib.file_digest(handle, "sha256").hexdigest() != sha
                or _identity(path.lstat()) != identity):
            raise ValueError(f"raw object failed post-check: {sha}")
    return current - provider.size(path)


def maintain(root: Path, *, apply: bool, seconds: int, max_files: int) -> dict:
    if not (1 <= seconds <= 1800 and 1 <= max_files <= 50000):
        raise ValueError("invalid maintenance budget")
    root = root.absolute()
    catalog = root / "catalog.sqlite3"
    if catalog.resolve(strict=True) != catalog:
        raise ValueError("redirected lake catalog")
    start = time.monotonic()
    now = time.time()
    provider = Wof() if apply else None
    free = shutil.disk_usage(root).free
    result = {"free_before_mib": free // MIB, "compressed": 0, "scanned": 0, "saved_bytes": 0}
    state = root / "cold-storage.json"
    if state.is_symlink() or state.resolve() != state:
        raise ValueError("redirected maintenance state")
    prior = json.loads(state.read_text(encoding="ascii")) if state.exists() else {}
    result["policy"] = POLICY
    checkpoint = prior if prior.get("policy") == POLICY else {}
    cursor = checkpoint.get("cursor", 0) or 2**63 - 1
    # Resume the same age window after a time limit. Recheck all eligible objects once a month.
    cutoff = checkpoint.get("pending_cutoff", now - DAY)
    lower = checkpoint.get("through", 0)
    last_full = checkpoint.get("last_full", 0)
    if not checkpoint.get("cursor") and now - last_full >= 30 * DAY:
        lower = 0
    fresh = checkpoint.get("fresh_through", cutoff)
    if not 0 <= lower <= cutoff <= fresh <= now - DAY:
        raise ValueError("invalid cold storage checkpoint")
    with closing(sqlite3.connect(catalog.as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
        result["daily_logical_mib"] = dict(db.execute(
            "SELECT date(created_at,'unixepoch','+8 hours'), sum(size) >> 20 FROM object "
            "WHERE created_at >= ? GROUP BY 1 ORDER BY 1", (time.time() - 8 * DAY,)
        ))
        def scan(after: float, until: float, position: int) -> int:
            # Fetch a page and release the catalog cursor before touching the filesystem.
            while apply and time.monotonic() - start < seconds and result["compressed"] < max_files:
                if shutil.disk_usage(root).free < 512 * MIB:
                    raise OSError("insufficient scratch space")
                rows = db.execute(
                    "SELECT rowid,sha256,rel_path,size FROM object WHERE rowid < ? AND kind='raw' "
                    "AND size BETWEEN 16384 AND 1048576 AND created_at > ? AND created_at <= ? "
                    "ORDER BY rowid DESC LIMIT 256", (position, after, until),
                ).fetchall()
                if not rows:
                    return 0
                for rowid, *row in rows:
                    if time.monotonic() - start >= seconds or result["compressed"] >= max_files:
                        return position
                    delta = compact_one(root, row, until, provider)
                    position = rowid
                    result["scanned"] += 1
                    if delta is not None:
                        result["saved_bytes"] += delta
                        result["compressed"] += 1
                time.sleep(0.05)
            return position

        # A large monthly sweep can span multiple days. Keep up with newly cold data first.
        if checkpoint.get("cursor") and now - DAY - fresh >= 3600:
            if not scan(fresh, now - DAY, 2**63 - 1):
                fresh = now - DAY
        cursor = scan(lower, cutoff, cursor)
    result.update(cursor=cursor, free_after_mib=shutil.disk_usage(root).free // MIB,
                  elapsed_seconds=round(time.monotonic() - start, 2), measured_at=time.time())
    result["last_full"] = now if not cursor and not lower else last_full
    result["through"] = lower if cursor else fresh
    if cursor:
        result["pending_cutoff"] = cutoff
        result["fresh_through"] = fresh
    today = datetime.now(timezone(timedelta(hours=8))).date()
    samples = {k: v for k, v in prior.get("free_mib", {}).items()
               if (today - timedelta(days=7)).isoformat() <= k < today.isoformat()}
    samples[today.isoformat()] = result["free_after_mib"]
    result["free_mib"] = samples
    first = min(samples)
    days = (today - datetime.fromisoformat(first).date()).days
    lost = samples[first] - result["free_after_mib"]
    if days >= 2 and lost > 0:
        result["days_to_reserve"] = round(max(0, result["free_after_mib"] - 5120) * days / lost, 1)
    if apply:
        temp = state.with_suffix(f".{os.getpid()}.tmp")
        with temp.open("x", encoding="ascii") as output:
            json.dump(result, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp, state)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--seconds", type=int, default=900)
    parser.add_argument("--max-files", type=int, default=30000)
    args = parser.parse_args()
    print(json.dumps(maintain(config.load().lake_root, **vars(args))))


if __name__ == "__main__":
    main()
