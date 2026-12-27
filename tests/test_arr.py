import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import arr  # noqa: E402


class TestArrHelpers(unittest.TestCase):
    def test_original_language_alpha3_handles_regional_and_special_names(self):
        for name, expected in [
            ("English", "eng"),
            ("Portuguese (Brazil)", "por"),
            ("Spanish (Latino)", "spa"),
            ("Greek", "ell"),
            ("Flemish", "nld"),
            ("Cantonese", "zho"),
            ("Malay", "msa"),
            ("Swahili", "swa"),
        ]:
            self.assertEqual(arr.original_language_alpha3({"originalLanguage": {"name": name}}), expected)

    def test_release_title_appends_abridged_speed_token(self):
        self.assertEqual(
            arr.release_title("Movie (2024) [1080p]", "heavy"),
            "Movie (2024) [1080p].ABRIDGED.HEAVY.HEVC",
        )
        self.assertEqual(
            arr.release_title("Movie.2024.1080p-SPARKS", "medium", video_codec="h264"),
            "Movie.2024.1080p-SPARKS.ABRIDGED.MEDIUM.H264",
        )


if __name__ == "__main__":
    unittest.main()
