"""Lifecycle and binary protocol for the optional RVC GPU sidecar.

The UI process never imports torch.  Models are validated and loaded in a
separate process from ``.rvc`` so CUDA memory is released deterministically
when the room closes.
"""
from __future__ import annotations

from collections import deque
from pathlib import Path
import json
import os
import queue
import subprocess
import threading
import time

HERE = Path(__file__).resolve().parent
RVC_HOME = HERE / ".rvc"
OFFICIAL = RVC_HOME / "RVC-official"
REGISTRY = HERE / "voice_models.json"
WORKER = HERE / "rvc_worker.py"
LOG_DIR = RVC_HOME / "logs"

# 24 kHz mono, 20 ms blocks.  These are the active path's native format.
SAMPLE_RATE = 24000
BLOCK_MS = 20
BLOCK_FRAMES = SAMPLE_RATE * BLOCK_MS // 1000
# Context only looks backwards; the SOLA overlap is capped to the 10 ms fade.
CROSSFADE_MS = 10
EXTRA_MS = 500


def _read_registry():
    try:
        data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    models = data.get("models") if isinstance(data, dict) else None
    return models if isinstance(models, dict) else {}


def _paths(key, spec):
    if not isinstance(spec, dict):
        raise RuntimeError("变声音色配置无效")
    model = (RVC_HOME / str(spec.get("model", ""))).resolve()
    if not model.is_relative_to(RVC_HOME) or model.suffix.lower() != ".pth" or not model.is_file():
        raise RuntimeError("所选变声模型文件未安装")
    index = str(spec.get("index") or "").strip()
    index_path = None
    if index:
        index_path = (RVC_HOME / index).resolve()
        if not index_path.is_relative_to(RVC_HOME) or index_path.suffix.lower() != ".index" or not index_path.is_file():
            raise RuntimeError("所选变声模型的索引文件不完整")
    return model, index_path


def available_models():
    """Installed models that can be selected in the UI."""
    answer = []
    for key, spec in _read_registry().items():
        try:
            _paths(key, spec)
        except RuntimeError:
            continue
        answer.append({
            "id": key,
            "name": str(spec.get("name") or key),
            "note": str(spec.get("note") or ""),
        })
    return answer


def resolve_model(key):
    if not isinstance(key, str) or key not in _read_registry():
        raise RuntimeError("所选变声音色不存在，请刷新后重试")
    spec = _read_registry()[key]
    model, index = _paths(key, spec)
    return {
        "id": key,
        "name": str(spec.get("name") or key),
        "note": str(spec.get("note") or ""),
        "model_path": model,
        "index_path": index,
    }


def runtime_files():
    """Check the private runtime before changing any audio route."""
    required = [
        WORKER,
        OFFICIAL / "RVCRealtimeVST" / "worker" / "rvc_worker.py",
        OFFICIAL / "infer" / "rtrvc.py",
        OFFICIAL / "assets" / "hubert_base" / "pytorch_model.bin",
        OFFICIAL / "assets" / "rmvpe" / "rmvpe.pt",
    ]
    missing = [path for path in required if not path.is_file()]
    site = RVC_HOME / "venv" / "Lib" / "site-packages"
    if not site.is_dir():
        missing.append(site)
    if missing:
        raise RuntimeError("RVC 私有运行环境不完整，请重新准备 voice_bridge/.rvc")
    return True


def _interpreters():
    """Prefer the base interpreter so shutdown cannot orphan a venv child."""
    venv = RVC_HOME / "venv"
    site = venv / "Lib" / "site-packages"
    cfg = venv / "pyvenv.cfg"
    try:
        for line in cfg.read_text(encoding="utf-8").splitlines():
            if line.strip().lower().startswith("home"):
                home = line.split("=", 1)[1].strip()
                base = Path(home) / "python.exe"
                if base.is_file():
                    return str(base), str(site)
    except (OSError, IndexError):
        pass
    launcher = venv / "Scripts" / "python.exe"
    return (str(launcher), str(site)) if launcher.is_file() else (None, str(site))


def _write_all(stream, data):
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if not written:
            raise RuntimeError("变声进程通信中断")
        view = view[written:]


def _read_exact(stream, size):
    chunks = bytearray()
    while len(chunks) < size:
        piece = stream.read(size - len(chunks))
        if not piece:
            raise RuntimeError("变声进程已退出")
        chunks.extend(piece)
    return bytes(chunks)


