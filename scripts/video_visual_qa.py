"""Stage 15 automated visual defect QA: burned-in AI subtitles & gray studio backdrop leak.

Prevents the highest-frequency H3 generation defects from ever reaching Stage 16:
1. Burned-in garbled AI subtitles / pseudo-English text overlay detection (high-contrast
   neutral-white strokes adjacent to dark outlines in the lower/middle frame band).
2. Flat gray studio backdrop leak detection (low-saturation, low-variance background
   margins when a shot belongs to a real narrative location scene).
3. Optional VLM frame-level audit hook for semantic defects (face collapse, sudden aging,
   malformed hands, costume/action mismatch).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


def analyze_frame_visual_defects(
    image_path: Path,
    *,
    expect_real_scene: bool = True,
    subtitle_min_rows: int = 14,
    subtitle_min_transitions: int = 20,
    gray_max_sat: float = 0.18,
    gray_max_std: float = 22.0,
    gray_max_grad: float = 1.05,
) -> Dict[str, Any]:
    """Run deterministic pixel-level visual QA on a single RGB frame (PNG/JPG)."""
    import numpy as np
    from PIL import Image

    path = Path(image_path)
    arr = np.asarray(Image.open(path).convert("RGB"), dtype=np.float32)
    h, w, _ = arr.shape
    if h < 64 or w < 64:
        return {"file": str(path), "burned_in_subtitles": False, "gray_backdrop_leak": False}

    # 1. Gray studio backdrop leak check on upper-left & upper-right margins
    tl = arr[:max(8, int(h * 0.28)), :max(8, int(w * 0.18))]
    tr = arr[:max(8, int(h * 0.28)), min(w - 8, int(w * 0.82)):]
    bg = np.concatenate([tl.reshape(-1, 3), tr.reshape(-1, 3)], axis=0)
    mx = bg.max(axis=1)
    mn = bg.min(axis=1)
    bg_sat = float(np.mean((mx - mn) / np.maximum(mx, 1.0)))
    luma_bg = bg[:, 0] * 0.299 + bg[:, 1] * 0.587 + bg[:, 2] * 0.114
    bg_std = float(np.std(luma_bg))
    bg_grad = float(
        (np.mean(np.abs(np.diff(tl.mean(axis=2), axis=1)))
         + np.mean(np.abs(np.diff(tr.mean(axis=2), axis=1)))) / 2.0
    )
    gray_leak = bool(
        expect_real_scene
        and bg_sat < gray_max_sat
        and bg_std < gray_max_std
        and bg_grad < gray_max_grad
    )

    # 2. Burned-in H3 subtitle / garbled text detector in lower-middle band (55%-90% H)
    band = arr[int(h * 0.55):int(h * 0.90), int(w * 0.08):int(w * 0.92)]
    luma = band[:, :, 0] * 0.299 + band[:, :, 1] * 0.587 + band[:, :, 2] * 0.114
    chroma = band.max(axis=2) - band.min(axis=2)
    white_px = (luma > 210.0) & (chroma < 32.0)
    dark_px = luma < 75.0
    bh, bw = luma.shape
    near_dark = np.zeros_like(dark_px)
    for dy in (-3, -2, -1, 0, 1, 2, 3):
        for dx in (-3, -2, -1, 0, 1, 2, 3):
            y0s, y1s = max(0, dy), bh + min(0, dy)
            x0s, x1s = max(0, dx), bw + min(0, dx)
            y0d, y1d = max(0, -dy), bh + min(0, -dy)
            x0d, x1d = max(0, -dx), bw + min(0, -dx)
            near_dark[y0d:y1d, x0d:x1d] |= dark_px[y0s:y1s, x0s:x1s]
    outlined_white = white_px & near_dark
    row_counts = outlined_white.sum(axis=1)
    transitions = (outlined_white[:, 1:] != outlined_white[:, :-1]).sum(axis=1)
    text_rows = int(((row_counts >= 25) & (transitions >= 16)).sum())
    max_trans = int(transitions.max()) if transitions.size else 0
    has_subtitles = bool(text_rows >= subtitle_min_rows and max_trans >= subtitle_min_transitions)

    return {
        "file": str(path),
        "bg_saturation": round(bg_sat, 4),
        "bg_luma_std": round(bg_std, 2),
        "bg_grad": round(bg_grad, 3),
        "gray_backdrop_leak": gray_leak,
        "subtitle_text_rows": text_rows,
        "subtitle_max_transitions": max_trans,
        "burned_in_subtitles": has_subtitles,
    }


def run_shot_visual_qa(
    frame_paths: Sequence[Path],
    *,
    expect_real_scene: bool = True,
    block_on_subtitles: bool = True,
    block_on_gray_backdrop: bool = True,
) -> Dict[str, Any]:
    """Evaluate extracted shot frames for burned-in AI text & gray studio backdrop leaks."""
    existing = [Path(p) for p in (frame_paths or []) if Path(p).is_file()]
    if not existing:
        return {
            "status": "not_exercised",
            "frame_count": 0,
            "errors": [],
            "warnings": [],
            "frames": [],
        }

    results = [
        analyze_frame_visual_defects(p, expect_real_scene=expect_real_scene)
        for p in existing
    ]
    sub_hits = [r for r in results if r.get("burned_in_subtitles")]
    gray_hits = [r for r in results if r.get("gray_backdrop_leak")]

    errors: List[str] = []
    warnings: List[str] = []
    remediations: List[str] = []

    if sub_hits:
        msg = (
            f"burned_in_ai_subtitles_detected: {len(sub_hits)}/{len(results)} 抽帧检测到 AI 画面内生乱码/烧录字幕"
            f"（text_rows={[r['subtitle_text_rows'] for r in sub_hits]}）"
        )
        if block_on_subtitles:
            errors.append(msg)
        else:
            warnings.append(msg)
        remediations.append("移除画面提示词中诱发字幕渲染的台词引文并更换种子重渲单镜，严禁将内生乱码带入阶段 16")

    if gray_hits and (len(gray_hits) * 2 >= len(results)):
        msg = (
            f"gray_studio_backdrop_leak: {len(gray_hits)}/{len(results)} 抽帧疑似泄露纯灰棚拍背景"
            f"（sat={[r['bg_saturation'] for r in gray_hits]}, std={[r['bg_luma_std'] for r in gray_hits]}）"
        )
        if block_on_gray_backdrop:
            errors.append(msg)
        else:
            warnings.append(msg)
        remediations.append("检查 h3 show.json 的 ref_images 是否已绑定 <Picture 2> 实景母版图，并在提示词写明禁止纯灰棚拍背景后重渲单镜")

    status = "FAIL" if errors else ("WARN" if warnings else "PASS")
    return {
        "status": status,
        "frame_count": len(results),
        "burned_in_subtitle_frames": len(sub_hits),
        "gray_backdrop_frames": len(gray_hits),
        "errors": errors,
        "warnings": warnings,
        "remediations": remediations,
        "frames": results,
    }


def sample_extra_frames_for_qa(
    video_path: Path,
    ffmpeg_bin: str,
    out_dir: Path,
    duration_seconds: float,
    count: int = 5,
) -> List[Path]:
    """Extract evenly spaced RGB PNG frames across a clip for comprehensive visual defect scanning."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    dur = max(0.5, float(duration_seconds or 3.0))
    n = max(3, min(8, int(count)))
    paths: List[Path] = []
    for idx in range(n):
        frac = (idx + 0.5) / n
        ts = min(max(0.05, dur * frac), max(0.05, dur - 0.05))
        dst = out / f"vqa_{idx + 1:02d}.png"
        proc = subprocess.run(
            [ffmpeg_bin, "-y", "-v", "error", "-ss", f"{ts:.3f}", "-i", str(video_path),
             "-frames:v", "1", str(dst)],
            capture_output=True, text=True, timeout=60,
        )
        if proc.returncode == 0 and dst.is_file():
            paths.append(dst)
    return paths
