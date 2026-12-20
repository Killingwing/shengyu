import json
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

from rvc_voice_dataset import analyze_file, analyze_samples, build_report, main


def write_pcm16(path, samples, sr=16000):
    x = np.asarray(samples, dtype=np.float64)
    if x.ndim == 1:
        x = x[:, None]
    pcm = np.clip(np.round(x * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(x.shape[1]); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(pcm.tobytes())


class VoiceDatasetTests(unittest.TestCase):
    def test_pcm16_mono_burst_is_measured_as_speech(self):
        sr = 16000
        t = np.arange(sr // 2) / sr
        x = 0.2 * np.sin(2 * np.pi * 220 * t)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "voice.wav"; write_pcm16(p, x, sr)
            m = analyze_file(p)
        self.assertEqual((m.sample_rate, m.channels), (16000, 1))
        self.assertAlmostEqual(m.duration_seconds, 0.5, places=2)
        self.assertGreater(m.speech_seconds, 0.35)
        self.assertLessEqual(m.speech_seconds, m.duration_seconds)
        self.assertLess(m.peak_dbfs, 0)
        self.assertLess(m.rms_dbfs, m.peak_dbfs)
        self.assertEqual(m.clipping_ratio, 0)

    def test_silence_is_not_counted_as_active_speech(self):
        m = analyze_samples(np.zeros(16000), 16000)
        self.assertEqual(m["duration_seconds"], 1.0)
        self.assertEqual(m["speech_seconds"], 0.0)
        self.assertLess(m["peak_dbfs"], -100)

    def test_report_shortfall_and_threshold_status(self):
        sr = 10000
        t = np.arange(sr) / sr
        m = analyze_samples(0.3 * np.sin(2 * np.pi * 180 * t), sr)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "one.wav"; write_pcm16(p, 0.3 * np.sin(2 * np.pi * 180 * t), sr)
            track = analyze_file(p)
        below = build_report([track], min_active_seconds=10, recommended_active_seconds=20)
        self.assertEqual(below["status"], "insufficient_speech")
        self.assertGreater(below["shortfall_to_minimum_seconds"], 8.5)
        mid = build_report([track], min_active_seconds=0.5, recommended_active_seconds=2)
        self.assertEqual(mid["status"], "minimum_met")
        self.assertEqual(mid["shortfall_to_minimum_seconds"], 0)
        self.assertGreater(m["speech_seconds"], 0.7)
        top = build_report([track], min_active_seconds=0.5, recommended_active_seconds=0.8)
        self.assertEqual(top["status"], "recommended_met")

    def test_multichannel_clipping_dc_and_low_rate_are_flagged(self):
        sr = 8000
        x = np.full((sr // 2, 2), 0.05)
        x[::10] = 1.0
        m = analyze_samples(x, sr)
        self.assertGreater(m["clipping_ratio"], 0)
        self.assertAlmostEqual(m["dc_offset"], float(np.mean(x.mean(axis=1))), places=5)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "stereo.wav"; write_pcm16(p, x, sr)
            report = build_report([analyze_file(p)])
        text = "\n".join(report["warnings"])
        self.assertIn("2 声道", text)
        self.assertIn("8000 Hz", text)
        self.assertIn("削波", text)
        self.assertIn("直流偏移", text)

    def test_cli_discovers_wavs_and_reports_json(self):
        sr = 16000
        t = np.arange(sr // 2) / sr
        with tempfile.TemporaryDirectory() as d:
            sub = Path(d) / "sub"; sub.mkdir()
            write_pcm16(sub / "a.WAV", 0.2 * np.sin(2 * np.pi * 220 * t), sr)
            (sub / "notes.txt").write_text("ignore", encoding="utf-8")
            import contextlib, io
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = main([d, "--json", "--min-active-seconds", "0.2", "--require-ready"])
        report = json.loads(buf.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(report["file_count"], 1)
        self.assertEqual(report["status"], "minimum_met")
        self.assertEqual(report["error_count"], 0)


if __name__ == "__main__":
    unittest.main()
