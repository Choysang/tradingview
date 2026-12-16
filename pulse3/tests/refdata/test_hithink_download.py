"""Offline safety checks for both legs of a signed market download."""
from __future__ import annotations

import logging

import httpx
import pytest

from pulse.adapters.sources.hithink import HithinkAdapter, HithinkKeyError, read_key
from pulse.adapters.sources.http import RateLimitedClient, SourceBlocked, TransportFailure
from pulse.workers import hithink


def test_managed_key_rejects_missing_file_and_accepts_bom(tmp_path):
    file = tmp_path / "mock.key"
    with pytest.raises(HithinkKeyError, match="no_key_file"):
        read_key(file, env={"HITHINK_FINANCE_API_KEY": "local-fallback"})
    file.write_text("\nunit-test\n", encoding="utf-8-sig")
    assert read_key(file, env={}) == "unit-test"


def test_api_requires_https_before_sending_key():
    with pytest.raises(ValueError, match="HTTPS"):
        HithinkAdapter(api_key="unit-test", base="http://data.example")


def test_download_paces_every_request_and_keeps_signatures_private(caplog, monkeypatch):
    monkeypatch.delenv("PULSE_HOST_PACING_DIR", raising=False)
    caplog.set_level(logging.INFO, logger="httpx")
    now = [0.0]
    requests = []
    signature = "temporary-test-signature"

    def handle(req):
        requests.append((req.url.path, now[0]))
        if len(requests) == 1:
            return httpx.Response(200, json={"code": 0, "data": {
                "presigned_url": f"https://data.example/start?sig={signature}",
            }})
        assert "X-api-key" not in req.headers
        if len(requests) == 2:
            return httpx.Response(302, headers={"location": f"/data?sig={signature}"})
        assert req.url.params["sig"] == signature
        return httpx.Response(200, content=b"PAR1testPAR1")

    transport = httpx.MockTransport(handle)
    client = RateLimitedClient(transport=transport, clock=lambda: now[0], sleep=lambda delta: now.__setitem__(0, now[0] + delta))
    try:
        with HithinkAdapter(client, api_key="unit-test", dump_transport=transport) as adapter:
            downloaded = adapter.download_market_dump("daily-k")
        assert [stamp for _, stamp in requests] == [0.0, 1.0, 2.0]
        assert client.requests_made == 3
        assert downloaded.parquet_bytes == b"PAR1testPAR1"
        assert signature not in repr(downloaded)
        assert signature.encode() not in downloaded.sign_capture.body
        assert signature not in caplog.text
    finally:
        client.close()


@pytest.mark.parametrize("status", [403, 429, 456, 501])
def test_download_block_stops_all_further_requests(status):
    calls = []

    def handle(req):
        calls.append(req.url.path)
        if len(calls) == 1:
            return httpx.Response(200, json={"code": 0, "data": {"presigned_url": "https://data.example/dump"}})
        return httpx.Response(status)

    with HithinkAdapter(api_key="unit-test", transport=httpx.MockTransport(handle), min_interval_seconds=0) as adapter:
        with pytest.raises(SourceBlocked) as caught:
            adapter.download_market_dump("daily-k")
        assert caught.value.status == status
        with pytest.raises(SourceBlocked, match="circuit_open"):
            adapter.trading_days()
        assert len(calls) == 2


def test_dump_rejects_insecure_redirect_before_sending():
    calls = []

    def handle(req):
        calls.append(req.url.path)
        if len(calls) == 1:
            return httpx.Response(200, json={"code": 0, "data": {"presigned_url": "https://data.example/dump"}})
        return httpx.Response(302, headers={"location": "http://data.example/leak?sig=hidden"})

    with HithinkAdapter(api_key="unit-test", transport=httpx.MockTransport(handle), min_interval_seconds=0) as adapter:
        with pytest.raises(TransportFailure) as exc:
            adapter.download_market_dump("daily-k")
        assert "hidden" not in str(exc.value)
        assert len(calls) == 2


@pytest.mark.parametrize("value", ["nan", "inf"])
def test_worker_rejects_nonfinite_intervals(tmp_path, value):
    assert hithink.main(["--lake", str(tmp_path), "--min-interval", value, "status"]) == 1
