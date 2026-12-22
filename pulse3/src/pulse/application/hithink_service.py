"""Tonghuashun (HiThink / Fuyao) local immutable lake warehouse & sync service.

Why: upstream rate limits and quotas can change at any time, whereas raw daily K, corporate actions,
PIT financial statements, daily valuations, short-term pools, LHB, abnormal monitors, hot lists,
call-auction snapshots, and dated sector memberships persisted locally into Pulse 3's lake are
permanent research assets.

Storage contract:
* Raw payloads (signed Market Dump Parquet blobs and API JSON Captures) are archived into
  ``LakeStore`` content-addressed objects (immutable sha256) whenever ``archive_raw=True``.
* Clean, deduplicated, atomically replaced Parquet datasets live under ``<lake_root>/hithink/datasets/``
  with explicit CST ``trade_date`` / ``snapshot_date`` / ``report_date`` and UTC ``available_at``,
  ready for Polars, PyArrow, or DuckDB queries without mutating any legacy or Sina/Tencent dataset.
* Forward ratio-adjustment (``bars_qfq_1d.parquet``) is computed locally in vectorized Polars from
  ``bars_raw_1d.parquet`` + ``adjustment_events.parquet``, preserving exact daily returns across
  ex-dates and strictly ignoring announced future ex-dates (> latest bar date).
"""
from __future__ import annotations

import hashlib
import io
from contextlib import ExitStack
import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import polars as pl
import pyarrow.parquet as pq

from pulse.adapters.lake import LakeStore
from pulse.adapters.sources import hithink as H
from pulse.adapters.sources.http import Capture, SourceBlocked, TransportFailure

CST = timezone(timedelta(hours=8))

# Dataset file names under <lake_root>/hithink/datasets/
DS_BARS_RAW = "bars_raw_1d"
DS_ADJ_EVENTS = "adjustment_events"
DS_BARS_QFQ = "bars_qfq_1d"
DS_TICKERS = "tickers"
DS_TICKERS_NAME_HIST = "tickers_name_history"
DS_CALENDAR = "calendar_trading_days"
DS_VALUATIONS_PIT = "valuations_pit_1d"
DS_FINANCIALS_PIT = "financials_pit"
DS_LIMIT_UP_POOL = "limit_up_pool"
DS_LIMIT_DOWN_POOL = "limit_down_pool"
DS_LIMIT_BREAK_POOL = "limit_break_pool"
DS_LIMIT_UP_STATS = "limit_up_stats"
DS_LIMIT_UP_LADDER = "limit_up_ladder"
DS_LHB_STOCKS = "lhb_stocks"
DS_LHB_HOT_MONEY = "lhb_hot_money"
DS_ABNORMAL_MONITOR = "abnormal_monitor"
DS_ANOMALY_ANALYSIS = "anomaly_analysis"
DS_HOT_STOCK_LIST = "hot_stock_list"
DS_SKYROCKET_LIST = "skyrocket_list"
DS_HOT_STOCK_HISTORY = "hot_stock_history"
DS_AUCTION_SNAPSHOT = "auction_snapshot"
DS_AUCTION_BENCHMARK = "auction_benchmark"
DS_AUCTION_OPPORTUNITIES = "auction_opportunities"
DS_SECTOR_CATALOG = "sector_catalog"
DS_SECTOR_MEMBERSHIP_PIT = "sector_membership_pit"
DS_INDEX_BARS = "index_bars_1d"
DS_NEWS_FLASH = "news_flash"
DS_IPO_CALENDAR = "ipo_calendar"
DS_FUTURES_BASIS = "futures_basis"

ALL_DATASETS = (
    DS_BARS_RAW,
    DS_ADJ_EVENTS,
    DS_BARS_QFQ,
    DS_TICKERS,
    DS_TICKERS_NAME_HIST,
    DS_CALENDAR,
    DS_VALUATIONS_PIT,
    DS_FINANCIALS_PIT,
    DS_LIMIT_UP_POOL,
    DS_LIMIT_DOWN_POOL,
    DS_LIMIT_BREAK_POOL,
    DS_LIMIT_UP_STATS,
    DS_LIMIT_UP_LADDER,
    DS_LHB_STOCKS,
    DS_LHB_HOT_MONEY,
    DS_ABNORMAL_MONITOR,
    DS_ANOMALY_ANALYSIS,
    DS_HOT_STOCK_LIST,
    DS_SKYROCKET_LIST,
    DS_HOT_STOCK_HISTORY,
    DS_AUCTION_SNAPSHOT,
    DS_AUCTION_BENCHMARK,
    DS_AUCTION_OPPORTUNITIES,
    DS_SECTOR_CATALOG,
    DS_SECTOR_MEMBERSHIP_PIT,
    DS_INDEX_BARS,
    DS_NEWS_FLASH,
    DS_IPO_CALENDAR,
    DS_FUTURES_BASIS,
)


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today_cst() -> date:
    return datetime.now(CST).date()


def _date_iso_from_ms(ms: int | None) -> str | None:
    d = H.ms_to_cst_date(ms)
    return d.isoformat() if d is not None else None


def _is_st_name(name: str | None) -> bool:
    if not name:
        return False
    u = name.upper()
    return "ST" in u or "退" in name


def _atomic_write_parquet(path: Path, df: pl.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}_", suffix=".parquet.tmp", dir=str(path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        df.write_parquet(tmp_path, compression="zstd")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}_", suffix=".json.tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def _rows_to_df(rows: Sequence[Mapping[str, Any]]) -> pl.DataFrame:
    """Build a Polars DataFrame from arbitrary API JSON dicts without 100-row schema truncation."""
    return pl.DataFrame(list(rows), infer_schema_length=None, strict=False)


def _merge_parquet(
    path: Path,
    new_df: pl.DataFrame,
    key_cols: Sequence[str],
    sort_cols: Sequence[str] | None = None,
) -> int:
    """Merge ``new_df`` into existing Parquet at ``path`` keeping the newest row per ``key_cols``."""
    if new_df.height == 0:
        return pl.read_parquet(path).height if path.exists() else 0
    if path.exists():
        old_df = pl.read_parquet(path)
        combined = pl.concat([old_df, new_df], how="diagonal_relaxed")
    else:
        combined = new_df
    deduped = combined.unique(subset=list(key_cols), keep="last", maintain_order=False)
    if sort_cols:
        deduped = deduped.sort(list(sort_cols))
    _atomic_write_parquet(path, deduped)
    return deduped.height


def normalize_daily_k_parquet(parquet_bytes: bytes) -> pl.DataFrame:
    """Parse raw Tonghuashun Market Dump daily-k Parquet into Pulse 3 canonical raw daily bar frame."""
    tbl = pq.read_table(io.BytesIO(parquet_bytes))
    return _normalize_bars(pl.from_arrow(tbl))


def _normalize_bars(raw: pl.DataFrame) -> pl.DataFrame:
    for column, expected in (("adjusted", "none"), ("interval", "1d")):
        if column in raw.columns and not (raw[column] == expected).fill_null(False).all():
            raise ValueError(f"daily-k must have {column}={expected}")
    required = {"thscode", "date_ms", "open_price", "high_price", "low_price", "close_price", "volume", "turnover"}
    missing = required - set(raw.columns)
    if missing:
        raise ValueError(f"daily-k parquet missing columns: {sorted(missing)}")
    if raw.height == 0:
        return pl.DataFrame(
            schema={
                "thscode": pl.String,
                "ticker": pl.String,
                "exchange": pl.String,
                "trade_date": pl.String,
                "date_ms": pl.Int64,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "volume": pl.Float64,
                "turnover": pl.Float64,
                "currency": pl.String,
            }
        )
    parts = pl.col("thscode").str.split_exact(".", 1)
    trade_date_expr = (
        pl.from_epoch(pl.col("date_ms"), time_unit="ms")
        .dt.replace_time_zone("UTC")
        .dt.convert_time_zone("Asia/Shanghai")
        .dt.strftime("%Y-%m-%d")
    )
    currency_expr = pl.col("currency").cast(pl.String) if "currency" in raw.columns else pl.lit("CNY")
    return raw.select(
        pl.col("thscode").cast(pl.String).alias("thscode"),
        parts.struct.field("field_0").alias("ticker"),
        parts.struct.field("field_1").alias("exchange"),
        trade_date_expr.alias("trade_date"),
        pl.col("date_ms").cast(pl.Int64).alias("date_ms"),
        pl.col("open_price").cast(pl.Float64).alias("open"),
        pl.col("high_price").cast(pl.Float64).alias("high"),
        pl.col("low_price").cast(pl.Float64).alias("low"),
        pl.col("close_price").cast(pl.Float64).alias("close"),
        pl.col("volume").cast(pl.Float64).alias("volume"),
        pl.col("turnover").cast(pl.Float64).alias("turnover"),
        currency_expr.alias("currency"),
    )