class RvcEngine:
    """Own one sidecar process and exchange fixed-size audio frames."""

    def __init__(self, model_id, pitch=0, *, startup_timeout=90.0):
        self.model = resolve_model(model_id)
        self.pitch = float(pitch)
        self.startup_timeout = float(startup_timeout)
        self.proc = None
        self.info = {}
        self._stderr = deque(maxlen=60)
        self._stderr_thread = None
        self.started = threading.Event()
        self.calls = 0
        self.total_ms = 0.0
        self.peak_ms = 0.0
        self.last_ms = 0.0
        self._reply_bytes = BLOCK_FRAMES * 4

    def _diagnostic(self):
        lines = [line.strip() for line in list(self._stderr) if line.strip()]
        return " | ".join(lines[-8:])[-1600:]

    def _log_failure(self, reason):
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with (LOG_DIR / "runtime.log").open("a", encoding="utf-8") as log:
                log.write(f"[{stamp}] {self.model['id']}: {reason}\n{self._diagnostic()}\n")
        except OSError:
            pass

    def start(self):
        if self.proc is not None:
            return self.info
        runtime_files()
        python, site = _interpreters()
        if not python or not Path(python).is_file():
            raise RuntimeError("RVC 私有 Python 环境缺失，请重新准备 voice_bridge/.rvc")
        cfg = {
            "version": 1,
            "rvc_root": str(OFFICIAL),
            "sample_rate": SAMPLE_RATE,
            "block_ms": BLOCK_MS,
            "crossfade_ms": CROSSFADE_MS,
            "extra_ms": EXTRA_MS,
            "model_path": str(self.model["model_path"]),
            "index_path": str(self.model["index_path"]) if self.model["index_path"] else "",
            "pitch_semitones": self.pitch,
            "formant": 0.0,
            "index_rate": 0.0,
            "rms_mix": 1.0,
            "threshold": -60.0,
            "f0_method": 0,
        }
        env = os.environ.copy()
        env.update({
            "PYTHONPATH": site,
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "RVC_CUDA_GRAPH": "1",
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
        })
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                [python, "-B", "-X", "utf8", str(WORKER)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                bufsize=0, cwd=str(HERE), env=env, creationflags=flags,
            )
        except OSError as exc:
            raise RuntimeError("无法启动 RVC 变声进程：" + str(exc)) from exc
        self.proc = proc

        def drain_stderr():
            try:
                while True:
                    line = proc.stderr.readline()
                    if not line:
                        break
                    self._stderr.append(line.decode("utf-8", "replace").rstrip())
            except (OSError, ValueError):
                pass

        self._stderr_thread = threading.Thread(target=drain_stderr, daemon=True)
        self._stderr_thread.start()
        replies = queue.Queue(maxsize=1)

        def read_banner():
            try:
                replies.put(proc.stdout.readline(65536))
            except Exception:
                replies.put(b"")

        threading.Thread(target=read_banner, daemon=True).start()
        try:
            _write_all(proc.stdin, (json.dumps(cfg, ensure_ascii=False) + "\n").encode("utf-8"))
            banner = replies.get(timeout=self.startup_timeout)
        except queue.Empty:
            self.stop(grace=0.2)
            self._log_failure("startup timeout")
            raise RuntimeError("RVC 模型加载超时，请检查显卡是否被其他程序占满")
        except Exception:
            self.stop(grace=0.2)
            self._log_failure("startup write failed")
            raise
        if banner.startswith(b"READY "):
            try:
                self.info = json.loads(banner[6:].decode("ascii"))
            except (ValueError, UnicodeDecodeError):
                self.info = {}
        else:
            error = "变声进程未能完成初始化"
            if banner.startswith(b"ERR "):
                try:
                    error = str(json.loads(banner[4:].decode("ascii")).get("error") or error)
                except (ValueError, UnicodeDecodeError):
                    pass
            self.stop(grace=2)
            self._log_failure(error)
            raise RuntimeError("RVC 模型加载失败：" + error)
        if (self.info.get("sample_rate") != SAMPLE_RATE
                or self.info.get("block_frames") != BLOCK_FRAMES):
            self.stop(grace=0.5)
            self._log_failure("unexpected audio frame shape")
            raise RuntimeError("RVC 内核返回了不匹配的音频格式")
        self.started.set()
        return self.info

    def process(self, samples):
        """Convert one float32 block; raises on any broken stream."""
        import numpy as np
        if self.proc is None or self.proc.poll() is not None:
            raise RuntimeError("RVC 变声进程已退出")
        frame = np.ascontiguousarray(samples, dtype="<f4")
        if frame.shape != (BLOCK_FRAMES,):
            raise RuntimeError("变声输入块长度错误")
        started = time.perf_counter()
        try:
            _write_all(self.proc.stdin, frame.tobytes())
            raw = _read_exact(self.proc.stdout, self._reply_bytes)
        except (OSError, ValueError, RuntimeError) as exc:
            raise RuntimeError("RVC 变声进程中断") from exc
        elapsed = (time.perf_counter() - started) * 1000.0
        output = np.frombuffer(raw, dtype="<f4").astype(np.float32, copy=True)
        if not np.isfinite(output).all():
            raise RuntimeError("RVC 返回了无效音频")
        self.calls += 1
        self.total_ms += elapsed
        self.peak_ms = max(self.peak_ms, elapsed)
        self.last_ms = elapsed
        return output

    def stats(self):
        return {
            "calls": self.calls,
            "avg_ms": self.total_ms / self.calls if self.calls else 0.0,
            "peak_ms": self.peak_ms,
            "last_ms": self.last_ms,
        }

    def stop(self, grace=4.0):
        proc, self.proc = self.proc, None
        self.started.clear()
        if proc is None:
            return
        try:
            proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        drainer, self._stderr_thread = self._stderr_thread, None
        if drainer and drainer is not threading.current_thread():
            drainer.join(1.0)

    def __del__(self):
        try:
            self.stop(grace=0.2)
        except Exception:
            pass
