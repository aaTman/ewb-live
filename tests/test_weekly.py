"""Offline tests for the weekly cycle's failure handling and its run-status flag file."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

import ewb_live
from ewb_live import weekly


@pytest.fixture
def cycle(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict:
    """Run the weekly in tmp_path with every external step stubbed; returns call records."""
    monkeypatch.chdir(tmp_path)
    for k in (
        "EWB_LIVE_AR_JOBS",
        "EWB_LIVE_RUN_WEEK",
        "EWB_LIVE_RUN_ID",
        "EWB_LIVE_RUN_WINDOW_END",
    ):
        monkeypatch.setenv(k, "test")
    calls: dict = {"pipeline_rc": 0, "pipeline": 0, "store_error": None}

    def store() -> bool:
        if calls["store_error"]:
            raise RuntimeError(calls["store_error"])
        return True

    def pipeline_run(**_kw: object) -> int:
        calls["pipeline"] += 1
        return calls["pipeline_rc"]

    fake = types.SimpleNamespace(run=pipeline_run)
    monkeypatch.setitem(sys.modules, "ewb_live.pipeline", fake)
    monkeypatch.setattr(ewb_live, "pipeline", fake, raising=False)
    monkeypatch.setattr(weekly, "update_mlwp_icechunk", store)
    monkeypatch.setattr(
        weekly.subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=0)
    )
    calls["order"] = []
    calls["leak_at"] = None

    def leak_gate(stage: str) -> bool:
        calls["order"].append(f"gate:{stage}")
        return stage != calls["leak_at"]

    def store_finish(days: int) -> None:
        calls["order"].append("results_store")

    monkeypatch.setattr(weekly, "_leak_gate", leak_gate)
    monkeypatch.setattr(weekly, "_augment_meta", lambda week, now: None)
    monkeypatch.setattr(weekly, "snapshot", lambda week: tmp_path)
    monkeypatch.setattr(weekly, "results_store_finish", store_finish)
    calls["free_gb"] = 500
    monkeypatch.setattr(weekly, "free_bytes", lambda path: calls["free_gb"] * 10**9)
    return calls


def status() -> dict:
    return json.loads(Path(weekly.STATUS).read_text())


def test_clean_run_sets_complete_flag(cycle: dict) -> None:
    assert weekly.run() == 0
    s = status()
    assert s["status"] == "complete"
    assert s["complete"] is True
    assert s["exit_code"] == 0
    assert s["step"] == "done"
    assert s["finished"]


def test_store_failure_is_not_fatal(cycle: dict) -> None:
    """2026-11-30 and 12-07: one store crash skipped detection and publishing entirely."""
    cycle["store_error"] = "mlwp-icechunk update exited 1"
    assert weekly.run() == weekly.EXIT_DEGRADED
    assert cycle["pipeline"] == 1
    s = status()
    assert s["status"] == "degraded"
    assert s["complete"] is True
    assert any("mlwp_store" in d for d in s["degraded"])


def test_pipeline_failure_marks_run_failed(cycle: dict) -> None:
    cycle["pipeline_rc"] = 3
    assert weekly.run() == 3
    s = status()
    assert s["status"] == "failed"
    assert s["complete"] is False
    assert s["step"] == "pipeline"
    assert "pipeline" in s["error"]


def test_status_file_is_outside_the_served_tree() -> None:
    assert weekly.RESULTS not in Path(weekly.STATUS).parents


def test_results_store_publishes_only_after_a_clean_final_gate(cycle: dict) -> None:
    """A tagged store snapshot cannot be quarantined, so the gate must run first."""
    assert weekly.run() == 0
    assert cycle["order"][-2:] == ["gate:post-publish", "results_store"]


def test_results_store_is_not_published_when_the_final_gate_fails(cycle: dict) -> None:
    cycle["leak_at"] = "post-publish"
    assert weekly.run() == 1
    assert "results_store" not in cycle["order"]


def test_low_disk_stops_the_run_before_any_work(cycle: dict) -> None:
    """2026-12-21: the run scored for hours, then died on a full disk and published nothing."""
    cycle["free_gb"] = 20
    assert weekly.run() == 1
    assert cycle["pipeline"] == 0
    assert "20 GB free" in status()["error"]
