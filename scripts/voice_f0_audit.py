"""Acoustic voice consistency (F0) audit for VoxCPM2 / IndexTTS-2.5 / FishAudio S2-Pro.

Implements voice-consistency quantitative gates using zero heavy external
dependencies (pure Python stdlib wave/struct/math autocorrelation, with optional
numpy acceleration when present).

Thresholds (soft-gate WARN by default):
- Same character across lines/shots: F0 median spread <= 2.0 semitones (~12%)
- Distinct characters in same scene: F0 median separation >= 3.0 semitones (or >= 25 Hz)
"""

from __future__ import annotations

import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from configuration import tool_path
from h3_locator import find_h3_script


def semitone_diff(f1: float, f2: float) -> float:
    if f1 <= 0 or f2 <= 0:
        return 0.0
    return abs(12.0 * math.log2(f1 / f2))


def _read_wav_mono(path: Path) -> Tuple[int, List[float]]:
    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        nframes = wf.getnframes()
        raw = wf.readframes(nframes)

    if sampwidth == 2:
        fmt = f"<{nframes * channels}h"
        ints = struct.unpack(fmt, raw)
        scale = 32768.0
    elif sampwidth == 1:
        ints = [b - 128 for b in raw]
        scale = 128.0
    elif sampwidth == 4:
        fmt = f"<{nframes * channels}i"
        ints = struct.unpack(fmt, raw)
        scale = 2147483648.0
    else:
        raise ValueError(f"unsupported WAV sample width: {sampwidth}")

    if channels == 1:
        samples = [v / scale for v in ints]
    else:
        samples = [
            sum(ints[i + c] for c in range(channels)) / (channels * scale)
            for i in range(0, len(ints), channels)
        ]
    return framerate, samples


