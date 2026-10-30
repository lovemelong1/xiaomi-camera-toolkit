from __future__ import annotations

import os
import re
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from .models import Segment

# 00_20260630000514_20260630001718.mp4: newer cameras writing to NAS/SMB (XiaomiCamera_00_<SN>/),
# split into ~128MB pieces. The leading two digits are a sequence/channel number.
FLAT_INTERVAL_RE = re.compile(r"^(\d{2})_(\d{14})_(\d{14})\.mp4$", re.IGNORECASE)
# 2026032013/00M43S_1768395643.mp4: one-minute files in hour folders (SD card, xiaomi_camera_videos/<MAC>/,
# MIJIA_RECORD_VIDEO/). MM/SS are local time inside the folder hour; the number is a UTC epoch.
HOUR_DIR_RE = re.compile(r"^\d{10}$")
MINUTE_EPOCH_RE = re.compile(r"^(\d{2})M(\d{2})S_(\d{9,11})\.mp4$", re.IGNORECASE)

FORMATS = {
    "flat_interval": "NN_开始时间_结束时间.mp4（XiaomiCamera_NN_<SN>/，双通道为 XiaomiCamera_01_<SN>/0 和 /1）",
    "hourly_epoch": "YYYYMMDDHH/MMmSSs_时间戳.mp4（SD 卡、xiaomi_camera_videos/<MAC>/、MIJIA_RECORD_VIDEO/）",
    "minute_epoch": "MMmSSs_时间戳.mp4，没有小时文件夹，按时间戳换算成本地时间",
}


def _camera(folder: Path, root: Path | None) -> str:
    if root is None:
        return ""
    try:
        rel = folder.relative_to(root)
    except ValueError:
        return folder.name
    return "" if rel == Path(".") else rel.as_posix()


def _epoch(value: str) -> datetime | None:
    try:
        moment = datetime.fromtimestamp(int(value))
    except (OverflowError, OSError, ValueError):
        return None
    return moment if 2000 <= moment.year <= 2100 else None


def parse_segment(path: Path, root: Path | None = None) -> Segment | None:
    """Parse one supported Xiaomi camera segment path."""
    name = path.name

    flat = FLAT_INTERVAL_RE.match(name)
    if flat:
        try:
            start = datetime.strptime(flat.group(2), "%Y%m%d%H%M%S")
            end = datetime.strptime(flat.group(3), "%Y%m%d%H%M%S")
        except ValueError:
            return None
        return Segment(path=path, start=start, end=end, format_name="flat_interval", camera=_camera(path.parent, root))

    minute = MINUTE_EPOCH_RE.match(name)
    if not minute:
        return None
    parent = path.parent
    if HOUR_DIR_RE.match(parent.name):
        try:
            hour_start = datetime.strptime(parent.name, "%Y%m%d%H")
        except ValueError:
            return None
        start = hour_start + timedelta(minutes=int(minute.group(1)), seconds=int(minute.group(2)))
        return Segment(path=path, start=start, format_name="hourly_epoch", camera=_camera(parent.parent, root))

    start = _epoch(minute.group(3))
    if start is None:
        return None
    return Segment(path=path, start=start, format_name="minute_epoch", camera=_camera(parent, root))


def _skip_dir(name: str) -> bool:
    # Hidden folders, Synology thumbnails (@eaDir) and recycle bins (#recycle).
    return name.startswith((".", "@", "#"))


def scan_segments(root: Path, exclude: Path | None = None) -> list[Segment]:
    """Find every supported segment under root. System folders and `exclude` (an output folder inside the input) are skipped."""
    segments: list[Segment] = []
    exclude_real = os.path.realpath(exclude) if exclude else None
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if not _skip_dir(d) and os.path.realpath(os.path.join(dirpath, d)) != exclude_real
        )
        for filename in filenames:
            if not filename.lower().endswith(".mp4") or filename.startswith("."):
                continue
            segment = parse_segment(Path(dirpath) / filename, root)
            if segment is not None:
                segments.append(segment)
    segments.sort(key=lambda item: (item.camera, item.start, str(item.path)))
    return segments


def group_by_camera_day(segments: list[Segment]) -> dict[tuple[str, str], list[Segment]]:
    grouped: dict[tuple[str, str], list[Segment]] = defaultdict(list)
    for segment in segments:
        grouped[(segment.camera, segment.day)].append(segment)
    for items in grouped.values():
        items.sort(key=lambda item: (item.start, str(item.path)))
    return dict(sorted(grouped.items()))
