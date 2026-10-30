from __future__ import annotations

import shutil
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from .ffmpeg import FFMPEG, comment_tag, frame_count, low_priority, run_command, valid_video
from .models import Segment


def weighted_targets(day: str, frames: int) -> list[datetime]:
    date = datetime.strptime(day, "%Y%m%d")
    bands = [
        (0, 6, 0.2),
        (6, 18, 1.0),
        (18, 24, 0.5),
    ]
    slots: list[datetime] = []
    weighted_seconds = sum((end - start) * 3600 * weight for start, end, weight in bands)
    step = weighted_seconds / max(frames, 1)

    for index in range(frames):
        cursor = (index + 0.5) * step
        for start, end, weight in bands:
            band_seconds = (end - start) * 3600 * weight
            if cursor <= band_seconds or end == 24:
                real_seconds = cursor / weight if weight else 0
                slots.append(date + timedelta(hours=start, seconds=real_seconds))
                break
            cursor -= band_seconds
    return slots


def _distance(segment: Segment, target: datetime) -> float:
    if segment.end and segment.start <= target <= segment.end:
        return 0
    if segment.end and target > segment.end:
        return (target - segment.end).total_seconds()
    return abs((segment.start - target).total_seconds())


def _candidates(segments: list[Segment], target: datetime, max_gap_seconds: float) -> list[Segment]:
    # Only the first frame of a segment is used (seeking inside Xiaomi's fragmented
    # MP4s is slow or fails on older ffmpeg), so rank by how close each segment starts.
    near = [segment for segment in segments if _distance(segment, target) <= max_gap_seconds]
    return sorted(near, key=lambda segment: abs((segment.start - target).total_seconds()))


FRAMES_TAG = "xiaomi-camera-toolkit:frames"
SMOOTH_TAG = "xiaomi-camera-toolkit:smooth"


def _extract_frame(segment: Segment, output: Path, dry_run: bool = False) -> bool:
    args = [
        FFMPEG,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(segment.path),
        "-frames:v",
        "1",
        "-q:v",
        "4",
        str(output),
    ]
    try:
        run_command(args, dry_run=dry_run)
        return dry_run or (output.exists() and output.stat().st_size >= 1024)
    except Exception as exc:
        print(f"skip bad segment: {segment.path} ({exc})", flush=True)
        return False


def build_timelapse(
    day: str,
    segments: list[Segment],
    output: Path,
    frames: int,
    fps: int,
    width: int,
    overwrite: bool = False,
    dry_run: bool = False,
    max_frame_attempts: int = 8,
    max_gap_minutes: int = 20,
) -> Path | None:
    if output.exists() and not overwrite and valid_video(output):
        print(f"exists: {output}", flush=True)
        return output

    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f"xiaomi-{day}-"))
    out_tmp = output.with_name(f".{output.stem}.tmp.mp4")
    try:
        made = 0
        used: set[Path] = set()
        for target in weighted_targets(day, frames):
            # No footage near this moment: skip the frame instead of repeating another time of day.
            for segment in _candidates(segments, target, max_gap_minutes * 60)[:max_frame_attempts]:
                if segment.path in used:
                    continue
                frame = tmp / f"frame_{made + 1:04d}.jpg"
                if _extract_frame(segment, frame, dry_run=dry_run):
                    used.add(segment.path)
                    made += 1
                    break
        if made == 0:
            print(f"no frames: {day}", flush=True)
            return None

        args = [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-framerate",
            str(fps),
            "-pattern_type",
            "glob",
            "-i",
            str(tmp / "frame_*.jpg"),
            "-vf",
            f"scale={width}:-2",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "28",
            "-pix_fmt",
            "yuv420p",
            "-metadata",
            f"comment={FRAMES_TAG}",
            "-movflags",
            "+faststart",
            str(out_tmp),
        ]
        run_command(args, dry_run=dry_run)
        if dry_run:
            return output
        if valid_video(out_tmp):
            out_tmp.replace(output)
            print(f"timelapse ok: {output} ({made} frames)", flush=True)
            return output
        print(f"invalid output: {output}", flush=True)
        return None
    finally:
        out_tmp.unlink(missing_ok=True)
        shutil.rmtree(tmp, ignore_errors=True)


def smooth_step(total_frames: int, target_frames: int) -> int:
    """Keep every Nth frame of the daily video so the timelapse ends up near target_frames."""
    if total_frames <= 0:
        return 1
    return max(1, round(total_frames / max(target_frames, 1)))


def smooth_needs_build(merged: Path, output: Path, overwrite: bool = False) -> bool:
    if overwrite or not output.exists():
        return True
    if output.stat().st_mtime < merged.stat().st_mtime:
        return True  # the daily video was rebuilt
    return comment_tag(output) != SMOOTH_TAG


def build_smooth_timelapse(
    day: str,
    merged: Path,
    output: Path,
    target_frames: int = 600,
    fps: int = 30,
    width: int = 1920,
    crf: int = 23,
    maxrate_mbit: int = 15,
    overwrite: bool = False,
    dry_run: bool = False,
) -> Path | None:
    """Smooth timelapse sampled from the daily video (works best with MERGE_MODE=keyframe).

    The default 600 frames at 30fps gives a 20s 1080p clip of about 30MB; the bitrate cap keeps
    it under the 50MB limit common to chat bots.
    """
    if not dry_run and not smooth_needs_build(merged, output, overwrite):
        print(f"exists: {output}", flush=True)
        return output
    step = smooth_step(0 if dry_run else frame_count(merged), target_frames)
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(f".{output.stem}.smooth.tmp.mp4")
    args = [
        *low_priority(), FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-nostdin", "-i", str(merged), "-an",
        "-vf", f"select=not(mod(n\\,{step})),setpts=N/{fps}/TB,scale='min(iw,{width})':-2,format=yuv420p",
        "-r", str(fps), "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
        "-maxrate", f"{maxrate_mbit}M", "-bufsize", f"{maxrate_mbit * 2}M",
        "-metadata", f"comment={SMOOTH_TAG}", "-movflags", "+faststart", str(tmp),
    ]
    try:
        run_command(args, dry_run=dry_run)
    except Exception as exc:
        print(f"smooth timelapse failed: {day} ({exc})", flush=True)
        tmp.unlink(missing_ok=True)
        return None
    if dry_run:
        return output
    if not valid_video(tmp):
        tmp.unlink(missing_ok=True)
        print(f"invalid output: {output}", flush=True)
        return None
    tmp.replace(output)
    print(f"smooth timelapse ok: {output} (step={step}, {output.stat().st_size / 1048576:.1f}MB)", flush=True)
    return output
