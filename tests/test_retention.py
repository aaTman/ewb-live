"""Offline tests for the cache retention job (SPEC §6 cache bounding)."""

from __future__ import annotations

import datetime as dt
import fcntl
import importlib.util
import json
import os
from collections import namedtuple
from pathlib import Path

import pytest

from ewb_live import retention
from ewb_live.scoring import truth_mirror

NOW = dt.datetime(2026, 12, 28, 6)
Usage = namedtuple("Usage", "total used free")


def entry(path: Path, idle_days: float = 30, size: int = 8192) -> Path:
    """Make a cache entry whose one file was last used ``idle_days`` before NOW."""
    path.mkdir(parents=True)
    f = path / "chunk"
    f.write_bytes(b"x" * size)
    stamp = (NOW - dt.timedelta(days=idle_days)).replace(tzinfo=dt.UTC).timestamp()
    os.utime(f, (stamp, stamp))
    return path


def subset(root: Path, init: str, **kw: float) -> Path:
    return entry(root / "subsets" / "aurora" / f"{init}Z", **kw)


def part(root: Path, init: str, **kw: float) -> Path:
    return entry(root / "fc_parts" / f"ifs_hres_{init}Z_abc_0x1x2x3_def.zarr", **kw)


def test_age_prune_covers_subsets_and_fc_parts(tmp_path: Path) -> None:
    old = [subset(tmp_path, "2026090100"), part(tmp_path, "2026090100")]
    new = [subset(tmp_path, "2026091000"), part(tmp_path, "2026091000")]
    retention.prune_old(tmp_path, keep_days=115, now=NOW)
    assert not any(p.exists() for p in old)
    assert all(p.exists() for p in new)


def test_age_prune_dry_run_keeps_everything(tmp_path: Path) -> None:
    old = [subset(tmp_path, "2026090100"), part(tmp_path, "2026090100")]
    removed = retention.prune_old(tmp_path, keep_days=115, now=NOW, dry_run=True)
    assert len(removed) == 2
    assert all(p.exists() for p in old)


def fake_disk(monkeypatch: pytest.MonkeyPatch, root: Path, capacity: int) -> None:
    """A disk of ``capacity`` bytes holding only the files under ``root``."""

    def usage(_path: object) -> Usage:
        used = sum(f.stat().st_size for f in root.rglob("*") if f.is_file())
        return Usage(capacity, used, capacity - used)

    monkeypatch.setattr(retention.shutil, "disk_usage", usage)


def test_floor_removes_least_recently_used_until_met(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    oldest = part(tmp_path, "2026120100", idle_days=20)
    middle = subset(tmp_path, "2026120100", idle_days=10)
    latest = subset(tmp_path, "2026120200", idle_days=5)
    fake_disk(monkeypatch, tmp_path, capacity=4 * 8192)  # 1 free; want 2
    removed = retention.enforce_floor(tmp_path, floor_bytes=2 * 8192, now=NOW)
    assert removed == [oldest]
    assert middle.exists() and latest.exists()


def test_floor_never_removes_recently_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    busy = subset(tmp_path, "2026120100", idle_days=1)
    fake_disk(monkeypatch, tmp_path, capacity=8192)
    assert retention.enforce_floor(tmp_path, floor_bytes=8192, now=NOW) == []
    assert busy.exists()


def make_mirror(root: Path, days: list[str]) -> Path:
    """Minimal mirror: one 2-D and one 3-D chunk per day, all marked complete."""
    store = root / "truth" / "era5.zarr"
    origin = dt.datetime.fromisoformat(days[0])
    for name, chunk in (("2m_temperature", "{i}.0.0"), ("specific_humidity", "{i}.0.0.0")):
        (store / name).mkdir(parents=True)
        (store / name / ".zarray").write_text("{}")
        for day in days:
            index = (dt.datetime.fromisoformat(day) - origin) // dt.timedelta(hours=6)
            (store / name / chunk.format(i=index)).write_bytes(b"x")
    (store / ".zattrs").write_text(json.dumps({"origin": days[0]}))
    manifest = {"complete": {f"{d[:13]}": ["2m_temperature"] for d in days}, "unavailable": {days[0]: ["q"]}}
    (store.parent / "era5_mirror_manifest.json").write_text(json.dumps(manifest))
    return store


def test_truth_trim_removes_manifest_entries_and_chunks(tmp_path: Path) -> None:
    store = make_mirror(tmp_path, ["2026-08-01T00", "2026-10-01T00"])
    assert retention.trim_truth(tmp_path, keep_days=115, now=NOW) == ["2026-08-01T00"]
    manifest = json.loads((store.parent / "era5_mirror_manifest.json").read_text())
    assert list(manifest["complete"]) == ["2026-10-01T00"]
    assert manifest["unavailable"] == {}
    assert sorted(p.name for p in (store / "2m_temperature").iterdir()) == [".zarray", "244.0.0"]
    assert sorted(p.name for p in (store / "specific_humidity").iterdir()) == [".zarray", "244.0.0.0"]


def test_truth_trim_skips_while_the_mirror_is_syncing(tmp_path: Path) -> None:
    store = make_mirror(tmp_path, ["2026-08-01T00"])
    with open(store.parent / truth_mirror.LOCK_NAME, "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert retention.trim_truth(tmp_path, keep_days=115, now=NOW) == []
    assert (store / "2m_temperature" / "0.0.0").exists()


def test_ensure_mirror_holds_the_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EWB_LIVE_CACHE", str(tmp_path))

    def locked(**_kw: object) -> dict:
        with open(tmp_path / "truth" / truth_mirror.LOCK_NAME, "a") as other, pytest.raises(BlockingIOError):
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return {"ran": True}

    monkeypatch.setattr(truth_mirror, "sync_mirror", locked)
    assert truth_mirror.ensure_mirror(end=NOW) == {"ran": True}


def test_freshness_check_alerts_on_low_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = importlib.util.spec_from_file_location("freshness_check", "ops/freshness_check.py")
    assert spec and spec.loader
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    logged: list[str] = []
    monkeypatch.setattr(check, "_log", logged.append)
    monkeypatch.setattr(check, "_active", lambda unit: False)
    monkeypatch.setattr(check.shutil, "disk_usage", lambda p: Usage(500e9, 450e9, 50e9))
    assert check.main([]) == 2
    assert "ALERT" in logged[0]
    monkeypatch.setattr(check.shutil, "disk_usage", lambda p: Usage(500e9, 300e9, 200e9))
    assert check.main([]) == 0


def test_dry_run_floor_counts_what_age_pruning_would_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    subset(tmp_path, "2020010100")
    kept = subset(tmp_path, "2099010100")
    fake_disk(monkeypatch, tmp_path, capacity=2 * 8192)  # full; one aged entry frees enough
    monkeypatch.setattr(retention, "FREE_FLOOR_BYTES", 8192)
    with caplog.at_level("INFO"):
        retention.run(tmp_path, dry_run=True)
    assert "1 old entries, 0 ERA5 times, 0 entries for free space" in caplog.text
    assert kept.exists()