def normalize_adjustment_events_parquet(parquet_bytes: bytes) -> pl.DataFrame:
    """Parse raw Tonghuashun Market Dump adjustment-factors Parquet into canonical events frame."""
    tbl = pq.read_table(io.BytesIO(parquet_bytes))
    raw = pl.from_arrow(tbl)
    if not isinstance(raw, pl.DataFrame):
        raise ValueError("expected DataFrame from adjustment-factors parquet")
    required = {"thscode", "ex_date_ms", "dividend_per_share", "per_share_bonus"}
    missing = required - set(raw.columns)
    if missing:
        raise ValueError(f"adjustment-factors parquet missing columns: {sorted(missing)}")
    ex_date_expr = (
        pl.from_epoch(pl.col("ex_date_ms"), time_unit="ms")
        .dt.replace_time_zone("UTC")
        .dt.convert_time_zone("Asia/Shanghai")
        .dt.strftime("%Y-%m-%d")
    )
    ticker_expr = (
        pl.col("ticker").cast(pl.String)
        if "ticker" in raw.columns
        else pl.col("thscode").str.split_exact(".", 1).struct.field("field_0")
    )
    allot_ratio_expr = pl.col("allotment_ratio").cast(pl.Float64).fill_null(0.0) if "allotment_ratio" in raw.columns else pl.lit(0.0)
    allot_price_expr = pl.col("allotment_price").cast(pl.Float64).fill_null(0.0) if "allotment_price" in raw.columns else pl.lit(0.0)
    currency_expr = pl.col("currency").cast(pl.String) if "currency" in raw.columns else pl.lit("CNY")
    return raw.select(
        pl.col("thscode").cast(pl.String).alias("thscode"),
        ticker_expr.alias("ticker"),
        ex_date_expr.alias("ex_date"),
        pl.col("ex_date_ms").cast(pl.Int64).alias("ex_date_ms"),
        pl.col("dividend_per_share").cast(pl.Float64).fill_null(0.0).alias("dividend_per_share"),
        pl.col("per_share_bonus").cast(pl.Float64).fill_null(0.0).alias("per_share_bonus"),
        allot_ratio_expr.alias("allotment_ratio"),
        allot_price_expr.alias("allotment_price"),
        currency_expr.alias("currency"),
    )


def compute_ratio_qfq(raw_bars: pl.DataFrame, adj_events: pl.DataFrame) -> pl.DataFrame:
    """Vectorized ratio forward-adjustment preserving exact daily returns across all ex-dates.

    Invariants:
    * Latest bar of each stock always has ``fwd_factor == 1.0`` (``close_qfq == close``).
    * Future announced ex-dates (``ex_date > max(trade_date)`` of a stock) are NOT applied.
    * Ex-dates on or before the first bar of a stock (no observable ``prev_close``) do not distort history.
    * Ex-right reference price:
      ``P_ex = (prev_close - dividend_per_share + allotment_ratio * allotment_price) / (1 + per_share_bonus + allotment_ratio)``,
      ``k = P_ex / prev_close``. Every bar strictly prior to the ex-date multiplies by ``k``.
    """
    if raw_bars.height == 0:
        return raw_bars.with_columns(
            pl.lit(1.0).alias("fwd_factor"),
            pl.lit(None, dtype=pl.Float64).alias("open_qfq"),
            pl.lit(None, dtype=pl.Float64).alias("high_qfq"),
            pl.lit(None, dtype=pl.Float64).alias("low_qfq"),
            pl.lit(None, dtype=pl.Float64).alias("close_qfq"),
        )

    bars = raw_bars.sort(["thscode", "date_ms"]).with_columns(
        pl.col("close").shift(1).over("thscode").alias("_prev_close")
    )

    if adj_events.height == 0:
        return (
            bars.drop("_prev_close")
            .with_columns(
                pl.lit(1.0).alias("fwd_factor"),
                pl.col("open").alias("open_qfq"),
                pl.col("high").alias("high_qfq"),
                pl.col("low").alias("low_qfq"),
                pl.col("close").alias("close_qfq"),
            )
        )

    # Collapse any duplicate same-day events for a stock before matching to the first trading bar >= ex_date_ms
    ev = (
        adj_events.filter(
            (pl.col("dividend_per_share") != 0.0)
            | (pl.col("per_share_bonus") != 0.0)
            | (pl.col("allotment_ratio") != 0.0)
        )
        .group_by(["thscode", "ex_date_ms"])
        .agg(
            pl.col("dividend_per_share").sum().alias("d"),
            pl.col("per_share_bonus").sum().alias("b"),
            pl.col("allotment_ratio").sum().alias("r"),
            (pl.col("allotment_ratio") * pl.col("allotment_price")).sum().alias("rp"),
        )
        .sort(["thscode", "ex_date_ms"])
    )

    # Forward join_asof matches each event to the first bar of that stock with date_ms >= ex_date_ms.
    # Future unreached ex-dates produce null date_ms and are dropped cleanly.
    bar_keys = bars.select(["thscode", "date_ms", "_prev_close"])
    matched = ev.join_asof(
        bar_keys,
        left_on="ex_date_ms",
        right_on="date_ms",
        by="thscode",
        strategy="forward",
        check_sortedness=False,
    ).filter(pl.col("date_ms").is_not_null() & (pl.col("_prev_close") > 0.0))

    if matched.height == 0:
        return (
            bars.drop("_prev_close")
            .with_columns(
                pl.lit(1.0).alias("fwd_factor"),
                pl.col("open").alias("open_qfq"),
                pl.col("high").alias("high_qfq"),
                pl.col("low").alias("low_qfq"),
                pl.col("close").alias("close_qfq"),
            )
        )

    denom = 1.0 + pl.col("b") + pl.col("r")
    p_ex = (pl.col("_prev_close") - pl.col("d") + pl.col("rp")) / denom
    per_bar_k = (
        matched.with_columns(
            pl.when((denom > 0.0) & (p_ex > 0.0))
            .then(p_ex / pl.col("_prev_close"))
            .otherwise(1.0)
            .alias("_k")
        )
        .group_by(["thscode", "date_ms"])
        .agg(pl.col("_k").product().alias("_event_k"))
    )

    out = (
        bars.join(per_bar_k, on=["thscode", "date_ms"], how="left")
        .with_columns(pl.col("_event_k").fill_null(1.0))
        .with_columns(
            pl.col("_event_k")
            .shift(-1, fill_value=1.0)
            .reverse()
            .cum_prod()
            .reverse()
            .over("thscode")
            .alias("fwd_factor")
        )
        .with_columns(
            (pl.col("open") * pl.col("fwd_factor")).alias("open_qfq"),
            (pl.col("high") * pl.col("fwd_factor")).alias("high_qfq"),
            (pl.col("low") * pl.col("fwd_factor")).alias("low_qfq"),
            (pl.col("close") * pl.col("fwd_factor")).alias("close_qfq"),
        )
        .drop(["_prev_close", "_event_k"])
    )
    return out


def _stage_bars(directory: Path, raw_path: Path, incoming: bytes, adj: pl.DataFrame, *,
                rebuild_qfq: bool, batch_size: int = 131072) -> tuple[int, int]:
    """Bound memory by grouping all dates of each ticker together, even across Parquet row groups."""
    parts: dict[str, list[Path]] = {}
    sources = [raw_path] if raw_path.exists() else []
    downloaded = 0
    for source in [*sources, io.BytesIO(incoming)]:
        with pq.ParquetFile(source) as pf:
            for batch in pf.iter_batches(batch_size, use_threads=False):
                frame = pl.from_arrow(batch)
                if source is not raw_path:
                    frame = _normalize_bars(frame)
                    downloaded += frame.height
                if (frame["trade_date"].null_count() or
                        not frame["thscode"].str.contains(r"^\d{6}\.[A-Z]+$").fill_null(False).all()):
                    raise ValueError("invalid daily-k key")
                # Scratch names use sequence numbers only. New data follows old in each bucket.
                groups = frame.with_columns(pl.col("thscode").str.slice(0, 4).alias("_prefix"))
                for (prefix,), chunk in groups.partition_by("_prefix", as_dict=True, include_key=False).items():
                    paths = parts.setdefault(prefix, [])
                    path = directory / f"{prefix}-{len(paths)}.ipc"
                    chunk.write_ipc(path, compression="lz4")
                    paths.append(path)
    if downloaded == 0:
        raise ValueError("empty daily-k dump")

    total = 0
    writers = {}
    with ExitStack() as stack:
        def write(name, frame):
            table = frame.to_arrow()
            if name not in writers:
                writers[name] = stack.enter_context(pq.ParquetWriter(directory / name, table.schema, compression="zstd"))
            writers[name].write_table(table)

        for prefix, paths in sorted(parts.items()):
            bars = pl.concat([pl.read_ipc(p.read_bytes()) for p in paths], how="vertical_relaxed")
            for path in paths:
                path.unlink()
            bars = bars.unique(subset=["thscode", "trade_date"], keep="last").sort(["thscode", "date_ms"])
            write(raw_path.name, bars)
            if rebuild_qfq:
                events = adj.filter(pl.col("thscode").str.starts_with(prefix))
                write(f"{DS_BARS_QFQ}.parquet", compute_ratio_qfq(bars, events))
            total += bars.height
    if any(pq.read_metadata(directory / name).num_rows != total for name in writers):
        raise ValueError("incomplete staged daily bars")
    return downloaded, total


