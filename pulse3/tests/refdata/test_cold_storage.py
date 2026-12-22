"""Storage control must never rewrite hot, redirected, mutable or unverified evidence."""
import hashlib
import os
import time
from pathlib import Path

import pytest

from pulse.adapters.lake import LakeStore
from pulse.workers import storage


class Provider:
    def __init__(self):
        self.compressed = False

    def size(self, path):
        return path.stat().st_size // (2 if self.compressed else 1)

    def compress(self, handle):
        self.compressed = True

    def external(self, path):
        return self.compressed


def test_cold_storage_checks_hash_path_age_and_identity(tmp_path):
    data = b"<p>quote</p>" * 2000
    ref = LakeStore(tmp_path).put_bytes(data, owner="test", kind="raw", suffix=".html")
    path = tmp_path / ref.rel_path
    row = (ref.sha256, ref.rel_path, ref.size)
    provider = Provider()
    cutoff = time.time() + 60
    assert storage.compact_one(tmp_path, row, cutoff - 3600, provider) is None
    assert storage.compact_one(tmp_path, (ref.sha256, "../" + ref.rel_path, ref.size), cutoff, provider) is None
    other = tmp_path / "other"
    os.link(path, other)
    assert storage.compact_one(tmp_path, row, cutoff, provider) is None
    other.unlink()
    assert not provider.compressed
    assert storage.compact_one(tmp_path, row, cutoff, provider) == ref.size // 2
    assert storage.compact_one(tmp_path, row, cutoff, provider) is None
    assert path.read_bytes() == data
    path.write_bytes(b"!" * ref.size)
    with pytest.raises(ValueError, match="pre-check"):
        storage.compact_one(tmp_path, row, cutoff, Provider())


def test_maintenance_inventory_and_new_data_never_compress(tmp_path, monkeypatch):
    lake = LakeStore(tmp_path)
    raw = lake.put_bytes(b"x" * 16384, owner="test", kind="raw", suffix=".json")
    state = tmp_path / "cold-storage.json"
    assert storage.maintain(tmp_path, apply=False, seconds=1, max_files=1)["scanned"] == 0
    assert not state.exists()
    monkeypatch.setattr(storage, "Wof", Provider)
    assert storage.maintain(tmp_path, apply=True, seconds=1, max_files=1)["compressed"] == 0
    assert state.exists() and lake.read_object(raw) == b"x" * 16384
    with pytest.raises(ValueError):
        storage.maintain(tmp_path, apply=True, seconds=0, max_files=1)


def test_limited_run_resumes_then_skips_completed_age_window(tmp_path, monkeypatch):
    lake = LakeStore(tmp_path, clock=lambda: time.time() - 3 * storage.DAY)
    for letter in (b"a", b"b"):
        lake.put_bytes(letter * 20000, owner="test", kind="raw", suffix=".html")
    monkeypatch.setattr(storage, "Wof", Provider)
    checked = []

    def compact(root, row, cutoff, provider):
        checked.append(row[0])
        return 500

    monkeypatch.setattr(storage, "compact_one", compact)
    first = storage.maintain(tmp_path, apply=True, seconds=5, max_files=1)
    second = storage.maintain(tmp_path, apply=True, seconds=5, max_files=4)
    assert first["cursor"] and not second["cursor"] and first["pending_cutoff"] == second["through"]
    assert len(set(checked)) == 2
    assert storage.maintain(tmp_path, apply=True, seconds=5, max_files=4)["scanned"] == 0


def test_newly_eligible_files_take_priority_during_a_long_sweep(tmp_path, monkeypatch):
    now = time.time()
    clock = [now - 5 * storage.DAY]
    lake = LakeStore(tmp_path, clock=lambda: clock[0])
    for letter in (b"a", b"b"):
        lake.put_bytes(letter * 20000, owner="test", kind="raw", suffix=".html")
    clock[0] = now - storage.DAY / 2
    fresh = lake.put_bytes(b"c" * 20000, owner="test", kind="raw", suffix=".html")
    seen = []
    monkeypatch.setattr(storage, "Wof", Provider)
    monkeypatch.setattr(storage, "compact_one", lambda _, row, *args: seen.append(row[0]) or 250)
    storage.maintain(tmp_path, apply=True, seconds=5, max_files=1)
    assert fresh.sha256 not in seen
    monkeypatch.setattr(storage.time, "time", lambda: now + storage.DAY)
    result = storage.maintain(tmp_path, apply=True, seconds=5, max_files=5)
    assert seen[1] == fresh.sha256 and len(set(seen)) == 3
    assert result["saved_bytes"] == 500 and result["cursor"] == 0
    assert storage.maintain(tmp_path, apply=True, seconds=5, max_files=1)["scanned"] == 0


@pytest.mark.skipif(os.name != "nt", reason="Windows Overlay Filter API")
def test_real_wof_round_trip_on_disposable_raw_object(tmp_path: Path):
    payload = b"<p>immutable test data for storage</p>" * 2000
    lake = LakeStore(tmp_path)
    ref = lake.put_bytes(payload, owner="test", kind="raw", suffix=".html")
    row = (hashlib.sha256(payload).hexdigest(), ref.rel_path, len(payload))
    size = storage.compact_one(tmp_path, row, time.time() + 60, storage.Wof())
    assert size and size > 0 and lake.read_object(ref) == payload
    assert storage.Wof().external(tmp_path / ref.rel_path)
    assert storage.compact_one(tmp_path, row, time.time() + 60, storage.Wof()) is None


@pytest.mark.skipif(os.name != "nt", reason="Windows Overlay Filter API")
def test_wof_counts_only_incremental_savings_on_ntfs_compressed_files(tmp_path: Path):
    import subprocess

    payload = b"".join(b"<td>quote</td>" + hashlib.sha256(str(i).encode()).hexdigest().encode()
                       for i in range(640))
    lake = LakeStore(tmp_path)
    ref = lake.put_bytes(payload, owner="test", kind="raw", suffix=".html")
    path = tmp_path / ref.rel_path
    subprocess.run(["compact.exe", "/c", "/q", str(path)], check=True, capture_output=True)
    provider = storage.Wof()
    before = provider.size(path)
    assert path.stat().st_file_attributes & 0x800 and not provider.external(path)
    row = (ref.sha256, ref.rel_path, ref.size)
    delta = storage.compact_one(tmp_path, row, time.time() + 60, provider)
    assert delta == before - provider.size(path) and lake.read_object(ref) == payload
    assert provider.external(path) and storage.compact_one(tmp_path, row, time.time() + 60, provider) is None
