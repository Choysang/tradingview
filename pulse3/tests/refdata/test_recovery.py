"""Offline regressions for local history recovery, provider budgets and listing provenance."""
from datetime import date, timedelta
from types import SimpleNamespace

import httpx
import polars as pl
import pytest

from pulse.adapters.sources import hithink as H
from pulse.adapters.sources.http import SourceBlocked
from pulse.application import hithink_service as W
from pulse.application import refdata_core as C
from pulse.application.refdata_service import RefDataError

from .support import World
from .test_hithink import _ms, _parquet_bytes
from .test_pg_flow import build, manifests


def bar(code, day, close):
    return dict(thscode=code, interval="1d", adjusted="none", date_ms=_ms(day), open_price=close,
                high_price=close, low_price=close, close_price=close, volume=100, turnover=500)


def test_history_bucket_reconciles_overlapping_incrementals_and_split_dates(tmp_path):
    old = tmp_path / "bars.parquet"
    data = [bar("600519.SH", "2026-12-15", 10), bar("600519.SH", "2026-12-16", 20)]
    W.normalize_daily_k_parquet(_parquet_bytes(data)).write_parquet(old)
    incoming = [bar("600519.SH", "2026-12-16", 12), bar("000001.SZ", "2026-12-16", 22),
                bar("600519.SH", "2026-12-17", 25)]
    adj = W.normalize_adjustment_events_parquet(_parquet_bytes([
        dict(thscode="600519.SH", ex_date_ms=_ms("2026-12-17"), dividend_per_share=2., per_share_bonus=0.)
    ]))
    stage = tmp_path / "stage"
    stage.mkdir()
    assert W._stage_bars(stage, old, _parquet_bytes(incoming), adj, rebuild_qfq=True, batch_size=1) == (3, 4)
    raw = pl.read_parquet(stage / old.name)
    assert raw["close"].to_list() == [22., 10., 12., 25.]
    qfq = pl.read_parquet(stage / f"{W.DS_BARS_QFQ}.parquet")
    assert qfq.equals(W.compute_ratio_qfq(raw, adj))
    assert qfq["close_qfq"].to_list() == pytest.approx([22., 10 * 10 / 12, 10., 25.])


def test_replay_is_offline_and_rolls_back_on_publish_error(tmp_path, monkeypatch):
    svc = W.HithinkWarehouseService(tmp_path)
    def archive(rows):
        return svc._archive_parquet_blob(_parquet_bytes(rows))

    one = archive([bar("000001.SZ", "2026-12-15", 10)])
    two = archive([bar("000001.SZ", "2026-12-16", 12)])
    adj = archive([dict(thscode="000001.SZ", ex_date_ms=_ms("2026-12-16"), dividend_per_share=2., per_share_bonus=0.)])
    assert svc.restore_dumps(one, adj)["total_bars_rows"] == 1
    before = {p: p.read_bytes() for p in svc.datasets_dir.glob("*.parquet")}
    def fail(_):
        raise OSError("disk full")
    monkeypatch.setattr(svc, "save_state", fail)
    with pytest.raises(OSError, match="disk full"):
        svc.restore_dumps(two, adj)
    assert all(path.read_bytes() == data for path, data in before.items())
    assert svc.load_state()["last_history_import"]["bars_raw_sha256"] == one
    svc.state_path.write_text("{", encoding="utf8")
    with pytest.raises(ValueError):
        svc.load_state()


