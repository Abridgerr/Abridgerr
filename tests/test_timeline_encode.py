import sys
import unittest
from fractions import Fraction
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

from abridge_core import encode, timeline  # noqa: E402


class TestTimelineAndEncode(unittest.TestCase):
    def test_derive_speeds_standard_and_hfr(self):
        # Standard 23.976fps unchanged
        self.assertEqual(timeline.derive_speeds(Fraction(24000, 1001)), (1.25, 2.5, 5.0))
        # 29.97fps unchanged
        self.assertEqual(timeline.derive_speeds(Fraction(30000, 1001)), (1.0, 2.0, 4.0))
        # HFR sources never slow dialog below ~1.0x and remain exact ratios against 59.94fps
        target_fps = float(Fraction(60000, 1001))
        for src in (Fraction(48000, 1001), Fraction(50, 1), Fraction(60000, 1001), Fraction(60, 1)):
            d, m, h = timeline.derive_speeds(src)
            self.assertGreaterEqual(d, 0.99, msg=f"src={src} dialog={d}")
            for sp in (d, m, h):
                strat, _ = timeline.resolve_frame_rate_strategy(src, sp, target_fps)
                self.assertIsNotNone(strat, msg=f"src={src} sp={sp} had no clean strategy")

    def test_common_timescale_fits_int_max_for_hfr(self):
        target_fps = float(Fraction(60000, 1001))
        for src in (Fraction(24000, 1001), Fraction(48000, 1001), Fraction(60000, 1001), Fraction(500, 21)):
            tb = encode.compute_common_timescale(src, target_fps)
            self.assertLessEqual(tb, 2_147_483_647)
            self.assertEqual(tb % src.numerator, 0)
            self.assertEqual(tb % 60000, 0)

    def test_snap_segments_merges_adjacent_same_type(self):
        segs = [(0.0, 1.0, True), (1.0, 1.01, False), (1.01, 2.0, True)]
        snapped = timeline.snap_segments_to_frame_grid(segs, 24.0, frame_quantum=2)
        self.assertEqual(len(snapped), 1)
        self.assertTrue(snapped[0][2])

    def test_video_encode_args_10bit_hevc_and_bframes(self):
        _, vf, codec_args = encode.video_encode_args("qsv", video_codec="hevc", qsv_quality=20)
        self.assertIn("vpp_qsv=format=p010le", vf)
        self.assertIn("hevc_qsv", codec_args)
        self.assertIn("main10", codec_args)
        self.assertIn("medium", codec_args)
        self.assertIn("-bf", codec_args)
        self.assertEqual(codec_args[codec_args.index("-bf") + 1], "3")
        self.assertEqual(codec_args[codec_args.index("-global_quality") + 1], "20")

        _, vf_10src, _ = encode.video_encode_args("qsv", video_codec="hevc", qsv_quality=20, source_is_10bit=True)
        self.assertIn("format=p010le,hwupload", vf_10src)
        self.assertNotIn("vpp_qsv", vf_10src)

        _, vf_cpu, cpu_args = encode.video_encode_args("cpu", video_codec="hevc", crf=20)
        self.assertIn("yuv420p10le", vf_cpu)
        self.assertIn("libx265", cpu_args)
        self.assertNotIn("-bf", cpu_args)

        _, vf_h264, h264_args = encode.video_encode_args("qsv", video_codec="h264", qsv_quality=20)
        self.assertIn("format=nv12", vf_h264)
        self.assertIn("h264_qsv", h264_args)
        self.assertNotIn("main10", h264_args)

    def test_plan_segment_frame_counts_exact_ratios(self):
        src_fps = Fraction(24000, 1001)
        target_fps = float(Fraction(60000, 1001))
        d, m, h = timeline.derive_speed_fractions(src_fps, Fraction(60000, 1001))
        # 24 frames (1.001s) each of dialog (dup 2), medium (passthrough), heavy (decimate 2)
        t1 = float(Fraction(24) / src_fps)
        t2 = float(Fraction(48) / src_fps)
        t3 = float(Fraction(72) / src_fps)
        plan = encode.plan_segment_frame_counts([(0.0, t1, d), (t1, t2, m), (t2, t3, h)], src_fps, target_fps)
        self.assertEqual([p["in_frames"] for p in plan], [24, 24, 24])
        self.assertEqual([p["planned_out_frames"] for p in plan], [48, 24, 12])
        self.assertEqual([p["strategy"] for p in plan], ["duplicate", "passthrough", "decimate"])

    def test_resolve_encoder_auto_reaches_nvenc_and_falls_back_to_cpu(self):
        with mock.patch.object(encode, "probe_encoder", side_effect=lambda v, c, d="", bit_depth=None: v == "nvenc"):
            self.assertEqual(encode.resolve_encoder("auto", "hevc"), "nvenc")
        with mock.patch.object(encode, "probe_encoder", return_value=False):
            self.assertEqual(encode.resolve_encoder("auto", "hevc"), "cpu")


if __name__ == "__main__":
    unittest.main()
