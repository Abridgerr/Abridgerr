import json
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ABRIDGE_PY = str(Path(__file__).resolve().parent.parent / "app" / "abridge.py")


def _make_sample_mkv(path, fps="24000/1001", duration=6):
    srt = path.with_suffix(".srt")
    srt.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nHello world\n\n"
        "2\n00:00:04,500 --> 00:00:05,200\n1984\n"
    )
    subprocess.run([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc=duration={duration}:size=160x120:rate={fps}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}:sample_rate=48000",
        "-i", str(srt),
        "-map", "0:v", "-map", "1:a", "-map", "2:s",
        "-metadata:s:a:0", "language=eng",
        "-metadata:s:s:0", "language=eng",
        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-c:s", "srt",
        str(path),
    ], check=True)


def _probe_streams(path):
    r = subprocess.run([
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration:stream=codec_name,codec_type,pix_fmt",
        "-of", "json", str(path),
    ], capture_output=True, text=True, check=True)
    data = json.loads(r.stdout)
    vstream = next(s for s in data["streams"] if s["codec_type"] == "video")
    astream = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    sstream = next((s for s in data["streams"] if s["codec_type"] == "subtitle"), None)
    return vstream, astream, sstream, float(data["format"]["duration"])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
class TestEndToEndFFmpeg(unittest.TestCase):
    def test_heavy_hevc_10bit_mkv_and_events_file(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            src = td / "sample.mkv"
            _make_sample_mkv(src, fps="24000/1001", duration=6)
            out_dir = td / "out"
            tmp_dir = td / "tmp"
            ev_file = td / "events.jsonl"
            r = subprocess.run([
                sys.executable, ABRIDGE_PY, str(src), str(out_dir),
                "--speed", "heavy", "--lang", "en", "--embed-subs",
                "--encoder", "cpu", "--video-codec", "hevc",
                "--temp-dir", str(tmp_dir), "--events-file", str(ev_file),
            ], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, msg=r.stdout + r.stderr)
            events = [json.loads(l) for l in ev_file.read_text().splitlines()]
            completed = [e for e in events if e["event"] == "completed"][0]
            out_path = Path(completed["output_path"])
            self.assertEqual(out_path.name, "sample.ABRIDGED.HEAVY.HEVC.mkv")
            vstream, astream, sstream, dur = _probe_streams(out_path)
            self.assertEqual(vstream["codec_name"], "hevc")
            self.assertEqual(vstream["pix_fmt"], "yuv420p10le")
            self.assertIsNotNone(astream)
            self.assertEqual(astream["codec_name"], "aac")
            self.assertIsNotNone(sstream)
            self.assertEqual(sstream["codec_name"], "subrip")
            self.assertLess(dur, 5.5)
            self.assertFalse(list(tmp_dir.glob("abridge_*")))

    def test_light_mode_mkv(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            src = td / "light_sample.mkv"
            _make_sample_mkv(src, fps="24000/1001", duration=5)
            out_dir = td / "out"
            r = subprocess.run([
                sys.executable, ABRIDGE_PY, str(src), str(out_dir),
                "--speed", "light", "--lang", "eng", "--embed-subs",
                "--encoder", "cpu", "--video-codec", "h264",
            ], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, msg=r.stdout + r.stderr)
            outputs = list(out_dir.glob("*.mkv"))
            self.assertEqual(len(outputs), 1)
            vstream, astream, sstream, dur = _probe_streams(outputs[0])
            self.assertEqual(vstream["codec_name"], "h264")
            self.assertIsNotNone(astream)
            self.assertIsNotNone(sstream)
            self.assertAlmostEqual(dur, 4.0, delta=0.25)

    def test_hfr_5994_does_not_overflow_timescale_or_slow_down(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            src = td / "hfr.mkv"
            # 10s clip with a wide gap (2.5s..7.5s) so both dialog and 4x decimate segments run.
            srt = src.with_suffix(".srt")
            srt.write_text(
                "1\n00:00:01,000 --> 00:00:02,000\nHello world\n\n"
                "2\n00:00:08,000 --> 00:00:09,000\n1984\n"
            )
            subprocess.run([
                "ffmpeg", "-v", "error", "-y",
                "-f", "lavfi", "-i", "testsrc=duration=10:size=160x120:rate=60000/1001",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=10:sample_rate=48000",
                "-i", str(srt),
                "-map", "0:v", "-map", "1:a", "-map", "2:s",
                "-metadata:s:a:0", "language=eng",
                "-metadata:s:s:0", "language=eng",
                "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-c:s", "srt",
                str(src),
            ], check=True)
            out_dir = td / "out"
            r = subprocess.run([
                sys.executable, ABRIDGE_PY, str(src), str(out_dir),
                "--speed", "heavy", "--lang", "eng", "--embed-subs",
                "--encoder", "cpu", "--video-codec", "h264",
            ], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, msg=r.stdout + r.stderr)
            outputs = list(out_dir.glob("*.mkv"))
            self.assertEqual(len(outputs), 1)
            _, _, _, dur = _probe_streams(outputs[0])
            # Original is 10s with ~5s gap at 4x; output must be significantly shorter than 10s.
            self.assertLess(dur, 8.5)

    def test_sigterm_cleans_up_tempdir(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            src = td / "long.mkv"
            _make_sample_mkv(src, fps="24000/1001", duration=12)
            out_dir = td / "out"
            tmp_dir = td / "scratch"
            proc = subprocess.Popen([
                sys.executable, ABRIDGE_PY, str(src), str(out_dir),
                "--speed", "heavy", "--lang", "eng", "--encoder", "cpu",
                "--temp-dir", str(tmp_dir),
            ], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                deadline = time.monotonic() + 5
                while not list(tmp_dir.glob("abridge_*")) and time.monotonic() < deadline and proc.poll() is None:
                    time.sleep(0.05)
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=10)
            finally:
                if proc.stdout:
                    proc.stdout.close()
            self.assertFalse(list(tmp_dir.glob("abridge_*")))


if __name__ == "__main__":
    unittest.main()
