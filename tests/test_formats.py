import tempfile
from datetime import datetime
from pathlib import Path
from unittest import TestCase, main

from xiaomi_camera_toolkit.formats import group_by_camera_day, parse_segment, scan_segments
from xiaomi_camera_toolkit.merge import part_args
from xiaomi_camera_toolkit.models import output_path
from xiaomi_camera_toolkit.timelapse import _candidates, smooth_step, weighted_targets


class FormatTests(TestCase):
    def test_flat_interval(self):
        segment = parse_segment(Path("/data/00_20260630000514_20260630001718.mp4"))
        self.assertIsNotNone(segment)
        self.assertEqual(segment.day, "20260630")
        self.assertEqual(segment.format_name, "flat_interval")
        self.assertEqual(segment.end, datetime(2026, 6, 30, 0, 17, 18))

    def test_flat_interval_other_sequence_number(self):
        segment = parse_segment(Path("/data/01_20260630000514_20260630001718.mp4"))
        self.assertIsNotNone(segment)
        self.assertEqual(segment.format_name, "flat_interval")

    def test_flat_interval_rejects_bad_date(self):
        self.assertIsNone(parse_segment(Path("/data/00_20261340000514_20261340001718.mp4")))

    def test_hourly_epoch(self):
        segment = parse_segment(Path("/data/2026032013/00M43S_1768395643.mp4"))
        self.assertIsNotNone(segment)
        self.assertEqual(segment.day, "20260320")
        self.assertEqual(segment.start.strftime("%H:%M:%S"), "13:00:43")
        self.assertEqual(segment.format_name, "hourly_epoch")

    def test_device_hourly_epoch(self):
        segment = parse_segment(Path("/data/607ea4aade93/2026032013/59M01S_1768395643.mp4"))
        self.assertIsNotNone(segment)
        self.assertEqual(segment.day, "20260320")
        self.assertEqual(segment.start.strftime("%H:%M:%S"), "13:59:01")

    def test_lowercase_minute_name(self):
        segment = parse_segment(Path("/data/2026032013/05m10s_1768395643.mp4"))
        self.assertEqual(segment.start.strftime("%H:%M:%S"), "13:05:10")

    def test_minute_epoch_without_hour_folder(self):
        segment = parse_segment(Path("/data/xiaomi_camera_videos/01M28S_1787040088.mp4"))
        self.assertIsNotNone(segment)
        self.assertEqual(segment.format_name, "minute_epoch")
        self.assertEqual(segment.start, datetime.fromtimestamp(1787040088))

    def test_minute_epoch_rejects_nonsense_timestamp(self):
        self.assertIsNone(parse_segment(Path("/data/01M28S_123456789.mp4")))

    def test_unrelated_files_are_ignored(self):
        self.assertIsNone(parse_segment(Path("/data/holiday.mp4")))
        self.assertIsNone(parse_segment(Path("/data/2026032013/00M43S_1768395643.jpg")))


class CameraTests(TestCase):
    def test_camera_is_folder_relative_to_root(self):
        root = Path("/in")
        flat = parse_segment(root / "XiaomiCamera_00_ABC/00_20260701100000_20260701101000.mp4", root)
        dual = parse_segment(root / "XiaomiCamera_01_DEF/1/00_20260701100000_20260701101000.mp4", root)
        hourly = parse_segment(root / "xiaomi_camera_videos/607ea4aade93/2026070110/00M00S_1782871200.mp4", root)
        bare = parse_segment(root / "2026070110/00M00S_1782871200.mp4", root)
        self.assertEqual(flat.camera, "XiaomiCamera_00_ABC")
        self.assertEqual(dual.camera, "XiaomiCamera_01_DEF/1")
        self.assertEqual(hourly.camera, "xiaomi_camera_videos/607ea4aade93")
        self.assertEqual(bare.camera, "")

    def test_scan_groups_by_camera_and_skips_hidden_and_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = [
                "XiaomiCamera_00_A/00_20260701100000_20260701101000.mp4",
                "XiaomiCamera_00_A/00_20260702100000_20260702101000.mp4",
                "mac1/2026070110/00M00S_1782871200.mp4",
                ".merge-work/00_20260701100000_20260701101000.mp4",
                "XiaomiCamera_00_A/@eaDir/00_20260701100000_20260701101000.mp4",
                "#recycle/00_20260701100000_20260701101000.mp4",
                "out/00_20260701100000_20260701101000.mp4",
            ]
            for name in files:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes(b"x")
            groups = group_by_camera_day(scan_segments(root, exclude=root / "out"))
            self.assertEqual(
                sorted(groups),
                [("XiaomiCamera_00_A", "20260701"), ("XiaomiCamera_00_A", "20260702"), ("mac1", "20260701")],
            )

    def test_output_path_layout(self):
        root = Path("/out")
        self.assertEqual(output_path(root, "延时摄影", "20260701"), root / "延时摄影/202607/20260701.mp4")
        self.assertEqual(
            output_path(root, "日期录像", "20260701", "XiaomiCamera_01_X/1", split=True),
            root / "日期录像/XiaomiCamera_01_X_1/202607/20260701.mp4",
        )
        self.assertEqual(
            output_path(root, "日期录像", "20260701", "XiaomiCamera_01_X/1", split=False),
            root / "日期录像/202607/20260701.mp4",
        )


class TimelapseTests(TestCase):
    def test_weighted_targets_cover_full_day(self):
        targets = weighted_targets("20260701", 30)
        self.assertEqual(len(targets), 30)
        self.assertLess(targets[0].hour, 6)
        self.assertGreaterEqual(targets[-1].hour, 18)

    def test_candidates_skip_gaps_and_prefer_nearest_start(self):
        a = parse_segment(Path("/data/00_20260701100000_20260701101000.mp4"))
        b = parse_segment(Path("/data/00_20260701101000_20260701102000.mp4"))
        self.assertEqual(_candidates([a, b], datetime(2026, 7, 1, 10, 9), 1200), [b, a])
        self.assertEqual(_candidates([a, b], datetime(2026, 7, 1, 14, 0), 1200), [])

    def test_smooth_step(self):
        self.assertEqual(smooth_step(14615, 600), 24)  # one keyframe-merged day
        self.assertEqual(smooth_step(50, 600), 1)
        self.assertEqual(smooth_step(0, 600), 1)


class MergeArgsTests(TestCase):
    def test_keyframe_mode_only_decodes_keyframes(self):
        args = part_args(Path("in.mp4"), Path("out.mp4"), "keyframe", 1920, 30, 10)
        self.assertIn("-discard", args)
        self.assertIn("-an", args)

    def test_encode_mode_keeps_audio_as_aac(self):
        args = part_args(Path("in.mp4"), Path("out.mp4"), "encode", 1280, 28, 10)
        self.assertNotIn("-discard", args)
        self.assertIn("aac", args)


if __name__ == "__main__":
    main()
