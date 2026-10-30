from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

TIMELAPSE_DIR = "延时摄影"
DAILY_DIR = "日期录像"
WORK_DIR = ".merge-work"
PROGRESS_FILE = "合并进度.txt"


@dataclass(frozen=True)
class Segment:
    path: Path
    start: datetime
    end: datetime | None = None
    format_name: str = "unknown"
    # Camera/channel folder relative to the input root ("" when the files sit directly in it).
    camera: str = ""

    @property
    def day(self) -> str:
        return self.start.strftime("%Y%m%d")

    @property
    def month(self) -> str:
        return self.start.strftime("%Y%m")


def camera_folder(camera: str) -> str:
    return camera.replace("/", "_").replace("\\", "_")


def output_path(output_root: Path, kind: str, day: str, camera: str = "", split: bool = False) -> Path:
    """`kind/YYYYMM/YYYYMMDD.mp4`, or `kind/<camera>/YYYYMM/YYYYMMDD.mp4` when several cameras share one input."""
    base = output_root / kind
    if split and camera:
        base = base / camera_folder(camera)
    return base / day[:6] / f"{day}.mp4"
