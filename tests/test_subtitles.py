import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

from abridge_core import subtitles  # noqa: E402


class TestSubtitles(unittest.TestCase):
    def test_parse_subtitles_keeps_numeric_dialogue_and_skips_sequence_index(self):
        srt = (
            "1\n00:00:01,000 --> 00:00:02,000\n1984\n\n"
            "2\n00:00:03,000 --> 00:00:04,500\n42\n"
            "3\n00:00:05,000 --> 00:00:06,000\nHello\n"
        )
        with tempfile.NamedTemporaryFile("w", suffix=".srt", delete=False) as f:
            f.write(srt)
            path = f.name
        try:
            entries = subtitles.parse_subtitles(path)
            self.assertEqual(
                entries,
                [
                    (1.0, 2.0, ["1984"]),
                    (3.0, 4.5, ["42"]),
                    (5.0, 6.0, ["Hello"]),
                ],
            )
        finally:
            os.unlink(path)

    def test_sdh_filters_html_ass_tags_and_multiline_brackets(self):
        self.assertTrue(subtitles.is_sdh_line("<i>[sighs]</i>"))
        self.assertTrue(subtitles.is_sdh_line(r"{\an8}(thunder crashes)"))
        self.assertTrue(subtitles.is_sdh_line('<font color="#ffff00">[music]</font>'))
        self.assertTrue(subtitles.is_sdh_line("♪ singing"))
        self.assertFalse(subtitles.is_sdh_line("<i>Hello there</i>"))

        entries = [
            (1.0, 2.0, ["<i>[sighs]</i>"]),
            (3.0, 4.0, ["[dramatic orchestral music", "playing loudly]"]),
            (5.0, 6.0, ["[door slams]", "Hi there"]),
            (7.0, 8.0, ["<i>Wait!</i>"]),
        ]
        kept, dropped = subtitles.filter_sdh(entries)
        self.assertEqual(dropped, 2)
        self.assertEqual(kept, [(5.0, 6.0, ["Hi there"]), (7.0, 8.0, ["<i>Wait!</i>"])])

    def test_language_normalization_2_and_3_letter_codes(self):
        self.assertEqual(subtitles.canonical_lang("en"), "eng")
        self.assertEqual(subtitles.canonical_lang("ENG"), "eng")
        self.assertEqual(subtitles.canonical_lang("fr"), "fra")
        self.assertEqual(subtitles.canonical_lang("fre"), "fra")
        self.assertEqual(subtitles.canonical_lang("ger"), "deu")
        self.assertEqual(subtitles.lang_alpha3_to_alpha2("en"), "en")
        self.assertEqual(subtitles.lang_alpha3_to_alpha2("fre"), "fr")
        self.assertEqual(subtitles.lang_alpha3_to_alpha2("spa"), "es")

    def test_without_partial_tracks_uses_median_and_lazy_counting(self):
        tracks = [
            {"abs_index": 2, "lang": "eng", "title": "Pikey parts", "is_text": True, "forced": False, "events": 80},
            {"abs_index": 3, "lang": "eng", "title": "", "is_text": True, "forced": False, "events": 900},
            # First alt track is an SDH track with 2x cues; median of non-HI alt tracks should be 950.
            {"abs_index": 4, "lang": "spa", "title": "SDH", "is_text": True, "forced": False, "events": 2000},
            {"abs_index": 5, "lang": "fra", "title": "", "is_text": True, "forced": False, "events": 950},
            {"abs_index": 6, "lang": "deu", "title": "", "is_text": True, "forced": False, "events": 980},
        ]
        kept = subtitles._without_partial_tracks(tracks[:2], tracks, "eng")
        self.assertEqual([t["abs_index"] for t in kept], [3])

        # Single match must NOT invoke expensive full-file packet counting.
        single = [{"abs_index": 2, "lang": "eng", "title": "", "is_text": True, "forced": False, "events": None}]
        with mock.patch.object(subtitles, "count_subtitle_events") as m_count:
            subtitles._without_partial_tracks(single, single + tracks[2:], "eng", input_path="/fake.mkv")
            m_count.assert_not_called()

    def test_darken_transparent_palette_handles_truncated_sup(self):
        # Truncated PDS segment declaring size 100 with only 10 bytes present should not raise IndexError.
        data = b"PG" + b"\x00" * 8 + bytes([0x14]) + (100).to_bytes(2, "big") + b"\x00\x00" + bytes([0, 235, 128, 128, 0])
        with tempfile.NamedTemporaryFile("wb", suffix=".sup", delete=False) as f:
            f.write(data)
            path = f.name
        try:
            subtitles.darken_transparent_palette_entries(path)
            patched = Path(path).read_bytes()
            # Bright transparent entry (Y=235, A=0) darkened to Y=0x10.
            self.assertEqual(patched[16:19], b"\x10\x80\x80")
        finally:
            os.unlink(path)

    def test_ocr_pgs_subtitle_caches_untouched_srt_and_invalidates_on_change(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            src = td / "movie.mkv"
            src.write_bytes(b"original-video-bytes")
            cache_dir = td / "ocr_cache"
            t1, t2, t3 = td / "run1", td / "run2", td / "run3"
            for d in (t1, t2, t3):
                d.mkdir()

            run_calls = []

            def fake_run(cmd, capture=False, env=None):
                run_calls.append(cmd)
                if cmd[0] == "ffmpeg":
                    Path(cmd[-1]).write_bytes(b"PG\x00\x00")
                else:
                    # pgsrip writes matching .srt beside .sup
                    sup = Path(cmd[3])
                    sup.with_suffix(".srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHello cached\n")
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch.dict(os.environ, {"ABRIDGERR_OCR_CACHE_DIR": str(cache_dir)}), \
                 mock.patch.object(subtitles.subprocess, "run", return_value=mock.Mock(returncode=0, stderr="")), \
                 mock.patch.object(subtitles, "run", side_effect=fake_run), \
                 mock.patch.object(subtitles, "darken_transparent_palette_entries"), \
                 mock.patch.object(subtitles, "fix_ocr_music_notes"):
                # 1) First run invokes ffmpeg + pgsrip and populates cache
                out1 = subtitles.ocr_pgs_subtitle(str(src), 3, "eng", str(t1))
                self.assertIsNotNone(out1)
                self.assertIn("Hello cached", Path(out1).read_text())
                self.assertEqual(len(run_calls), 2)
                self.assertEqual(len(list(cache_dir.glob("*.srt"))), 1)

                # 2) Second run hits cache without invoking ffmpeg or pgsrip
                out2 = subtitles.ocr_pgs_subtitle(str(src), 3, "eng", str(t2))
                self.assertIsNotNone(out2)
                self.assertIn("Hello cached", Path(out2).read_text())
                self.assertEqual(len(run_calls), 2)

                # 3) File upgrade (size changes) invalidates cache and re-OCRs
                src.write_bytes(b"upgraded-remux-video-bytes-longer")
                out3 = subtitles.ocr_pgs_subtitle(str(src), 3, "eng", str(t3))
                self.assertIsNotNone(out3)
                self.assertEqual(len(run_calls), 4)


if __name__ == "__main__":
    unittest.main()