def test_backfill_never_requests_live_endpoints_and_checkpoints_only_complete_days(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "_today_cst", lambda: date(2026, 12, 22))
    calls = []

    def pool(*, session_date):
        calls.append(session_date.isoformat())
        # History responses carry the time of the request, not the trading session.
        return [], [{"thscode": "600519.SH", "last_price": 100.0}], _ms("2026-12-22")

    def stats(*, session_date, **kwargs):
        return None, {"trade_date": session_date.isoformat()}

    def hot(day):
        if day == "2026-12-15":
            raise SourceBlocked("stop")
        return None, {"date": day, "item": [{"thscode": "600519.SH", "rank": 1}]}

    adapter = SimpleNamespace(limit_up_pool=pool, limit_down_pool=pool, limit_break_pool=pool,
                              limit_up_statistics=stats, dragon_tiger_list=stats, hot_stock_list_history=hot)
    svc = W.HithinkWarehouseService(tmp_path, adapter, archive_raw=False)
    svc.datasets_dir.mkdir(parents=True)
    pl.DataFrame({"trade_date": ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-22"]}).write_parquet(
        svc.dataset_path(W.DS_CALENDAR))
    with pytest.raises(SourceBlocked):
        svc.backfill_special_history(before="2026-12-17", max_days=2)
    assert calls == ["2026-12-16"] * 3 + ["2026-12-15"] * 3
    assert svc.load_state()["backfill_special_days"] == ["2026-12-16"]
    assert set(pl.read_parquet(svc.dataset_path(W.DS_LIMIT_UP_POOL))["trade_date"]) == {"2026-12-15", "2026-12-16"}
    adapter.limit_up_statistics = lambda **kwargs: (None, {"trade_date": "2026-12-22"})
    with pytest.raises(ValueError, match="different session"):
        svc.backfill_special_history(before="2026-12-17", max_days=1)
    with pytest.raises(ValueError, match="positive"):
        svc.backfill_special_history(max_days=-1)


@pytest.mark.parametrize("stop", ["blocked_today", "daily_cap", "switch_off"])
def test_persistent_budget_stops_a_second_worker_before_network(tmp_path, stop):
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(429 if stop == "blocked_today" else 200, json={"code": 0, "data": {}})
    off = tmp_path / "hithink.off"
    def client():
        return H.BudgetedClient(tmp_path / "ledger.sqlite3", daily_cap=1 if stop == "daily_cap" else 10,
                                off_file=off, transport=httpx.MockTransport(handler), min_interval_seconds=0)
    for attempt in (1, 2):
        c = client()
        try:
            with H.HithinkAdapter(c, api_key="fixture") as adapter:
                if attempt == 2:
                    if stop == "switch_off":
                        off.touch()
                    with pytest.raises(SourceBlocked, match=stop):
                        adapter.tickers_search("600519")
                elif stop == "blocked_today":
                    with pytest.raises(SourceBlocked):
                        adapter.tickers_search("600519")
                else:
                    adapter.tickers_search("600519")
        finally:
            c.close()
    assert len(calls) == 1


@pytest.mark.parametrize("mode", ["complete", "mismatch", "blocked", "concurrent", "partial", "low_disk"])
def test_verified_sessions_are_gated_by_receipts_prices_and_unchanged_live_files(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(W, "_today_cst", lambda: date(2026, 12, 23))
    monkeypatch.setattr(W.shutil, "disk_usage", lambda _: SimpleNamespace(free=(4 if mode == "low_disk" else 6) << 30))
    calls = []
    day = "2026-11-30"
    symbol = "600519.SH"

    def capture():
        calls.append(day)
        return SimpleNamespace(endpoint_id="test", body=b"{}", fetched_at=W.datetime.now(W.timezone.utc))

    def pool(**kwargs):
        return [capture()], [{"thscode": symbol, "last_price": 9.0 if mode == "mismatch" else 10.0}], None

    def stats(**kwargs):
        return capture(), {"trade_date": day}

    def hot(session):
        if mode == "blocked":
            raise SourceBlocked("stop")
        if mode == "concurrent":
            pl.DataFrame({"trade_date": ["2026-12-22"]}).write_parquet(svc.dataset_path(W.DS_LHB_STOCKS))
        return capture(), {"date": session, "item": [{"thscode": symbol, "rank": 1}]}

    adapter = SimpleNamespace(limit_up_pool=pool, limit_down_pool=pool, limit_break_pool=pool,
                              limit_up_statistics=stats, dragon_tiger_list=stats, hot_stock_list_history=hot)
    svc = W.HithinkWarehouseService(tmp_path, adapter)
    svc.datasets_dir.mkdir(parents=True)
    pl.DataFrame({"trade_date": [day, "2026-12-22"]}).write_parquet(svc.dataset_path(W.DS_CALENDAR))
    pl.DataFrame({"trade_date": [day], "thscode": [symbol], "close": [10.0]}).write_parquet(
        svc.dataset_path(W.DS_BARS_RAW))
    target = svc.dataset_path(W.DS_LIMIT_UP_POOL)
    pl.DataFrame({"trade_date": [day if mode == "partial" else "2026-12-22"],
                  "thscode": [symbol], "last_price": [11.0]}).write_parquet(target)
    original = target.read_bytes()

    def run():
        return svc.recover_missing_sessions(before="2026-12-01", max_days=1)

    if mode == "complete":
        assert run()["days_processed"] == 1 and run()["days_processed"] == 0
        assert pl.read_parquet(target)["last_price"].to_list() == [10.0, 11.0]
        assert svc.load_state()["backfill_special_days"] == [day]
        assert len(next(svc.base_dir.glob("backfill-*.jsonl")).read_text().splitlines()) == 9
        assert len(calls) == 8
    else:
        with pytest.raises({"blocked": SourceBlocked, "low_disk": OSError}.get(mode, ValueError)):
            run()
        assert not svc.load_state() and target.read_bytes() == original
        if mode in ("low_disk", "partial"):
            assert not calls
        else:
            count = len(calls)
            with pytest.raises(FileExistsError):
                run()
            assert count == len(calls) > 0


@pytest.mark.pg
def test_offline_listings_publish_with_provenance_and_no_future_data(conn, lake):
    world = World()
    svc, rs = build(conn, lake, world)
    file = W.HithinkWarehouseService(lake.root).dataset_path(W.DS_TICKERS)
    file.parent.mkdir(parents=True, exist_ok=True)
    def inventory(offset=0, names=("000001.SZ", "600519.SH", "300001.SZ", "688001.SH", "920001.BJ")):
        ts = svc.clock() + timedelta(days=offset)
        day = ts.astimezone(C.CST).date()
        pl.DataFrame([dict(ticker=n[:6], thscode=n, name="example", exchange=n[-2:], asset_type="a-share",
                           snapshot_date=day.isoformat(), available_at=ts.isoformat(), list_date="2001-01-01")
                      for n in names]).write_parquet(file)
    for offset in (-8, 1):
        inventory(offset)
        with pytest.raises(RefDataError):
            rs.listings_from_hithink(min_rows=2)
    inventory(names=("600519.SH", "600000.SH"))
    with pytest.raises(RefDataError):
        rs.listings_from_hithink(min_rows=2)
    assert not manifests(conn, C.LISTING_DATASET)
    inventory()
    assert rs.listings_from_hithink(min_rows=2).counts["listings"] == 3
    assert rs.listings_from_hithink(min_rows=2).counts["snapshots_unchanged"] == 1
    assert len(manifests(conn, C.LISTING_DATASET)) == 1 and not world.requests
    cov = manifests(conn, C.LISTING_DATASET)[0]["coverage_document"]
    assert lake.read_object(cov["inventory_sha256"]) == file.read_bytes()
    frame = rs.read_frame(C.LISTING_DATASET)
    assert set(frame["source"]) == {"hithink"} and frame["listed_on"].min() == date(2001, 1, 1)
    assert frame["available_at"].min() == svc.clock()
