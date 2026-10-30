from __future__ import annotations

import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from .ffmpeg import FFMPEG, ffprobe_duration, frame_count, low_priority, run_command, valid_video
from .models import Segment

MERGE_MODES = ("keyframe", "encode", "copy")
# More failed segments than this and no output is written; finished parts are kept for the next run.
MAX_FAIL_RATIO = 0.1


def part_args(src: Path, part: Path, mode: str, width: int, crf: int, fps: int) -> list[str]:
    head = [*low_priority(), FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-nostdin"]
    encode = ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p"]
    if mode in ("keyframe", "keyframe-decoder"):
        # Decode only keyframes (one every ~6s on Xiaomi cameras): decoding every 4K HEVC frame
        # is far too slow for low-power NAS CPUs, and keyframes still show all activity.
        # -discard drops non-keyframes in the demuxer as well, so they are never read or parsed;
        # "keyframe-decoder" leaves that to the decoder, for files whose keyframe flags the demuxer misses.
        demux = ["-discard", "nokey"] if mode == "keyframe" else []
        return [
            *head, *demux, "-skip_frame", "nokey", "-i", str(src), "-map", "0:v:0",
            "-vf", f"scale={width}:-2,setpts=N/{fps}/TB", "-r", str(fps), *encode, "-an", str(part),
        ]
    # Full re-encode at real speed. Xiaomi records pcm_alaw audio, which MP4 cannot hold: convert to AAC.
    return [
        *head, "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-vf", f"scale={width}:-2",
        *encode, "-c:a", "aac", "-b:a", "64k", str(part),
    ]


def _encode_part(src: Path, part: Path, mode: str, width: int, crf: int, fps: int) -> bool:
    if part.exists() and part.stat().st_size >= 1024:
        return True
    tmp = part.with_suffix(".tmp.mp4")
    attempts = [mode, "keyframe-decoder"] if mode == "keyframe" else [mode]
    for attempt in attempts:
        try:
            run_command(part_args(src, tmp, attempt, width, crf, fps))
        except Exception as exc:
            print(f"segment failed ({attempt}): {src} ({exc})", flush=True)
        # An exit code of 0 with no video in it also counts as a failure.
        if tmp.exists() and tmp.stat().st_size >= 1024 and frame_count(tmp) > 0:
            tmp.replace(part)
            return True
        tmp.unlink(missing_ok=True)
    print(f"skip bad segment: {src}", flush=True)
    return False


def _readable(segment: Segment) -> bool:
    try:
        return ffprobe_duration(segment.path) > 0
    except Exception:
        print(f"skip bad segment: {segment.path}", flush=True)
        return False


def _write_progress(progress_file: Path | None, text: str) -> None:
    if progress_file is None:
        return
    try:
        progress_file.write_text(text, encoding="utf-8")
    except OSError:
        pass


def _concat(list_file: Path, output: Path, copy_audio_as_aac: bool, dry_run: bool) -> bool:
    tmp = output.with_name(f".{output.stem}.tmp.mp4")
    streams = ["-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy", "-c:a", "aac", "-b:a", "64k"]
    args = [
        FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-nostdin", "-f", "concat", "-safe", "0",
        "-i", str(list_file), *(streams if copy_audio_as_aac else ["-c", "copy"]),
        "-movflags", "+faststart", str(tmp),
    ]
    try:
        run_command(args, dry_run=dry_run)
    except Exception as exc:
        print(f"concat failed: {output} ({exc})", flush=True)
        tmp.unlink(missing_ok=True)
        return False
    if dry_run:
        return True
    if not valid_video(tmp):
        tmp.unlink(missing_ok=True)
        return False
    # Write next to the output and rename: renames across file systems (e.g. NAS shares) fail.
    tmp.replace(output)
    return True


def _list_line(path: Path) -> str:
    escaped = str(path).replace("'", "'\\''")
    return f"file '{escaped}'\n"


def build_daily_video(
    label: str,
    segments: list[Segment],
    output: Path,
    work_dir: Path,
    mode: str = "keyframe",
    overwrite: bool = False,
    dry_run: bool = False,
    crf: int = 30,
    width: int = 1920,
    fps: int = 10,
    workers: int = 2,
    progress_file: Path | None = None,
) -> Path | None:
    if output.exists() and not overwrite and valid_video(output):
        print(f"exists: {output}", flush=True)
        return output
    if mode not in MERGE_MODES:
        raise ValueError(f"unknown merge mode: {mode}")
    started = datetime.now()
    print(f"merge {label}: {len(segments)} segments, mode={mode}", flush=True)
    if dry_run:
        for segment in segments[:3]:
            run_command(part_args(segment.path, work_dir / "part.mp4", mode, width, crf, fps), dry_run=True)
        print(f"daily video planned: {output}", flush=True)
        return output

    output.parent.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    list_file = work_dir / "list.txt"

    if mode == "copy":
        # Lossless and fast, but every segment must share codec/resolution; corrupt ones are left out.
        good = [segment for segment in segments if _readable(segment)]
        failed = len(segments) - len(good)
        if not good or failed > len(segments) * MAX_FAIL_RATIO:
            print(f"merge failed {label}: {failed}/{len(segments)} segments unreadable", flush=True)
            return None
        list_file.write_text("".join(_list_line(segment.path) for segment in good), encoding="utf-8")
        ok = _concat(list_file, output, copy_audio_as_aac=True, dry_run=False)
    else:
        # One part per segment, named by start time, so an interrupted day resumes where it stopped.
        jobs = [(s.path, work_dir / f"{s.start:%Y%m%d%H%M%S}_{i:04d}.mp4") for i, s in enumerate(segments)]
        resumed = sum(1 for _, part in jobs if part.exists())
        done, failed = resumed, 0
        with ThreadPoolExecutor(max(workers, 1)) as pool:
            futures = [pool.submit(_encode_part, src, part, mode, width, crf, fps) for src, part in jobs]
            for future in as_completed(futures):
                done += 1
                failed += 0 if future.result() else 1
                elapsed = (datetime.now() - started).total_seconds()
                new = done - resumed
                eta = f"{(len(jobs) - done) * elapsed / new / 60:.0f} 分钟" if new > 0 and done < len(jobs) else "计算中"
                _write_progress(
                    progress_file,
                    f"正在合并: {label}\n进度: {done}/{len(jobs)} 段 ({done * 100 // max(len(jobs), 1)}%)\n"
                    f"已用时: {elapsed / 60:.0f} 分钟（续跑跳过 {resumed} 段）\n预计剩余: {eta}\n"
                    f"更新时间: {datetime.now():%Y-%m-%d %H:%M:%S}\n",
                )
                if done % 10 == 0 or done == len(jobs):
                    print(f"progress {label}: {done}/{len(jobs)} eta={eta}", flush=True)
        if failed > len(jobs) * MAX_FAIL_RATIO:
            print(f"merge failed {label}: {failed}/{len(jobs)} segments failed, finished parts kept", flush=True)
            return None
        parts = [part for _, part in jobs if part.exists()]
        list_file.write_text("".join(_list_line(part) for part in parts), encoding="utf-8")
        ok = _concat(list_file, output, copy_audio_as_aac=False, dry_run=False)

    if not ok:
        print(f"invalid output: {output}", flush=True)
        return None
    shutil.rmtree(work_dir, ignore_errors=True)
    minutes = (datetime.now() - started).total_seconds() / 60
    size_gb = output.stat().st_size / 1024**3
    _write_progress(progress_file, f"{label} 已完成 {datetime.now():%Y-%m-%d %H:%M}，用时 {minutes:.0f} 分钟，{size_gb:.2f}GB\n")
    print(f"daily video ok: {output} ({size_gb:.2f}GB, {minutes:.0f} min)", flush=True)
    return output
