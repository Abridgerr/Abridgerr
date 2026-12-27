import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

from abridge_core.activity import _resample_linear, _scale_linear  # noqa: E402
from abridge_core.analyze import downsample_timeline  # noqa: E402
from db import Database  # noqa: E402
import migrate  # noqa: E402
from movielens import MovieLensClient, parse_session_cookie  # noqa: E402
from ratings import _best_rt_hit, compute_rating_ttl_seconds  # noqa: E402
from rules import evaluate_movie_speed  # noqa: E402
from sync import LibrarySyncer, build_episode_target_path, build_movie_target_path  # noqa: E402
from worker import EncodeWorker, EventBroadcaster  # noqa: E402


class _FakeSourceRadarr:
    def __init__(self, movies):
        self._movies = movies

    def movies(self):
        return self._movies


class _FakeSourceSonarr:
    def __init__(self, series, files, episodes):
        self._series = series
        self._files = files
        self._episodes = episodes

    def series(self):
        return self._series

    def episode_files(self, series_id):
        return self._files.get(series_id, [])

    def episodes(self, series_id):
        return self._episodes.get(series_id, [])


class TestNativeBackend(unittest.TestCase):
    def test_downsample_timeline(self):
        # First half gap, second half dialog
        segs = [(0.0, 50.0, True), (50.0, 100.0, False)]
        bins = downsample_timeline(segs, 100.0, bins=10)
        self.assertEqual(bins[:5], [0.0, 0.0, 0.0, 0.0, 0.0])
        self.assertEqual(bins[5:], [1.0, 1.0, 1.0, 1.0, 1.0])
        scaled = _scale_linear([0.4, 1.0, 2.2], 0.4, 2.2)
        self.assertEqual(scaled[0], 0.0)
        self.assertEqual(scaled[-1], 1.0)
        self.assertAlmostEqual(scaled[1], 0.333, places=2)
        resamp = _resample_linear([0.0, 1.0], 4)
        self.assertEqual(len(resamp), 4)
        self.assertLess(resamp[0], resamp[-1])

    def test_target_path_mirroring(self):
        movie = {
            "title": "Dune",
            "year": 2021,
            "source_folder": "Dune (2021)",
            "source_rel_path": "Dune (2021).mkv",
            "source_path": "/mnt/media/movies/Dune (2021)/Dune (2021).mkv",
            "source_scene_name": "Dune.2021.1080p.BluRay-SPARKS",
            "source_release_group": "SPARKS",
        }
        out = build_movie_target_path("/mnt/media/abridged-movies", movie, "heavy")
        self.assertEqual(out, "/mnt/media/abridged-movies/Dune (2021)/Dune (2021).ABRIDGED.HEAVY.HEVC.mkv")
        out_h264 = build_movie_target_path("/mnt/media/abridged-movies", movie, "heavy", video_codec="h264")
        self.assertEqual(out_h264, "/mnt/media/abridged-movies/Dune (2021)/Dune (2021).ABRIDGED.HEAVY.H264.mkv")

        series = {"title": "Severance", "source_folder": "Severance (2022)"}
        ep = {
            "source_rel_path": "Season 01/Severance.S01E01.1080p-NTb.mkv",
            "source_path": "/mnt/media/shows/Severance (2022)/Season 01/Severance.S01E01.1080p-NTb.mkv",
            "source_scene_name": "",
            "source_release_group": "NTb",
        }
        ep_out = build_episode_target_path("/mnt/media/abridged-shows", series, ep, "medium")
        self.assertEqual(
            ep_out,
            "/mnt/media/abridged-shows/Severance (2022)/Season 01/Severance.S01E01.1080p-NTb.ABRIDGED.MEDIUM.HEVC.mkv",
        )

    def test_legacy_radarr_migration_adopts_exclusions_and_existing_files(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            radarr_dir = td / "config" / "radarr"
            radarr_dir.mkdir(parents=True)
            abridged_root = td / "abridged-movies"
            existing_file = abridged_root / "Gladiator II (2024)" / "Gladiator.II.2024.ABRIDGED.MEDIUM-GRP.mp4"
            existing_file.parent.mkdir(parents=True)
            existing_file.write_bytes(b"mp4data")

            # Build minimal legacy radarr.db
            con = sqlite3.connect(str(radarr_dir / "radarr.db"))
            con.executescript("""
                CREATE TABLE ImportExclusions (Id INTEGER, TmdbId INTEGER);
                CREATE TABLE QualityProfiles (Id INTEGER, Name TEXT);
                CREATE TABLE Tags (Id INTEGER, Label TEXT);
                CREATE TABLE MovieMetadata (Id INTEGER, TmdbId INTEGER);
                CREATE TABLE MovieFiles (Id INTEGER, RelativePath TEXT, Size INTEGER);
                CREATE TABLE Movies (Id INTEGER, Path TEXT, Monitored INTEGER, QualityProfileId INTEGER,
                                     Tags TEXT, MovieFileId INTEGER, MovieMetadataId INTEGER);
            """)
            con.execute("INSERT INTO ImportExclusions VALUES (1, 999)")
            con.execute("INSERT INTO QualityProfiles VALUES (2, 'Medium')")
            con.execute("INSERT INTO Tags VALUES (1, 'abridgerr-lang-es'), (2, 'runtime-118-24-12')")
            con.execute("INSERT INTO MovieMetadata VALUES (1, 558449)")
            con.execute("INSERT INTO MovieFiles VALUES (10, 'Gladiator.II.2024.ABRIDGED.MEDIUM-GRP.mp4', 7)")
            con.execute(
                "INSERT INTO Movies VALUES (1, ?, 1, 2, '[1, 2]', 10, 1)",
                (str(existing_file.parent),),
            )
            con.commit()
            con.close()

            db = Database(td / "config" / "abridgerr.db")
            bc = EventBroadcaster()
            worker = EncodeWorker(db, td / "downloads", {"radarr": abridged_root}, bc)
            src = _FakeSourceRadarr([
                {
                    "id": 1, "tmdbId": 558449, "title": "Gladiator II", "year": 2024, "runtime": 148,
                    "hasFile": True, "path": "/movies/Gladiator II (2024)",
                    "originalLanguage": {"name": "English"},
                    "movieFile": {"id": 50, "path": "/movies/Gladiator II (2024)/g2.mkv",
                                  "relativePath": "g2.mkv", "size": 1000, "dateAdded": "2026-01-01T00:00:00Z"},
                },
                {
                    "id": 2, "tmdbId": 999, "title": "Excluded Movie", "year": 2020, "runtime": 100,
                    "hasFile": True, "path": "/movies/Excluded (2020)",
                    "originalLanguage": {"name": "English"},
                    "movieFile": {"id": 51, "path": "/movies/Excluded (2020)/ex.mkv",
                                  "relativePath": "ex.mkv", "size": 1000, "dateAdded": "2026-01-01T00:00:00Z"},
                },
            ])
            syncer = LibrarySyncer(db, {"radarr": src}, {"radarr": abridged_root}, td / "config", worker, bc)
            syncer.sync_all()

            g2 = db.get_movie(558449)
            self.assertEqual(g2["status"], "completed")
            self.assertEqual(g2["speed"], "medium")
            self.assertEqual(g2["lang_override"], "spa")
            self.assertEqual(g2["runtimes"], {"light": 118.0, "medium": 94.0, "heavy": 82.0})
            self.assertEqual(g2["output_path"], str(existing_file))

            ex = db.get_movie(999)
            self.assertEqual(ex["speed"], "off")
            self.assertEqual(ex["status"], "skipped")
            # Neither should be queued for encoding!
            self.assertEqual(db.list_jobs()["queued"], [])
            db.close()

    def test_worker_executes_job_and_moves_to_target(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            fake_abridge = td / "fake_abridge.py"
            fake_abridge.write_text(
                "import argparse, json\n"
                "from pathlib import Path\n"
                "ap = argparse.ArgumentParser()\n"
                "ap.add_argument('src'); ap.add_argument('out')\n"
                "ap.add_argument('--events-file'); ap.add_argument('--temp-dir')\n"
                "args, _ = ap.parse_known_args()\n"
                "out = Path(args.out) / 'Sample.ABRIDGED.HEAVY.HEVC.mkv'\n"
                "out.write_bytes(b'encoded-video')\n"
                "Path(args.events_file).write_text(\n"
                "  json.dumps({'event': 'segments_built', 'total': 2}) + '\\n' +\n"
                "  json.dumps({'event': 'segment_done', 'index': 0, 'completed': 1, 'total': 2}) + '\\n' +\n"
                "  json.dumps({'event': 'segment_done', 'index': 1, 'completed': 2, 'total': 2}) + '\\n' +\n"
                "  json.dumps({'event': 'completed', 'output_path': str(out), 'summary': 'saved 40%', "
                "'runtimes': {'light': 80.0, 'medium': 65.0, 'heavy': 55.0}, "
                "'timeline': [0.0, 1.0, 0.0], 'dialog_pct': 45.0, 'final_duration_sec': 3300.0, "
                "'encoder_used': 'cpu'}) + '\\n'\n"
                ")\n"
                "print('ok')\n"
            )
            db = Database(td / "abridgerr.db")
            abridged_root = td / "abridged-movies"
            bc = EventBroadcaster()
            worker = EncodeWorker(db, td / "downloads", {"radarr": abridged_root}, bc, abridge_script=fake_abridge)

            db.upsert_movie({
                "tmdb_id": 10, "source_id": 1, "title": "Sample", "year": 2025, "runtime_min": 100,
                "original_language": "eng", "source_file_id": 77,
                "source_path": "/src/Sample.mkv", "source_rel_path": "Sample.mkv",
                "source_folder": "Sample (2025)", "source_size": 5000, "speed": "heavy",
            })
            target = abridged_root / "Sample (2025)" / "Sample.ABRIDGED.HEAVY.mp4"
            job = db.enqueue_job({
                "media_type": "movie", "media_key": "10", "title": "Sample (2025)",
                "source_path": "/src/Sample.mkv", "target_path": str(target),
                "speed": "heavy", "lang": "eng", "source_size": 5000,
            })
            worker._run_job(job)

            self.assertTrue(target.is_file())
            self.assertEqual(target.read_bytes(), b"encoded-video")
            m = db.get_movie(10)
            self.assertEqual(m["status"], "completed")
            self.assertEqual(m["abridged_runtime_min"], 55.0)
            self.assertEqual(m["timeline"], [0.0, 1.0, 0.0])
            self.assertEqual(m["saved_min"], 45.0)
            j = db.get_job(job["id"])
            self.assertEqual(j["status"], "completed")
            self.assertEqual(j["encoder_used"], "cpu")
            db.close()

    def test_sonarr_episode_hierarchy_and_season_overrides(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            db = Database(td / "abridgerr.db")
            db.upsert_series({
                "tvdb_id": 200, "source_id": 5, "title": "Test Show", "year": 2024,
                "runtime_min": 50, "original_language": "eng", "speed": "heavy", "auto_abridge": True,
            })
            db.upsert_episode_file({
                "source_file_id": 1001, "tvdb_id": 200, "season_number": 1, "episode_numbers": [1, 2],
                "episode_title": "Pilot Part 1 / Part 2", "source_path": "/tv/S01E01E02.mkv",
                "source_rel_path": "Season 01/S01E01E02.mkv", "runtime_min": 90,
            })
            db.upsert_episode_file({
                "source_file_id": 1002, "tvdb_id": 200, "season_number": 2, "episode_numbers": [1],
                "episode_title": "Season 2 Premiere", "source_path": "/tv/S02E01.mkv",
                "source_rel_path": "Season 02/S02E01.mkv", "runtime_min": 50,
            })
            db.set_season_speed(200, 1, "off")
            detail = db.get_series_detail(200)
            self.assertEqual(len(detail["seasons"]), 2)
            self.assertEqual(detail["seasons"][0]["effective_speed"], "off")
            self.assertEqual(detail["seasons"][0]["episodes"][0]["effective_speed"], "off")
            self.assertEqual(detail["seasons"][1]["effective_speed"], "heavy")
            self.assertEqual(detail["seasons"][1]["episodes"][0]["effective_speed"], "heavy")
            db.close()

    def test_movielens_cookie_parser_and_sorting(self):
        netscape = (
            "# Netscape HTTP Cookie File\n"
            ".movielens.org\tTRUE\t/\tTRUE\t2147483647\tml4_session\tabc123_def456-7890\n"
        )
        self.assertEqual(parse_session_cookie(netscape), "abc123_def456-7890")
        json_arr = json.dumps([{"domain": ".movielens.org", "name": "ml4_session", "value": "tok_json_123"}])
        self.assertEqual(parse_session_cookie(json_arr), "tok_json_123")
        self.assertEqual(parse_session_cookie("ml4_session=tok_plain_456"), "tok_plain_456")
        self.assertEqual(parse_session_cookie("bare_token_value_1234567890"), "bare_token_value_1234567890")

        client = MovieLensClient("/nonexistent")
        results = [
            {"movie": {"movieId": 1, "tmdbMovieId": 111, "imdbMovieId": "0000111", "title": "Wrong", "releaseYear": "2024"}},
            {"movie": {"movieId": 2, "tmdbMovieId": 222, "imdbMovieId": "0000222", "title": "Right", "releaseYear": "2024"}},
        ]
        hit = client._pick_match(results, "Wrong", 2024, tmdb_id=222)
        self.assertEqual(hit["movie"]["movieId"], 2)

        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "abridgerr.db")
            for tid, title, pred in ((1, "Low", 2.5), (2, "High", 4.3), (3, "Unrated", None)):
                db.upsert_movie({
                    "tmdb_id": tid, "source_id": tid, "title": title, "year": 2025,
                    "runtime_min": 100, "source_file_id": tid, "source_path": f"/{tid}.mkv",
                    "source_rel_path": f"{tid}.mkv", "source_folder": title,
                })
                if pred is not None:
                    db.update_movie(tid, ml_prediction=pred, ml_num_ratings=50, ml_checked_at=1.0)
            self.assertEqual([m["title"] for m in db.list_movies(sort="ml_desc")], ["High", "Low", "Unrated"])
            self.assertEqual([m["title"] for m in db.list_movies(sort="ml_asc")], ["Low", "High", "Unrated"])
            db.close()

    def test_adaptive_rating_ttl_and_rt_matching(self):
        # Reference timestamp: 2026-12-21T12:00:00Z
        now = 1797854400.0
        # Brand-new release with no score yet -> 12h
        self.assertEqual(
            compute_rating_ttl_seconds(votes=200, release_date="2026-12-15", has_score=False, scale="imdb", now=now),
            12 * 3600,
        )
        # Brand-new release with score -> 24h
        self.assertEqual(
            compute_rating_ttl_seconds(votes=8000, release_date="2026-12-15", has_score=True, scale="imdb", now=now),
            24 * 3600,
        )
        # Older movie with very few votes still refreshes daily (24h)
        self.assertEqual(
            compute_rating_ttl_seconds(votes=15, year=2018, has_score=True, scale="movielens", now=now),
            24 * 3600,
        )
        # Older classic with huge vote count settles to max_days (30d)
        self.assertEqual(
            compute_rating_ttl_seconds(votes=500000, year=2001, has_score=True, scale="imdb", max_days=30, now=now),
            30 * 86400,
        )
        # RT title+year matcher picks right year over remake
        hits = [
            {"title": "Dune", "releaseYear": "1984", "vanity": "dune", "rottenTomatoes": {"criticsScore": 36}},
            {"title": "Dune", "releaseYear": "2021", "vanity": "dune_2021", "rottenTomatoes": {"criticsScore": 83}},
        ]
        self.assertEqual(_best_rt_hit(hits, "Dune", year=2021)["vanity"], "dune_2021")

    def test_analyze_job_queues_with_priority_and_does_not_overwrite_movie_status(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            db = Database(td / "abridgerr.db")
            bc = EventBroadcaster()
            worker = EncodeWorker(db, td / "scratch", {"radarr": td / "out"}, bc)
            src = td / "sample.mkv"
            src.write_bytes(b"fake")
            db.upsert_movie({
                "tmdb_id": 42, "source_id": 1, "title": "Test Film", "year": 2025,
                "runtime_min": 100, "original_language": "eng", "source_file_id": 1,
                "source_path": str(src), "source_rel_path": "sample.mkv",
                "source_folder": "Test Film (2025)", "speed": "off", "status": "skipped",
            })
            # Queue an encode job (priority 0) and an analyze job (priority 10) for the same movie
            enc_j = db.enqueue_job({
                "job_type": "encode", "media_type": "movie", "media_key": "42",
                "title": "Test Film", "source_path": str(src), "target_path": str(td / "out.mp4"),
                "speed": "heavy", "lang": "eng", "priority": 0,
            })
            an_j = db.enqueue_job({
                "job_type": "analyze", "media_type": "movie", "media_key": "42",
                "title": "Test Film", "source_path": str(src), "target_path": "",
                "speed": "off", "lang": "eng", "priority": 10,
            })
            # Both exist simultaneously (different job_type) and analyze runs first
            self.assertNotEqual(enc_j["id"], an_j["id"])
            self.assertEqual(db.next_queued_job()["id"], an_j["id"])
            # Cancelling encode jobs leaves analyze job queued
            db.cancel_queued_for_media("movie", "42", job_type="encode")
            self.assertEqual(db.get_job(enc_j["id"])["status"], "cancelled")
            self.assertEqual(db.get_job(an_j["id"])["status"], "queued")
            # Cancelling an analyze job leaves movie status untouched
            worker.cancel_job(an_j["id"])
            self.assertEqual(db.get_movie(42)["status"], "skipped")
            db.close()

    def test_auto_speed_rules_evaluation_and_deferred_wait(self):
        rules = [
            {"id": "r1", "enabled": True, "field": "genre", "op": "contains", "value": "Horror", "speed": "light"},
            {"id": "r2", "enabled": True, "field": "movielens", "op": "gte", "value": 7.0, "speed": "medium"},
        ]
        # Genre matches immediately even before MovieLens has checked the movie
        sp, rule, wait = evaluate_movie_speed(
            {"genres": ["Horror", "Thriller"], "ml_prediction": None, "ml_checked_at": 0},
            rules, "heavy", movielens_enabled=True,
        )
        self.assertEqual((sp, rule["id"], wait), ("light", "r1", None))

        # Non-horror movie waits for MovieLens if MovieLens is enabled and unchecked
        sp, rule, wait = evaluate_movie_speed(
            {"genres": ["Drama"], "ml_prediction": None, "ml_checked_at": 0},
            rules, "heavy", movielens_enabled=True,
        )
        self.assertEqual((sp, rule, wait), (None, None, "movielens"))

        # MovieLens 3.6/5 -> 7.2/10 >= 7.0 -> medium
        sp, rule, wait = evaluate_movie_speed(
            {"genres": ["Drama"], "ml_prediction": 3.6, "ml_checked_at": 100.0},
            rules, "heavy", movielens_enabled=True,
        )
        self.assertEqual((sp, rule["id"], wait), ("medium", "r2", None))

        # MovieLens 3.2/5 -> 6.4/10 < 7.0 -> falls back to default (heavy)
        sp, rule, wait = evaluate_movie_speed(
            {"genres": ["Drama"], "ml_prediction": 3.2, "ml_checked_at": 100.0},
            rules, "heavy", movielens_enabled=True,
        )
        self.assertEqual((sp, rule, wait), ("heavy", None, None))

    def test_switching_speed_while_encoding_cancels_running_and_queues_new(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            db = Database(td / "abridgerr.db")
            bc = EventBroadcaster()
            worker = EncodeWorker(db, td / "scratch", {"radarr": td / "out"}, bc)
            syncer = LibrarySyncer(db, {}, {"radarr": td / "out"}, td, worker, bc)
            db.upsert_movie({
                "tmdb_id": 77, "source_id": 7, "title": "Active Film", "year": 2025,
                "runtime_min": 100, "original_language": "eng", "source_file_id": 1,
                "source_path": "/src/Active.mkv", "source_rel_path": "Active.mkv",
                "source_folder": "Active Film (2025)", "speed": "medium", "status": "encoding",
            })
            med_job = db.enqueue_job({
                "media_type": "movie", "media_key": "77", "title": "Active Film (2025)",
                "source_path": "/src/Active.mkv",
                "target_path": str(td / "out" / "Active Film (2025)" / "Active.ABRIDGED.MEDIUM.mp4"),
                "speed": "medium", "lang": "eng",
            })
            db.update_job(med_job["id"], status="encoding", phase="encoding")
            worker._running_job = db.get_job(med_job["id"])

            # User switches to heavy while medium is actively encoding
            db.update_movie(77, speed="heavy", speed_manual=True)
            heavy_job = syncer.queue_movie(77)

            self.assertNotEqual(heavy_job["id"], med_job["id"])
            self.assertEqual(heavy_job["speed"], "heavy")
            self.assertEqual(heavy_job["status"], "queued")
            self.assertIn(med_job["id"], worker._cancelled_ids)

            # When cancelled medium unwinds, movie stays queued (not idle)
            worker._reset_media_status_after_cancel(med_job)
            self.assertEqual(db.get_movie(77)["status"], "queued")
            self.assertEqual(db.next_queued_job()["id"], heavy_job["id"])
            db.close()

    def test_studio_card_detects_first_stable_logo_and_captures_jpeg(self):
        import subprocess
        from abridge_core.studio import detect_studio_card_timestamp, extract_studio_card

        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            clip = td / "intro.mkv"
            # 2s black -> 3s first static logo -> 2s motion wipe -> 3s second static logo (no black between)
            cmd = [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=black:s=320x180:d=2:r=24",
                "-f", "lavfi", "-i", "color=c=black:s=320x180:d=3:r=24,drawbox=x=90:y=50:w=140:h=80:color=white:t=fill",
                "-f", "lavfi", "-i", "testsrc2=s=320x180:d=2:r=24",
                "-f", "lavfi", "-i", "color=c=black:s=320x180:d=3:r=24,drawbox=x=40:y=30:w=240:h=120:color=white:t=fill",
                "-filter_complex", "[0:v][1:v][2:v][3:v]concat=n=4:v=1:a=0[v]",
                "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip),
            ]
            subprocess.run(cmd, check=True)

            ts = detect_studio_card_timestamp(str(clip), scan_sec=12.0)
            # Must land on the FIRST stable logo [2.0, 5.0], not the second [7.0, 10.0]
            self.assertGreaterEqual(ts, 2.0)
            self.assertLessEqual(ts, 5.2)

            out_jpg = td / "studio_cards" / "123.jpg"
            captured = extract_studio_card(str(clip), str(out_jpg), scan_sec=12.0)
            self.assertIsNotNone(captured)
            self.assertTrue(out_jpg.is_file())
            data = out_jpg.read_bytes()
            self.assertTrue(data.startswith(b"\xff\xd8\xff"))

    def test_delete_movie_in_radarr_deletes_blocks_and_cleans_local_state(self):
        class FakeRadarr:
            def __init__(self):
                self.deleted = []

            def delete_movie(self, movie_id, delete_files=True, add_import_exclusion=True):
                self.deleted.append((movie_id, delete_files, add_import_exclusion))

        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            db = Database(td / "abridgerr.db")
            bc = EventBroadcaster()
            out_root = td / "abridged-movies"
            out_file = out_root / "Bad Film (2025)" / "Bad.ABRIDGED.HEAVY.mp4"
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_bytes(b"mp4")
            card = td / "studio_cards" / "555.jpg"
            card.parent.mkdir(parents=True, exist_ok=True)
            card.write_bytes(b"\xff\xd8\xff")

            worker = EncodeWorker(db, td / "scratch", {"radarr": out_root}, bc)
            fake_radarr = FakeRadarr()
            syncer = LibrarySyncer(db, {"radarr": fake_radarr}, {"radarr": out_root}, td, worker, bc)
            db.upsert_movie({
                "tmdb_id": 555, "source_id": 42, "title": "Bad Film", "year": 2025,
                "runtime_min": 95, "original_language": "eng", "source_file_id": 9,
                "source_path": "/src/Bad.mkv", "source_rel_path": "Bad.mkv",
                "source_folder": "Bad Film (2025)", "speed": "heavy", "status": "completed",
            })
            db.update_movie(555, output_path=str(out_file), studio_card_ts=4.0)
            q_job = db.enqueue_job({
                "job_type": "analyze", "media_type": "movie", "media_key": "555",
                "title": "Bad Film (2025)", "source_path": "/src/Bad.mkv",
                "target_path": "", "speed": "heavy", "lang": "eng",
            })

            res = syncer.delete_movie_in_radarr(555)
            self.assertEqual(res, {"deleted": True, "tmdb_id": 555, "title": "Bad Film"})
            self.assertEqual(fake_radarr.deleted, [(42, True, True)])
            self.assertIsNone(db.get_movie(555))
            self.assertFalse(out_file.exists())
            self.assertFalse(out_file.parent.exists())
            self.assertFalse(card.exists())
            self.assertEqual(db.get_job(q_job["id"])["status"], "cancelled")
            db.close()

    def test_cursor_remap_exact_and_bins(self):
        from abridge_core.timeline import remap_time_between_speeds, remap_time_from_bins

        # 0-100s dialog (1.25x), 100-300s gap (2.5x med / 5.0x heavy), 300-400s dialog (1.25x)
        segs = [(0.0, 100.0, False), (100.0, 300.0, True), (300.0, 400.0, False)]
        # At orig_t = 350s:
        #   heavy  = 100/1.25 + 200/5.0 + 50/1.25 = 80 + 40 + 40 = 160s
        #   medium = 100/1.25 + 200/2.5 + 50/1.25 = 80 + 80 + 40 = 200s
        #   light  = 350/1.25 = 280s
        self.assertAlmostEqual(
            remap_time_between_speeds(160.0, "heavy", "medium", segs, 1.25, 2.5, 5.0),
            200.0,
            places=2,
        )
        self.assertAlmostEqual(
            remap_time_between_speeds(200.0, "medium", "heavy", segs, 1.25, 2.5, 5.0),
            160.0,
            places=2,
        )
        self.assertAlmostEqual(
            remap_time_between_speeds(160.0, "heavy", "light", segs, 1.25, 2.5, 5.0),
            280.0,
            places=2,
        )
        # Bins fallback (4 equal 100s bins: [1, 0, 0, 1]) -> same exact values
        self.assertAlmostEqual(
            remap_time_from_bins(160.0, "heavy", "medium", [1.0, 0.0, 0.0, 1.0], 400.0, 1.25, 2.5, 5.0),
            200.0,
            places=2,
        )
        # Original (1x) <-> Medium & Heavy exact remapping
        self.assertAlmostEqual(
            remap_time_between_speeds(200.0, "medium", "original", segs, 1.25, 2.5, 5.0),
            350.0,
            places=2,
        )
        self.assertAlmostEqual(
            remap_time_between_speeds(350.0, "original", "medium", segs, 1.25, 2.5, 5.0),
            200.0,
            places=2,
        )
        self.assertAlmostEqual(
            remap_time_between_speeds(160.0, "heavy", "original", segs, 1.25, 2.5, 5.0),
            350.0,
            places=2,
        )

    def test_original_hardlink_roundtrip_sidecars_and_source_removal_cleanup(self):
        import os
        from sync import hidden_cached_path

        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            db = Database(td / "abridgerr.db")
            bc = EventBroadcaster()
            src_dir = td / "movies" / "Dune (2021)"
            src_dir.mkdir(parents=True)
            src_file = src_dir / "Dune.2021-GRP.mkv"
            src_srt = src_dir / "Dune.2021-GRP.en.srt"
            src_file.write_bytes(b"original-remux-data")
            src_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n")

            out_root = td / "abridged-movies"
            med_file = out_root / "Dune (2021)" / "Dune.2021-GRP.ABRIDGED.MEDIUM.HEVC.mkv"
            med_file.parent.mkdir(parents=True)
            med_file.write_bytes(b"medium-encoded-bytes")

            worker = EncodeWorker(db, td / "scratch", {"radarr": out_root}, bc)
            syncer = LibrarySyncer(db, {}, {"radarr": out_root}, td, worker, bc)
            db.upsert_movie({
                "tmdb_id": 89, "source_id": 9, "title": "Dune", "year": 2021,
                "runtime_min": 155, "original_language": "eng", "source_file_id": 10,
                "source_path": str(src_file), "source_rel_path": "Dune.2021-GRP.mkv",
                "source_folder": "Dune (2021)", "speed": "medium", "status": "completed",
            })
            db.update_movie(
                89, output_path=str(med_file), output_speed="medium",
                abridged_source_file_id=10, output_size=20,
            )

            # 1) Switch Medium -> Original (1x hardlink): hides Medium as dotfile, links original + sidecar
            db.update_movie(89, speed="original", speed_manual=True)
            res = syncer.link_original_movie(89)
            self.assertEqual(res["output_speed"], "original")
            self.assertEqual(res["output_size"], 0)
            orig_out = Path(res["output_path"])
            self.assertEqual(orig_out.name, "Dune.2021-GRP.mkv")
            self.assertTrue(os.path.samefile(src_file, orig_out))
            out_srt = orig_out.parent / "Dune.2021-GRP.en.srt"
            self.assertTrue(out_srt.is_file() and os.path.samefile(src_srt, out_srt))
            self.assertFalse(med_file.exists())
            self.assertTrue(hidden_cached_path(med_file).is_file())
            self.assertEqual(syncer.get_cached_movie_speeds(89), ["medium"])

            # 2) Switch Original -> Medium (cached): unlinks hardlink + sidecar (source untouched!) and restores Medium
            db.update_movie(89, speed="medium", speed_manual=True)
            job = syncer.queue_movie(89)
            self.assertIsNone(job)
            m = db.get_movie(89)
            self.assertEqual(m["output_speed"], "medium")
            self.assertTrue(med_file.is_file())
            self.assertFalse(orig_out.exists())
            self.assertFalse(hidden_cached_path(orig_out).exists())  # Never dotfile-hide an original hardlink
            self.assertFalse(out_srt.exists())
            self.assertTrue(src_file.is_file() and src_srt.is_file())

            # 3) Switch back to Original, then simulate Radarr removing the movie (with delete_on_source_removed=False):
            #    orphaned hardlink must STILL be unlinked so disk space is freed.
            db.update_movie(89, speed="original", speed_manual=True)
            syncer.link_original_movie(89)
            self.assertTrue(orig_out.exists())
            db.update_settings({"delete_on_source_removed": False})
            syncer.sources["radarr"] = _FakeSourceRadarr([])
            syncer._sync_radarr(None)
            self.assertFalse(orig_out.exists())
            self.assertTrue(src_file.is_file())
            db.close()

    def test_dotfile_speed_cache_swap_and_reabridge_purge(self):
        from sync import hidden_cached_path

        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            db = Database(td / "abridgerr.db")
            bc = EventBroadcaster()
            out_root = td / "abridged-movies"
            worker = EncodeWorker(db, td / "scratch", {"radarr": out_root}, bc)
            syncer = LibrarySyncer(db, {}, {"radarr": out_root}, td, worker, bc)

            med_file = out_root / "Dune (2021)" / "Dune.2021-GRP.ABRIDGED.MEDIUM.HEVC.mkv"
            # Also verify backward compatibility when a legacy .mp4 dotfile without codec token is cached
            heavy_hidden = hidden_cached_path(out_root / "Dune (2021)" / "Dune.2021-GRP.ABRIDGED-HEAVY.mp4")
            med_file.parent.mkdir(parents=True, exist_ok=True)
            med_file.write_bytes(b"medium-bytes")
            heavy_hidden.write_bytes(b"heavy-bytes")

            db.upsert_movie({
                "tmdb_id": 88, "source_id": 8, "title": "Dune", "year": 2021,
                "runtime_min": 155, "original_language": "eng", "source_file_id": 10,
                "source_path": "/src/Dune.2021-GRP.mkv", "source_rel_path": "Dune.2021-GRP.mkv",
                "source_folder": "Dune (2021)", "speed": "medium", "status": "completed",
            })
            db.update_movie(
                88, output_path=str(med_file), output_speed="medium",
                abridged_source_file_id=10, runtimes={"light": 124.0, "medium": 100.0, "heavy": 80.0},
            )

            self.assertEqual(syncer.get_cached_movie_speeds(88), ["heavy"])

            # Switching back to cached heavy swaps instantly (no encode job created)
            db.update_movie(88, speed="heavy", speed_manual=True)
            job = syncer.queue_movie(88)
            self.assertIsNone(job)
            m = db.get_movie(88)
            self.assertEqual(m["status"], "completed")
            self.assertEqual(m["output_speed"], "heavy")
            self.assertTrue(Path(m["output_path"]).is_file())
            self.assertEqual(Path(m["output_path"]).read_bytes(), b"heavy-bytes")
            self.assertTrue(hidden_cached_path(med_file).is_file())
            self.assertEqual(syncer.get_cached_movie_speeds(88), ["medium"])

            # Re-abridge purges hidden cached dotfiles immediately and sets purge_cache=True
            re_job = syncer.queue_movie(88, force=True, purge_cache=True)
            self.assertIsNotNone(re_job)
            self.assertTrue(re_job["purge_cache"])
            self.assertFalse(hidden_cached_path(med_file).exists())
            self.assertEqual(syncer.get_cached_movie_speeds(88), [])

            # Off cleans up active file + any hidden dotfiles + empty folder
            hidden_cached_path(med_file).write_bytes(b"stale")
            syncer.remove_movie_output(88)
            self.assertFalse(Path(m["output_path"]).exists())
            self.assertFalse(hidden_cached_path(med_file).exists())
            self.assertFalse(med_file.parent.exists())
            db.close()

    def test_plex_client_matches_only_abridged_section(self):
        import xml.etree.ElementTree as ET
        from plex import PlexClient

        xml_sections = ET.fromstring("""
            <MediaContainer>
                <Directory key="1" type="movie" title="Movies">
                    <Location path="/mnt/movies" />
                </Directory>
                <Directory key="5" type="movie" title="Abridged Movies">
                    <Location path="/mnt/abridged-movies" />
                </Directory>
                <Directory key="7" type="show" title="Shows">
                    <Location path="/mnt/shows" />
                </Directory>
            </MediaContainer>
        """)
        client = PlexClient("http://plex:32400", "tok")
        client._get_xml = lambda path, timeout=10: xml_sections
        sec_id, loc = client.find_abridged_section("movie", "/mnt/media/abridged-movies")
        self.assertEqual((sec_id, loc), ("5", "/mnt/abridged-movies"))
        # Must NOT match non-abridged Shows section when abridged-shows isn't present
        self.assertEqual(client.find_abridged_section("episode", "/mnt/media/abridged-shows"), (None, None))

        # Edition tag formatting & PUT call
        puts = []
        client._put_ok = lambda path, timeout=10: puts.append(path) or 200
        self.assertEqual(client.set_movie_edition("5", "42", "heavy"), "Abridged Heavy")
        self.assertIn("editionTitle.value=Abridged+Heavy", puts[-1])
        self.assertIn("editionTitle.locked=1", puts[-1])
        self.assertEqual(client.set_movie_edition("5", "42", "original"), "")
        self.assertIn("editionTitle.value=", puts[-1])
        self.assertIn("editionTitle.locked=0", puts[-1])


if __name__ == "__main__":
    unittest.main()
