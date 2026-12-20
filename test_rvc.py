"""Offline tests for the RVC lifecycle and streaming adapter (no GPU needed)."""
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import rvc_backend
import voice_fx


class FakeEngine:
    instances = []

    def __init__(self, model_id, pitch=0):
        self.model = {"id": model_id, "name": "演示音色", "note": ""}
        self.pitch = pitch
        self.proc = object()
        self.calls = 0
        self.total_ms = 0.0
        self.peak_ms = 0.0
        self.fail_start = None
        self.fail_process = None
        self.gain = 0.03
        self.blocks = []
        self.logs = []
        self.stopped = []
        self.started = 0
        FakeEngine.instances.append(self)

    def start(self):
        self.started += 1
        if self.fail_start:
            raise self.fail_start
        return {"device": "cuda:0", "sample_rate": 24000, "block_frames": 480,
                "block_ms": 20.0, "extra_ms": 500, "prewarm_s": 1.25}

    def stats(self):
        return {"calls": self.calls, "avg_ms": self.total_ms / max(1, self.calls),
                "peak_ms": self.peak_ms, "last_ms": 0.0}

    def process(self, samples):
        self.calls += 1
        self.total_ms += 12.345
        self.peak_ms = max(self.peak_ms, 18.9)
        self.blocks.append(np.array(samples, copy=True))
        if self.fail_process:
            raise self.fail_process
        return np.full(480, self.gain, dtype=np.float32)

    def stop(self, grace=4.0):
        self.stopped.append(grace)

    def _log_failure(self, reason):
        self.logs.append(reason)


class FakeSource:
    def __init__(self, chunks, stop):
        self.chunks = list(chunks)
        self.stop = stop
        self.reads = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        self.reads += 1
        if self.chunks:
            return self.chunks.pop(0)
        self.stop.set()
        return b""


class FakeSink:
    def __init__(self, *args, **kwargs):
        self.written = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def write(self, data):
        # Match wasapi.Stream.write: consume the caller's bytearray.
        take = len(data)
        self.written.extend(data)
        del data[:take]
        return take // 2


class RvcManifestTests(unittest.TestCase):
    def test_only_installed_manifest_model_is_exposed(self):
        with TemporaryDirectory() as directory, patch.object(rvc_backend, "RVC_HOME", Path(directory).resolve()):
            self.assertEqual(rvc_backend.available_models(), [])
            model = Path(directory) / rvc_backend._read_registry()["youzhan-demo"]["model"]
            model.parent.mkdir(parents=True)
            model.touch()
            models = rvc_backend.available_models()
        self.assertEqual([m["id"] for m in models], ["youzhan-demo"])
        self.assertIn("演示", models[0]["name"])
        self.assertIn("不是 cherry", models[0]["note"])

    def test_unknown_model_and_paths_outside_private_home_are_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "不存在"):
            rvc_backend.resolve_model("../sovits")
        with self.assertRaisesRegex(RuntimeError, "未安装"):
            rvc_backend._paths("x", {"model": "../../outside.pth"})


