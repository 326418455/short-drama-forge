"""H3 quantitative media QA: 128px fixed-grid detection & action near-static MAD ratio.

Implements quantitative post-generation checks without requiring OpenCV:
- Fixed 128px tile-grid seam check -> strictly separates clean / residual / suspected
  (never upgrades ``residual`` to ``clean``).
- Action near-static check -> extracts 8-12 grayscale frames via ffmpeg and computes
  inter-frame MAD; flags ``slow_motion_suspected`` if MAD < 1.0 exceeds 20% or
  continuous static span exceeds 0.5s.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from h3_locator import find_h3_script


def _read_pgm(path: Path) -> Tuple[int, int, bytes]:
    """Parse binary PGM (P5) produced by ffmpeg -pix_fmt gray."""
    data = path.read_bytes()
    idx = 0
    tokens: List[bytes] = []
    n = len(data)
    while len(tokens) < 4 and idx < n:
        while idx < n and data[idx] in b" \t\r\n":
            idx += 1
        if idx < n and data[idx] == ord("#"):
            while idx < n and data[idx] != ord("\n"):
                idx += 1
            continue
        start = idx
        while idx < n and data[idx] not in b" \t\r\n":
            idx += 1
        if idx > start:
            tokens.append(data[start:idx])
    if len(tokens) < 4 or tokens[0] != b"P5":
        raise ValueError("invalid P5 PGM frame")
    width = int(tokens[1])
    height = int(tokens[2])
    # Skip single whitespace byte after maxval
    if idx < n and data[idx] in b" \t\r\n":
        idx += 1
    pixels = data[idx:idx + width * height]
    if len(pixels) != width * height:
        raise ValueError("truncated PGM payload")
    return width, height, pixels


def compute_grid_seam_ratio(width: int, height: int, pixels: bytes, stride: int = 128) -> Dict[str, Any]:
    """Measure edge-gradient ratio at ``stride``-pixel boundaries vs interior columns/rows.

    Returns status in {``clean``, ``residual``, ``suspected``}.
    """
    if width < stride * 2 and height < stride * 2:
        return {"status": "not_exercised", "ratio": 1.0, "reason": "resolution smaller than 2x grid stride"}

    def col_grad(x: int) -> float:
        total = 0
        for y in range(height):
            off = y * width + x
            total += abs(pixels[off] - pixels[off - 1])
        return total / max(1, height)

    def row_grad(y: int) -> float:
        total = 0
        off = y * width
        prev = (y - 1) * width
        for x in range(width):
            total += abs(pixels[off + x] - pixels[prev + x])
        return total / max(1, width)

    seam_vals: List[float] = []
    neighbor_vals: List[float] = []

    for x in range(stride, width - 2, stride):
        seam_vals.append(col_grad(x))
        for dx in (-4, -2, 2, 4):
            nx = x + dx
            if 1 <= nx < width:
                neighbor_vals.append(col_grad(nx))

    for y in range(stride, height - 2, stride):
        seam_vals.append(row_grad(y))
        for dy in (-4, -2, 2, 4):
            ny = y + dy
            if 1 <= ny < height:
                neighbor_vals.append(row_grad(ny))

    if not seam_vals or not neighbor_vals:
        return {"status": "not_exercised", "ratio": 1.0}

    seam_mean = sum(seam_vals) / len(seam_vals)
    neigh_mean = sum(neighbor_vals) / len(neighbor_vals)
    # Handle completely flat backgrounds cleanly
    if seam_mean < 1.5 and neigh_mean < 1.5:
        ratio = 1.0
    else:
        ratio = seam_mean / max(neigh_mean, 0.5)

    if ratio >= 1.85:
        status = "suspected"
    elif ratio >= 1.25:
        status = "residual"
    else:
        status = "clean"

    return {
        "status": status,
        "stride": stride,
        "ratio": round(ratio, 3),
        "seam_grad_mean": round(seam_mean, 3),
        "neighbor_grad_mean": round(neigh_mean, 3),
    }


def compute_frame_mad(pixels_a: bytes, pixels_b: bytes) -> float:
    """Compute mean absolute difference (0-255 scale) between two equal-sized frames."""
    n = min(len(pixels_a), len(pixels_b))
    if n == 0:
        return 0.0
    # Sample every 4th pixel for fast, accurate pure-Python MAD on high-res frames
    step = 4 if n > 100000 else 1
    total = 0
    count = 0
    for i in range(0, n, step):
        total += abs(pixels_a[i] - pixels_b[i])
        count += 1
    return total / max(1, count)


def analyze_action_motion(
    frame_buffers: Sequence[bytes],
    sample_interval_seconds: float,
    mad_threshold: float = 1.0,
    max_near_static_ratio: float = 0.20,
    max_freeze_seconds: float = 0.50,
) -> Dict[str, Any]:
    """Evaluate action-shot motion continuity from sampled frames."""
    if len(frame_buffers) < 2:
        return {"status": "not_exercised", "pair_count": 0, "near_static_ratio": 0.0, "max_freeze_seconds": 0.0}

    mads: List[float] = []
    near_static_pairs = 0
    longest_static_run = 0
    current_run = 0

    for i in range(len(frame_buffers) - 1):
        mad = compute_frame_mad(frame_buffers[i], frame_buffers[i + 1])
        mads.append(round(mad, 3))
        if mad < mad_threshold:
            near_static_pairs += 1
            current_run += 1
            longest_static_run = max(longest_static_run, current_run)
        else:
            current_run = 0

    ratio = near_static_pairs / len(mads)
    freeze_sec = longest_static_run * sample_interval_seconds
    flagged = (ratio > max_near_static_ratio) or (freeze_sec > max_freeze_seconds)

    return {
        "status": "slow_motion_suspected" if flagged else "PASS",
        "pair_count": len(mads),
        "mads": mads,
        "near_static_ratio": round(ratio, 3),
        "max_freeze_seconds": round(freeze_sec, 3),
        "thresholds": {
            "mad_threshold": mad_threshold,
            "max_near_static_ratio": max_near_static_ratio,
            "max_freeze_seconds": max_freeze_seconds,
        },
        "remediation": (
            "动作段近静止比例过高或存在 >0.5s 停顿，禁止后期变速/插帧掩盖；请回阶段 11/14 提高事件密度或接入白模预演重生成。"
            if flagged else ""
        ),
    }


def run_h3_native_grid_check(
    video_path: Path,
    out_dir: Path,
    *,
    ffmpeg_bin: Optional[str] = None,
    ffprobe_bin: Optional[str] = None,
    period: int = 128,
    max_frames: int = 48,
    keep_visuals: bool = True,
) -> Optional[Dict[str, Any]]:
    """Invoke bundled h3lite-main `h3_grid_check.py` for full native Rec.709 128px grid screening.

    Returns normalized grid_check dict (with `engine: "h3_grid_check.py"`), or None if the
    native script or its dependencies (numpy/PIL) cannot run so the caller can fall back.
    """
    script = find_h3_script("h3_grid_check.py")
    if not script or not script.is_file():
        return None
    video = Path(video_path).resolve()
    if not video.is_file():
        return None
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, str(script),
        "--video", str(video),
        "--out-dir", str(out),
        "--period", str(int(period)),
        "--max-frames", str(int(max_frames)),
        "--json",
    ]
    if not keep_visuals:
        cmd.append("--no-visuals")
    if ffmpeg_bin:
        cmd += ["--ffmpeg", str(ffmpeg_bin)]
    if ffprobe_bin:
        cmd += ["--ffprobe", str(ffprobe_bin)]

    try:
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=180
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode not in (0, 1):
        return None
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        report_file = out / f"{video.stem}_grid_report.json"
        if report_file.is_file():
            payload = json.loads(report_file.read_text(encoding="utf-8"))
        else:
            return None
    verdict = payload.get("verdict") if isinstance(payload, dict) else None
    if not isinstance(verdict, dict) or "status" not in verdict:
        return None
    return {
        "engine": "h3_grid_check.py",
        "status": str(verdict.get("status") or "clean"),
        "stride": int(payload.get("period") or period),
        "ratio": round(float(verdict.get("max_step_ratio") or 1.0), 3),
        "x_step_ratio": round(float(verdict.get("x_step_ratio") or 1.0), 3),
        "y_step_ratio": round(float(verdict.get("y_step_ratio") or 1.0), 3),
        "min_fraction_frames_above_1": round(float(verdict.get("min_fraction_frames_above_1") or 0.0), 3),
        "frame_count": int(payload.get("frame_count") or 0),
        "visuals": payload.get("visuals") or {},
        "report_path": payload.get("report_path"),
    }


def run_video_grid_and_motion_qa(
    video_path: Path,
    ffmpeg_bin: str,
    work_dir: Path,
    duration_seconds: float = 5.0,
    sample_count: int = 10,
    is_action: bool = False,
    ffprobe_bin: Optional[str] = None,
    prefer_h3_native: bool = True,
) -> Dict[str, Any]:
    """Run native `h3_grid_check.py` (with pure-Python fallback) + action near-static MAD QA."""
    video = Path(video_path)
    out_dir = Path(work_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if not video.is_file():
        return {"status": "FAIL", "error": f"video_not_found: {video}"}

    count = max(4, min(12, int(sample_count)))
    fps = max(0.5, count / max(duration_seconds, 1.0))
    pattern = out_dir / "frame_%03d.pgm"
    for old in out_dir.glob("frame_*.pgm"):
        old.unlink(missing_ok=True)

    proc = subprocess.run(
        [ffmpeg_bin, "-y", "-v", "error", "-i", str(video),
         "-vf", f"fps={fps:.4f}", "-frames:v", str(count), "-pix_fmt", "gray", str(pattern)],
        capture_output=True, text=True, timeout=120,
    )
    if proc.returncode != 0:
        return {"status": "FAIL", "error": f"ffmpeg frame extraction failed: {proc.stderr.strip()}"}

    frames = sorted(out_dir.glob("frame_*.pgm"))
    if len(frames) < 2:
        return {"status": "FAIL", "error": "fewer than 2 frames extracted"}

    parsed = [_read_pgm(f) for f in frames]
    grid_result: Optional[Dict[str, Any]] = None
    if prefer_h3_native:
        grid_result = run_h3_native_grid_check(
            video,
            out_dir / "h3_grid",
            ffmpeg_bin=ffmpeg_bin,
            ffprobe_bin=ffprobe_bin,
            period=128,
            max_frames=36,
            keep_visuals=True,
        )
    if grid_result is None:
        mid_w, mid_h, mid_pix = parsed[len(parsed) // 2]
        grid_result = compute_grid_seam_ratio(mid_w, mid_h, mid_pix, stride=128)
        grid_result["engine"] = "pure_python_fallback"
    interval = max(duration_seconds, 1.0) / max(1, len(parsed) - 1)
    motion_result = analyze_action_motion([p[2] for p in parsed], sample_interval_seconds=interval)

    overall = "PASS"
    warnings: List[str] = []
    if grid_result["status"] == "suspected":
        overall = "WARN"
        warnings.append(f"检测到疑似 128px 固定网格/接缝（ratio={grid_result['ratio']}，engine={grid_result.get('engine')}），建议做 fp16 VAE 单变量 A/B，勿用模糊遮盖")
    elif grid_result["status"] == "residual":
        warnings.append(f"128px 网格检查为 residual（ratio={grid_result['ratio']}），已按实记录不改写为 clean")

    if is_action and motion_result["status"] == "slow_motion_suspected":
        overall = "FAIL"
        warnings.append(motion_result["remediation"])

    return {
        "status": overall,
        "video": str(video),
        "sampled_frames": len(parsed),
        "grid_check": grid_result,
        "motion_check": motion_result,
        "warnings": warnings,
    }
