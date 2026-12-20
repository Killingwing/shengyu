"""声屿 · RVC 专属音色训练前的数据体检。

只读取 WAV、计算音量/有效语音时长等客观指标，不训练、不复制、不修改录音。
有效语音门槛是本项目的工程准入线，不是 RVC 的硬性限制，也不能代替人耳质检。
可在 voice_bridge/.rvc/venv 的 Python 中运行（额外支持浮点 WAV）。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import wave
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

# 参考当前的 audible speech，而不是文件总时长或静音填充。
MIN_ACTIVE_SECONDS = 600.0       # 10 分钟：仅达到做小规模训练实验的最低线
RECOMMENDED_ACTIVE_SECONDS = 1200.0  # 20 分钟：更值得投入正式训练的建议目标
FRAME_HOP_SECONDS = 0.02
FRAME_WINDOW_SECONDS = 0.04
ACTIVE_DYNAMIC_DB = 35.0
ABSOLUTE_SILENCE_DBFS = -80.0
MIN_SEGMENT_SECONDS = 0.08
MERGE_GAP_SECONDS = 0.18


def _db(amplitude: float) -> float:
    return 20.0 * math.log10(max(float(amplitude), 1e-8))


def _load_pcm_stdlib(path: Path) -> tuple[np.ndarray, int, int]:
    with wave.open(str(path), "rb") as w:
        channels, width, sr, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(frames)
    if channels < 1 or sr < 1 or frames < 1:
        raise ValueError("WAV 没有音频帧")
    if width == 1:
        x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float64) - 128.0) / 128.0
    elif width == 2:
        x = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    elif width == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        v = np.where(v & 0x800000, v - 0x1000000, v)
        x = v.astype(np.float64) / 8388608.0
    elif width == 4:
        x = np.frombuffer(raw, dtype="<i4").astype(np.float64) / 2147483648.0
    else:
        raise ValueError(f"不支持的 PCM 位宽: {width * 8} bit")
    x = x.reshape(-1, channels)
    return x, sr, channels


def load_wav(path: Path) -> tuple[np.ndarray, int, int]:
    """返回 (frames[, channels], sample_rate,原声道数)。优先用标准库读 PCM。"""
    try:
        return _load_pcm_stdlib(path)
    except wave.Error as exc:
        # 浮点 WAV 等格式：仅在 .rvc 环境中用 soundfile 读取。
        try:
            import soundfile as sf
            data, sr = sf.read(str(path), dtype="float64", always_2d=True)
            if data.shape[0] < 1:
                raise ValueError("WAV 没有音频帧")
            return data, int(sr), int(data.shape[1])
        except ImportError as missing:
            raise ValueError(f"无法解析 WAV（仅直接支持 PCM；浮点格式需要 soundfile）: {exc}") from missing


def analyze_samples(samples: np.ndarray, sr: int) -> dict:
    """分析单声道或分声道采样；返回不含路径的客观指标。"""
    arr = np.asarray(samples, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr[:, None]
    if arr.ndim != 2 or arr.shape[0] < 1 or arr.shape[1] < 1:
        raise ValueError("音频数组形状无效")
    if sr < 1:
        raise ValueError("采样率必须大于 0")
    if not np.all(np.isfinite(arr)):
        raise ValueError("音频包含 NaN 或 Inf")
    mono = arr.mean(axis=1)
    duration = len(mono) / float(sr)
    peak = float(np.max(np.abs(mono)))
    rms = float(np.sqrt(np.mean(mono * mono)))
    clipping_ratio = float(np.mean(np.abs(mono) >= 0.999))

    hop = max(1, int(round(sr * FRAME_HOP_SECONDS)))
    win = max(hop, int(round(sr * FRAME_WINDOW_SECONDS)))
    pad = np.pad(mono, (win // 2, win // 2))
    if len(pad) < win:
        pad = np.pad(pad, (0, win - len(pad)))
    starts = np.arange(0, len(pad) - win + 1, hop, dtype=np.int64)
    cs = np.concatenate(([0.0], np.cumsum(pad * pad, dtype=np.float64)))
    frame_rms = np.sqrt(np.maximum((cs[starts + win] - cs[starts]) / win, 1e-16))
    frame_db = 20.0 * np.log10(np.maximum(frame_rms, 1e-8))
    max_frame_db = float(np.max(frame_db))
    # 全零/极低电平的数字静音不能因为“相对自身只差 0 dB”被算作语音。
    active = (frame_db >= (max_frame_db - ACTIVE_DYNAMIC_DB)) & (max_frame_db > ABSOLUTE_SILENCE_DBFS)

    # 转为短时区间，丢弃过短碎片，避免把孤立咔哒声计入有效语料。
    edges = np.diff(np.concatenate(([0], active.astype(np.int8), [0])))
    run_starts = np.flatnonzero(edges == 1)
    run_ends = np.flatnonzero(edges == -1)
    active_intervals: list[tuple[float, float]] = []
    for a, b in zip(run_starts, run_ends):
        t0, t1 = max(0.0, (int(a) * hop - win / 2) / sr), min(duration, (int(b) * hop + win / 2) / sr)
        if t1 - t0 >= MIN_SEGMENT_SECONDS:
            active_intervals.append((t0, t1))
    # 有效语音只累计有声区间，不把停顿算进去；分段统计才把极短换气停顿合并。
    speech_seconds = min(duration, float(sum(b - a for a, b in active_intervals)))
    groups: list[list[float]] = []
    for t0, t1 in active_intervals:
        if groups and t0 - groups[-1][1] < MERGE_GAP_SECONDS:
            groups[-1][1] = t1
        else:
            groups.append([t0, t1])

    return {
        "duration_seconds": round(duration, 3),
        "peak_dbfs": round(_db(peak), 2),
        "rms_dbfs": round(_db(rms), 2),
        "clipping_ratio": round(clipping_ratio, 6),
        "dc_offset": round(float(np.mean(mono)), 6),
        "noise_floor_dbfs_p10": round(float(np.percentile(frame_db, 10)), 2),
        "speech_seconds": round(speech_seconds, 3),
        "speech_ratio": round(speech_seconds / duration, 4),
        "segment_count": len(groups),
        "longest_segment_seconds": round(max((b - a for a, b in groups), default=0.0), 3),
    }


@dataclass
class TrackMetrics:
    path: str
    sample_rate: int
    channels: int
    duration_seconds: float
    peak_dbfs: float
    rms_dbfs: float
    clipping_ratio: float
    dc_offset: float
    noise_floor_dbfs_p10: float
    speech_seconds: float
    speech_ratio: float
    segment_count: int
    longest_segment_seconds: float


def analyze_file(path: str | Path) -> TrackMetrics:
    p = Path(path)
    frames, sr, channels = load_wav(p)
    if frames.shape[0] < 1 or sr < 1:
        raise ValueError("WAV 没有音频帧")
    metrics = analyze_samples(frames, sr)
    return TrackMetrics(path=str(p.resolve()), sample_rate=int(sr), channels=int(channels), **metrics)


def build_report(
    tracks: list[TrackMetrics],
    errors: list[dict[str, str]] | None = None,
    *,
    min_active_seconds: float = MIN_ACTIVE_SECONDS,
    recommended_active_seconds: float = RECOMMENDED_ACTIVE_SECONDS,
) -> dict:
    errors = list(errors or [])
    total_duration = float(sum(t.duration_seconds for t in tracks))
    speech_seconds = float(sum(t.speech_seconds for t in tracks))
    if speech_seconds < min_active_seconds:
        status = "insufficient_speech"
    elif speech_seconds < recommended_active_seconds:
        status = "minimum_met"
    else:
        status = "recommended_met"
    warnings: list[str] = []
    for t in tracks:
        if t.channels > 1:
            warnings.append(f"{Path(t.path).name}: {t.channels} 声道，体检会混成单声道；请保留原始干净录音并检查是否相位相消")
        if t.sample_rate < 16000:
            warnings.append(f"{Path(t.path).name}: 采样率 {t.sample_rate} Hz 偏低，训练通常需要至少 16 kHz")
        if t.clipping_ratio > 0.001:
            warnings.append(f"{Path(t.path).name}: 削波样本比例 {t.clipping_ratio:.2%}，请更换未过载的录音")
        if abs(t.dc_offset) > 0.01:
            warnings.append(f"{Path(t.path).name}: 直流偏移 {t.dc_offset:.4f}，建议先检查录音设备")
        if t.duration_seconds > 0 and t.speech_ratio < 0.5:
            warnings.append(f"{Path(t.path).name}: 有效语音只占 {t.speech_ratio:.1%}，静音较多；必要时先按句剪开")
    if not tracks:
        status = "unreadable"
    notes = [
        "门槛是本项目的工程准入线，不是 RVC 的硬性限制；达标也不保证音色质量。",
        "有效语音只累计响度相对最高帧不超过 -35 dB 的有声区间，停顿不计入；分段数把短于 180ms 的停顿合并。"
        "音乐、混响、底噪、多说话人、版权与授权仍需人工核查。",
        "本工具不训练、不克隆、不修改任何音频；达标后仍需离线训练、盲听对比和真人验收。",
    ]
    return {
        "status": status,
        "minimum_active_seconds": min_active_seconds,
        "recommended_active_seconds": recommended_active_seconds,
        "file_count": len(tracks),
        "error_count": len(errors),
        "total_duration_seconds": round(total_duration, 3),
        "active_speech_seconds": round(speech_seconds, 3),
        "total_duration_minutes": round(total_duration / 60.0, 2),
        "active_speech_minutes": round(speech_seconds / 60.0, 2),
        "shortfall_to_minimum_seconds": round(max(0.0, min_active_seconds - speech_seconds), 2),
        "shortfall_to_recommended_seconds": round(max(0.0, recommended_active_seconds - speech_seconds), 2),
        "warnings": warnings,
        "errors": errors,
        "tracks": [asdict(t) for t in tracks],
        "notes": notes,
    }


def _discover(inputs: list[str]) -> tuple[list[Path], list[dict[str, str]]]:
    found: list[Path] = []
    errors: list[dict[str, str]] = []
    seen: set[Path] = set()
    for raw in inputs:
        p = Path(raw)
        if p.is_dir():
            candidates = sorted(q for q in p.rglob("*") if q.is_file() and q.suffix.lower() == ".wav")
            if not candidates:
                errors.append({"path": str(p), "error": "目录下没有 WAV"})
        elif p.is_file():
            candidates = [p]
        else:
            candidates = []
            errors.append({"path": str(p), "error": "路径不存在"})
        for q in candidates:
            key = q.resolve()
            if key not in seen:
                seen.add(key)
                found.append(q)
    return found, errors


def _status_text(status: str) -> str:
    return {
        "insufficient_speech": "暂不进入训练：有效语音不足",
        "minimum_met": "达到最低数据线，可做小规模训练实验（尚未训练）",
        "recommended_met": "达到建议数据量，可进入正式训练准备（尚未训练）",
        "unreadable": "没有可读取的有效音频",
    }.get(status, status)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="声屿 RVC 专属音色训练前数据体检（只读）")
    ap.add_argument("inputs", nargs="+", help="WAV 文件或包含 WAV 的目录（递归）")
    ap.add_argument("--json", action="store_true", help="输出 JSON 报告")
    ap.add_argument("--min-active-seconds", type=float, default=MIN_ACTIVE_SECONDS)
    ap.add_argument("--recommended-seconds", dest="recommended_active_seconds", type=float,
                    default=RECOMMENDED_ACTIVE_SECONDS)
    ap.add_argument("--require-ready", action="store_true", help="未达到最低有效语音线时返回非零退出码")
    args = ap.parse_args(argv)
    if args.min_active_seconds <= 0 or args.recommended_active_seconds < args.min_active_seconds:
        ap.error("要求 0 < min-active-seconds <= recommended-seconds")
    files, errors = _discover(args.inputs)
    tracks: list[TrackMetrics] = []
    for p in files:
        try:
            tracks.append(analyze_file(p))
        except Exception as exc:
            errors.append({"path": str(p), "error": str(exc)})
    report = build_report(tracks, errors, min_active_seconds=args.min_active_seconds,
                          recommended_active_seconds=args.recommended_active_seconds)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("声屿 · RVC 音色数据体检（只读）")
        for t in tracks:
            print(f"[{Path(t.path).name}] {t.sample_rate} Hz / {t.channels} 声道，总时长 {t.duration_seconds:.2f}s，"
                  f"有效语音 {t.speech_seconds:.2f}s（{t.segment_count} 段，最长 {t.longest_segment_seconds:.2f}s）")
            print(f"  峰值 {t.peak_dbfs:.2f} dBFS，RMS {t.rms_dbfs:.2f} dBFS，削波比例 {t.clipping_ratio:.4%}，"
                  f"底噪参考 P10 {t.noise_floor_dbfs_p10:.1f} dBFS")
        for e in errors:
            print(f"[无法分析] {e['path']}: {e['error']}")
        for w in report["warnings"]:
            print(f"[提示] {w}")
        print(f"结论：{_status_text(report['status'])}")
        print(f"有效语音 {report['active_speech_minutes']:.2f} 分钟 / 目标至少 "
              f"{args.min_active_seconds / 60:.1f} 分钟（建议 {args.recommended_active_seconds / 60:.1f} 分钟）；"
              f"距最低线还差 {report['shortfall_to_minimum_seconds']:.1f}s，"
              f"距建议线还差 {report['shortfall_to_recommended_seconds']:.1f}s。")
        for n in report["notes"]:
            print(f"说明：{n}")
    if not tracks:
        return 2
    if args.require_ready and report["status"] == "insufficient_speech":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
