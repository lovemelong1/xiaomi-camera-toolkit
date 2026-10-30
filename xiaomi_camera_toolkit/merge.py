from __future__ import annotations

import os
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .ffmpeg import run_command, valid_video
from .models import Segment


def _encode_keyframes(segment: Segment, part: Path, width: int, crf: int, fps: int, dry_run: bool) -> bool:
    # Decode only keyframes (one every few seconds on Xiaomi cameras): decoding every 4K HEVC
    # frame is far too slow for low-power NAS CPUs, and keyframes still show all activity.
    args = [
        "nice",
        "-n",
        "19",
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-nostdin",
        # Drop non-keyframes in the demuxer as well, so they are never read or parsed.
        "-discard",
        "nokey",
        "-skip_frame",
        "nokey",
        "-i",
        str(segment.path),
        "-map",
        "0:v:0",
        "-vf",
        f"scale={width}:-2,setpts=N/{fps}/TB",
        "-r",
        str(fps),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        "-an",
        str(part),
    ]
    try:
        run_command(args, dry_run=dry_run)
        return dry_run or (part.exists() and part.stat().st_size >= 1024)
    except Exception as exc:
        print(f"skip bad segment: {segment.path} ({exc})", flush=True)
        return False


def build_daily_video(
    day: str,
    segments: list[Segment],
    output_root: Path,
    overwrite: bool = False,
    dry_run: bool = False,
    crf: int = 30,
    width: int = 1920,
    fps: int = 10,
    workers: int = int(os.getenv("MERGE_WORKERS", "2")),
) -> Path | None:
    month = day[:6]
    output = output_root / "日期录像" / month / f"{day}.mp4"
    if output.exists() and not overwrite and valid_video(output):
        print(f"exists: {output}", flush=True)
        return output

    output.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f"xiaomi-merge-{day}-"))
    try:
        jobs = [(segment, work / f"{i:04d}.mp4") for i, segment in enumerate(segments)]
        with ThreadPoolExecutor(max(workers, 1)) as pool:
            results = list(
                pool.map(lambda job: _encode_keyframes(job[0], job[1], width, crf, fps, dry_run), jobs)
            )
        parts = [part for (_, part), ok in zip(jobs, results) if ok]
        if not parts or len(parts) < len(jobs) * 0.9:
            print(f"merge failed: {len(jobs) - len(parts)}/{len(jobs)} segments unreadable", flush=True)
            return None

        list_file = work / "list.txt"
        list_file.write_text("".join(f"file '{part}'\n" for part in parts), encoding="utf-8")
        args = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(output),
        ]
        run_command(args, dry_run=dry_run)
        if dry_run or valid_video(output):
            print(f"daily video ok: {output}", flush=True)
            return output
        print(f"invalid output: {output}", flush=True)
        return None
    finally:
        shutil.rmtree(work, ignore_errors=True)
