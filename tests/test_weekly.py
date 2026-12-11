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
    monkeypatch.setattr(weekly, "_leak_gate", lambda stage: True)
    monkeypatch.setattr(weekly, "_augment_meta", lambda week, now: None)
    monkeypatch.setattr(weekly, "snapshot", lambda week: tmp_path)
    monkeypatch.setattr(weekly, "_results_store_finish", lambda days: None)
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
