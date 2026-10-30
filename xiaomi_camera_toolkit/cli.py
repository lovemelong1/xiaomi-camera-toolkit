from __future__ import annotations

import argparse
import os
import time
from datetime import datetime, timedelta
from pathlib import Path

from .cleanup import can_delete_day, delete_old_outputs, delete_sources, remove_empty_dirs
from .ffmpeg import valid_video
from .formats import group_by_camera_day, scan_segments
from .merge import MERGE_MODES, build_daily_video
from .models import DAILY_DIR, PROGRESS_FILE, TIMELAPSE_DIR, WORK_DIR, camera_folder, output_path
from .timelapse import build_smooth_timelapse, build_timelapse, smooth_needs_build

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "y", "on"}


def env_int(name: str) -> int | None:
    value = os.getenv(name)
    return int(value) if value else None


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Xiaomi camera multi-format daily merge and timelapse tool")
    p.add_argument("--input", default=os.getenv("INPUT_DIR", "/data/input"))
    p.add_argument("--output", default=os.getenv("OUTPUT_DIR", "/data/output"))
    p.add_argument("--mode", choices=["timelapse", "merge-day", "both"], default=os.getenv("MODE", "both"))
    p.add_argument("--merge-mode", choices=MERGE_MODES, default=os.getenv("MERGE_MODE", "keyframe"))
    p.add_argument("--timelapse-mode", choices=["smooth", "frames"], default=os.getenv("TIMELAPSE_MODE", "smooth"))
    p.add_argument("--run-mode", choices=["once", "scheduler"], default=os.getenv("RUN_MODE", "once"))
    p.add_argument("--schedule-time", default=os.getenv("SCHEDULE_TIME", "06:00"))
    p.add_argument("--interval-days", type=int, default=int(os.getenv("INTERVAL_DAYS", "1")))
    p.add_argument("--target-day", default=os.getenv("TARGET_DAY"))
    p.add_argument("--target-lag-days", type=int, default=int(os.getenv("TARGET_LAG_DAYS", "1")))
    p.add_argument("--backfill-days", type=int, default=int(os.getenv("BACKFILL_DAYS", "7")))
    p.add_argument("--settle-days", type=int, default=int(os.getenv("SETTLE_DAYS", "3")))
    p.add_argument("--max-gap-minutes", type=int, default=int(os.getenv("MAX_GAP_MIN", "20")))
    p.add_argument("--min-age-minutes", type=int, default=int(os.getenv("MIN_AGE_MIN", "30")))
    p.add_argument("--frames", type=int, default=int(os.getenv("FRAMES", "30")))
    p.add_argument("--fps", type=int, default=int(os.getenv("FPS", "3")))
    p.add_argument("--width", type=int, default=int(os.getenv("WIDTH", "1280")))
    p.add_argument("--smooth-frames", type=int, default=int(os.getenv("SMOOTH_FRAMES", "600")))
    p.add_argument("--smooth-fps", type=int, default=int(os.getenv("SMOOTH_FPS", "30")))
    p.add_argument("--smooth-width", type=int, default=int(os.getenv("SMOOTH_WIDTH", "1920")))
    p.add_argument("--smooth-crf", type=int, default=int(os.getenv("SMOOTH_CRF", "23")))
    p.add_argument("--smooth-maxrate", type=int, default=int(os.getenv("SMOOTH_MAXRATE_MBIT", "15")))
    p.add_argument("--merge-crf", type=int, default=int(os.getenv("MERGE_CRF", "30")))
    p.add_argument("--merge-width", type=int, default=int(os.getenv("MERGE_WIDTH", "1920")))
    p.add_argument("--merge-fps", type=int, default=int(os.getenv("MERGE_FPS", "10")))
    p.add_argument("--merge-workers", type=int, default=int(os.getenv("MERGE_WORKERS", "2")))
    p.add_argument("--daily-keep-days", type=int, default=env_int("DAILY_KEEP_DAYS"))
    p.add_argument("--delete-source", action="store_true", default=env_bool("DELETE_SOURCE", False))
    p.add_argument("--keep-days", type=int, default=env_int("KEEP_DAYS"))
    p.add_argument("--delete-empty-dirs", action="store_true", default=env_bool("DELETE_EMPTY_DIRS", True))
    p.add_argument("--overwrite", action="store_true", default=env_bool("OVERWRITE", False))
    p.add_argument("--dry-run", action="store_true", default=env_bool("DRY_RUN", False))
    return p


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return time.time()


