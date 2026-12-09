"""Thin ffprobe/ffmpeg/Whisper adapters producing reviewable media evidence."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from production_contracts import asr_similarity
from h3_contract import sha256_file
from pipeline_io import write_json
from configuration import command_template, tool_path
from stage_layout import artifact_path


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def run(command: Sequence[str], timeout: int = 120) -> Tuple[int, str, str]:
    try:
        result = subprocess.run(list(command), capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=timeout)
        return result.returncode, result.stdout, result.stderr
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, "", str(exc)


def executable(name: str, configured: Optional[str] = None) -> Optional[str]:
    if configured:
        return configured if Path(configured).exists() else None
    return shutil.which(name)


def probe_video(video: Path, ffprobe: Optional[str] = None) -> Dict[str, Any]:
    binary = executable("ffprobe", ffprobe or tool_path("FFPROBE_BIN"))
    if not binary:
        return {"media_ok": False, "errors": ["ffprobe_unavailable"]}
    code, stdout, stderr = run([
        binary, "-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json", str(video),
    ], timeout=120)
    if code != 0:
        return {"media_ok": False, "errors": ["ffprobe_failed"], "stderr": stderr[-2000:]}
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        return {"media_ok": False, "errors": ["ffprobe_json_invalid"], "stderr": str(exc)}
    streams = data.get("streams", [])
    video_stream = next((item for item in streams if item.get("codec_type") == "video"), {})
    audio_streams = [item for item in streams if item.get("codec_type") == "audio"]
    duration_value = video_stream.get("duration") or data.get("format", {}).get("duration")
    try:
        duration = float(duration_value)
    except (TypeError, ValueError):
        duration = 0.0
    frames_value = video_stream.get("nb_read_frames") or video_stream.get("nb_frames")
    try:
        frames = int(frames_value)
    except (TypeError, ValueError):
        frames = None
    fps_text = video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate") or "0/1"
    try:
        numerator, denominator = fps_text.split("/", 1)
        fps = float(numerator) / float(denominator)
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    errors = []
    if not video_stream:
        errors.append("video_stream_missing")
    if duration <= 0:
        errors.append("duration_unverified")
    if frames is None:
        errors.append("frames_unverified")
    return {
        "media_ok": not errors,
        "errors": errors,
        "duration": duration,
        "actual_frames": frames,
        "fps": fps,
        "width": video_stream.get("width"),
        "height": video_stream.get("height"),
        "has_video": bool(video_stream),
        "has_audio": bool(audio_streams),
        "audio_stream_count": len(audio_streams),
        "probe": data,
        "video_sha256": sha256_file(video),
    }


def extract_three_frames(video: Path, output_dir: Path, duration: float,
                         ffmpeg: Optional[str] = None) -> Dict[str, Any]:
    binary = executable("ffmpeg", ffmpeg or tool_path("FFMPEG_BIN"))
    if not binary:
        return {"status": "FAIL", "errors": ["ffmpeg_unavailable"], "frames": {}}
    output_dir.mkdir(parents=True, exist_ok=True)
    times = {"first": 0.0, "middle": max(0.0, duration / 2), "last": max(0.0, duration - 0.05)}
    frames: Dict[str, str] = {}
    errors: List[str] = []
    for label, seconds in times.items():
        target = output_dir / f"{label}.png"
        code, _, stderr = run([
            binary, "-y", "-ss", f"{seconds:.3f}", "-i", str(video), "-frames:v", "1", str(target),
        ], timeout=120)
        if code != 0 or not target.is_file() or target.stat().st_size == 0:
            errors.append(f"{label}_frame_extract_failed: {stderr[-500:]}")
        else:
            frames[label] = str(target)
    return {"status": "FAIL" if errors else "EXTRACTED", "errors": errors, "frames": frames}


def asr_transcript(video: Path, output_dir: Path, expected_text: str) -> Dict[str, Any]:
    """Run an explicit ASR adapter; unavailable ASR is an error, never a zero-score pass."""
    output_dir.mkdir(parents=True, exist_ok=True)
    output_json = output_dir / "asr.json"
    custom = command_template("STORY2DRAMA_ASR_COMMAND").strip()
    if custom:
        command = []
        for part in shlex.split(custom):
            command.append(part.replace("{video}", str(video)).replace("{output_dir}", str(output_dir))
                           .replace("{output}", str(output_json)).replace("{language}", "zh"))
    else:
        binary = executable("whisper", tool_path("WHISPER_BIN"))
        if not binary:
            raise RuntimeError("ASR unavailable: set STORY2DRAMA_ASR_COMMAND or WHISPER_BIN")
        command = [binary, str(video), "--language", "Chinese", "--output_format", "json",
                   "--output_dir", str(output_dir), "--word_timestamps", "True"]
    code, stdout, stderr = run(command, timeout=900)
    if code != 0:
        raise RuntimeError("ASR command failed: " + (stderr or stdout)[-2000:])
    candidates = [output_json, output_dir / (video.stem + ".json")]
    payload = None
    source = None
    for candidate in candidates:
        if candidate.is_file():
            payload = json.loads(candidate.read_text(encoding="utf-8"))
            source = candidate
            break
    if payload is None:
        try:
            payload = json.loads(stdout)
            source = output_json
            write_json(source, payload)
        except json.JSONDecodeError as exc:
            raise RuntimeError("ASR adapter did not produce JSON with text/segments") from exc
    transcripts: List[str] = []
    if isinstance(payload, dict):
        primary = str(payload.get("text") or "").strip()
        if not primary and isinstance(payload.get("segments"), list):
            primary = "".join(str(item.get("text", "")) for item in payload["segments"] if isinstance(item, dict)).strip()
        if primary:
            transcripts.append(primary)
        candidates = payload.get("candidates")
        if isinstance(candidates, list):
            for item in candidates:
                value = str(item.get("text") if isinstance(item, dict) else item or "").strip()
                if value and value not in transcripts:
                    transcripts.append(value)
    if not transcripts:
        raise RuntimeError("ASR transcript is empty")
    scored = [(asr_similarity(expected_text, text), text) for text in transcripts]
    similarity, transcript = max(scored, key=lambda item: item[0])
    receipt = {
        "status": "PASS" if similarity >= 0.80 else "FAIL",
        "expected_text": expected_text,
        "transcript": transcript,
        "similarity": similarity,
        "threshold": 0.80,
        "alternatives": [{"transcript": text, "similarity": score}
                         for score, text in scored if text != transcript],
        "video_sha256": sha256_file(video),
        "evidence_file": str(source) if source else None,
        "raw_asr": payload,
        "created_at": utc_now(),
    }
    write_json(output_dir / "asr-receipt.json", receipt)
    return receipt


def append_recovery(project: Path, record: Dict[str, Any], target: Optional[Path] = None) -> None:
    path = target or artifact_path(project, "recovery_log")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(dict(record, recorded_at=utc_now()), ensure_ascii=False) + "\n")