def reconcile_bars(hithink_raw: pl.DataFrame, reference_raw: pl.DataFrame, *, rel_tol: float = 1e-4) -> dict[str, Any]:
    """Compare Tonghuashun raw daily bars against another Pulse 3 raw dataset (e.g. Sina) by (ticker, trade_date)."""
    h_cols = {"ticker", "trade_date", "open", "high", "low", "close", "volume"}
    r_cols = {"ticker", "trade_date", "open", "high", "low", "close", "volume"}
    if not h_cols.issubset(set(hithink_raw.columns)) or not r_cols.issubset(set(reference_raw.columns)):
        raise ValueError("both frames must include ticker, trade_date, open, high, low, close, volume")
    joined = hithink_raw.select(list(h_cols)).join(
        reference_raw.select(list(r_cols)),
        on=["ticker", "trade_date"],
        how="inner",
        suffix="_ref",
    )
    if joined.height == 0:
        return {"overlap_rows": 0, "close_mismatch_rows": 0, "max_close_rel_diff": None}
    diffs = joined.with_columns(
        ((pl.col("close") - pl.col("close_ref")).abs() / pl.col("close_ref").abs().clip(lower_bound=1e-9)).alias("rel_diff")
    )
    mismatches = diffs.filter(pl.col("rel_diff") > rel_tol).height
    max_diff = float(diffs["rel_diff"].max() or 0.0)
    return {
        "overlap_rows": joined.height,
        "close_mismatch_rows": mismatches,
        "max_close_rel_diff": max_diff,
        "rel_tol": rel_tol,
    }


@dataclass
class SyncReport:
    ok: bool = True
    blocked: bool = False
    unreachable: bool = False
    steps: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    requests_made: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "blocked": self.blocked,
            "unreachable": self.unreachable,
            "requests_made": self.requests_made,
            "steps": self.steps,
            "errors": self.errors,
        }


