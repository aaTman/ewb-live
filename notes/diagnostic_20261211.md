# Diagnostic: stale dashboard and event capture vs SPEC (2026-12-11)

## Summary (for human review)

The dashboard stopped updating because the weekly run has failed since 2026-11-30.
A change in the CIRA source files (zlib level 1, was 4) crashed the daily store update, and the weekly run stopped at that step.
The fix in branch `fix/weekly-unblock` accepts the new files and keeps the weekly run going if the store update fails.
The published events pass the SPEC tracker and overlap rules, but the data is 17 days old and several smaller issues remain (listed per event type below).
Open risks: the ERA5-only lanes always miss the last ~7 days, and six items need an owner decision.

Legend: `[verified] ✅` = a tool or test checked it (the check is named). `[unverified] ⚠️` = nobody checked it yet.

## 1. Why the dashboard does not update

| # | Finding | Flag |
|---|---------|------|
| D1 | The daily store update (`ewb-live-store.service`) failed on every run from 2026-11-29 to 2026-12-11. The error is `NotImplementedError: ... cannot concatenate arrays which were stored using different codecs` (zlib level 1 vs 4). | [verified] ✅ `journalctl -u ewb-live-store`, `logs/store.log` |
| D2 | CIRA writes new files with zlib level 1 from about 2026-11-29 (all 8 models). CIRA also re-uploaded old inits at level 1 (for example AURO_v100_GFS 2025-01-01, PANG_v100_GFS 2021-12-04, GRAP_v100_GFS 2024-08-26). | [verified] ✅ read-only probe on the box (`virtual_init` on sampled files, 2026-12-11) |
| D3 | A re-uploaded old init is an "interior gap", so the planner switches that model to `rewrite` and re-reads its whole archive (30,216 files). That batch mixes level 4 and level 1, and the combine step fails. One model's failure stopped the commit for all models. | [verified] ✅ `store.log` file counts, `mlwp_icechunk.sync` code |
| D4 | The weekly run treats a store failure as fatal. W49 (2026-11-30) and W50 (2026-12-07) stopped after 10–17 minutes and published nothing. The last publish is W48: 2026-11-24 22:23 UTC, window 2026-08-26 to 2026-11-24. | [verified] ✅ `logs/weekly-2026-11-30.log`, `logs/weekly-2026-12-07.log`, `meta.json` |
| D5 | Store maintenance fails on every run with "Too many open files" (since at least 2026-11-24). It does not stop the update, but old snapshots are not expired. | [verified] ✅ `data/icechunk/store_metrics.jsonl` |
| D6 | The box runs develop `6ae5729` (PRs #33–#36). `DEPLOYED_FROM` has no entry after 2026-11-24 for that deploy. | [verified] ✅ git blob hashes of 229 files on the box vs `origin/develop` |

## 2. Fixes in `fix/weekly-unblock`

| Change | Test | Flag |
|--------|------|------|
| `harmonize_codecs()`: when files differ only in a zlib/gzip `level`, all refs declare one pipeline (the stored group's on append, else the first file's). Zlib decoding ignores the level. Other codec changes still raise. | `tests/test_mlwp_icechunk.py` (6 new tests, incl. an offline `sync` with a level-1 re-upload and a level-1 append) | [verified] ✅ pytest |
| An era that cannot be combined is refused; the other models still commit. Nothing is written before the refusal. | `test_sync_isolates_a_model_whose_era_cannot_combine` | [verified] ✅ pytest |
| Weekly: a store failure is logged and recorded; the run continues on the last committed snapshot and exits 2 (`EXIT_DEGRADED`). | `tests/test_weekly.py` | [verified] ✅ pytest |
| Weekly: `data/weekly_status.json` holds `status` (running, complete, degraded, failed), `complete` (true only after publish), `step`, `pid`, `error`. | `tests/test_weekly.py` | [verified] ✅ pytest |
| `LimitNOFILE=65536` on the store and weekly units. | maintenance on the store copy (section 5) | [verified] ✅ |
| Real-data check: the fixed update against a copy of the live store. | section 5 | [verified] ✅ |

Full offline suite on the branch: 935 passed, 3 skipped. [verified] ✅ `pytest -m "not network and not e2e"`

## 3. Event capture vs SPEC, per event type

Source: the live `events_selected.json` / `events.json` / `meta.json` (W48 publish, copied 2026-12-11).
Checker scripts: `workspaces/ewb-live/weekly-monitor-20261211/check_{temp,overlap,lanes}.py`.

### Cross-cutting

- **C1. Stale window.** No event of any type is newer than 2026-11-24. This is D1–D4. Fixed by the branch plus a new weekly run. [verified] ✅ `meta.json`
- **C2. ERA5 lag for detection.** Heat, freeze, cold snap, AR and midlatitude-cyclone detection stops at the ARCO cutoff (2026-11-17 for W48, about 7 days before the run). SPEC §2 says to fall back to IFS HRES 0-h analysis when ERA5 is too late. The code uses that fallback only for scoring truth, not for detection (`events/__init__.py` clamps `det_end` to the cutoff). [verified] ✅ code read. **Owner decision:** keep the clamp (one climatology, no IFS-vs-ERA5 bias) or detect the last days on IFS analysis.
- **C3. No-overlap rule.** 0 same-type overlaps; 5 cross-type overlaps, all below the 0.5 containment floor. [verified] ✅ `check_overlap.py`

### Heat wave (15 published of 155 found)

- Rules pass: `start <= qualified < end`, 3–45 days, `core_clock=qualified`, `merge_survivor=largest_close`, one tracker-param set. [verified] ✅ `check_temp.py`
- `fill` is null on 2 events (`81730114c2c6`, `c15f6bbe6213`). Known cause: `land_mask` raises during the scan (`temperature.py`). [verified] ✅ checker; cause [unverified] ⚠️
- 1 event has fill < 0.6 (`e03286f74e8f`, 0.547). [verified] ✅
- The US heat wave of Sep 16–22 (`86f0f5d4a29a`) is still not published, although PR #27 was expected to bring it back. [verified] ✅ id absent from `events_selected.json`. The id may have changed when the window moved. [unverified] ⚠️
- All events report `mask_source: era5_arco`. SPEC says detection reads the published raw-exceedance frames when they cover the window. [unverified] ⚠️ whether the frames covered the window.
- **Plan:** (1) fix the null-fill path (small code fix + test). (2) After the new run, look for the Sep 16–22 spell in `events.json` and `curation.json` (it stays inside the new window). (3) Check why the frame mask source was not used. (4) Owner decision: a fill gate at publish time.

### Freeze (12 of 13)

- Rules pass, including `<= 0 degC` (no positive `peak_value` or `min_temp_c`). [verified] ✅ `check_temp.py`
- 5 of 12 have fill < 0.6; 1 has `fill` null (`33ed152ee686`). [verified] ✅
- **Plan:** same null-fill fix as heat. Owner decision on a fill gate (freeze boxes are the loosest).

### Cold snap (14 of 31)

- Rules pass. No published cold snap overlaps a freeze (subsumption works). [verified] ✅ `check_temp.py`, `check_overlap.py`
- 2 have fill < 0.6; 1 is `ongoing`. [verified] ✅
- **Plan:** no code change. It follows the freeze decisions.

### Atmospheric river (15 of 95)

- Rules pass: landfall >= 1 day, ocean start >= 0.5, |centroid lat| >= 15, 2–9 days, `qualified_at` set. [verified] ✅ `check_lanes.py`
- `09ee38b3172d` starts 2026-08-24, two days before the window start (2026-08-26). The heat lane clamps the start and sets `window_start_truncated`; the AR lane does neither. [verified] ✅
- **Plan:** clamp or flag AR starts at the window edge like the heat lane (small fix + test).

### Tropical cyclone (42 of 46 storms in the window)

- Rules pass: >= 34 kt, >= 3 fixes, >= 12 h. [verified] ✅ `check_lanes.py`
- `details.ongoing` is true on 20 of 42 storms, for example Lowell (ended 2026-09-11). The code sets it when the track *ends at storm strength*, not when the storm is still active (`tc.py`, `"ongoing": qf.max() >= f.max()`). The map is correct because `viz/tc_wind.py` recomputes it. Other readers of the JSON get a wrong flag. [verified] ✅ code read + data
- **Plan:** set `ongoing` only when the track reaches the window end or the IBTrACS archive edge. The score cache key is start/end/bbox, so this does not cause re-scoring. [verified] ✅ `pipeline.fingerprint`

### Midlatitude cyclone (80 of 150)

- Rules pass: genesis |lat| 25–70, genesis elevation < 500 m, lifetime >= 48 h, displacement >= 1000 km, min MSLP <= 990 hPa. [verified] ✅ `check_lanes.py`
- The quota (80) binds: 70 qualifying lows are not published. [verified] ✅ counts
- 19 of 80 tracks have gap-filled fixes (expected; #35 fixed gap-fill across the antimeridian). [verified] ✅
- **Plan:** owner decision on the quota. Detection also has the C2 lag.

### Flood (40 of 735)

- Source is PARDIG-NRT (owner decision 2026-11-19). All 40 are `provisional` by design. [verified] ✅ data + `weekly.py` comment
- The quota (40) binds. A comment in `select.py` still says the flood lane reads IMERG. [verified] ✅
- **Plan:** fix the stale comment. Owner decision on the quota.

## 4. Owner decisions needed

1. C2: detect the last ~7 days on IFS HRES analysis, or keep the ERA5 clamp.
2. Fill gate at publish time for heat/freeze/cold snap.
3. Midlatitude-cyclone quota (80 of 150 published).
4. Flood quota (40 of 735 published).
5. Whether a degraded weekly (store failed, everything else published) should exit 2 (unit shows failed) or 0. The branch uses 2.
6. Whether to keep CIRA re-uploads of old inits as `rewrite` (re-reads ~30k files per model change) or treat them as appends to a separate era.

## 5. Real-data verification and the monitored run

- The fixed `update` ran against a copy of the live store on the box (`/opt/ewb-live/worktrees/weekly-unblock`, 2026-12-11 13:14–15:05 UTC). All 8 models committed (16 era groups, 30,203 inits, commit `57AQ8K6DHTW5D86TV2N0`), 13 corrupt upstream files were skipped (HDF5 checksum errors), 0 eras refused, 1.8 h. [verified] ✅ `logs/storetest.log`
- Maintenance ran clean with `LimitNOFILE=65536` (17 snapshots expired, 0.42 GB freed). [verified] ✅ `store_metrics.jsonl` of the copy
- Store reads equal direct netCDF reads, bit for bit, for 12 variable/init pairs: new level-1 inits (GRAP_v100_GFS 2026-12-08 12Z, PANG_v100_GFS 2026-12-05 12Z), an old level-4 init (GRAP_v100_IFS 2026-11-26 12Z) and a level-1 re-upload (AURO_v100_GFS 2025-01-01 00Z). [verified] ✅ `check_decode.py`
- The monitored weekly run: see section 6.

## 6. Run log

(empty)

## Appendix A: Full Draft

The first draft of these findings, kept as written:

- weekly failed Nov 30 + Dec 7 at step 1: `RuntimeError: mlwp-icechunk update exited 1`
- store failed daily since Nov 29: virtualizarr `check_same_codecs`, zlib level 1 vs 4
- backlog 5,016 -> 15,427 -> 30,208 files: planner `rewrite` after interior gaps (CIRA re-uploads)
- store maintenance: "Too many open files" since >= Nov 24
- last publish W48 2026-11-24 22:23Z; window 08-26..11-24; ARCO cutoff 11-17
- box == develop 6ae5729 (no DEPLOYED_FROM line for #33–#36)
- selected 218: MLC 80, TC 42, flood 40, AR 15, heat 15, cold snap 14, freeze 12
- heat: fill null 2, fill<0.6 1, window_start_truncated 2; freeze: fill<0.6 5, null 1; cold snap: fill<0.6 2, ongoing 1
- overlaps: same-type 0; cross-type 5 grazes, max containment 0.436
- AR 09ee38b3172d starts 08-24 (before window)
- TC ongoing 20/42 (flag = "ends at TS strength"); viz recomputes
- MLC quota 80/150 binds; 19 gap-filled
- flood PARDIG, 40/40 provisional, quota 40/735
- 86f0f5d4a29a (US Sep 16–22 heat) not selected
- mask_source era5_arco everywhere (frames path not used)
- detection clamps to ARCO cutoff; SPEC fallback (IFS analysis) used for scoring only
