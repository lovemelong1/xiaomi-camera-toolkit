"""End-to-end run on tiny generated recordings. Needs ffmpeg/ffprobe on PATH; skipped otherwise."""
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest import TestCase, main, skipUnless

from xiaomi_camera_toolkit.cli import parser, run_once
from xiaomi_camera_toolkit.ffmpeg import comment_tag, frame_count, valid_video
from xiaomi_camera_toolkit.timelapse import FRAMES_TAG, SMOOTH_TAG

HAS_FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


def make_clip(path: Path, seconds: int = 6, video: str = "libx264", audio: str = "pcm_alaw") -> None:
    # 20fps with a keyframe every 2s. Real cameras record H.264 or HEVC with A-law (older models)
    # or Opus (newer models) audio.
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = "48000" if audio == "libopus" else "8000"
    keyframes = ["-x265-params", "keyint=40:min-keyint=40:log-level=error"] if video == "libx265" else ["-g", "40"]
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=640x360:rate=20:duration={seconds}",
            "-f", "lavfi", "-i", f"sine=duration={seconds}:sample_rate={rate}", "-c:v", video, *keyframes,
            "-pix_fmt", "yuv420p", "-c:a", audio, "-f", "mp4" if audio == "libopus" else "mov", str(path),
        ],
        check=True,
    )


@skipUnless(HAS_FFMPEG, "ffmpeg not installed")
class PipelineTests(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.input = self.tmp / "in"
        self.output = self.tmp / "out"
        day = datetime(2026, 7, 1)
        # Camera A: flat interval files; camera B: hour folders with minute files.
        for hour in (1, 9, 13, 20):
            start = day + timedelta(hours=hour)
            end = start + timedelta(seconds=6)
            make_clip(self.input / "XiaomiCamera_00_A" / f"00_{start:%Y%m%d%H%M%S}_{end:%Y%m%d%H%M%S}.mp4")
            make_clip(self.input / "mac_b" / f"{start:%Y%m%d%H}" / f"00M00S_{int(start.timestamp())}.mp4")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_tool(self, *extra):
        args = parser().parse_args(
            ["--input", str(self.input), "--output", str(self.output), "--min-age-minutes", "0", *extra]
        )
        return run_once(args)

    def test_both_keyframe_smooth_per_camera(self):
        self.run_tool("--mode", "both", "--merge-mode", "keyframe", "--timelapse-mode", "smooth")
        for camera in ("XiaomiCamera_00_A", "mac_b"):
            daily = self.output / "日期录像" / camera / "202607" / "20260701.mp4"
            timelapse = self.output / "延时摄影" / camera / "202607" / "20260701.mp4"
            self.assertTrue(valid_video(daily), daily)
            # 4 clips x 3 keyframes each
            self.assertEqual(frame_count(daily), 12)
            self.assertEqual(comment_tag(timelapse), SMOOTH_TAG)
        self.assertFalse((self.output / ".merge-work" / "mac_b" / "20260701").exists())
        self.assertIn("已完成", (self.output / "合并进度.txt").read_text(encoding="utf-8"))

    def test_copy_mode_keeps_every_frame(self):
        self.run_tool("--mode", "merge-day", "--merge-mode", "copy")
        daily = self.output / "日期录像" / "mac_b" / "202607" / "20260701.mp4"
        self.assertEqual(frame_count(daily), 4 * 6 * 20)

    def test_frames_timelapse_without_merge(self):
        self.run_tool("--mode", "timelapse", "--timelapse-mode", "smooth")
        timelapse = self.output / "延时摄影" / "XiaomiCamera_00_A" / "202607" / "20260701.mp4"
        # No daily video to sample from, so the 30-frame fallback is used.
        self.assertEqual(comment_tag(timelapse), FRAMES_TAG)
        # 01:00 is more than 20 minutes from the nearest night sample point, so that clip is skipped.
        self.assertEqual(frame_count(timelapse), 3)

    def test_corrupt_segment_is_skipped(self):
        bad = self.input / "mac_b" / "2026070122" / f"00M00S_{int(datetime(2026, 7, 1, 22).timestamp())}.mp4"
        bad.parent.mkdir(parents=True)
        bad.write_bytes(b"\0" * 4096)
        # 1 of 5 fails: above the 10% limit, so no output yet and finished parts are kept for a retry.
        self.run_tool("--mode", "merge-day", "--merge-mode", "keyframe")
        self.assertFalse((self.output / "日期录像" / "mac_b" / "202607" / "20260701.mp4").exists())
        parts = list((self.output / ".merge-work" / "mac_b" / "20260701").glob("*.mp4"))
        self.assertEqual(len(parts), 4)

    def test_codecs_seen_on_real_cameras(self):
        shutil.rmtree(self.input)
        start = datetime(2026, 7, 1, 10)
        for name, video, audio in [("hevc_opus", "libx265", "libopus"), ("hevc_alaw", "libx265", "pcm_alaw")]:
            for i in range(2):
                a, b = start + timedelta(minutes=10 * i), start + timedelta(minutes=10 * i, seconds=6)
                make_clip(self.input / name / f"00_{a:%Y%m%d%H%M%S}_{b:%Y%m%d%H%M%S}.mp4", video=video, audio=audio)
        for merge_mode in ("keyframe", "copy"):
            out = self.tmp / f"out_{merge_mode}"
            args = parser().parse_args(
                ["--input", str(self.input), "--output", str(out), "--min-age-minutes", "0",
                 "--mode", "merge-day", "--merge-mode", merge_mode]
            )
            run_once(args)
            for name in ("hevc_opus", "hevc_alaw"):
                daily = out / "日期录像" / name / "202607" / "20260701.mp4"
                expected = 2 * 3 if merge_mode == "keyframe" else 2 * 6 * 20
                self.assertEqual(frame_count(daily), expected, (merge_mode, name))

    def test_files_still_being_written_are_left_alone(self):
        args = parser().parse_args(["--input", str(self.input), "--output", str(self.output), "--mode", "timelapse"])
        run_once(args)  # default MIN_AGE_MIN=30 and every clip was just written
        self.assertFalse((self.output / "延时摄影").exists())

    def test_single_camera_uses_plain_layout_and_deletes_sources(self):
        shutil.rmtree(self.input / "mac_b")
        self.run_tool("--mode", "both", "--delete-source", "--keep-days", "0")
        self.assertTrue(valid_video(self.output / "日期录像" / "202607" / "20260701.mp4"))
        self.assertTrue(valid_video(self.output / "延时摄影" / "202607" / "20260701.mp4"))
        self.assertEqual(list(self.input.rglob("*.mp4")), [])


if __name__ == "__main__":
    main()
