"""Daily cache cleanup (SPEC §6 cache bounding, approved by the owner 2026-12-28).

    python -m ewb_live.retention [--cache data/cache] [--dry-run]

Three steps, all on data that can be fetched again from public sources:

1. Remove ``subsets`` and ``fc_parts`` entries with an init older than ``KEEP_DAYS``.
2. Drop ERA5 mirror points older than ``KEEP_DAYS``.
3. While free space is under ``FREE_FLOOR_BYTES``, remove the ``subsets`` and
   ``fc_parts`` entries that were used longest ago.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import logging
import os
import shutil
from pathlib import Path

from ewb_live.scoring import truth_mirror
from ewb_live.sources.cache import MAX_AGE_DAYS as KEEP_DAYS
from ewb_live.tools.cache_retention import entry_date, tree_bytes

logger = logging.getLogger(__name__)

FREE_FLOOR_BYTES = 100 * 10**9
#: entries used more recently than this may belong to a running job
MIN_IDLE = dt.timedelta(hours=48)


def cache_entries(cache_root: Path) -> list[Path]:
    """Every removable forecast entry: ``subsets/<model>/<init>Z`` and ``fc_parts/<name>``."""
    found = [*cache_root.glob("subsets/*/*"), *cache_root.glob("fc_parts/*")]
    return [p for p in found if p.is_dir() and not p.is_symlink()]


def prune_old(cache_root: Path, keep_days: int, now: dt.datetime, dry_run: bool = False) -> list[Path]:
    """Remove entries whose init time (from the name) is more than ``keep_days`` old."""
    keep_from = now.date() - dt.timedelta(days=keep_days)
    old = [p for p in cache_entries(cache_root) if (d := entry_date("fc_parts", p.name)) and d < keep_from]
    if not dry_run:
        for path in old:
            shutil.rmtree(path, ignore_errors=True)
    return old


def last_used(path: Path) -> dt.datetime:
    """Latest read or write of any file in an entry, as naive UTC."""
    stats = [os.lstat(os.path.join(base, name)) for base, _, names in os.walk(path) for name in names]
    stamp = max((max(s.st_atime, s.st_mtime) for s in stats), default=path.stat().st_mtime)
    return dt.datetime.fromtimestamp(stamp, dt.UTC).replace(tzinfo=None)


def enforce_floor(
    cache_root: Path, floor_bytes: int, now: dt.datetime, dry_run: bool = False, going: frozenset[Path] = frozenset()
) -> list[Path]:
    """Remove the least recently used entries until ``floor_bytes`` are free.

    ``going`` names entries a dry run has already counted as removed.
    """
    short = floor_bytes - shutil.disk_usage(cache_root).free - sum(tree_bytes(p) for p in going if p.exists())
    if short <= 0:
        return []
    left = (p for p in cache_entries(cache_root) if p not in going)
    idle = sorted((used, p) for p in left if (used := last_used(p)) < now - MIN_IDLE)
    removed: list[Path] = []
    for _, path in idle:
        if short <= 0:
            break
        short -= tree_bytes(path)
        if not dry_run:
            shutil.rmtree(path, ignore_errors=True)
        removed.append(path)
    if short > 0:
        logger.warning("still %.1f GB under the free-space floor; nothing else is idle", short / 1e9)
    return removed


def trim_truth(cache_root: Path, keep_days: int, now: dt.datetime, dry_run: bool = False) -> list[str]:
    """Drop ERA5 mirror points older than ``keep_days``; return their times.

    The time axis and origin stay, so later indices do not move. A missing chunk
    reads back as 0.0, so the manifest forgets a point before its file goes. Skips
    when a mirror sync holds the lock, because the sync rewrites the manifest.
    """
    store = cache_root / "truth" / "era5.zarr"
    manifest_path = store.parent / "era5_mirror_manifest.json"
    if not manifest_path.exists():
        return []
    with open(store.parent / truth_mirror.LOCK_NAME, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.info("truth mirror is syncing; not trimmed this time")
            return []
        manifest = json.loads(manifest_path.read_text())
        keep_from = (now - dt.timedelta(days=keep_days)).strftime("%Y-%m-%dT%H")
        keys = set(manifest.get("complete", {})) | set(manifest.get("unavailable", {}))
        old = sorted(k for k in keys if k < keep_from)
        if dry_run or not old:
            return old
        for section in ("complete", "unavailable"):
            for key in old:
                manifest.get(section, {}).pop(key, None)
        tmp = manifest_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(manifest))
        tmp.replace(manifest_path)
        origin = dt.datetime.fromisoformat(json.loads((store / ".zattrs").read_text())["origin"])
        indices = {str((dt.datetime.fromisoformat(k) - origin) // dt.timedelta(hours=6)) for k in old}
        for variable in truth_mirror.MIRROR_VARS:
            if not (store / variable).is_dir():
                continue
            for chunk in (store / variable).iterdir():
                if chunk.name.split(".")[0] in indices:
                    chunk.unlink()
    return old


def run(cache_root: Path, dry_run: bool = False) -> dict[str, int]:
    """Apply all three steps; log and return how much each removed."""
    if not cache_root.is_dir():
        return {}
    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    aged = prune_old(cache_root, KEEP_DAYS, now, dry_run)
    times = trim_truth(cache_root, KEEP_DAYS, now, dry_run)
    crowded = enforce_floor(cache_root, FREE_FLOOR_BYTES, now, dry_run, frozenset(aged))
    logger.info(
        "cache retention%s: %d old entries, %d ERA5 times, %d entries for free space, %.0f GB free",
        " (dry run)" if dry_run else "",
        len(aged),
        len(times),
        len(crowded),
        shutil.disk_usage(cache_root).free / 1e9,
    )
    return {"old": len(aged), "era5_times": len(times), "crowded": len(crowded)}


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point used by ``ewb-live-retention.service``."""
    from ewb_live._guard import require_ewb_host

    require_ewb_host()
    ap = argparse.ArgumentParser(prog="ewb_live.retention")
    ap.add_argument("--cache", type=Path, default=Path(os.environ.get("EWB_LIVE_CACHE", "data/cache")))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    run(args.cache, args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
