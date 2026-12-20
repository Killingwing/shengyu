"""Isolated GPU worker for streaming RVC voice conversion.

Run with the private ``.rvc`` interpreter, never with the UI interpreter.
The parent sends a JSON config line followed by raw little-endian float32
frames.  After a one-line READY/ERR handshake this process returns exactly one
float32 frame for every input frame.  Upstream diagnostic prints are redirected
to stderr so the binary protocol stays clean.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time
import traceback

HERE = Path(__file__).resolve().parent
RVC_HOME = HERE / ".rvc"
OFFICIAL = RVC_HOME / "RVC-official"


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("protocol write failed")
        view = view[written:]


def _read_frame(stream, size: int):
    """Return exactly size bytes, or None at a clean frame boundary."""
    chunks = bytearray()
    while len(chunks) < size:
        piece = stream.read(size - len(chunks))
        if not piece:
            if not chunks:
                return None
            raise EOFError("partial audio frame")
        chunks.extend(piece)
    return bytes(chunks)


def main() -> int:
    # Keep the original stdout solely for framed binary replies.  RVC's
    # upstream engine prints timings to stdout on every block.
    protocol_fd = os.dup(1)
    os.dup2(2, 1)

    def reply(line: bytes) -> None:
        _write_all(protocol_fd, line)

    handshake = False
    try:
        raw = sys.stdin.buffer.readline(65536)
        if not raw:
            raise RuntimeError("缺少启动配置")
        cfg = json.loads(raw.decode("utf-8"))
        if cfg.get("version") != 1:
            raise RuntimeError("变声进程协议版本不匹配")
        os.chdir(OFFICIAL)
        if str(OFFICIAL) not in sys.path:
            sys.path.insert(0, str(OFFICIAL))
        # RVC's Config parses process-wide WebUI CLI arguments.
        sys.argv = [sys.argv[0]]
        os.environ.setdefault("RVC_CUDA_GRAPH", "1")

        import numpy as np
        import torch
        from RVCRealtimeVST.worker.rvc_worker import RVCStreamEngine

        if not torch.cuda.is_available():
            raise RuntimeError("未检测到可用的 NVIDIA CUDA 显卡")
        engine = RVCStreamEngine(cfg)
        if not getattr(engine.rvc, "net_g", None) or not getattr(engine.rvc, "tgt_sr", None):
            raise RuntimeError("RVC 模型未能完整加载")
        started = time.perf_counter()
        engine.prewarm()
        if torch.device(engine.config.device).type == "cuda":
            torch.cuda.synchronize(engine.config.device)
        warm_seconds = time.perf_counter() - started
        frame_bytes = engine.block_frame * 4
        ready = {
            "device": str(engine.config.device),
            "sample_rate": engine.sample_rate,
            "block_frames": engine.block_frame,
            "block_ms": round(1000.0 * engine.block_frame / engine.sample_rate, 2),
            "crossfade_ms": round(engine.effective_crossfade_ms, 2),
            "extra_ms": engine.extra_ms,
            "target_rate": int(engine.rvc.tgt_sr),
            "cuda_graph": os.environ.get("RVC_CUDA_GRAPH") == "1",
            "prewarm_s": round(warm_seconds, 3),
        }
        reply(b"READY " + json.dumps(ready, ensure_ascii=True).encode("ascii") + b"\n")
        handshake = True

        pitch = float(cfg.get("pitch_semitones", 0.0))
        formant = float(cfg.get("formant", 0.0))
        index_rate = float(cfg.get("index_rate", 0.0))
        rms_mix = float(cfg.get("rms_mix", 1.0))
        threshold = float(cfg.get("threshold", -60.0))
        method = int(cfg.get("f0_method", 0))
        source = sys.stdin.buffer
        with torch.inference_mode():
            while True:
                frame = _read_frame(source, frame_bytes)
                if frame is None:
                    return 0
                samples = np.frombuffer(frame, dtype="<f4").astype(np.float32, copy=True)
                converted = engine.process(
                    samples, pitch, formant, index_rate, rms_mix, threshold, method
                )
                output = np.ascontiguousarray(converted, dtype="<f4")
                if output.shape != (engine.block_frame,):
                    raise RuntimeError("变声内核返回了错误的音频块长度")
                reply(output.tobytes())
    except Exception as exc:
        if not handshake:
            detail = {"error": str(exc)}
            try:
                reply(b"ERR " + json.dumps(detail, ensure_ascii=True).encode("ascii") + b"\n")
            except Exception:
                pass
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