def _lock(output_root: Path):
    """Keep two runs (scheduler + a manual `docker exec`) from merging the same day at once."""
    if fcntl is None:
        return True
    (output_root / WORK_DIR).mkdir(parents=True, exist_ok=True)
    handle = open(output_root / WORK_DIR / ".lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def run_once(args: argparse.Namespace) -> int:
    input_root = Path(args.input)
    output_root = Path(args.output)
    want_timelapse = args.mode in {"timelapse", "both"}
    want_merge = args.mode in {"merge-day", "both"}
    lock = None
    if want_merge and not args.dry_run:
        lock = _lock(output_root)
        if lock is None:
            print("another run is merging, skip this one", flush=True)
            return 0

    segments = scan_segments(input_root, exclude=output_root)
    # The camera may still be writing its newest files; leave them for a later run.
    if args.min_age_minutes > 0:
        cutoff = time.time() - args.min_age_minutes * 60
        fresh = [segment for segment in segments if _mtime(segment.path) > cutoff]
        if fresh:
            print(f"skip {len(fresh)} files modified in the last {args.min_age_minutes} minutes", flush=True)
            segments = [segment for segment in segments if _mtime(segment.path) <= cutoff]
    groups = group_by_camera_day(segments)
    cameras = sorted({camera for camera, _ in groups})
    # One camera keeps the plain layout; several get one sub-folder each so their days never mix.
    split = len(cameras) > 1

    def out(kind: str, key: tuple[str, str]) -> Path:
        return output_path(output_root, kind, key[1], key[0], split)

    def wanted(key: tuple[str, str]) -> list[Path]:
        kinds = ([TIMELAPSE_DIR] if want_timelapse else []) + ([DAILY_DIR] if want_merge else [])
        return [out(kind, key) for kind in kinds]

    def source_is_newer(key: tuple[str, str], output: Path) -> bool:
        if not output.exists():
            return True
        try:
            newest = max(segment.path.stat().st_mtime for segment in groups[key])
            return newest > output.stat().st_mtime + 60
        except OSError:
            return False

    def day_complete(key: tuple[str, str]) -> bool:
        next_day = datetime.strptime(key[1], "%Y%m%d") + timedelta(days=1)
        last = max((segment.end or segment.start) for segment in groups[key])
        return last >= next_day - timedelta(minutes=15)

    def day_settled(day: str) -> bool:
        return datetime.strptime(day, "%Y%m%d") + timedelta(days=1 + args.settle_days) <= datetime.now()

    def smooth_pending(key: tuple[str, str]) -> bool:
        # The 30-frame stand-in is still there although the daily video now exists.
        if not (want_timelapse and args.timelapse_mode == "smooth"):
            return False
        merged = out(DAILY_DIR, key)
        return valid_video(merged) and smooth_needs_build(merged, out(TIMELAPSE_DIR, key))

    target_label = args.target_day
    if args.target_day:
        keys = [key for key in groups if key[1] == args.target_day]
    elif args.run_mode == "scheduler":
        target_label = (datetime.now() - timedelta(days=args.target_lag_days)).strftime("%Y%m%d")
        start_day = (
            datetime.strptime(target_label, "%Y%m%d") - timedelta(days=max(args.backfill_days - 1, 0))
        ).strftime("%Y%m%d")
        keys = []
        for key in groups:
            if not start_day <= key[1] <= target_label:
                continue
            if all(valid_video(path) and not source_is_newer(key, path) for path in wanted(key)) and not smooth_pending(key):
                continue
            # Recordings often sync late: wait for a full day unless it is already old.
            if not day_complete(key) and not day_settled(key[1]):
                print(f"wait {key[0] or '-'} {key[1]}: recordings incomplete", flush=True)
                continue
            keys.append(key)
    else:
        keys = list(groups)

    print(
        f"found {len(segments)} segments, {len(cameras)} camera(s), {len(groups)} camera-days; "
        f"target_day={target_label or 'all'} process={len(keys)} mode={args.mode} "
        f"merge_mode={args.merge_mode} timelapse_mode={args.timelapse_mode}",
        flush=True,
    )

    success: set[tuple[str, str]] = set()
    for key in keys:
        camera, day = key
        label = f"{camera_folder(camera)} {day}" if camera else day
        day_segments = groups[key]
        ok = True
        merged = out(DAILY_DIR, key)
        if want_merge:
            work = output_root / WORK_DIR / (camera_folder(camera) or "_") / day
            result = build_daily_video(
                label,
                day_segments,
                merged,
                work,
                mode=args.merge_mode,
                overwrite=args.overwrite or source_is_newer(key, merged),
                dry_run=args.dry_run,
                crf=args.merge_crf,
                width=args.merge_width,
                fps=args.merge_fps,
                workers=args.merge_workers,
                progress_file=output_root / PROGRESS_FILE,
            )
            ok = result is not None
        if want_timelapse:
            timelapse = out(TIMELAPSE_DIR, key)
            if args.timelapse_mode == "smooth" and (args.dry_run and want_merge or valid_video(merged)):
                result = build_smooth_timelapse(
                    day,
                    merged,
                    timelapse,
                    target_frames=args.smooth_frames,
                    fps=args.smooth_fps,
                    width=args.smooth_width,
                    crf=args.smooth_crf,
                    maxrate_mbit=args.smooth_maxrate,
                    overwrite=args.overwrite,
                    dry_run=args.dry_run,
                )
            else:
                # No daily video yet: a quick 30-frame version, replaced by the smooth one once it exists.
                result = build_timelapse(
                    day,
                    day_segments,
                    timelapse,
                    frames=args.frames,
                    fps=args.fps,
                    width=args.width,
                    overwrite=args.overwrite or source_is_newer(key, timelapse),
                    dry_run=args.dry_run,
                    max_gap_minutes=args.max_gap_minutes,
                )
            ok = ok and result is not None
        if ok:
            success.add(key)

    if args.delete_source:
        for key in groups:
            if not can_delete_day(key[1], args.keep_days):
                continue
            outputs = wanted(key)
            done = all(path.exists() for path in outputs)
            # A day whose merge keeps failing is still released a week later, as long as its timelapse exists.
            timelapse_only = (
                want_merge
                and want_timelapse
                and outputs[0].exists()
                and can_delete_day(key[1], (args.keep_days or 0) + 7)
            )
            if done or timelapse_only:
                count = delete_sources(groups[key], dry_run=args.dry_run)
                print(f"deleted {count} source files for {key[0] or '-'} {key[1]}", flush=True)
        if args.delete_empty_dirs:
            remove_empty_dirs(input_root, dry_run=args.dry_run)

    removed = delete_old_outputs(output_root / DAILY_DIR, args.daily_keep_days, dry_run=args.dry_run)
    if removed:
        print(f"deleted {removed} daily videos older than {args.daily_keep_days} days", flush=True)
    print(f"done: {len(success)}/{len(keys)} camera-days ok", flush=True)
    if lock not in (None, True):
        lock.close()
    return 0


def _sleep_until_next(schedule_time: str, interval_days: int) -> None:
    hour, minute = [int(part) for part in schedule_time.split(":", 1)]
    now = datetime.now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=max(interval_days, 1))
    seconds = max((target - now).total_seconds(), 1)
    print(f"next run: {target:%Y-%m-%d %H:%M:%S}", flush=True)
    time.sleep(seconds)


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.run_mode == "once":
        return run_once(args)

    while True:
        run_once(args)
        _sleep_until_next(args.schedule_time, args.interval_days)
