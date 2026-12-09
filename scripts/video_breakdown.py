"""Reference video breakdown & quantitative pacing benchmark (pre-Stage 3).

Absorbs the deterministic measurement philosophy of drama-skills' breakdown_tool.py
and the adaptive cut-detection metrics of Toonflow's frameAnalysisNode/sceneDetector.ts:
- Probes video duration, resolution, aspect ratio, and fps via ffprobe.
- Detects shot cuts via ffmpeg scene-change detection (with edge-ignore and
  minimum-shot-length debounce) and computes shot length distributions (mean,
  median, p10, p90, short-shot ratio, long-shot ratio, opening 3s & 15s cuts).
- Measures audio voiced intervals (silencedetect) and integrated loudness (ebur128).
- Parses optional SRT/VTT transcripts to compute real dialogue_chars_per_sec &
  dialogue_turns_per_15s.
- Optionally builds a visual contact-sheet PNG (one thumbnail per detected shot).
- Writes `00-benchmark/benchmark-card.json` & `benchmark-card.md` with explicit
  `pacing_anchors` consumed automatically by Stages 5, 6, and 11.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import statistics
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from configuration import tool_path
from pipeline_io import write_json

DEFAULT_SCENE_THRESHOLD = 0.28
EDGE_IGNORE_SECONDS = 0.30
MIN_SCENE_SECONDS = 0.50
LONG_SHOT_SECONDS = 4.0
SHORT_SHOT_SECONDS = 2.0


def _resolve_bin(name: str, key: str) -> Optional[str]:
    cfg = tool_path(key)
    if cfg and Path(cfg).is_file():
        return cfg
    return shutil.which(name)


def _probe_video(ffprobe: str, video: Path) -> Dict[str, Any]:
    proc = subprocess.run(
        [ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(video)],
        capture_output=True, text=True, timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {video}: {proc.stderr.strip()}")
    data = json.loads(proc.stdout or "{}")
    vstream = next((s for s in data.get("streams") or [] if s.get("codec_type") == "video"), None)
    astream = next((s for s in data.get("streams") or [] if s.get("codec_type") == "audio"), None)
    if not vstream:
        raise RuntimeError(f"No video stream in {video}")
    dur = float(vstream.get("duration") or (data.get("format") or {}).get("duration") or 0.0)
    r_fps = str(vstream.get("r_frame_rate") or "24/1")
    try:
        num, den = r_fps.split("/")
        fps = float(num) / max(float(den), 1.0)
    except Exception:
        fps = 24.0
    width = int(vstream.get("width") or 0)
    height = int(vstream.get("height") or 0)
    aspect = "9:16" if height > width else ("16:9" if width > height else "1:1")
    return {
        "duration": round(dur, 3),
        "width": width,
        "height": height,
        "fps": round(fps, 3),
        "aspect": aspect,
        "has_audio": astream is not None,
    }


def _detect_cuts_rgb_adaptive(
    ffmpeg: str,
    video: Path,
    duration: float,
    sample_fps: float = 4.0,
    score_threshold: float = 28.0,
) -> List[float]:
    """Toonflow-inspired RGB spatial + histogram cut detector (catches pure-color cuts missed by luma SAD)."""
    w, h = 64, 36
    frame_bytes = w * h * 3
    proc = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-v", "error", "-i", str(video), "-an",
            "-vf", f"fps={sample_fps:.2f},scale={w}:{h}:flags=bilinear,format=rgb24",
            "-f", "rawvideo", "-",
        ],
        capture_output=True, timeout=180,
    )
    if proc.returncode != 0 or not proc.stdout:
        return []
    raw = proc.stdout
    n_frames = len(raw) // frame_bytes
    if n_frames < 2:
        return []
    cuts: List[float] = []
    prev = raw[:frame_bytes]
    for i in range(1, n_frames):
        cur = raw[i * frame_bytes:(i + 1) * frame_bytes]
        # Spatial max-channel RGB difference (Toonflow sceneDetector.ts formula)
        spatial_sum = 0
        for p in range(0, frame_bytes, 3):
            dr = abs(prev[p] - cur[p])
            dg = abs(prev[p + 1] - cur[p + 1])
            db = abs(prev[p + 2] - cur[p + 2])
            spatial_sum += max(dr, dg, db)
        score = 100.0 * spatial_sum / ((frame_bytes // 3) * 255.0)
        t = round(i / sample_fps, 3)
        if score >= score_threshold and EDGE_IGNORE_SECONDS <= t <= max(EDGE_IGNORE_SECONDS, duration - EDGE_IGNORE_SECONDS):
            cuts.append(t)
        prev = cur
    return cuts


def detect_cuts_ffmpeg(
    ffmpeg: str,
    video: Path,
    duration: float,
    threshold: float = DEFAULT_SCENE_THRESHOLD,
    min_scene_seconds: float = MIN_SCENE_SECONDS,
) -> List[float]:
    """Hybrid cut detector combining ffmpeg luma scene-score + Toonflow RGB channel distance."""
    proc = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-v", "info", "-i", str(video),
            "-vf", f"select='gt(scene,{threshold:.3f})',showinfo",
            "-an", "-f", "null", "-",
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    raw_times: List[float] = []
    for m in re.finditer(r"pts_time:([0-9]+(?:\.[0-9]+)?)", proc.stderr or ""):
        t = float(m.group(1))
        if EDGE_IGNORE_SECONDS <= t <= max(EDGE_IGNORE_SECONDS, duration - EDGE_IGNORE_SECONDS):
            raw_times.append(round(t, 3))

    # Merge RGB channel cuts so chroma-dominant transitions are never missed
    rgb_cuts = _detect_cuts_rgb_adaptive(ffmpeg, video, duration, score_threshold=max(20.0, threshold * 100.0))
    raw_times.extend(rgb_cuts)

    # Debounce rapid flash frames using min_scene_seconds (Toonflow-inspired guard)
    cuts: List[float] = []
    last_t = 0.0
    for t in sorted(raw_times):
        if t - last_t >= min_scene_seconds:
            cuts.append(t)
            last_t = t
    return cuts


def measure_audio_rhythm(ffmpeg: str, video: Path, duration: float) -> Dict[str, Any]:
    """Measure voiced speech ratio (via silencedetect) and integrated LUFS (ebur128)."""
    proc = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-i", str(video),
            "-af", "silencedetect=noise=-35dB:d=0.35,ebur128=peak=true",
            "-vn", "-f", "null", "-",
        ],
        capture_output=True, text=True, timeout=240,
    )
    stderr = proc.stderr or ""
    silences: List[Tuple[float, float]] = []
    cur_start: Optional[float] = None
    for line in stderr.splitlines():
        ms = re.search(r"silence_start:\s*([0-9.]+)", line)
        if ms:
            cur_start = float(ms.group(1))
        me = re.search(r"silence_end:\s*([0-9.]+)", line)
        if me and cur_start is not None:
            silences.append((cur_start, float(me.group(1))))
            cur_start = None
    if cur_start is not None and duration > cur_start:
        silences.append((cur_start, duration))

    silent_sec = sum(max(0.0, e - s) for s, e in silences)
    voiced_ratio = max(0.0, min(1.0, (duration - silent_sec) / max(duration, 0.001)))

    lufs_match = re.findall(r"I:\s*(-?[0-9]+(?:\.[0-9]+)?)\s*LUFS", stderr)
    lufs = float(lufs_match[-1]) if lufs_match else None
    tp_match = re.findall(r"Peak:\s*(-?[0-9]+(?:\.[0-9]+)?)\s*dBFS", stderr)
    true_peak = float(tp_match[-1]) if tp_match else None

    return {
        "silence_count": len(silences),
        "silent_seconds": round(silent_sec, 3),
        "voiced_ratio": round(voiced_ratio, 3),
        "integrated_lufs": lufs,
        "true_peak_dbfs": true_peak,
    }


def parse_subtitle_metrics(srt_path: Path, duration: float) -> Dict[str, Any]:
    """Extract real dialogue density (chars/sec) and turns per 15s from SRT/VTT."""
    text = srt_path.read_text(encoding="utf-8", errors="replace")
    ts_re = re.compile(
        r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})"
    )
    blocks = re.split(r"\r?\n\s*\r?\n", text.strip())
    cues: List[Dict[str, Any]] = []
    for b in blocks:
        lines = [l.strip() for l in b.splitlines() if l.strip()]
        ts_idx = next((i for i, l in enumerate(lines) if ts_re.search(l)), -1)
        if ts_idx < 0:
            continue
        m = ts_re.search(lines[ts_idx])
        if not m:
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = [int(x) for x in m.groups()]
        start = h1 * 3600 + m1 * 60 + s1 + ms1 / 1000.0
        end = h2 * 3600 + m2 * 60 + s2 + ms2 / 1000.0
        body = " ".join(lines[ts_idx + 1:]).strip()
        clean_chars = len(re.sub(r"[\s，。！？、；：…—,.!?;:\"'“”‘’()（）\[\]【】]", "", body))
        if clean_chars > 0 and end > start:
            cues.append({"start": start, "end": end, "chars": clean_chars, "text": body})

    total_chars = sum(c["chars"] for c in cues)
    speech_dur = sum(max(0.1, c["end"] - c["start"]) for c in cues)
    eff_dur = max(duration, speech_dur, 1.0)
    return {
        "cue_count": len(cues),
        "total_chars": total_chars,
        "speech_seconds": round(speech_dur, 3),
        "dialogue_chars_per_sec": round(total_chars / eff_dur, 2),
        "speech_rate_chars_per_sec": round(total_chars / max(speech_dur, 0.1), 2) if speech_dur else 0.0,
        "turns_per_15s": round(len(cues) * (15.0 / eff_dur), 2),
        "first_line_at": round(cues[0]["start"], 3) if cues else None,
    }


def build_contact_sheet(
    ffmpeg: str,
    video: Path,
    shots: Sequence[Dict[str, Any]],
    out_png: Path,
    max_thumbs: int = 36,
) -> Optional[str]:
    """Extract midpoint thumbnails for detected shots and compose a contact sheet PNG."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    picked = list(shots[:max_thumbs])
    if not picked:
        return None
    thumbs: List[Tuple[int, float, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for sh in picked:
            mid = (float(sh["start"]) + float(sh["end"])) / 2.0
            frame_png = tmp_dir / f"s_{sh['index']:03d}.png"
            proc = subprocess.run(
                [ffmpeg, "-hide_banner", "-v", "error", "-ss", f"{mid:.3f}", "-i", str(video),
                 "-frames:v", "1", "-vf", "scale=240:-2", str(frame_png)],
                capture_output=True, text=True, timeout=30,
            )
            if proc.returncode == 0 and frame_png.is_file():
                thumbs.append((sh["index"], sh["duration"], Image.open(frame_png).convert("RGB")))
        if not thumbs:
            return None
        tw, th = thumbs[0][2].size
        cols = min(6, len(thumbs))
        rows = math.ceil(len(thumbs) / cols)
        pad = 8
        label_h = 22
        canvas = Image.new("RGB", (cols * (tw + pad) + pad, rows * (th + label_h + pad) + pad), (20, 22, 26))
        draw = ImageDraw.Draw(canvas)
        for i, (sidx, sdur, img) in enumerate(thumbs):
            r, c = divmod(i, cols)
            x = pad + c * (tw + pad)
            y = pad + r * (th + label_h + pad)
            canvas.paste(img, (x, y))
            draw.text((x + 4, y + th + 4), f"#{sidx:02d}  {sdur:.2f}s", fill=(230, 235, 240))
        out_png.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(out_png)
        return str(out_png)


def measure_reference_video(
    video_path: Path,
    *,
    srt_path: Optional[Path] = None,
    threshold: float = DEFAULT_SCENE_THRESHOLD,
    min_scene_seconds: float = MIN_SCENE_SECONDS,
    contact_sheet_out: Optional[Path] = None,
) -> Dict[str, Any]:
    """Measure one reference episode video into deterministic pacing & audio metrics."""
    ffmpeg = _resolve_bin("ffmpeg", "FFMPEG_BIN")
    ffprobe = _resolve_bin("ffprobe", "FFPROBE_BIN")
    if not ffmpeg or not ffprobe:
        raise RuntimeError("需要 ffmpeg 与 ffprobe 才能执行视频拉片测量")

    video = Path(video_path).resolve()
    if not video.is_file():
        raise FileNotFoundError(f"对标视频不存在：{video}")

    info = _probe_video(ffprobe, video)
    duration = info["duration"]
    cuts = detect_cuts_ffmpeg(ffmpeg, video, duration, threshold=threshold, min_scene_seconds=min_scene_seconds)
    boundaries = [0.0] + cuts + [duration]
    shots: List[Dict[str, Any]] = []
    for idx in range(len(boundaries) - 1):
        s, e = boundaries[idx], boundaries[idx + 1]
        d = round(max(0.0, e - s), 3)
        if d > 0:
            shots.append({"index": len(shots) + 1, "start": round(s, 3), "end": round(e, 3), "duration": d})

    durs = [sh["duration"] for sh in shots] or [duration]
    sorted_d = sorted(durs)
    k = len(sorted_d)
    p10 = sorted_d[max(0, int(0.10 * (k - 1)))]
    p90 = sorted_d[min(k - 1, int(0.90 * (k - 1)))]

    audio = measure_audio_rhythm(ffmpeg, video, duration) if info["has_audio"] else {"voiced_ratio": 0.0, "integrated_lufs": None}
    transcript = parse_subtitle_metrics(Path(srt_path), duration) if srt_path and Path(srt_path).is_file() else None
    sheet_path = build_contact_sheet(ffmpeg, video, shots, contact_sheet_out) if contact_sheet_out else None

    return {
        "file": str(video),
        "video_info": info,
        "threshold": threshold,
        "shot_count": len(shots),
        "cut_timestamps": cuts,
        "shots": shots,
        "shot_stats": {
            "avg_shot_seconds": round(sum(durs) / len(durs), 2),
            "median_shot_seconds": round(statistics.median(durs), 2),
            "min_shot_seconds": round(min(durs), 2),
            "max_shot_seconds": round(max(durs), 2),
            "p10_shot_seconds": round(p10, 2),
            "p90_shot_seconds": round(p90, 2),
            "short_shot_ratio": round(sum(1 for d in durs if d <= SHORT_SHOT_SECONDS) / len(durs), 3),
            "long_shot_ratio": round(sum(1 for d in durs if d >= LONG_SHOT_SECONDS) / len(durs), 3),
            "opening_3s_cuts": sum(1 for t in cuts if t <= 3.0),
            "opening_15s_cuts": sum(1 for t in cuts if t <= 15.0),
        },
        "audio_rhythm": audio,
        "transcript": transcript,
        "contact_sheet": sheet_path,
    }


def write_benchmark_from_videos(
    project: Path,
    video_paths: Sequence[Path],
    *,
    title: str,
    srt_paths: Optional[Sequence[Path]] = None,
    source_tier: str = "T1",
    platform: str = "抖音/红果",
    threshold: float = DEFAULT_SCENE_THRESHOLD,
    transferable: Sequence[str] = (),
    non_transferable: Sequence[str] = (),
    notes: str = "",
    make_contact_sheet: bool = True,
) -> Dict[str, Any]:
    """Measure one or more reference videos and emit `00-benchmark/benchmark-card.json` + `.md`."""
    root = Path(project).resolve()
    bench_dir = root / "00-benchmark"
    bench_dir.mkdir(parents=True, exist_ok=True)
    srts = list(srt_paths or [])

    measured_episodes: List[Dict[str, Any]] = []
    for idx, vp in enumerate(video_paths):
        srt = srts[idx] if idx < len(srts) else None
        cs_out = (bench_dir / f"contact-sheet-{idx + 1:02d}.png") if make_contact_sheet else None
        m = measure_reference_video(
            Path(vp), srt_path=srt, threshold=threshold, contact_sheet_out=cs_out
        )
        measured_episodes.append(m)

    all_avgs = [m["shot_stats"]["avg_shot_seconds"] for m in measured_episodes]
    all_meds = [m["shot_stats"]["median_shot_seconds"] for m in measured_episodes]
    all_durs = [m["video_info"]["duration"] for m in measured_episodes]
    all_open3 = [m["shot_stats"]["opening_3s_cuts"] for m in measured_episodes]
    all_open15 = [m["shot_stats"]["opening_15s_cuts"] for m in measured_episodes]
    all_lufs = [m["audio_rhythm"]["integrated_lufs"] for m in measured_episodes if m["audio_rhythm"].get("integrated_lufs") is not None]
    all_dens = [m["transcript"]["dialogue_chars_per_sec"] for m in measured_episodes if isinstance(m.get("transcript"), dict)]

    avg_shot = round(statistics.mean(all_avgs), 2) if all_avgs else 3.2
    med_shot = round(statistics.median(all_meds), 2) if all_meds else 2.8
    ep_sec = round(statistics.mean(all_durs), 1) if all_durs else 90.0
    dial_density = round(statistics.mean(all_dens), 2) if all_dens else 3.5

    pacing_anchors = {
        "target_episode_seconds": ep_sec,
        "target_avg_shot_seconds": avg_shot,
        "target_median_shot_seconds": med_shot,
        "avg_shot_tolerance_ratio": 0.35,
        "opening_3s_min_cuts": max(1, int(round(statistics.mean(all_open3)))) if all_open3 else 1,
        "opening_15s_target_cuts": max(3, int(round(statistics.mean(all_open15)))) if all_open15 else 5,
        "target_dialogue_chars_per_sec": dial_density,
        "reference_lufs": round(statistics.mean(all_lufs), 1) if all_lufs else -16.0,
    }

    card = {
        "schema_version": "2.0",
        "reference_title": title,
        "source_tier": source_tier,
        "target_platform": platform,
        "measurement_mode": "video_breakdown",
        "metrics": {
            "avg_shot_seconds": avg_shot,
            "median_shot_seconds": med_shot,
            "first_hook_seconds": 3.0,
            "dialogue_chars_per_sec": dial_density,
            "opening_3s_cuts": pacing_anchors["opening_3s_min_cuts"],
            "opening_15s_cuts": pacing_anchors["opening_15s_target_cuts"],
        },
        "pacing_anchors": pacing_anchors,
        "episodes": measured_episodes,
        "transferable_patterns": [p.strip() for p in transferable if str(p).strip()],
        "non_transferable_elements": [p.strip() for p in non_transferable if str(p).strip()],
        "notes": notes,
    }

    card_path = bench_dir / "benchmark-card.json"
    md_path = bench_dir / "benchmark-card.md"
    write_json(card_path, card)

    md_lines = [
        f"# 对标剧拉片测量报告 · {title}",
        "",
        f"- 测量模式：实测拉片（{len(measured_episodes)} 集视频）｜信源分级：{source_tier}｜目标平台：{platform}",
        f"- **节奏锚点**：单集时长 `{ep_sec}s`｜平均镜长 `{avg_shot}s`（中位 `{med_shot}s`）｜前 3s 切镜 `{pacing_anchors['opening_3s_min_cuts']}` 次｜前 15s 切镜 `{pacing_anchors['opening_15s_target_cuts']}` 次｜对白密度 `{dial_density} 字/秒`",
        "",
        "## 分集拉片明细",
        "| 样本 | 时长(s) | 镜头数 | 平均镜长(s) | 中位镜长(s) | 短镜占比(≤2s) | 有声占比 | 实测LUFS |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for m in measured_episodes:
        st = m["shot_stats"]
        au = m["audio_rhythm"]
        lufs_str = f"{au['integrated_lufs']:.1f}" if au.get("integrated_lufs") is not None else "—"
        md_lines.append(
            f"| {Path(m['file']).name} | {m['video_info']['duration']} | {m['shot_count']} | "
            f"{st['avg_shot_seconds']} | {st['median_shot_seconds']} | {int(st['short_shot_ratio']*100)}% | "
            f"{int(au.get('voiced_ratio', 0)*100)}% | {lufs_str} |"
        )
    md_lines.extend([
        "",
        "## 可迁移结构点",
        *([f"- {x}" for x in card["transferable_patterns"]] or ["- （待补充）"]),
        "",
        "## 不可迁移点（防照抄红线）",
        *([f"- {x}" for x in card["non_transferable_elements"]] or ["- （待补充）"]),
        "",
    ])
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return {
        "status": "passed",
        "benchmark_card": str(card_path),
        "benchmark_md": str(md_path),
        "pacing_anchors": pacing_anchors,
        "measured_episodes": len(measured_episodes),
    }
