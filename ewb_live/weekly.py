"""EWB Live weekly refresh cycle (SPEC section 5).

    python -m ewb_live.weekly [--days 90] [--jobs 2]

Order: (1) mlwp_icechunk update + source refresh hook, (2) new extreme-event
search over the rolling 90-day window, (3) EWB eval for new/changed events and
newly available forecasts (pipeline.run is incremental), (4) atomic rewrite of
data/results/*.json, (5) snapshot to data/results/history/<YYYY-WW>/.

meta.json gains cycle/week/next_update. Logs to logs/weekly-<date>.log, exits
non-zero on failure (2 = published with a degraded step, e.g. the store update),
safe to re-run. Progress and the final outcome go to ``STATUS``
(data/weekly_status.json): ``complete`` is true once the week is published.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import shutil
import importlib.util
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger("ewb_live.weekly")

RESULTS = Path("data/results")
HISTORY = RESULTS / "history"
LOGS = Path("logs")
#: a full run writes tens of GB; refuse to start with less
MIN_FREE_BYTES = 60 * 10**9
#: run-status flag file for monitors; outside the served tree (data/results is public)
STATUS = Path(os.environ.get("EWB_LIVE_WEEKLY_STATUS", "data/weekly_status.json"))
#: exit code of a run that published but had a degraded step (e.g. the store update)
EXIT_DEGRADED = 2


def _iso_week(now: dt.datetime) -> str:
    y, w, _ = now.isocalendar()
    return f"{y}-W{w:02d}"


def _next_update(now: dt.datetime) -> dt.datetime:
    """Next Monday 07:00 UTC strictly after now (ops timer schedule)."""
    days_ahead = (0 - now.weekday()) % 7
    candidate = (now + dt.timedelta(days=days_ahead)).replace(
        hour=7, minute=0, second=0, microsecond=0
    )
    if candidate <= now:
        candidate += dt.timedelta(days=7)
    return candidate


def now_iso() -> str:
    """Current UTC time as an ISO string to the second (status-file stamps)."""
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def write_status(doc: dict, **fields: object) -> dict:
    """Merge ``fields`` into the run-status ``doc`` and write ``STATUS`` atomically.

    ``doc["status"]`` is running | complete | degraded | failed; ``doc["complete"]``
    is true only once the week is published. Never raises: a status write must not
    stop the run.
    """
    doc.update(fields, updated=now_iso())
    try:
        STATUS.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATUS.with_name(STATUS.name + ".tmp")
        tmp.write_text(json.dumps(doc, indent=1))
        os.replace(tmp, STATUS)
    except OSError as exc:
        logger.warning("weekly status write failed: %s", exc)
    return doc


# ------------------------------------------------------------- step 0 -------

def free_bytes(path: Path) -> int:
    """Free space on the disk that holds ``path``."""
    return shutil.disk_usage(path).free


def preflight() -> None:
    """Clean the caches, then fail early when the disk cannot hold a run."""
    try:
        from ewb_live import retention

        retention.run(Path(os.environ.get("EWB_LIVE_CACHE", "data/cache")))
    except Exception as exc:  # noqa: BLE001 (the space check below still decides)
        logger.warning("cache retention failed: %s", exc)
    free = free_bytes(Path("."))
    if free < MIN_FREE_BYTES:
        raise RuntimeError(f"only {free // 10**9} GB free; the weekly needs {MIN_FREE_BYTES // 10**9} GB")


# ------------------------------------------------------------- step 1 -------

def update_mlwp_icechunk(timeout: int = 3 * 3600) -> bool:
    """Run the CIRA MLWP Icechunk store update; skip cleanly if unavailable.

    Preferred path is the in-repo store module `ewb_live.stores.mlwp_icechunk`
    (virtual Icechunk store over s3://noaa-oar-mlwp-data, FULL archive, updated
    daily by ewb-live-store.timer at 05:30 UTC). This weekly call is a harmless
    catch-up: `update` appends only inits missing since the last commit and is
    flock-guarded, so while the daily update runs it exits 0 having done nothing.
    Falls back to a `mlwp-icechunk` executable or a top-level `mlwp_icechunk`
    module for older installs.

    Returns True if an update ran successfully, False if skipped. Raises
    RuntimeError on a failed update; ``run_cycle`` catches it, records
    ``mlwp_store`` in the status file's ``degraded`` list and goes on with the
    last committed store snapshot, so the run publishes and exits 2
    (``EXIT_DEGRADED``) instead of 0.
    """
    try:
        import ewb_live.stores.mlwp_icechunk  # noqa: F401

        cmd = [sys.executable, "-m", "ewb_live.stores.mlwp_icechunk", "update"]
    except ImportError:
        exe = shutil.which("mlwp-icechunk")
        if exe is None:
            try:
                # pyrefly: ignore[missing-import]  (optional legacy install, guarded)
                import mlwp_icechunk  # noqa: F401

                exe = None  # module present, no CLI: use -m
            except ImportError:
                logger.warning("mlwp_icechunk not installed; skipping source update step")
                return False
        cmd = [exe, "update"] if exe else [sys.executable, "-m", "mlwp_icechunk", "update"]
    logger.info("running: %s", " ".join(cmd))
    proc = subprocess.run(cmd, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"mlwp-icechunk update exited {proc.returncode}")
    return True


# ------------------------------------------------------------- step 5 -------

def snapshot(week: str) -> Path:
    """Copy the current results dir into history/<week>/ (atomic-ish)."""
    dest = HISTORY / week
    dest.mkdir(parents=True, exist_ok=True)
    for f in RESULTS.iterdir():
        if f.is_file():
            tmp = dest / (f.name + f".tmp.{os.getpid()}")  # pid suffix: sweep-visible
            shutil.copy2(f, tmp)
            os.replace(tmp, dest / f.name)
    logger.info("snapshot written to %s", dest)
    return dest


def _augment_meta(week: str, now: dt.datetime) -> None:
    path = RESULTS / "meta.json"
    meta = json.loads(path.read_text()) if path.exists() else {}
    meta["cycle"] = "weekly"
    meta["week"] = week
    meta["next_update"] = _next_update(now).isoformat()
    tmp = path.with_suffix(f".json.tmp.{os.getpid()}")  # pid suffix: sweep-visible
    tmp.write_text(json.dumps(meta, indent=1))
    os.replace(tmp, path)


# ---------------------------------------------------------------- main ------

def _leak_gate(stage: str) -> bool:
    """Run the public-scrub gate; on a hit, quarantine every flagged file
    under data/results out of the served tree so the failure removes the
    leak (not just logs it). Returns True when CLEAN."""
    gate = subprocess.run(
        ["bash", str(Path(__file__).resolve().parents[1] / "scripts" / "public_scrub_check.sh")],
        capture_output=True, text=True,
    )
    if gate.returncode == 0:
        logger.info("public_scrub_check: CLEAN (%s)", stage)
        return True
    logger.error("public_scrub_check FAILED at %s:\n%s", stage,
                 (gate.stdout + gate.stderr)[-4000:])
    # quarantine must land OUTSIDE data/results: the gate rescans that tree
    # every run and install.sh gates deploys on it, so an in-tree rename would
    # poison all future weeklies/redeploys (ponytail 2026-11-08, my bug)
    qdir = RESULTS.parent / "quarantine"
    qdir.mkdir(exist_ok=True)
    moved = []
    for ln in (gate.stdout + gate.stderr).splitlines():
        head, sep, rest = ln.partition(":")
        if not sep or not rest.split(":", 1)[0].isdigit():
            continue  # not a grep "path:line:content" hit line
        f = Path(head)
        try:
            f = f.resolve()
        except OSError:
            continue
        if f.is_file() and RESULTS.resolve() in f.parents:
            # stamp the name: two runs leaking the same filename must not
            # overwrite each other's evidence (ponytail 2026-11-08); flatten
            # the RELATIVE path too: one run flagging four meta.json's (live
            # + history + minis) otherwise collapses to one survivor
            stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ_")
            rel = str(f.relative_to(RESULTS)).replace("/", "__")
            f = f.rename(qdir / (stamp + rel))
            moved.append(str(f))
    logger.error("QUARANTINED %d leaked file(s): %s", len(moved), moved)
    return False


def run(days: int = 90, jobs: int = 2, models: list[str] | None = None) -> int:
    os.environ.setdefault("EWB_LIVE_AR_JOBS", "1")
    now = dt.datetime.now(dt.UTC)
    week = _iso_week(now)
    LOGS.mkdir(parents=True, exist_ok=True)
    log_path = LOGS / f"weekly-{now:%Y-%m-%d}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stderr),
            logging.FileHandler(log_path),
        ],
    )
    logging.getLogger("extremeweatherbench").setLevel(logging.WARNING)
    logger.info("=== weekly run start week=%s (UTC %s) ===", week, now.isoformat())
    # one run identity for the pipeline's per-event commits AND this weekly's publish step
    os.environ.setdefault("EWB_LIVE_RUN_WEEK", week)
    os.environ.setdefault("EWB_LIVE_RUN_ID", f"{week}-{now:%Y%m%dT%H%M%SZ}")
    os.environ.setdefault("EWB_LIVE_RUN_WINDOW_END", str(now.date()))   # a 14 h run crosses midnight

    status = {"week": week, "run_id": os.environ["EWB_LIVE_RUN_ID"], "pid": os.getpid(),
              "started": now.isoformat(), "log": str(log_path), "status": "running",
              "complete": False, "step": "start", "degraded": [], "error": None,
              "exit_code": None, "finished": None}
    write_status(status)
    try:
        write_status(status, step="preflight")
        preflight()
        rc = run_cycle(status, week, now, days, jobs, models)
    except Exception as exc:  # noqa: BLE001 (SPEC: non-zero exit on failure)
        logger.exception("weekly run failed")
        status["error"] = f"{type(exc).__name__}: {exc}"
        rc = 1
    if rc == 0 and status["degraded"]:
        rc = EXIT_DEGRADED
    published = rc in (0, EXIT_DEGRADED)
    final = {"status": "complete" if rc == 0 else "degraded" if published else "failed",
             "complete": published, "exit_code": rc, "finished": now_iso()}
    write_status(status, **final, **({"step": "done"} if published else {}))
    if published:
        logger.info("=== weekly run complete (log: %s)%s ===", log_path,
                    f" degraded: {status['degraded']}" if status["degraded"] else "")
    return rc


def run_cycle(status: dict, week: str, now: dt.datetime, days: int, jobs: int,
              models: list[str] | None) -> int:
    """Steps 1-7 of the weekly cycle. Returns the exit code; ``status`` records progress."""
    # 1. forecast source update (skips cleanly when mlwp_icechunk absent). Not fatal:
    # detection needs no forecasts and scoring reads the last committed snapshot, so a
    # store crash must not skip the week (2026-11-30 and 12-07 published nothing).
    write_status(status, step="store")
    try:
        update_mlwp_icechunk()
    except Exception as exc:  # noqa: BLE001 (recorded, and the run ends EXIT_DEGRADED)
        logger.error("mlwp store update failed; continuing on the last committed snapshot: %s", exc)
        status["degraded"].append(f"mlwp_store: {exc}")

    write_status(status, step="pardig")
    # 1b. PARDIG-NRT daily flood cache (owner 2026-11-19: the flood lane's
    # rain source, EWB_FLOOD_SOURCE=pardig default). Streaming anonymous
    # fetch, incremental (only days not already cached); non-fatal: the
    # flood lane treats uncached days as absent, and IMERG remains the
    # selectable fallback (EWB_FLOOD_SOURCE=imerg).
    if importlib.util.find_spec("ewb_live.sources.pardig") is None:
        logger.info("ewb_live.sources.pardig not present; skipping PARDIG build step")
    else:
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "ewb_live.sources.pardig", "--days", "96"],
                check=False, timeout=2 * 3600)
            logger.info("ewb_live.sources.pardig exited %d", proc.returncode)
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("PARDIG build step failed (non-fatal): %s", exc)

    # 2-4. detect + incremental eval + atomic results write
    write_status(status, step="pipeline")
    from ewb_live import pipeline

    rc = pipeline.run(days=days, models=models, jobs=jobs)
    if rc != 0:
        logger.error("pipeline.run exited %d", rc)
        status["error"] = f"pipeline.run exited {rc}"
        return rc

    # 4b. public leak gate (owner rule 2026-11-08) BEFORE meta-augment /
    # history snapshot / viz: on a hit, quarantine flagged files out of
    # the served tree so the gate failure actually removes the leak
    # (ponytail 2026-11-08: a post-publish-only check left leaked files
    # served AND copied into history/)
    write_status(status, step="leak_gate")
    if not _leak_gate("post-scoring"):
        status["error"] = "public leak gate failed (post-scoring)"
        return 1

    # 5. meta cycle fields + history snapshot
    write_status(status, step="snapshot")
    _augment_meta(week, now)
    snapshot(week)
    write_status(status, step="viz")

    # 6. dashboard per-event viz assets (design team; non-fatal:
    # a viz failure must not fail the weekly cycle). Cold-cache build
    # is network-heavy (~30-60 min), warm runs take minutes; idempotent,
    # skips events whose asset is at the current schema AND still matches
    # the event's window/box (the ongoing-event rebuild, review #1). A
    # soft time budget (margin under the step timeout) stops starting new
    # event builds so the global steps still run this pass; the skipped
    # ids are logged and ewb-live-viz.service (started when this unit
    # succeeds, and daily) builds them after the publish (round-4). The
    # margin must outlast one in-flight build (longest logged: 1,042 s).
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "ewb_live.viz", "--all",
             "--time-budget-s", "3900"],
            timeout=5400,
        )
        logger.info("ewb_live.viz --all exited %d", proc.returncode)
    except Exception as exc:  # noqa: BLE001 (viz is best-effort)
        logger.warning("ewb_live.viz step failed (non-fatal): %s", exc)

    # 6b. global raw-exceedance frames (design's raw map, briefs/
    # raw_exceedance_map.md): per-6h heat/freeze/AR bitmasks under
    # data/results/raw_exceedance/, incremental (only new frames).
    # Non-fatal like viz; skipped until design lands the builder.
    if importlib.util.find_spec("ewb_live.viz.exceedance") is None:
        logger.info("ewb_live.viz.exceedance not present; skipping raw-exceedance step")
    else:
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "ewb_live.viz.exceedance"],
                timeout=5400,
            )
            logger.info("ewb_live.viz.exceedance exited %d", proc.returncode)
        except Exception as exc:  # noqa: BLE001 (best-effort like viz)
            logger.warning("ewb_live.viz.exceedance step failed (non-fatal): %s", exc)

    # 6b2. flood lane daily raw-map frames (defect F0, ne-fix-flood): the
    # union-rule exceedance footprint per UTC day (flood_<YYYYMMDD>.cls)
    # + the additive 'flood' key in the exceedance index. It MUST follow
    # step 6b (it merges into that index). Non-fatal like the steps above.
    if importlib.util.find_spec("ewb_live.viz.flood_frames") is None:
        logger.info("ewb_live.viz.flood_frames not present; skipping flood-frames step")
    else:
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "ewb_live.viz.flood_frames"],
                timeout=3600,
            )
            logger.info("ewb_live.viz.flood_frames exited %d", proc.returncode)
        except Exception as exc:  # noqa: BLE001 (best-effort like viz)
            logger.warning("ewb_live.viz.flood_frames step failed (non-fatal): %s", exc)

    # 6c. regional scorecard refresh (regions lane): pipeline.run wrote
    # scorecard_by_region.json BEFORE viz assets existed for newly detected
    # events, so those fell back to the bbox-centroid rule. Re-run the regen
    # now that viz (step 6) published the footprint masks, so the published
    # numbers are footprint-based in the same cycle. Non-fatal: the file
    # written in step 3 is already a valid (centroid-fallback) breakdown.
    try:
        proc = subprocess.run(
            [sys.executable, "scripts/build_region_scores.py", "data/results"],
            timeout=1800,
        )
        logger.info("build_region_scores exited %d", proc.returncode)
    except Exception as exc:  # noqa: BLE001 (best-effort like viz)
        logger.warning("region scorecard refresh failed (non-fatal): %s", exc)

    # 6d. tropical-cyclone wind field (briefs-new-events/tc_map.md): the ERA5
    # 10 m wind envelopes the dashboard's TC layer shades under each storm's
    # track, in data/results/tc_wind.json. The track LINES need no asset: the
    # layer reads the best-track fixes the TC lane already publishes on each
    # event (ev.track.fixes). The field stops with the storm: only the 6-hourly
    # steps inside the event's own life window are read, so a dead storm has no
    # cells at all (see ewb_live/viz/tc_wind.py's dissipation rule).
    # Non-fatal like viz; the layer hides itself when the asset is absent.
    if importlib.util.find_spec("ewb_live.viz.tc_wind") is None:
        logger.info("ewb_live.viz.tc_wind not present; skipping TC wind step")
    else:
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "ewb_live.viz.tc_wind"],
                timeout=3600,
            )
            logger.info("ewb_live.viz.tc_wind exited %d", proc.returncode)
        except Exception as exc:  # noqa: BLE001 (best-effort like viz)
            logger.warning("TC wind step failed (non-fatal): %s", exc)

    # 7. final public leak gate (re-check after meta/viz writes)
    write_status(status, step="final_gate")
    if not _leak_gate("post-publish"):
        status["error"] = "public leak gate failed (post-publish)"
        return 1
    logger.info("public_scrub_check: CLEAN (post-publish)")

    # 8. results store (SPEC §6 phase 2, dual-write): attach viz + run docs to the
    # events the pipeline committed, then tag the week and move `main`. Only after a
    # clean final gate: the gate can quarantine a file, but not a tagged snapshot.
    # Non-fatal: the files above stay the source of truth until the server switches over.
    write_status(status, step="results_store")
    results_store_finish(days)
    return 0



def results_store_finish(days: int) -> None:
    """Attach per-event viz + docs to the run branch, publish it, log a parity report.

    Never raises: the dual-write must never fail the weekly.
    """
    try:
        from ewb_live.results_sink import ResultsSink
        from ewb_live.tools import results_parity

        end = dt.date.fromisoformat(os.environ.get("EWB_LIVE_RUN_WINDOW_END", str(dt.date.today())))
        sink = ResultsSink.open(end - dt.timedelta(days=days), end)
        if sink is None:
            return
        ids = [e["id"] for e in json.loads((RESULTS / "events_selected.json").read_text())]
        logger.info("results store attach: %s", sink.attach_files(RESULTS, ids))
        pub = sink.publish()
        if pub:
            rep = results_parity.compare(RESULTS, sink.repo, "main")
            logger.info("results store parity vs files: %s (store %.1f MB)",
                        "OK" if rep["ok"] else f"MISMATCH {json.dumps(rep['problems'][:5])}",
                        pub.get("bytes", 0) / 1e6)
    except Exception as exc:  # noqa: BLE001 (dual-write must never fail the weekly)
        logger.warning("results store finish failed (non-fatal): %s", exc)


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="ewb_live.weekly")
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--models", type=str, default=None, help="comma-separated model ids")
    return ap


def main(argv: list[str] | None = None) -> int:
    from ewb_live._guard import require_ewb_host  # CLI-only guard (see _guard.py)

    require_ewb_host()
    args = _build_parser().parse_args(argv)
    return run(days=args.days, jobs=args.jobs,
               models=args.models.split(",") if args.models else None)


if __name__ == "__main__":
    raise SystemExit(main())