def estimate_f0_hz(
    samples: Sequence[float],
    sample_rate: int,
    fmin: float = 70.0,
    fmax: float = 380.0,
    frame_ms: float = 40.0,
    hop_ms: float = 20.0,
) -> Dict[str, Any]:
    """Estimate voiced F0 median (Hz), p10-p90 and RMS dBFS via normalized autocorrelation."""
    n = len(samples)
    if n == 0 or sample_rate <= 0:
        return {"voiced_frames": 0, "f0_median_hz": None, "f0_p10_hz": None, "f0_p90_hz": None, "rms_dbfs": -120.0}

    rms = math.sqrt(sum(s * s for s in samples) / n)
    rms_dbfs = 20.0 * math.log10(max(rms, 1e-6))

    # Downsample to <= 16 kHz for fast, accurate pitch tracking in pure Python
    step = max(1, sample_rate // 16000)
    ds = samples[::step]
    sr = sample_rate / step

    frame_len = max(64, int(round(sr * frame_ms / 1000.0)))
    hop_len = max(32, int(round(sr * hop_ms / 1000.0)))
    lag_min = max(2, int(sr / max(fmax, 50.0)))
    lag_max = min(frame_len - 2, int(sr / max(fmin, 40.0)))
    if lag_max <= lag_min or len(ds) < frame_len:
        return {"voiced_frames": 0, "f0_median_hz": None, "f0_p10_hz": None, "f0_p90_hz": None, "rms_dbfs": round(rms_dbfs, 2)}

    f0_values: List[float] = []
    energy_floor = max(rms * 0.25, 0.008)

    for start in range(0, len(ds) - frame_len + 1, hop_len):
        frame = ds[start:start + frame_len]
        mean_val = sum(frame) / frame_len
        centered = [x - mean_val for x in frame]
        energy = sum(x * x for x in centered)
        if math.sqrt(energy / frame_len) < energy_floor or energy <= 1e-10:
            continue

        # Normalized autocorrelation across [lag_min, lag_max]
        best_lag = 0
        best_corr = 0.0
        for lag in range(lag_min, lag_max + 1):
            m = frame_len - lag
            num = 0.0
            e1 = 0.0
            e2 = 0.0
            for i in range(m):
                a = centered[i]
                b = centered[i + lag]
                num += a * b
                e1 += a * a
                e2 += b * b
            denom = math.sqrt(e1 * e2)
            corr = (num / denom) if denom > 1e-10 else 0.0
            if corr > best_corr:
                best_corr = corr
                best_lag = lag

        if best_corr >= 0.55 and best_lag > 0:
            f0_values.append(sr / best_lag)

    if not f0_values:
        return {"voiced_frames": 0, "f0_median_hz": None, "f0_p10_hz": None, "f0_p90_hz": None, "rms_dbfs": round(rms_dbfs, 2)}

    f0_values.sort()
    k = len(f0_values)
    return {
        "voiced_frames": k,
        "f0_median_hz": round(f0_values[k // 2], 2),
        "f0_p10_hz": round(f0_values[max(0, int(0.10 * (k - 1)))], 2),
        "f0_p90_hz": round(f0_values[min(k - 1, int(0.90 * (k - 1)))], 2),
        "rms_dbfs": round(rms_dbfs, 2),
    }


def measure_wav_f0(
    wav_path: Path,
    band: Tuple[float, float] = (70.0, 380.0),
) -> Dict[str, Any]:
    """Measure F0 statistics for a single WAV file."""
    path = Path(wav_path)
    if not path.is_file():
        return {"file": str(path), "error": "file_not_found", "f0_median_hz": None}
    sr, samples = _read_wav_mono(path)
    stats = estimate_f0_hz(samples, sr, fmin=band[0], fmax=band[1])
    stats["file"] = str(path)
    stats["sample_rate"] = sr
    stats["duration_seconds"] = round(len(samples) / sr, 3) if sr else 0.0
    return stats


def run_h3_native_voice_audit(
    entries: Sequence[Dict[str, Any]],
    *,
    ffmpeg_bin: Optional[str] = None,
    max_same_char_semitones: float = 2.0,
    max_centroid_spread: float = 0.25,
    min_distinct_char_semitones: float = 3.0,
    min_distinct_hz: float = 25.0,
) -> Optional[Dict[str, Any]]:
    """Invoke bundled h3lite-main `h3_voice_audit.py` for full F0 + spectral centroid audit.

    Supports both WAV (Stage 11 TTS) and MP4 (Stage 15 native-audio shots).
    Returns normalized audit dict with `engine: "h3_voice_audit.py"`, or None if unavailable.
    """
    script = find_h3_script("h3_voice_audit.py")
    if not script or not script.is_file():
        return None
    ffmpeg = ffmpeg_bin or tool_path("FFMPEG_BIN") or shutil.which("ffmpeg")
    if not ffmpeg or not Path(ffmpeg).is_file():
        return None

    windows: List[Dict[str, Any]] = []
    meta_by_idx: List[Dict[str, Any]] = []
    for item in entries or []:
        if not isinstance(item, dict):
            continue
        char = str(item.get("character") or "").strip()
        media_raw = str(item.get("wav_path") or item.get("file") or "").strip()
        if not char or not media_raw:
            continue
        p = Path(media_raw)
        if not p.is_file():
            continue
        start = float(item.get("start") or 0.0)
        end = float(item.get("end") or 0.0)
        if end <= start:
            if p.suffix.lower() == ".wav":
                try:
                    with wave.open(str(p), "rb") as wf:
                        end = max(start + 0.1, wf.getnframes() / max(1, wf.getframerate()))
                except Exception:
                    end = start + 10.0
            else:
                end = start + float(item.get("duration") or 10.0)
        band = item.get("band") if isinstance(item.get("band"), (list, tuple)) and len(item["band"]) == 2 else [70, 380]
        windows.append({
            "character": char,
            "file": str(p.resolve()),
            "start": round(start, 3),
            "end": round(end, 3),
            "band": [float(band[0]), float(band[1])],
            "note": str(item.get("line_id") or item.get("shot_id") or ""),
        })
        meta_by_idx.append({
            "scene_id": str(item.get("scene_id") or "GLOBAL"),
            "line_id": str(item.get("line_id") or item.get("shot_id") or ""),
        })

    if not windows:
        return None

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        plan_path = tmp_dir / "voice_windows.json"
        out_json = tmp_dir / "voice_report.json"
        plan_path.write_text(json.dumps({"windows": windows}, ensure_ascii=False, indent=2), encoding="utf-8")
        cmd = [
            sys.executable, str(script),
            "--plan", str(plan_path),
            "--json", str(out_json),
            "--ffmpeg", str(ffmpeg),
            "--max-spread-semitones", str(float(max_same_char_semitones)),
            "--max-centroid-spread", str(float(max_centroid_spread)),
            "--min-separation-semitones", str(float(min_distinct_char_semitones)),
            "--no-gate",
        ]
        try:
            env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
            proc = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=180
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0 or not out_json.is_file():
            return None
        raw = json.loads(out_json.read_text(encoding="utf-8"))

    # Normalize h3_voice_audit output to short-drama-forge schema while preserving centroid/periodicity
    warnings: List[Dict[str, Any]] = []
    char_summary: Dict[str, Dict[str, Any]] = {}
    measurements: List[Dict[str, Any]] = []
    by_scene_char: Dict[str, Dict[str, List[float]]] = {}

    for row, meta in zip(raw.get("windows") or [], meta_by_idx):
        m = {
            "file": row.get("file"),
            "character": row.get("character"),
            "line_id": meta["line_id"],
            "scene_id": meta["scene_id"],
            "f0_median_hz": row.get("f0_med"),
            "f0_p10_hz": row.get("f0_p10"),
            "f0_p90_hz": row.get("f0_p90"),
            "rms_dbfs": row.get("db"),
            "voiced_ratio": row.get("voiced"),
            "periodicity": row.get("period"),
            "spectral_centroid_hz": row.get("centroid"),
            "hf_ratio": row.get("hf_ratio"),
        }
        measurements.append(m)
        if row.get("character") and row.get("f0_med"):
            by_scene_char.setdefault(meta["scene_id"], {}).setdefault(str(row["character"]), []).append(float(row["f0_med"]))

    for char, cinfo in (raw.get("characters") or {}).items():
        spread = float(cinfo.get("f0_spread_semitones") or 0.0)
        cent_spread = float(cinfo.get("centroid_spread_rel") or 0.0)
        char_summary[char] = {
            "sample_count": int(cinfo.get("voiced_windows") or 0),
            "min_f0_hz": cinfo.get("f0_min"),
            "max_f0_hz": cinfo.get("f0_max"),
            "spread_semitones": round(spread, 2),
            "centroid_min_hz": cinfo.get("centroid_min"),
            "centroid_max_hz": cinfo.get("centroid_max"),
            "centroid_spread_rel": round(cent_spread, 3),
        }
        if spread > max_same_char_semitones:
            warnings.append({
                "code": "VOICE_F0_DRIFT",
                "character": char,
                "spread_semitones": round(spread, 2),
                "threshold": max_same_char_semitones,
                "message": (
                    f"角色 '{char}' 跨镜 F0 中位数极差 {spread:.2f} 半音 > {max_same_char_semitones} 半音"
                    f"（{cinfo.get('f0_min')}–{cinfo.get('f0_max')} Hz），音色出现年轻/苍老漂移风险"
                ),
            })
        if cent_spread > max_centroid_spread:
            warnings.append({
                "code": "VOICE_CENTROID_DRIFT",
                "character": char,
                "centroid_spread_rel": round(cent_spread, 3),
                "threshold": max_centroid_spread,
                "message": (
                    f"角色 '{char}' 跨镜频谱质心漂移 {cent_spread * 100:.0f}% > {max_centroid_spread * 100:.0f}%"
                    f"（{cinfo.get('centroid_min')}–{cinfo.get('centroid_max')} Hz），音色明暗/质感不一致"
                ),
            })

    scene_pairs: List[Dict[str, Any]] = []
    for scene_id, cmap in by_scene_char.items():
        chars = sorted(cmap.keys())
        for i in range(len(chars)):
            for j in range(i + 1, len(chars)):
                c1, c2 = chars[i], chars[j]
                f1 = sorted(cmap[c1])[len(cmap[c1]) // 2]
                f2 = sorted(cmap[c2])[len(cmap[c2]) // 2]
                st = semitone_diff(f1, f2)
                hz = abs(f1 - f2)
                scene_pairs.append({
                    "scene_id": scene_id,
                    "characters": [c1, c2],
                    "f0_hz": [round(f1, 2), round(f2, 2)],
                    "diff_semitones": round(st, 2),
                    "diff_hz": round(hz, 2),
                })
                if st < min_distinct_char_semitones and hz < min_distinct_hz:
                    warnings.append({
                        "code": "VOICE_CAST_COLLISION",
                        "scene_id": scene_id,
                        "characters": [c1, c2],
                        "diff_semitones": round(st, 2),
                        "diff_hz": round(hz, 2),
                        "message": (
                            f"场景 {scene_id} 中角色 '{c1}'({f1:.1f}Hz) 与 '{c2}'({f2:.1f}Hz) "
                            f"声学距离仅 {st:.2f} 半音 / {hz:.1f} Hz，低于门限，易混淆声线"
                        ),
                    })

    return {
        "engine": "h3_voice_audit.py",
        "status": "WARN" if warnings else "PASS",
        "gate_level": "soft_warn",
        "thresholds": {
            "max_same_char_semitones": max_same_char_semitones,
            "max_centroid_spread": max_centroid_spread,
            "min_distinct_char_semitones": min_distinct_char_semitones,
            "min_distinct_hz": min_distinct_hz,
        },
        "characters": char_summary,
        "scene_pairs": scene_pairs,
        "measurements": measurements,
        "warning_count": len(warnings),
        "warnings": warnings,
    }


def audit_voice_consistency(
    entries: Sequence[Dict[str, Any]],
    max_same_char_semitones: float = 2.0,
    min_distinct_char_semitones: float = 3.0,
    min_distinct_hz: float = 25.0,
    max_centroid_spread: float = 0.25,
    prefer_h3_native: bool = True,
    ffmpeg_bin: Optional[str] = None,
) -> Dict[str, Any]:
    """Audit cross-shot voice consistency and same-scene acoustic separation.

    Uses bundled h3lite-main `h3_voice_audit.py` (F0 + spectral centroid + periodicity
    on WAV/MP4) when ffmpeg + numpy are available, falling back cleanly to pure-Python WAV F0.
    """
    if prefer_h3_native and entries:
        native = run_h3_native_voice_audit(
            entries,
            ffmpeg_bin=ffmpeg_bin,
            max_same_char_semitones=max_same_char_semitones,
            max_centroid_spread=max_centroid_spread,
            min_distinct_char_semitones=min_distinct_char_semitones,
            min_distinct_hz=min_distinct_hz,
        )
        if native is not None:
            return native

    measurements: List[Dict[str, Any]] = []
    by_char: Dict[str, List[Dict[str, Any]]] = {}
    by_scene_char: Dict[str, Dict[str, List[float]]] = {}
    warnings: List[Dict[str, Any]] = []

    for item in entries or []:
        if not isinstance(item, dict):
            continue
        char = str(item.get("character") or "").strip()
        wav_path = Path(str(item.get("wav_path") or ""))
        band_raw = item.get("band")
        band = (float(band_raw[0]), float(band_raw[1])) if isinstance(band_raw, (list, tuple)) and len(band_raw) == 2 else (70.0, 380.0)
        m = measure_wav_f0(wav_path, band=band)
        m["character"] = char
        m["line_id"] = str(item.get("line_id") or "")
        m["scene_id"] = str(item.get("scene_id") or "GLOBAL")
        measurements.append(m)
        if char and m.get("f0_median_hz"):
            by_char.setdefault(char, []).append(m)
            by_scene_char.setdefault(m["scene_id"], {}).setdefault(char, []).append(float(m["f0_median_hz"]))

    # 1. Cross-shot F0 drift per character (<= 2.0 semitones)
    char_summary: Dict[str, Dict[str, Any]] = {}
    for char, items in by_char.items():
        vals = sorted(float(x["f0_median_hz"]) for x in items)
        spread_st = semitone_diff(vals[0], vals[-1]) if len(vals) >= 2 else 0.0
        char_summary[char] = {
            "sample_count": len(vals),
            "min_f0_hz": vals[0],
            "max_f0_hz": vals[-1],
            "median_f0_hz": vals[len(vals) // 2],
            "spread_semitones": round(spread_st, 2),
        }
        if spread_st > max_same_char_semitones:
            warnings.append({
                "code": "VOICE_F0_DRIFT",
                "character": char,
                "spread_semitones": round(spread_st, 2),
                "threshold": max_same_char_semitones,
                "message": (
                    f"角色 '{char}' 跨镜 F0 中位数极差 {spread_st:.2f} 半音 > {max_same_char_semitones} 半音"
                    f"（{vals[0]:.1f}–{vals[-1]:.1f} Hz），音色出现年轻/苍老漂移风险"
                ),
            })

    # 2. Same-scene character acoustic separation (>= 3.0 semitones or >= 25 Hz)
    scene_pairs: List[Dict[str, Any]] = []
    for scene_id, cmap in by_scene_char.items():
        chars = sorted(cmap.keys())
        for i in range(len(chars)):
            for j in range(i + 1, len(chars)):
                c1, c2 = chars[i], chars[j]
                f1 = sorted(cmap[c1])[len(cmap[c1]) // 2]
                f2 = sorted(cmap[c2])[len(cmap[c2]) // 2]
                st = semitone_diff(f1, f2)
                hz = abs(f1 - f2)
                pair_info = {
                    "scene_id": scene_id,
                    "characters": [c1, c2],
                    "f0_hz": [round(f1, 2), round(f2, 2)],
                    "diff_semitones": round(st, 2),
                    "diff_hz": round(hz, 2),
                }
                scene_pairs.append(pair_info)
                if st < min_distinct_char_semitones and hz < min_distinct_hz:
                    warnings.append({
                        "code": "VOICE_CAST_COLLISION",
                        "scene_id": scene_id,
                        "characters": [c1, c2],
                        "diff_semitones": round(st, 2),
                        "diff_hz": round(hz, 2),
                        "message": (
                            f"场景 {scene_id} 中角色 '{c1}'({f1:.1f}Hz) 与 '{c2}'({f2:.1f}Hz) "
                            f"声学距离仅 {st:.2f} 半音 / {hz:.1f} Hz，低于门限，易混淆声线"
                        ),
                    })

    return {
        "status": "WARN" if warnings else "PASS",
        "gate_level": "soft_warn",
        "thresholds": {
            "max_same_char_semitones": max_same_char_semitones,
            "min_distinct_char_semitones": min_distinct_char_semitones,
            "min_distinct_hz": min_distinct_hz,
        },
        "characters": char_summary,
        "scene_pairs": scene_pairs,
        "measurements": measurements,
        "warning_count": len(warnings),
        "warnings": warnings,
    }