class RvcEffectTests(unittest.TestCase):
    def setUp(self):
        FakeEngine.instances.clear()
        self.engine_patch = patch.object(rvc_backend, "RvcEngine", FakeEngine)
        self.engine_patch.start()
        self.addCleanup(self.engine_patch.stop)
        self.sink_device = SimpleNamespace(id="virtual-sink")
        self.fx = voice_fx.RvcEffect("youzhan-demo", self.sink_device, -2)
        self.engine = self.fx.engine

    def run_audio(self, chunks, gain=0.03):
        self.engine.gain = gain
        source = FakeSource(chunks, self.fx.stop)
        sink = FakeSink()
        streams = []

        def make_stream(*args, **kwargs):
            if kwargs.get("pid") is not None:
                streams.append(source)
                return source
            streams.append(sink)
            return sink

        ole = SimpleNamespace(CoInitializeEx=lambda *a: 0, CoUninitialize=lambda: None)
        with patch.object(voice_fx.w, "check"), patch.object(voice_fx.w, "ole", ole), \
                patch.object(voice_fx.w, "devices", return_value=[self.sink_device]), \
                patch.object(voice_fx.w, "Stream", side_effect=make_stream):
            self.fx.process(4242)
        self.assertEqual(streams, [source, sink])
        return sink.written

    def test_start_describe_and_close_release_backend(self):
        info = self.fx.start()
        self.assertEqual(info["device"], "cuda:0")
        self.fx.stop.clear()
        thread = threading.Thread(target=lambda: self.fx.stop.wait(1), daemon=True)
        thread.start()
        self.fx.thread = thread
        self.fx.pid = 4242
        self.fx.silent_blocks = 2
        self.fx.dropped_blocks = 1
        self.engine.calls = 4
        self.engine.total_ms = 52.0
        self.engine.peak_ms = 17.456
        stats = self.fx.describe()
        self.assertEqual(stats["mode"], "rvc")
        self.assertEqual(stats["model"], "演示音色")
        self.assertEqual(stats["shift"], -2.0)
        self.assertEqual(stats["calls"], 4)
        self.assertEqual(stats["avg_ms"], 13.0)
        self.assertEqual(stats["peak_ms"], 17.46)
        self.assertEqual(self.fx.sink, "virtual-sink")
        self.fx.close()
        self.assertEqual(self.engine.stopped, [3])
        self.assertTrue(self.fx.stop.is_set())
        self.assertIsNone(self.fx.thread)
        self.assertIsNone(self.fx.pid)

    def test_start_wraps_backend_errors_but_preserves_runtime_error(self):
        self.engine.fail_start = ValueError("bad runtime")
        with self.assertRaisesRegex(RuntimeError, "RVC 变声模型启动失败.*bad runtime"):
            self.fx.start()
        self.engine.fail_start = RuntimeError("模型加载失败：缺权重")
        with self.assertRaisesRegex(RuntimeError, "^模型加载失败：缺权重$"):
            self.fx.start()

    def test_silent_input_is_gated_and_never_leaks_model_hiss(self):
        out = self.run_audio([b"\x00\x00" * 480], gain=0.05)
        self.assertEqual(len(out), 960)
        self.assertEqual(set(out), {0})
        self.assertEqual(self.fx.silent_blocks, 1)
        self.assertEqual(self.engine.calls, 1)
        self.assertEqual(len(self.engine.blocks[0]), 480)
        self.assertEqual(self.engine.blocks[0].dtype, np.float32)

    def test_audible_block_is_clipped_and_encoded_as_pcm16(self):
        pcm = np.full(480, 1200, dtype="<i2")
        out = self.run_audio([pcm.tobytes()], gain=0.5)
        self.assertEqual(len(out), 960)
        decoded = np.frombuffer(bytes(out), dtype="<i2")
        self.assertTrue(np.all(decoded == 16384))
        self.assertEqual(self.fx.silent_blocks, 0)
        self.assertAlmostEqual(float(self.engine.blocks[0][0]), 1200 / 32768.0, places=6)
        self.assertGreater(self.fx.peak_ms, 0)
        self.assertGreater(self.fx.describe()["avg_ms"], 0)

    def test_backlog_drops_oldest_whole_blocks_and_keeps_120ms_bound(self):
        pcm = np.full(480 * 7, 1200, dtype="<i2")
        out = self.run_audio([pcm.tobytes()], gain=0.1)
        self.assertEqual(self.engine.calls, 4)
        self.assertEqual(self.fx.dropped_blocks, 3)
        self.assertEqual(len(out), 4 * 960)
        self.assertEqual(self.fx.describe()["dropped_blocks"], 3)

    def test_partial_block_is_carried_to_next_read(self):
        chunk = np.full(100, 1200, dtype="<i2").tobytes()
        out = self.run_audio([chunk, chunk, chunk, chunk, chunk], gain=0.1)
        # 500 input frames produce one full 480-frame block; no padding/duplication.
        self.assertEqual(self.engine.calls, 1)
        self.assertEqual(len(out), 960)
        self.assertEqual(len(self.engine.blocks[0]), 480)

    def test_worker_failure_mutes_route_and_is_reported_on_update(self):
        self.engine.fail_process = RuntimeError("CUDA out of memory")
        out = self.run_audio([b"\x00\x01" * 480])
        self.assertEqual(out, [])
        self.assertIn("RVC 变声中断，输出已静音", self.fx.failure)
        self.assertEqual(len(self.engine.logs), 1)
        self.assertIn("CUDA out of memory", self.engine.logs[0])
        with self.assertRaisesRegex(RuntimeError, "结束通话"):
            self.fx.update({4242})
        with self.assertRaisesRegex(RuntimeError, "多个发声进程"):
            self.fx.update({1, 2})

    def test_dead_worker_is_detected_and_more_than_one_source_is_rejected(self):
        thread = SimpleNamespace(is_alive=lambda: False)
        self.fx.thread = thread
        with self.assertRaisesRegex(RuntimeError, "RVC 变声中断"):
            self.fx.update(set())
        self.fx.failure = None
        self.fx.thread = None
        with self.assertRaisesRegex(RuntimeError, "多个发声进程"):
            self.fx.update({1, 2})

    def test_injected_engine_is_the_manifest_model(self):
        self.assertEqual(self.engine.model["id"], "youzhan-demo")
        self.assertEqual(self.engine.pitch, -2.0)
        self.fx.start()
        self.assertEqual(self.engine.started, 1)
        self.assertEqual(FakeEngine.instances, [self.engine])


if __name__ == "__main__":
    unittest.main()