class HithinkWarehouseService:
    """High-level orchestration for syncing Tonghuashun datasets into Pulse 3's local lake."""

    def __init__(
        self,
        lake_root: str | Path,
        adapter: H.HithinkAdapter | None = None,
        *,
        archive_raw: bool = True,
    ):
        self.lake_root = Path(lake_root)
        self.base_dir = self.lake_root / "hithink"
        self.datasets_dir = self.base_dir / "datasets"
        self.state_path = self.base_dir / "state.json"
        self.archive_raw = archive_raw
        self._lake_store: LakeStore | None = LakeStore(self.lake_root) if archive_raw else None
        self.adapter = adapter

    def _require_adapter(self) -> H.HithinkAdapter:
        if self.adapter is None:
            raise RuntimeError("HithinkWarehouseService requires an initialized HithinkAdapter for network sync")
        return self.adapter

    def dataset_path(self, name: str) -> Path:
        return self.datasets_dir / f"{name}.parquet"

    def load_state(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {}
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise ValueError("malformed HiThink checkpoint")
        return state

    def save_state(self, state: Mapping[str, Any]) -> None:
        _atomic_write_json(self.state_path, state)

    def _archive_capture(self, cap: Capture) -> str | None:
        if not self._lake_store:
            return None
        return self._lake_store.put_bytes(cap.body, owner="hithink", kind="raw", suffix=".json").sha256

    def _publish_staged(self, stage: Path, targets: Sequence[Path], state: dict) -> None:
        """Publish complete outputs with their checkpoint last. Restore replaced files on failure."""
        replaced = []
        try:
            for target in targets:
                if target.exists():
                    os.link(target, stage / target.stem)
                os.replace(stage / target.name, target)
                replaced.append(target)
            self.save_state(state)
        except BaseException:
            for target in reversed(replaced):
                prior = stage / target.stem
                if prior.exists():
                    os.replace(prior, target)
                else:
                    target.unlink()
            raise

    def _archive_parquet_blob(self, blob: bytes) -> str | None:
        if not self._lake_store:
            return None
        return self._lake_store.put_bytes(blob, owner="hithink", kind="raw", suffix=".parquet").sha256

    def status(self) -> dict[str, Any]:
        """Inspect local warehouse inventory without touching the network."""
        datasets: dict[str, Any] = {}
        total_bytes = 0
        for name in ALL_DATASETS:
            p = self.dataset_path(name)
            if not p.exists():
                continue
            size = p.stat().st_size
            total_bytes += size
            meta = pq.read_metadata(p)
            info: dict[str, Any] = {"rows": meta.num_rows, "bytes": size}
            df_head_cols = set(meta.schema.names)
            for date_col in ("trade_date", "snapshot_date", "ex_date", "report_date"):
                if date_col in df_head_cols and meta.num_rows > 0:
                    s = pl.read_parquet(p, columns=[date_col])[date_col].drop_nulls()
                    if s.len() > 0:
                        info[f"min_{date_col}"] = str(s.min())
                        info[f"max_{date_col}"] = str(s.max())
                    break
            datasets[name] = info
        return {
            "lake_root": str(self.lake_root),
            "hithink_dir": str(self.base_dir),
            "key_configured": H.is_configured(),
            "dataset_count": len(datasets),
            "total_bytes": total_bytes,
            "datasets": datasets,
            "state": self.load_state(),
        }

    # ── 1. Market Dumps (Full / Incremental Daily K + Adjustment Factors + Local QFQ) ──
    def sync_dumps(self, *, mode: str = "auto", rebuild_qfq: bool = True) -> dict[str, Any]:
        """Sync full-market Parquet dumps into ``bars_raw_1d``, ``adjustment_events`` and ``bars_qfq_1d``.

        ``mode="auto"`` picks ``daily-k`` (10y full) if local ``bars_raw_1d`` is missing or lags > 10
        calendar days, otherwise uses ``daily-k-10d``. Use restore-dumps for earlier holes.
        """
        adp = self._require_adapter()
        bars_path = self.dataset_path(DS_BARS_RAW)
        chosen = mode
        if mode == "auto":
            last = (pl.scan_parquet(bars_path).select(pl.col("trade_date").max()).collect().item()
                    if bars_path.exists() else None)
            chosen = "full" if not last or (_today_cst() - date.fromisoformat(last)).days > 10 else "incremental"

        dump_kind = "daily-k" if chosen == "full" else "daily-k-10d"
        bars = adp.download_market_dump(dump_kind).parquet_bytes
        bars_sha = self._archive_parquet_blob(bars)
        adj = adp.download_market_dump("adjustment-factors").parquet_bytes
        return self._install_dumps(bars, adj, bars_sha, self._archive_parquet_blob(adj),
                                   mode=chosen, dump_kind=dump_kind, rebuild_qfq=rebuild_qfq)

    def restore_dumps(self, bars_sha: str, adj_sha: str) -> dict[str, Any]:
        """Replay two hash-verified raw objects without credentials or HTTP."""
        if self._lake_store is None:
            raise ValueError("restore requires the raw archive")
        return self._install_dumps(self._lake_store.read_object(bars_sha), self._lake_store.read_object(adj_sha),
                                   bars_sha, adj_sha, mode="restore", dump_kind="archive", rebuild_qfq=True)

    def _install_dumps(self, bars: bytes, adj: bytes, bars_sha: str | None, adj_sha: str | None, *,
                       mode: str, dump_kind: str, rebuild_qfq: bool) -> dict[str, Any]:
        state = self.load_state()
        adj_df = normalize_adjustment_events_parquet(adj).unique(
            subset=["thscode", "ex_date"], keep="last"
        ).sort(["thscode", "ex_date_ms"])
        raw_path = self.dataset_path(DS_BARS_RAW)
        adj_path = self.dataset_path(DS_ADJ_EVENTS)
        self.datasets_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.datasets_dir, prefix=".bars-") as folder:
            stage = Path(folder)
            downloaded, total = _stage_bars(stage, raw_path, bars, adj_df, rebuild_qfq=rebuild_qfq)
            adj_df.write_parquet(stage / adj_path.name, compression="zstd")
            targets = [raw_path, adj_path]
            if rebuild_qfq:
                targets.append(self.dataset_path(DS_BARS_QFQ))
            checkpoint = {
                "at": _now_utc_iso(), "mode": mode, "dump_kind": dump_kind,
                "bars_rows": total, "adj_rows": adj_df.height, "qfq_rows": total if rebuild_qfq else 0,
                "bars_raw_sha256": bars_sha, "adj_raw_sha256": adj_sha,
            }
            state["last_dumps_sync"] = checkpoint
            if mode in {"full", "restore"}:
                state["last_history_import"] = checkpoint
            self._publish_staged(stage, targets, state)
        return {
            "mode": mode, "dump_kind": dump_kind, "downloaded_bars_rows": downloaded,
            "total_bars_rows": total, "adj_rows": adj_df.height, "qfq_rows": checkpoint["qfq_rows"],
            "bars_bytes": len(bars), "adj_bytes": len(adj),
        }

    # ── 2. Meta (All A-Shares + Indices + ETFs + Trading Calendar + IPO + Futures Basis) ──
    def sync_meta(self, *, asset_types: Sequence[str] = ("a-share", "a-share-index", "fund-etf", "futures")) -> dict[str, Any]:
        adp = self._require_adapter()
        ticker_rows: list[dict[str, Any]] = []
        name_hist_rows: list[dict[str, Any]] = []

        caps, items, _ = adp.tickers_list_all(asset_type=",".join(asset_types), page_size=10000)
        avail = _now_utc_iso()
        snap_date = datetime.fromisoformat(avail).astimezone(CST).date().isoformat()
        for c in caps:
            self._archive_capture(c)
        for it in items:
            row = {
                "thscode": it.get("thscode"),
                "ticker": it.get("ticker"),
                "name": it.get("name"),
                "exchange": it.get("exchange"),
                "asset_type": it.get("asset_type"),
                "currency": it.get("currency"),
                "list_date": it.get("list_date"),
                "end_date": it.get("end_date"),
                "last_trade_date": it.get("last_trade_date"),
                "last_delivery_date": it.get("last_delivery_date"),
                "snapshot_date": snap_date,
                "available_at": avail,
            }
            ticker_rows.append(row)
            if it.get("asset_type") == "a-share" and it.get("thscode"):
                name_hist_rows.append(
                    {
                        "snapshot_date": snap_date,
                        "thscode": it.get("thscode"),
                        "ticker": it.get("ticker"),
                        "name": it.get("name"),
                        "is_st": _is_st_name(it.get("name")),
                        "exchange": it.get("exchange"),
                        "list_date": it.get("list_date"),
                        "available_at": avail,
                    }
                )

        if ticker_rows:
            _atomic_write_parquet(self.dataset_path(DS_TICKERS), _rows_to_df(ticker_rows).sort(["asset_type", "thscode"]))
        name_hist_total = 0
        if name_hist_rows:
            name_hist_total = _merge_parquet(
                self.dataset_path(DS_TICKERS_NAME_HIST),
                _rows_to_df(name_hist_rows),
                ["snapshot_date", "thscode"],
                ["snapshot_date", "thscode"],
            )

        # Trading calendar (rolling 1y)
        cap_cal, cal_data = adp.trading_days()
        self._archive_capture(cap_cal)
        cal_rows = [
            {
                "trade_date": f"{x['date'][:4]}-{x['date'][4:6]}-{x['date'][6:8]}" if x.get("date") and len(str(x["date"])) == 8 else _date_iso_from_ms(x.get("date_ms")),
                "date_ms": x.get("date_ms"),
            }
            for x in (cal_data.get("item") or [])
        ]
        cal_total = _merge_parquet(self.dataset_path(DS_CALENDAR), _rows_to_df(cal_rows), ["trade_date"], ["trade_date"]) if cal_rows else 0

        # IPO calendar (sh_sz + bj x subscribable/awaiting_listing)
        ipo_rows: list[dict[str, Any]] = []
        for market in ("sh_sz", "bj"):
            for status in ("subscribable", "awaiting_listing"):
                try:
                    c_ipo, d_ipo = adp.ipo_calendar_list(market=market, status=status)
                    self._archive_capture(c_ipo)
                    for it in d_ipo.get("item") or []:
                        ipo_rows.append(
                            {
                                "market": market,
                                "status": status,
                                "thscode": it.get("thscode"),
                                "ticker": it.get("ticker"),
                                "name": it.get("name"),
                                "subscription_code": it.get("subscription_code"),
                                "subscription_date": it.get("subscription_date"),
                                "listing_date": it.get("listing_date"),
                                "issue_price": it.get("issue_price"),
                                "snapshot_date": snap_date,
                                "available_at": avail,
                            }
                        )
                except H.HithinkDataNotReady:
                    continue
        ipo_total = (
            _merge_parquet(
                self.dataset_path(DS_IPO_CALENDAR),
                _rows_to_df(ipo_rows),
                ["market", "status", "ticker"],
                ["market", "status", "ticker"],
            )
            if ipo_rows
            else 0
        )

        # Futures main-continuous basis
        c_fb, d_fb = adp.futures_basis_main_continuous_latest()
        self._archive_capture(c_fb)
        fb_rows = [
            {
                "snapshot_date": snap_date,
                "thscode": it.get("thscode"),
                "ticker": it.get("ticker"),
                "name": it.get("name"),
                "variety_name": it.get("variety_name"),
                "spot_publish_date": it.get("spot_publish_date"),
                "spot_price": it.get("spot_price"),
                "close_price": it.get("close_price"),
                "settle_price": it.get("settle_price"),
                "close_basis": it.get("close_basis"),
                "settle_basis": it.get("settle_basis"),
                "close_basis_rate": it.get("close_basis_rate"),
                "settle_basis_rate": it.get("settle_basis_rate"),
                "available_at": avail,
            }
            for it in (d_fb.get("item") or [])
            if it.get("thscode")
        ]
        fb_total = (
            _merge_parquet(
                self.dataset_path(DS_FUTURES_BASIS),
                _rows_to_df(fb_rows),
                ["snapshot_date", "thscode"],
                ["snapshot_date", "thscode"],
            )
            if fb_rows
            else 0
        )

        return {
            "tickers": len(ticker_rows),
            "a_share_name_history_rows": name_hist_total,
            "calendar_days": cal_total,
            "ipo_rows": ipo_total,
            "futures_basis_rows": fb_total,
        }

    def list_local_a_share_thscodes(self) -> list[str]:
        p = self.dataset_path(DS_TICKERS)
        if p.exists():
            df = pl.read_parquet(p)
            sub = df.filter(pl.col("asset_type") == "a-share") if "asset_type" in df.columns else df
            codes = sorted({str(c) for c in sub["thscode"].drop_nulls().to_list()})
            if codes:
                return codes
        p_bars = self.dataset_path(DS_BARS_RAW)
        if p_bars.exists():
            return sorted({str(c) for c in pl.read_parquet(p_bars, columns=["thscode"])["thscode"].drop_nulls().unique().to_list()})
        return []

    # ── 3. Daily PIT Valuation Snapshot (~56 requests for full A-share) ────
    def sync_valuations(self, thscodes: Sequence[str] | None = None, *, batch_size: int = 100) -> dict[str, Any]:
        adp = self._require_adapter()
        codes = [H.to_thscode(c) for c in thscodes] if thscodes else self.list_local_a_share_thscodes()
        if not codes:
            _, items, _ = adp.tickers_list_all(asset_type="a-share")
            codes = sorted({str(x["thscode"]) for x in items if x.get("thscode")})
        snap_date = _today_cst().isoformat()
        avail = _now_utc_iso()
        rows: list[dict[str, Any]] = []
        batches = 0
        for i in range(0, len(codes), min(batch_size, 100)):
            chunk = codes[i : i + min(batch_size, 100)]
            cap, data = adp.valuations_snapshot(chunk)
            self._archive_capture(cap)
            batches += 1
            data_ts = data.get("timestamp")
            for it in data.get("item") or []:
                rows.append(
                    {
                        "snapshot_date": snap_date,
                        "thscode": it.get("thscode"),
                        "ticker": it.get("ticker"),
                        "name": it.get("name"),
                        "pe_ttm": it.get("pe_ttm"),
                        "pe_mrq": it.get("pe_mrq"),
                        "pb_mrq": it.get("pb_mrq"),
                        "ps_ttm": it.get("ps_ttm"),
                        "pcf_ttm": it.get("pcf_ttm"),
                        "data_timestamp_ms": data_ts,
                        "available_at": avail,
                    }
                )
        total = (
            _merge_parquet(
                self.dataset_path(DS_VALUATIONS_PIT),
                _rows_to_df(rows),
                ["snapshot_date", "thscode"],
                ["snapshot_date", "thscode"],
            )
            if rows
            else 0
        )
        return {"batches": batches, "fetched_rows": len(rows), "total_rows": total, "snapshot_date": snap_date}

    # ── 4. Short-Term Special Data (Pools, Stats, Ladder, LHB, Abnormal, Anomaly, Hot, Auction, News) ──
    def sync_special_daily(self, *, session_date: date | str | None = None) -> dict[str, Any]:
        adp = self._require_adapter()
        target_d = date.fromisoformat(session_date) if isinstance(session_date, str) else session_date
        historical = target_d is not None and target_d < _today_cst()
        fallback_date = (target_d or _today_cst()).isoformat()
        summary: dict[str, Any] = {}

        # Limit-up statistics
        try:
            c_st, d_st = adp.limit_up_statistics(session_date=target_d)
            self._archive_capture(c_st)
            if target_d and d_st.get("trade_date") != fallback_date:
                raise ValueError("limit statistics returned a different session")
            avail = _now_utc_iso()
            if d_st.get("trade_date"):
                st_row = {
                    "trade_date": d_st.get("trade_date"),
                    "timestamp_ms": d_st.get("timestamp"),
                    "seal_rate": d_st.get("seal_rate"),
                    "open_stock_count": d_st.get("open_stock_count"),
                    "limit_up_stock_count": d_st.get("limit_up_stock_count"),
                    "touched_limit_up_stock_count": d_st.get("touched_limit_up_stock_count"),
                    "page_boards_json": json.dumps(d_st.get("page_boards") or [], ensure_ascii=False),
                    "exact_boards_json": json.dumps(d_st.get("exact_boards") or [], ensure_ascii=False),
                    "available_at": avail,
                }
                total = _merge_parquet(self.dataset_path(DS_LIMIT_UP_STATS), _rows_to_df([st_row]), ["trade_date"], ["trade_date"])
                summary["limit_up_stats"] = {"trade_date": d_st.get("trade_date"), "total": total}
        except H.HithinkDataNotReady as exc:
            if historical:
                raise
            summary["limit_up_stats"] = {"not_ready": str(exc)}

        # Limit-up / down / break pools
        for key, fn, ds_name in (
            ("limit_up_pool", adp.limit_up_pool, DS_LIMIT_UP_POOL),
            ("limit_down_pool", adp.limit_down_pool, DS_LIMIT_DOWN_POOL),
            ("limit_break_pool", adp.limit_break_pool, DS_LIMIT_BREAK_POOL),
        ):
            try:
                caps, items, ts = fn(session_date=target_d)
                for c in caps:
                    self._archive_capture(c)
                # The envelope timestamp is server time, even for historical date_ms requests.
                # Validate the trading session via the dated statistics and any explicit per-row dates.
                td = fallback_date if target_d else (_date_iso_from_ms(ts) if ts else fallback_date)
                if historical and any(it.get("trade_date") not in (None, td) for it in items):
                    raise ValueError(f"{key} response is for a different session")
                avail = _now_utc_iso()
                rows = [{**it, "trade_date": td, "available_at": avail} for it in items if it.get("thscode")]
                total = _merge_parquet(self.dataset_path(ds_name), _rows_to_df(rows), ["trade_date", "thscode"], ["trade_date", "thscode"]) if rows else 0
                summary[key] = {"fetched": len(rows), "total": total, "trade_date": td}
            except H.HithinkDataNotReady as exc:
                if historical:
                    raise
                summary[key] = {"not_ready": str(exc)}

        # Dragon-Tiger List (all, org, hot_money): when session_date is omitted, try today first
        # (upstream defaults to previous trading day on trading days), falling back to upstream default.
        lhb_stock_rows: list[dict[str, Any]] = []
        lhb_hm_rows: list[dict[str, Any]] = []
        lhb_target = target_d if target_d is not None else _today_cst()
        for btype in ("all", "org", "hot_money"):
            try:
                try:
                    c_lhb, d_lhb = adp.dragon_tiger_list(board_type=btype, session_date=lhb_target)
                except (H.HithinkDataNotReady, H.HithinkRequestError):
                    if target_d is not None:
                        raise
                    c_lhb, d_lhb = adp.dragon_tiger_list(board_type=btype, session_date=None)
                self._archive_capture(c_lhb)
                if historical and d_lhb.get("trade_date") != fallback_date:
                    raise ValueError("dragon-tiger list returned a different session")
                avail = _now_utc_iso()
                td = d_lhb.get("trade_date") or fallback_date
                for it in d_lhb.get("stock_items") or []:
                    if not it.get("thscode"):
                        continue
                    concepts = [c.get("name") for c in (it.get("concept_list") or []) if isinstance(c, dict) and c.get("name")]
                    lhb_stock_rows.append(
                        {
                            "trade_date": td,
                            "board_type": btype,
                            "thscode": it.get("thscode"),
                            "ticker": it.get("ticker"),
                            "name": it.get("name"),
                            "range_days": it.get("range_days") or 1,
                            "change": it.get("change"),
                            "net_value": it.get("net_value"),
                            "net_rate": it.get("net_rate"),
                            "buy_value": it.get("buy_value"),
                            "sell_value": it.get("sell_value"),
                            "amount": it.get("amount"),
                            "hot_rank": it.get("hot_rank"),
                            "limit_reason": it.get("limit_reason"),
                            "org_net_value": it.get("org_net_value"),
                            "org_net_rate": it.get("org_net_rate"),
                            "org_buy_num": it.get("org_buy_num"),
                            "org_sell_num": it.get("org_sell_num"),
                            "hot_money_net_value": it.get("hot_money_net_value"),
                            "hot_money_net_rate": it.get("hot_money_net_rate"),
                            "concepts_json": json.dumps(concepts, ensure_ascii=False),
                            "available_at": avail,
                        }
                    )
                for hm in d_lhb.get("hot_money_items") or []:
                    hm_name = hm.get("name")
                    for row in hm.get("rows") or []:
                        if not row.get("thscode"):
                            continue
                        lhb_hm_rows.append(
                            {
                                "trade_date": td,
                                "hot_money_name": hm_name,
                                "hot_money_total_buying": hm.get("buying"),
                                "thscode": row.get("thscode"),
                                "ticker": row.get("ticker"),
                                "name": row.get("name"),
                                "range_days": row.get("range_days") or 1,
                                "item_net_value": row.get("hot_money_item_net_value"),
                                "item_net_rate": row.get("hot_money_item_net_rate"),
                                "limit_reason": row.get("limit_reason"),
                                "available_at": avail,
                            }
                        )
            except (H.HithinkDataNotReady, H.HithinkRequestError):
                if historical:
                    raise
                continue
        if lhb_stock_rows:
            t_s = _merge_parquet(
                self.dataset_path(DS_LHB_STOCKS),
                _rows_to_df(lhb_stock_rows),
                ["trade_date", "board_type", "thscode", "range_days"],
                ["trade_date", "board_type", "thscode", "range_days"],
            )
            summary["lhb_stocks"] = {"fetched": len(lhb_stock_rows), "total": t_s}
        if lhb_hm_rows:
            t_h = _merge_parquet(
                self.dataset_path(DS_LHB_HOT_MONEY),
                _rows_to_df(lhb_hm_rows),
                ["trade_date", "hot_money_name", "thscode", "range_days"],
                ["trade_date", "hot_money_name", "thscode", "range_days"],
            )
            summary["lhb_hot_money"] = {"fetched": len(lhb_hm_rows), "total": t_h}

        # Undated live feeds must never run for every historical date or be stamped as past observations.
        if historical:
            return summary
        avail = _now_utc_iso()
        # Limit-up ladder (30d matrix)
        try:
            c_lad, d_lad = adp.limit_up_ladder()
            self._archive_capture(c_lad)
            lad_rows: list[dict[str, Any]] = []
            for day_obj in d_lad.get("item") or []:
                raw_d = str(day_obj.get("date") or "")
                td = f"{raw_d[:4]}-{raw_d[4:6]}-{raw_d[6:8]}" if len(raw_d) == 8 else raw_d
                boards = day_obj.get("boards") or {}
                for b_key, stocks in boards.items():
                    for s in stocks or []:
                        if not s.get("thscode"):
                            continue
                        lad_rows.append(
                            {
                                "trade_date": td,
                                "board_bucket": b_key,
                                "thscode": s.get("thscode"),
                                "ticker": s.get("ticker"),
                                "name": s.get("name"),
                                "board_num": s.get("board_num"),
                                "seal_nextday": s.get("seal_nextday"),
                                "sign_level": s.get("sign_level"),
                                "available_at": avail,
                            }
                        )
            total = _merge_parquet(self.dataset_path(DS_LIMIT_UP_LADDER), _rows_to_df(lad_rows), ["trade_date", "thscode"], ["trade_date", "thscode"]) if lad_rows else 0
            summary["limit_up_ladder"] = {"fetched": len(lad_rows), "total": total}
        except H.HithinkDataNotReady as exc:
            summary["limit_up_ladder"] = {"not_ready": str(exc)}

        # Abnormal monitor (严重异动 / 重点监控)
        caps_ab, ab_items = adp.abnormal_monitor_list(state="current")
        for c in caps_ab:
            self._archive_capture(c)
        ab_rows = [
            {
                "thscode": it.get("thscode"),
                "name": it.get("name"),
                "start_date": _date_iso_from_ms(it.get("start_date_ms")),
                "end_date": _date_iso_from_ms(it.get("end_date_ms")),
                "start_date_ms": it.get("start_date_ms"),
                "end_date_ms": it.get("end_date_ms"),
                "monitor_type": it.get("monitor_type"),
                "monitor_label": it.get("monitor_label"),
                "available_at": avail,
            }
            for it in ab_items
            if it.get("thscode")
        ]
        if ab_rows:
            t_ab = _merge_parquet(
                self.dataset_path(DS_ABNORMAL_MONITOR),
                _rows_to_df(ab_rows),
                ["thscode", "start_date", "monitor_type"],
                ["start_date", "thscode"],
            )
            summary["abnormal_monitor"] = {"fetched": len(ab_rows), "total": t_ab}

        # Anomaly analysis list (当日异动原因)
        try:
            c_an, d_an = adp.anomaly_analysis_list()
            self._archive_capture(c_an)
            td_an = _date_iso_from_ms(d_an.get("timestamp")) or fallback_date
            an_rows = [
                {
                    "trade_date": td_an,
                    "thscode": it.get("thscode"),
                    "stock_name": it.get("stock_name"),
                    "tag_name": it.get("tag_name"),
                    "analysis_content": it.get("analysis_content"),
                    "keywords_json": json.dumps(it.get("keyword_list") or [], ensure_ascii=False),
                    "available_at": avail,
                }
                for it in (d_an.get("item") or [])
                if it.get("thscode")
            ]
            if an_rows:
                t_an = _merge_parquet(
                    self.dataset_path(DS_ANOMALY_ANALYSIS),
                    _rows_to_df(an_rows),
                    ["trade_date", "thscode", "tag_name"],
                    ["trade_date", "thscode"],
                )
                summary["anomaly_analysis"] = {"fetched": len(an_rows), "total": t_an}
        except H.HithinkDataNotReady as exc:
            summary["anomaly_analysis"] = {"not_ready": str(exc)}

        # Hot stock list + Skyrocket list
        for key, fn, ds_name in (
            ("hot_stock_list", adp.hot_stock_list, DS_HOT_STOCK_LIST),
            ("skyrocket_list", adp.skyrocket_list, DS_SKYROCKET_LIST),
        ):
            try:
                c_hl, d_hl = fn(period="day", limit=100)
                self._archive_capture(c_hl)
                snap_d = _date_iso_from_ms(d_hl.get("timestamp")) or fallback_date
                hl_rows = [
                    {
                        "snapshot_date": snap_d,
                        "timestamp_ms": d_hl.get("timestamp"),
                        "thscode": it.get("thscode"),
                        "ticker": it.get("ticker"),
                        "name": it.get("name"),
                        "rank": it.get("rank"),
                        "heat": str(it.get("heat")) if it.get("heat") is not None else None,
                        "rank_change": it.get("rank_change"),
                        "rank_trend": it.get("rank_trend"),
                        "available_at": avail,
                    }
                    for it in (d_hl.get("item") or [])
                    if it.get("thscode")
                ]
                if hl_rows:
                    t_hl = _merge_parquet(
                        self.dataset_path(ds_name),
                        _rows_to_df(hl_rows),
                        ["snapshot_date", "thscode"],
                        ["snapshot_date", "rank"],
                    )
                    summary[key] = {"fetched": len(hl_rows), "total": t_hl}
            except H.HithinkDataNotReady as exc:
                summary[key] = {"not_ready": str(exc)}

        # Auction short-term benchmark & opportunities
        try:
            c_abm, d_abm = adp.auction_short_term_benchmark(session_date=target_d)
            self._archive_capture(c_abm)
            td_b = d_abm.get("date") or fallback_date
            bm_rows = [
                {
                    "trade_date": td_b,
                    "thscode": it.get("thscode"),
                    "ticker": it.get("ticker"),
                    "name": it.get("name"),
                    "auction_pct": it.get("auction_pct"),
                    "tags_json": json.dumps(it.get("tags") or [], ensure_ascii=False),
                    "available_at": avail,
                }
                for it in (d_abm.get("item") or [])
                if it.get("thscode")
            ]
            if bm_rows:
                t_bm = _merge_parquet(
                    self.dataset_path(DS_AUCTION_BENCHMARK),
                    _rows_to_df(bm_rows),
                    ["trade_date", "thscode"],
                    ["trade_date", "thscode"],
                )
                summary["auction_benchmark"] = {"fetched": len(bm_rows), "total": t_bm}
        except (H.HithinkDataNotReady, H.HithinkRequestError):
            pass

        try:
            caps_op, op_items, td_op = adp.auction_stock_opportunities(session_date=target_d, max_pages=5)
            for c in caps_op:
                self._archive_capture(c)
            td_op = td_op or fallback_date
            op_rows = [
                {
                    "trade_date": td_op,
                    "thscode": it.get("thscode"),
                    "ticker": it.get("ticker"),
                    "name": it.get("name"),
                    "warn_type": it.get("warn_type"),
                    "warn_name": it.get("warn_name"),
                    "warn_timestamp": it.get("warn_timestamp"),
                    "bid_price": it.get("bid_price"),
                    "bid_change_ratio": it.get("bid_change_ratio"),
                    "bid_amount": it.get("bid_amount"),
                    "previous_amount": it.get("previous_amount"),
                    "bid_volume_raw": it.get("bid_volume"),
                    "previous_volume_raw": it.get("previous_volume"),
                    "explain": it.get("explain"),
                    "grade": it.get("grade"),
                    "available_at": avail,
                }
                for it in op_items
                if it.get("thscode")
            ]
            if op_rows:
                t_op = _merge_parquet(
                    self.dataset_path(DS_AUCTION_OPPORTUNITIES),
                    _rows_to_df(op_rows),
                    ["trade_date", "thscode", "warn_type", "warn_timestamp"],
                    ["trade_date", "warn_timestamp", "thscode"],
                )
                summary["auction_opportunities"] = {"fetched": len(op_rows), "total": t_op}
        except (H.HithinkDataNotReady, H.HithinkRequestError):
            pass

        # Official 7x24 flashes (A-share + notice + anomaly)
        flash_rows: list[dict[str, Any]] = []
        for tag_name in ("a_share", "notice", "anomaly"):
            tag_id = H.NEWS_FLASH_TAGS[tag_name]
            try:
                c_fl, d_fl = adp.news_flash_list(tag_id=tag_id, seq="0")
                self._archive_capture(c_fl)
                for it in d_fl.get("items") or []:
                    flash_rows.append(
                        {
                            "flash_id": str(it.get("id") or ""),
                            "seq": str(it.get("seq") or ""),
                            "channel": tag_name,
                            "title": it.get("title"),
                            "summary": it.get("summary"),
                            "encoded_url": it.get("encoded_url"),
                            "create_time_ms": it.get("create_time_ms"),
                            "update_time_ms": it.get("update_time_ms"),
                            "tags_json": json.dumps(it.get("tags") or [], ensure_ascii=False),
                            "available_at": avail,
                        }
                    )
            except H.HithinkDataNotReady:
                continue
        if flash_rows:
            t_fl = _merge_parquet(
                self.dataset_path(DS_NEWS_FLASH),
                _rows_to_df(flash_rows),
                ["flash_id", "seq"],
                ["create_time_ms", "flash_id"],
            )
            summary["news_flash"] = {"fetched": len(flash_rows), "total": t_fl}

        return summary

    # ── 5. Call-Auction Snapshot (explicit LOTS -> SHARES normalization) ────
    def sync_auction_snapshot(self, thscodes: Sequence[str], *, stage: str = "final") -> dict[str, Any]:
        adp = self._require_adapter()
        codes = [H.to_thscode(c) for c in thscodes]
        snap_date = _today_cst().isoformat()
        avail = _now_utc_iso()
        rows: list[dict[str, Any]] = []
        for i in range(0, len(codes), 100):
            chunk = codes[i : i + 100]
            cap, data = adp.auction_snapshot(chunk, stage=stage)
            self._archive_capture(cap)
            phase = data.get("auction_phase")
            status = data.get("data_status")
            ts_ms = data.get("timestamp")
            for it in data.get("item") or []:
                vol_lots = it.get("auction_volume")
                unm_lots = it.get("auction_unmatched")
                rows.append(
                    {
                        "trade_date": snap_date,
                        "stage": stage,
                        "auction_phase": phase,
                        "data_status": status,
                        "timestamp_ms": ts_ms,
                        "thscode": it.get("thscode"),
                        "ticker": it.get("ticker"),
                        "name": it.get("name"),
                        "auction_price": it.get("auction_price"),
                        "auction_pct": it.get("auction_pct"),
                        "auction_volume_lots": vol_lots,
                        "auction_shares": (float(vol_lots) * 100.0) if vol_lots is not None else None,
                        "auction_amount": it.get("auction_amount"),
                        "auction_unmatched_lots": unm_lots,
                        "auction_unmatched_shares": (float(unm_lots) * 100.0) if unm_lots is not None else None,
                        "auction_turnover_pct": it.get("auction_turnover_pct"),
                        "auction_yesterday_ratio_pct": it.get("auction_yesterday_ratio_pct"),
                        "auction_volume_ratio": it.get("auction_volume_ratio"),
                        "pre_close_price": it.get("pre_close_price"),
                        "open_price": it.get("open_price"),
                        "last_price": it.get("last_price"),
                        "float_market_cap": it.get("float_market_cap"),
                        "available_at": avail,
                    }
                )
        total = (
            _merge_parquet(
                self.dataset_path(DS_AUCTION_SNAPSHOT),
                _rows_to_df(rows),
                ["trade_date", "stage", "thscode"],
                ["trade_date", "thscode"],
            )
            if rows
            else 0
        )
        return {"fetched": len(rows), "total": total, "trade_date": snap_date, "stage": stage}

    # ── 6. Sectors & Constituents (Forward PIT Membership) + Major Index Bars ──
    def sync_sectors(
        self,
        *,
        tags: Sequence[str] = ("industry", "cn_concept"),
        max_sectors: int | None = None,
        with_constituents: bool = True,
    ) -> dict[str, Any]:
        adp = self._require_adapter()
        snap_date = _today_cst().isoformat()
        avail = _now_utc_iso()
        cat_rows: list[dict[str, Any]] = []
        for tag in tags:
            c_cat, d_cat = adp.ths_index_list(tag=tag)
            self._archive_capture(c_cat)
            for it in d_cat.get("item") or []:
                if it.get("thscode"):
                    cat_rows.append(
                        {
                            "tag": tag,
                            "index_thscode": it["thscode"],
                            "index_name": it.get("name"),
                            "snapshot_date": snap_date,
                            "available_at": avail,
                        }
                    )
        cat_total = (
            _merge_parquet(
                self.dataset_path(DS_SECTOR_CATALOG),
                _rows_to_df(cat_rows),
                ["tag", "index_thscode"],
                ["tag", "index_thscode"],
            )
            if cat_rows
            else 0
        )

        mem_rows: list[dict[str, Any]] = []
        sectors_fetched = 0
        if with_constituents and cat_rows:
            state = self.load_state()
            cursor_key = f"sectors_cursor_{snap_date}"
            done_set = set(state.get(cursor_key) or [])
            pending = [r for r in cat_rows if r["index_thscode"] not in done_set]
            if max_sectors is not None:
                pending = pending[:max_sectors]
            try:
                for sec in pending:
                    c_con, d_con = adp.ths_index_constituents(sec["index_thscode"])
                    self._archive_capture(c_con)
                    sectors_fetched += 1
                    for st in d_con.get("item") or []:
                        if not st.get("thscode"):
                            continue
                        mem_rows.append(
                            {
                                "snapshot_date": snap_date,
                                "tag": sec["tag"],
                                "index_thscode": sec["index_thscode"],
                                "index_name": sec["index_name"],
                                "stock_thscode": st["thscode"],
                                "ticker": st.get("ticker"),
                                "stock_name": st.get("name"),
                                "available_at": avail,
                            }
                        )
                    done_set.add(sec["index_thscode"])
            finally:
                if mem_rows:
                    _merge_parquet(
                        self.dataset_path(DS_SECTOR_MEMBERSHIP_PIT),
                        _rows_to_df(mem_rows),
                        ["snapshot_date", "tag", "index_thscode", "stock_thscode"],
                        ["snapshot_date", "tag", "index_thscode", "stock_thscode"],
                    )
                state[cursor_key] = sorted(done_set)
                self.save_state(state)

        return {
            "catalog_rows": len(cat_rows),
            "catalog_total": cat_total,
            "sectors_fetched": sectors_fetched,
            "membership_rows_fetched": len(mem_rows),
            "snapshot_date": snap_date,
        }

    def sync_index_bars(self, thscodes: Sequence[str], *, years: int = 5) -> dict[str, Any]:
        """Sync rolling up to 5 years of daily index/sector bars in batches of 10."""
        adp = self._require_adapter()
        end_d = _today_cst()
        # Stay safely inside Tonghuashun's rolling 5-calendar-year lower bound
        start_d = end_d - timedelta(days=min(years, 5) * 365 - 2)
        start_ms = H.cst_day_start_ms(start_d)
        end_ms = H.cst_day_end_ms(end_d)
        avail = _now_utc_iso()
        rows: list[dict[str, Any]] = []
        codes = [c.strip().upper() for c in thscodes if c.strip()]
        for i in range(0, len(codes), 10):
            chunk = codes[i : i + 10]
            cap, data = adp.index_prices_historical_batch(chunk, start_ms=start_ms, end_ms=end_ms)
            self._archive_capture(cap)
            for grp in data.get("item") or []:
                tc = grp.get("thscode")
                for bar in grp.get("item") or []:
                    rows.append(
                        {
                            "thscode": tc,
                            "trade_date": _date_iso_from_ms(bar.get("date_ms")),
                            "date_ms": bar.get("date_ms"),
                            "open": bar.get("open_price"),
                            "high": bar.get("high_price"),
                            "low": bar.get("low_price"),
                            "close": bar.get("close_price"),
                            "volume": bar.get("volume"),
                            "turnover": bar.get("turnover"),
                            "available_at": avail,
                        }
                    )
        total = (
            _merge_parquet(
                self.dataset_path(DS_INDEX_BARS),
                _rows_to_df(rows),
                ["thscode", "trade_date"],
                ["thscode", "date_ms"],
            )
            if rows
            else 0
        )
        return {"indices": len(codes), "fetched_rows": len(rows), "total_rows": total}

    # ── 7. True PIT Financials (Resumable Batch Sync, 10 codes/req) ─────────
    def sync_financials_pit(
        self,
        *,
        thscodes: Sequence[str] | None = None,
        statements: Sequence[str] = ("income-statements", "balance-sheets", "cash-flow-statements"),
        period: str = "quarterly",
        limit: int = 20,
        max_codes: int | None = None,
    ) -> dict[str, Any]:
        """Resumable batch sync of consolidated PIT financial statements (``report_date`` = filing date)."""
        adp = self._require_adapter()
        state = self.load_state()
        cursor_key = f"financials_done_{period}_{limit}"
        done_set = set(state.get(cursor_key) or []) if thscodes is None else set()

        all_codes = [H.to_thscode(c) for c in thscodes] if thscodes else self.list_local_a_share_thscodes()
        pending = [c for c in all_codes if c not in done_set]
        if max_codes is not None:
            pending = pending[:max_codes]

        avail = _now_utc_iso()
        rows: list[dict[str, Any]] = []
        completed_codes: list[str] = []
        try:
            for i in range(0, len(pending), 10):
                chunk = pending[i : i + 10]
                for stmt in statements:
                    cap, data = adp.financials_batch(stmt, chunk, period=period, limit=limit)
                    self._archive_capture(cap)
                    for grp in data.get("item") or []:
                        for it in grp.get("item") or []:
                            rows.append(
                                {
                                    "statement_type": stmt,
                                    "thscode": it.get("thscode") or grp.get("thscode"),
                                    "ticker": it.get("ticker"),
                                    "period": it.get("period") or period,
                                    "fiscal_year": it.get("fiscal_year"),
                                    "fiscal_period": it.get("fiscal_period"),
                                    "report_date": _date_iso_from_ms(it.get("report_date_ms")),
                                    "period_end": _date_iso_from_ms(it.get("period_end_ms")),
                                    "report_date_ms": it.get("report_date_ms"),
                                    "period_end_ms": it.get("period_end_ms"),
                                    "currency": it.get("currency"),
                                    # Income statement fields
                                    "operating_income": it.get("operating_income"),
                                    "operating_costs": it.get("operating_costs"),
                                    "operating_profit": it.get("operating_profit"),
                                    "net_profit": it.get("net_profit"),
                                    "parent_holder_net_profit": it.get("parent_holder_net_profit"),
                                    "basic_eps": it.get("basic_eps"),
                                    # Balance sheet fields
                                    "assets_total": it.get("assets_total"),
                                    "total_current_assets": it.get("total_current_assets"),
                                    "cash": it.get("cash"),
                                    "total_debt": it.get("total_debt"),
                                    "holder_equity_total": it.get("holder_equity_total"),
                                    # Cash-flow fields
                                    "act_cash_flow_net": it.get("act_cash_flow_net"),
                                    "invest_cash_flow_net": it.get("invest_cash_flow_net"),
                                    "financing_cash_flow_net": it.get("financing_cash_flow_net"),
                                    "available_at": avail,
                                }
                            )
                completed_codes.extend(chunk)
        finally:
            total = 0
            if rows:
                total = _merge_parquet(
                    self.dataset_path(DS_FINANCIALS_PIT),
                    _rows_to_df(rows),
                    ["statement_type", "thscode", "period", "fiscal_year", "fiscal_period", "report_date"],
                    ["thscode", "statement_type", "period_end_ms", "report_date_ms"],
                )
            if thscodes is None and completed_codes:
                done_set.update(completed_codes)
                state[cursor_key] = sorted(done_set)
                self.save_state(state)

        return {
            "codes_processed": len(completed_codes),
            "remaining_codes": max(0, len(all_codes) - len(done_set)) if thscodes is None else 0,
            "fetched_rows": len(rows),
            "total_rows": total,
        }

    # ── 8. Resumable 1-Year History Backfill (Limit Stats, Hot History, LHB) ──
    def recover_missing_sessions(self, *, before: str, max_days: int) -> dict[str, Any]:
        """Fill empty sessions only. Leave a durable stop marker and raw receipts on any failure."""
        if not before or not 1 <= max_days <= 40 or not self._lake_store:
            raise ValueError("verified recovery needs an exclusive cutoff, 1–40 days and raw archiving")
        cutoff = min(date.fromisoformat(before), _today_cst()).isoformat()
        state = self.load_state()
        done = set(state.get("backfill_special_days", []))
        calendar = pl.read_parquet(self.dataset_path(DS_CALENDAR), columns=["trade_date"])
        pending = sorted({d for d in calendar["trade_date"] if d and d < cutoff} - done, reverse=True)
        if not pending:
            return {"days_processed": 0, "remaining_days": 0}
        days = pending[:max_days]
        pools = (DS_LIMIT_UP_POOL, DS_LIMIT_DOWN_POOL, DS_LIMIT_BREAK_POOL)
        names = (*pools, DS_LIMIT_UP_STATS, DS_LHB_STOCKS, DS_LHB_HOT_MONEY, DS_HOT_STOCK_HISTORY)

        def fingerprints():
            return {p: hashlib.sha256(p.read_bytes()).digest() for p in map(self.dataset_path, names) if p.exists()}

        original = fingerprints()
        current = {}
        for name in names:
            path = self.dataset_path(name)
            if path.exists():
                current[name] = pl.read_parquet(path)
                if set(days).intersection(current[name]["trade_date"]):
                    raise ValueError("session already partially populated; reconcile locally before fetching")
        prices = (pl.scan_parquet(self.dataset_path(DS_BARS_RAW))
                  .filter(pl.col("trade_date").is_in(days)).select("trade_date", "thscode", "close")
                  .collect(engine="streaming"))
        if set(prices["trade_date"]) != set(days):
            raise ValueError("missing reference prices for recovery")
        if shutil.disk_usage(self.base_dir).free < 5 * 1024 ** 3:
            raise OSError("below recovery disk reserve")
        lock = self.base_dir / "backfill-pending.jsonl"
        receipt = self.base_dir / f"backfill-{days[-1]}-{days[0]}.jsonl"
        if receipt.exists():
            raise ValueError("batch already archived")
        with lock.open("x", encoding="utf-8") as log, tempfile.TemporaryDirectory(dir=self.base_dir) as tmp:
            def record(**entry):
                log.write(json.dumps(entry) + "\n")
                log.flush()
                os.fsync(log.fileno())

            record(sessions=days)

            class StagingWarehouse(HithinkWarehouseService):
                def _archive_capture(staged, cap: Capture) -> str | None:
                    sha = self._archive_capture(cap)
                    record(endpoint=cap.endpoint_id, sha=sha, fetched_at=cap.fetched_at.isoformat())
                    return sha

            staged = StagingWarehouse(tmp, self._require_adapter(), archive_raw=False)
            staged.datasets_dir.mkdir(parents=True)
            pl.DataFrame({"trade_date": days}).write_parquet(staged.dataset_path(DS_CALENDAR))
            staged.backfill_special_history(max_days=len(days), before=cutoff)
            targets = []
            for name in names:
                patch = staged.dataset_path(name)
                required = name in (DS_LIMIT_UP_STATS, DS_HOT_STOCK_HISTORY)
                if not required and not patch.exists():
                    continue
                data = pl.read_parquet(patch)
                observed = set(data["trade_date"])
                if not observed.issubset(days) or (required and observed != set(days)):
                    raise ValueError(f"{name} did not cover the expected trading sessions")
                if name in pools:
                    matched = data.select("trade_date", "thscode", "last_price").join(
                        prices, on=["trade_date", "thscode"], how="left", validate="m:1")
                    if matched.filter((pl.col("last_price") - pl.col("close")).abs() < 0.001).height != data.height:
                        raise ValueError(f"{name} prices disagree with daily bars")
                if name in current:
                    combined = pl.concat([data, current[name]], how="diagonal_relaxed")
                    if not combined.tail(current[name].height).select(current[name].columns).equals(current[name]):
                        raise ValueError(f"{name} merge would change existing observations")
                    _atomic_write_parquet(patch, combined)
                targets.append(self.dataset_path(name))
            if self.load_state() != state or fingerprints() != original:
                raise ValueError("warehouse changed during recovery")
            state["backfill_special_days"] = sorted(done.union(days))
            self._publish_staged(staged.datasets_dir, targets, state)
        lock.rename(receipt)
        return {"days_processed": len(days), "remaining_days": len(pending) - len(days)}

    def backfill_special_history(self, *, max_days: int = 30, before: str | None = None) -> dict[str, Any]:
        """Backfill only historical endpoints, newest first. Checkpoint after each complete day."""
        if max_days < 1:
            raise ValueError("max_days must be positive")
        cutoff = min(date.fromisoformat(before), _today_cst()) if before else _today_cst()
        adp = self._require_adapter()
        cal_path = self.dataset_path(DS_CALENDAR)
        if not cal_path.exists():
            self.sync_meta()
        sessions = set(pl.read_parquet(cal_path, columns=["trade_date"])["trade_date"].drop_nulls().to_list())
        state = self.load_state()
        done = set(state.get("backfill_special_days") or [])
        pending = sorted((d for d in sessions - done if d < cutoff.isoformat()), reverse=True)
        processed = []
        for day in pending[:max_days]:
            self.sync_special_daily(session_date=day)
            cap, data = adp.hot_stock_list_history(day)
            self._archive_capture(cap)
            if data.get("date") and data["date"] != day:
                raise ValueError("hot stock list returned a different session")
            avail = _now_utc_iso()
            rows = [{"trade_date": day, "thscode": item["thscode"], "ticker": item.get("ticker"),
                     "name": item.get("name"), "rank": item.get("rank"), "available_at": avail}
                    for item in data.get("item") or [] if item.get("thscode")]
            if rows:
                _merge_parquet(self.dataset_path(DS_HOT_STOCK_HISTORY), _rows_to_df(rows),
                               ["trade_date", "thscode"], ["trade_date", "rank"])
            done.add(day)
            state["backfill_special_days"] = sorted(done)
            self.save_state(state)
            processed.append(day)
        return {"days_processed": len(processed), "remaining_days": len(pending) - len(processed)}

    # ── 9. Unified Daily Orchestrator ───────────────────────────────────────
    def run_daily(
        self,
        *,
        dump_mode: str = "auto",
        with_valuations: bool = False,
        with_major_indices: bool = True,
        session_date: str | None = None,
    ) -> SyncReport:
        rep = SyncReport()
        adp = self._require_adapter()
        try:
            rep.steps["dumps"] = self.sync_dumps(mode=dump_mode)
            rep.steps["meta"] = self.sync_meta()
            rep.steps["special"] = self.sync_special_daily(session_date=session_date)
            if with_major_indices:
                rep.steps["major_indices"] = self.sync_index_bars(
                    ["000001.SH", "399001.SZ", "399006.SZ", "000300.SH", "000905.SH", "000852.SH", "000688.SH", "000016.SH", "899050.BJ"]
                )
            if with_valuations:
                rep.steps["valuations"] = self.sync_valuations()
        except SourceBlocked as exc:
            rep.ok = False
            rep.blocked = True
            rep.errors.append(f"blocked: {exc}")
        except TransportFailure as exc:
            rep.ok = False
            rep.unreachable = True
            rep.errors.append(f"unreachable: {exc}")
        except H.HithinkApiError as exc:
            rep.ok = False
            rep.errors.append(str(exc))
        finally:
            rep.requests_made = adp.client.requests_made
        return rep
