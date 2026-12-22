"""Tonghuashun (HiThink / Fuyao) CLI worker.

Usage (from pulse3/)::

    uv run python -m pulse.workers.hithink status [--ping]
    uv run python -m pulse.workers.hithink sync-dumps [--mode auto|full|incremental]
    uv run python -m pulse.workers.hithink sync-meta
    uv run python -m pulse.workers.hithink sync-daily [--date YYYY-MM-DD] [--with-valuations]
    uv run python -m pulse.workers.hithink sync-valuations [--codes 600519.SH 000001.SZ]
    uv run python -m pulse.workers.hithink sync-auction [--stage final|live] [--codes ...] [--top N]
    uv run python -m pulse.workers.hithink sync-sectors [--tags industry cn_concept] [--max-sectors N]
    uv run python -m pulse.workers.hithink sync-financials [--period quarterly|annual] [--limit 20] [--max-codes 200]
    uv run python -m pulse.workers.hithink backfill-history [--max-days 30]

Exit codes: 0 ok, 1 failure/auth error, 2 rate-limited/blocked, 3 unreachable/switch-off.
Rate: honours <= 1 req/s (``--min-interval`` below 1.0 is refused) and stops immediately on block.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

from pulse import config
from pulse.adapters.sources import hithink as H
from pulse.adapters.sources.http import SourceBlocked, TransportFailure
from pulse.application.hithink_service import HithinkWarehouseService


def _switch_is_off() -> bool:
    p = os.environ.get(H.ENV_SWITCH_OFF_FILE)
    return bool(p and Path(p).exists())


def _print_json(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pulse.workers.hithink", description="Tonghuashun Fuyao local lake sync worker")
    parser.add_argument("--lake", type=Path, default=None, help="Override PULSE_LAKE directory")
    parser.add_argument("--key-file", type=Path, default=None, help="Explicit API key file (never pass raw key on CLI)")
    parser.add_argument("--min-interval", type=float, default=1.05, help="Minimum seconds between HTTP requests (>= 1.0)")
    parser.add_argument("--no-archive-raw", action="store_true", help="Skip content-addressed raw capture archival")

    sub = parser.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("status", help="Inspect local Tonghuashun warehouse inventory")
    p_st.add_argument("--ping", action="store_true", help="Send one minimal search request to verify live key auth")

    p_d = sub.add_parser("sync-dumps", help="Download Market Dumps Parquet (daily-k / daily-k-10d + adjustment-factors) and build local QFQ")
    p_d.add_argument("--mode", choices=("auto", "full", "incremental"), default="auto")
    p_d.add_argument("--no-qfq", action="store_true")
    replay = sub.add_parser("restore-dumps", help="Merge archived daily bars and adjustment factors offline")
    replay.add_argument("--bars-sha256", required=True)
    replay.add_argument("--adj-sha256", required=True)

    sub.add_parser("sync-meta", help="Sync full A-share/index/ETF/futures tickers, 1y calendar, IPOs and futures basis")

    p_day = sub.add_parser("sync-daily", help="Run after-close bundle (dumps + meta + special pools/LHB/hot/abnormal/news + major indices)")
    p_day.add_argument("--mode", choices=("auto", "full", "incremental"), default="auto")
    p_day.add_argument("--date", default=None, help="Optional YYYY-MM-DD session date for special data")
    p_day.add_argument("--with-valuations", action="store_true", help="Also sweep full-A PIT valuations (~56 requests)")
    p_day.add_argument("--no-major-indices", action="store_true")

    p_val = sub.add_parser("sync-valuations", help="Sync daily PIT PE/PB/PS/PCF valuation snapshot")
    p_val.add_argument("--codes", nargs="*", default=None)

    p_auc = sub.add_parser("sync-auction", help="Sync call-auction snapshot (volume normalized to lots & shares)")
    p_auc.add_argument("--stage", choices=("live", "final"), default="final")
    p_auc.add_argument("--codes", nargs="*", default=None)
    p_auc.add_argument("--top", type=int, default=200, help="When --codes omitted, sync first N local A-shares")

    p_sec = sub.add_parser("sync-sectors", help="Sync THS industry/concept catalog and forward PIT constituents")
    p_sec.add_argument("--tags", nargs="+", default=["industry", "cn_concept"])
    p_sec.add_argument("--max-sectors", type=int, default=None)
    p_sec.add_argument("--catalog-only", action="store_true")

    p_fin = sub.add_parser("sync-financials", help="Resumable batch sync of PIT consolidated financial statements (10 codes/req)")
    p_fin.add_argument("--codes", nargs="*", default=None)
    p_fin.add_argument("--period", choices=("quarterly", "annual"), default="quarterly")
    p_fin.add_argument("--limit", type=int, default=20)
    p_fin.add_argument("--max-codes", type=int, default=200)

    p_bf = sub.add_parser("backfill-history", help="Resumable polite backfill of 1y historical pools/stats/LHB/hot lists")
    p_bf.add_argument("--max-days", type=int, default=20)
    p_bf.add_argument("--before", help="Exclusive YYYY-MM-DD cutoff to skip dates already collected live")
    p_bf.add_argument("--verified", action="store_true", help="Require raw receipts and price checks, stop on partial coverage")

    args = parser.parse_args(argv)
    if not math.isfinite(args.min_interval) or args.min_interval < 1.0:
        print("error: --min-interval must be >= 1.0 s per Pulse 3 rate-limit policy", file=sys.stderr)
        return 1

    lake_root = args.lake or config.load().lake_root
    archive_raw = not args.no_archive_raw

    if args.cmd == "restore-dumps":
        svc = HithinkWarehouseService(lake_root)
        result = svc.restore_dumps(args.bars_sha256, args.adj_sha256)
        _print_json({"ok": True, "requests_made": 0, **result})
        return 0

    if args.cmd == "status" and not args.ping:
        svc = HithinkWarehouseService(lake_root, archive_raw=archive_raw)
        _print_json(svc.status())
        return 0

    if _switch_is_off():
        _print_json({"ok": False, "skipped": "switch_off", "switch_file": os.environ.get(H.ENV_SWITCH_OFF_FILE)})
        return 3

    try:
        ledger = Path(os.environ.get("PULSE_HITHINK_LEDGER") or lake_root / "hithink" / "usage.sqlite3")
        adapter = H.HithinkAdapter(key_file=args.key_file, min_interval_seconds=args.min_interval, ledger=ledger)
    except H.HithinkKeyError as exc:
        print(f"error: Tonghuashun API key unavailable ({exc})", file=sys.stderr)
        return 1

    try:
        with adapter:
            svc = HithinkWarehouseService(lake_root, adapter, archive_raw=archive_raw)
            if args.cmd == "status":
                st = svc.status()
                _, ping_data = adapter.tickers_search("600519", limit=1)
                st["ping"] = {"ok": True, "hits": len(ping_data.get("item") or [])}
                _print_json(st)
                return 0
            if args.cmd == "sync-dumps":
                out = svc.sync_dumps(mode=args.mode, rebuild_qfq=not args.no_qfq)
                _print_json({"ok": True, "requests_made": adapter.client.requests_made, **out})
                return 0
            if args.cmd == "sync-meta":
                out = svc.sync_meta()
                _print_json({"ok": True, "requests_made": adapter.client.requests_made, **out})
                return 0
            if args.cmd == "sync-daily":
                rep = svc.run_daily(
                    dump_mode=args.mode,
                    with_valuations=args.with_valuations,
                    with_major_indices=not args.no_major_indices,
                    session_date=args.date,
                )
                _print_json(rep.to_dict())
                if rep.blocked:
                    return 2
                if rep.unreachable:
                    return 3
                return 0 if rep.ok else 1
            if args.cmd == "sync-valuations":
                out = svc.sync_valuations(args.codes or None)
                _print_json({"ok": True, "requests_made": adapter.client.requests_made, **out})
                return 0
            if args.cmd == "sync-auction":
                codes = args.codes or svc.list_local_a_share_thscodes()[: args.top]
                out = svc.sync_auction_snapshot(codes, stage=args.stage)
                _print_json({"ok": True, "requests_made": adapter.client.requests_made, **out})
                return 0
            if args.cmd == "sync-sectors":
                out = svc.sync_sectors(
                    tags=args.tags,
                    max_sectors=args.max_sectors,
                    with_constituents=not args.catalog_only,
                )
                _print_json({"ok": True, "requests_made": adapter.client.requests_made, **out})
                return 0
            if args.cmd == "sync-financials":
                out = svc.sync_financials_pit(
                    thscodes=args.codes or None,
                    period=args.period,
                    limit=args.limit,
                    max_codes=args.max_codes,
                )
                _print_json({"ok": True, "requests_made": adapter.client.requests_made, **out})
                return 0
            if args.cmd == "backfill-history":
                method = svc.recover_missing_sessions if args.verified else svc.backfill_special_history
                out = method(max_days=args.max_days, before=args.before)
                _print_json({"ok": True, "requests_made": adapter.client.requests_made, **out})
                return 0
    except SourceBlocked as exc:
        _print_json({"ok": False, "blocked": True, "error": str(exc), "requests_made": adapter.client.requests_made})
        return 2
    except TransportFailure as exc:
        _print_json({"ok": False, "unreachable": True, "error": str(exc), "requests_made": adapter.client.requests_made})
        return 3
    except H.HithinkApiError as exc:
        _print_json({"ok": False, "error": str(exc), "code": exc.code, "requests_made": adapter.client.requests_made})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
