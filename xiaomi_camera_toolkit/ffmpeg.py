from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

# Old ffmpeg builds (e.g. 4.2 shipped with Synology DSM) only read the start of Xiaomi's
# fragmented MP4s. Point these at a newer static build when the system one is too old.
FFMPEG = os.getenv("FFMPEG", "ffmpeg")
FFPROBE = os.getenv("FFPROBE", "ffprobe")


def low_priority() -> list[str]:
    return ["nice", "-n", "19"] if shutil.which("nice") else []


def run_command(args: list[str], dry_run: bool = False) -> None:
    print("+ " + " ".join(args), flush=True)
    if dry_run:
        return
    subprocess.run(args, check=True)


def _probe(path: Path, *entries: str) -> dict:
    result = subprocess.run(
        [FFPROBE, "-v", "error", *entries, "-of", "json", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout or "{}")


def ffprobe_duration(path: Path) -> float:
    data = _probe(path, "-show_entries", "format=duration")
    return float(data.get("format", {}).get("duration") or 0)


def valid_video(path: Path, min_seconds: float = 0.1) -> bool:
    if not path.exists() or path.stat().st_size < 1024:
        return False
    try:
        return ffprobe_duration(path) >= min_seconds
    except Exception:
        return False


def frame_count(path: Path) -> int:
    try:
        data = _probe(path, "-select_streams", "v:0", "-show_entries", "stream=nb_frames")
        return int(data["streams"][0]["nb_frames"])
    except Exception:
        return 0


def comment_tag(path: Path) -> str:
    try:
        data = _probe(path, "-show_entries", "format_tags=comment")
        return data.get("format", {}).get("tags", {}).get("comment", "")
    except Exception:
        return ""
