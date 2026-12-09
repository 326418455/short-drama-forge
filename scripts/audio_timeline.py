"""Sample-accurate dialogue padding and PCM assembly; no speech speed changes."""

from __future__ import annotations

import hashlib
import math
import re
import sys
import wave
from array import array
from pathlib import Path
from typing import Iterable

from artifact_versions import publish_bundle, version_id
from configuration import tool_path
from pipeline_io import StageBlocked, read_json, write_json
from stage_layout import artifact_rel


def effective_dialogue_lead(shot: dict, fps: float, base_lead: float,
                            spoken: float = 0.0, total_seconds: float = 0.0) -> float:
    """Resolve the in-shot dialogue start so explicit cut_in handles never clip speech.

    When ``cut_in`` has no explicit cut frame, or ``cut_in / fps <= base_lead``,
    this preserves ``base_lead`` verbatim. When an explicit ``cut_in`` (such as
    ``handle_frames >= 6`` at 24 fps = 0.25 s) exceeds ``base_lead`` (0.20 s),
    speech is placed cleanly after ``in_seconds`` so audio, lip sync and
    subtitles stay locked on the same clock without clipping the opening word.
    """
    if not math.isfinite(fps) or fps <= 0:
        return base_lead
    edit = shot.get("edit") if isinstance(shot.get("edit"), dict) else {}
    cut_in = edit.get("cut_in") if isinstance(edit.get("cut_in"), dict) else {}
    cut_out = edit.get("cut_out") if isinstance(edit.get("cut_out"), dict) else {}
    head_raw = cut_in.get("cut_frame", cut_in.get("in_frame"))
    if head_raw is None:
        return base_lead
    try:
        in_seconds = max(0.0, int(head_raw)) / fps
    except (TypeError, ValueError):
        return base_lead
    if in_seconds <= base_lead + 1e-9:
        return base_lead
    out_raw = cut_out.get("cut_frame", cut_out.get("out_frame"))
    out_seconds = total_seconds
    if out_raw is not None:
        try:
            out_seconds = int(out_raw) / fps
        except (TypeError, ValueError):
            pass
    preferred = in_seconds + base_lead
    if spoken > 0 and out_seconds > 0:
        if preferred + spoken <= out_seconds + 0.025:
            return preferred
        if in_seconds + spoken <= out_seconds + 0.025:
            return in_seconds
    return preferred


def audio_duration(app, path: Path) -> float:
    value = app._probe_audio_duration(path)
    if value is None or not math.isfinite(value) or value <= 0:
        raise StageBlocked("无法探测逐句配音时长：" + str(path), "提供可读取的逐句 TTS 音频后重跑。")
    return float(value)


def aligned_voice(app, project: Path, shot: dict, video: Path, seconds: float,
                  lead: float, sample_rate: int = 48000, run_id: str = "") -> Path:
    line = next((x for x in shot.get("dialogue", []) if isinstance(x, dict)), None)
    if line is None:
        raise ValueError("aligned_voice requires one spoken line")
    tts = line.get("tts") if isinstance(line.get("tts"), dict) else {}
    source = app.project_asset_path(project, tts.get("path"), "逐句配音")
    if not source.is_file():
        raise StageBlocked("逐句配音文件缺失：" + str(tts.get("path")), "先生成本镜头的 TTS，不能用旧合集配音替代。")
    spoken = audio_duration(app, source)
    if lead < 0 or lead + spoken > seconds + 0.025:
        raise StageBlocked("逐句配音超过原始镜头时长", "延长或拆分镜头，保留正常语速。")
    key = app._ep_shot_key(shot, video)
    output = app.project_asset_path(project, artifact_rel(project, "tts_aligned", key=key), "对齐配音")
    receipt_path = output.with_suffix(".json")
    fingerprint = hashlib.sha256((app.sha256_file(source) + "|" +
                                  repr((lead, seconds, sample_rate))).encode()).hexdigest()
    receipt = read_json(receipt_path, {})
    if output.is_file() and receipt.get("fingerprint") == fingerprint \
            and receipt.get("audio_sha256") == app.sha256_file(output):
        return output
    ffmpeg = app.command_path("ffmpeg", tool_path("FFMPEG_BIN"))
    if not ffmpeg:
        raise StageBlocked("ffmpeg 未找到", "配置 tool_paths.FFMPEG_BIN。")
    output.parent.mkdir(parents=True, exist_ok=True)
    token = version_id()
    temporary = output.with_name(output.stem + ".work-" + token + ".wav")
    temporary_receipt = output.with_name(output.stem + ".work-" + token + ".json")
    delay = int(round(lead * sample_rate))
    samples = int(round(seconds * sample_rate))
    filt = "aresample=%d,adelay=%dS:all=1,apad=whole_len=%d,atrim=end_sample=%d" % (
        sample_rate, delay, samples, samples)
    try:
        code, stdout, stderr = app.run_command([
            ffmpeg, "-y", "-v", "error", "-i", str(source), "-af", filt,
            "-ar", str(sample_rate), "-ac", "1", "-c:a", "pcm_s16le", str(temporary),
        ], timeout=180)
        if code != 0 or not temporary.is_file():
            raise StageBlocked("逐句音频对齐失败：" + (stderr or stdout)[-800:], "检查 TTS 编码与音频时间轴后重跑。")
        write_json(temporary_receipt, {
            "fingerprint": fingerprint, "source": str(source.relative_to(project)),
            "source_sha256": app.sha256_file(source), "audio_sha256": app.sha256_file(temporary),
            "lead_seconds": lead, "voice_seconds": spoken, "seconds": seconds,
            "sample_rate": sample_rate,
        })
        publish_bundle(project, [(temporary, output), (temporary_receipt, receipt_path)], run_id=run_id)
    finally:
        for leftover in (temporary, temporary_receipt):
            if leftover.exists():
                leftover.unlink()
    return output


def _pcm_levels(path: Path, active_only: bool = False):
    """Return (rms_dbfs, peak_dbfs) from the rendered 16-bit stereo clip.

    A dialogue clip is mostly silent padding around one line, so its overall
    mean sits far below the spoken level.  Measuring only the active samples
    keeps the voice at a predictable loudness instead of over-amplifying it to
    hit an average that includes silence.
    """
    with wave.open(str(path), "rb") as handle:
        if handle.getsampwidth() != 2 or handle.getnchannels() not in (1, 2):
            raise StageBlocked("镜头音平测量需要 16 位 PCM", "检查镜头音频编码。")
        payload = handle.readframes(handle.getnframes())
    data = array("h")
    data.frombytes(payload)
    if sys.byteorder == "big":
        data.byteswap()
    if not data:
        return -120.0, -120.0
    scale = 1.0 / 32768.0
    peak = max(abs(min(data)), abs(max(data))) * scale
    values = data
    if active_only:
        gate = int(32768 * 10 ** (-50 / 20.0))
        active = [value for value in data if abs(value) >= gate]
        if active:
            values = active
    total = sum(float(value) * value for value in values)
    rms = math.sqrt(total / len(values)) * scale
    return 20 * math.log10(max(rms, 1e-6)), 20 * math.log10(max(peak, 1e-6))


def _level_match(app, ffmpeg: str, path: Path, target_db: float, sample_rate: int = 48000,
                 active_only: bool = False) -> None:
    """Apply one static gain so every shot sits on the same delivery level.

    Dialogue lines arrive from TTS around -40 dBFS while native shots carry a
    fully mixed performance near -18 dBFS.  Concatenating them raw makes the
    episode jump by more than 10 dB at every cut, which reads as "some shots
    have ambience, some have none".  A static gain keeps the shot's own
    dynamics and leaves the ambience bed on top of a predictable floor.
    """
    measured, peak = _pcm_levels(path, active_only)
    gain = target_db - measured
    gain = min(gain, -2.0 - peak)
    gain = max(-24.0, min(36.0, gain))
    if abs(gain) < 0.2:
        return
    temporary = path.with_name(path.stem + ".level.wav")
    code, stdout, stderr = app.run_command([
        ffmpeg, "-y", "-v", "error", "-i", str(path), "-af", "volume=%.2fdB" % gain,
        "-ar", str(sample_rate), "-ac", "2", "-c:a", "pcm_s16le", str(temporary),
    ], timeout=180)
    if code != 0 or not temporary.is_file():
        raise StageBlocked("镜头音平校准失败：" + (stderr or stdout or "")[-500:], "检查镜头音频增益。")
    temporary.replace(path)


def render_clip_audio(app, ffmpeg: str, source: Path, target: Path, start: float,
                      seconds: float, sample_rate: int = 48000, has_audio: bool = True,
                      target_mean_db: float | None = None, active_only: bool = False) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    samples = int(round(seconds * sample_rate))
    inputs = ["-i", str(source)] if has_audio else ["-f", "lavfi", "-i", "anullsrc=r=%d:cl=stereo" % sample_rate]
    filt = ("aresample=%d,atrim=start=%.9f,asetpts=PTS-STARTPTS,"
            "apad=whole_len=%d,atrim=end_sample=%d") % (sample_rate, start if has_audio else 0, samples, samples)
    code, stdout, stderr = app.run_command([
        ffmpeg, "-y", "-v", "error", *inputs, "-vn", "-af", filt,
        "-ar", str(sample_rate), "-ac", "2", "-c:a", "pcm_s16le", str(target),
    ], timeout=180)
    if code != 0 or not target.is_file():
        raise StageBlocked("镜头音频裁剪失败：" + (stderr or stdout)[-800:], "检查镜头入出点和配音文件。")
    with wave.open(str(target), "rb") as handle:
        if handle.getnframes() != samples:
            raise StageBlocked("镜头音频样本数与视频帧时间轴不一致", "按真实帧数重建镜头音频。")
    if target_mean_db is not None:
        _level_match(app, ffmpeg, target, float(target_mean_db), sample_rate, active_only)


def concatenate_pcm(paths: Iterable[Path], target: Path, sample_rate: int = 48000) -> int:
    target.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with wave.open(str(target), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        for path in paths:
            with wave.open(str(path), "rb") as source:
                if (source.getnchannels(), source.getsampwidth(), source.getframerate(), source.getcomptype()) \
                        != (2, 2, sample_rate, "NONE"):
                    raise ValueError("PCM inputs do not share the delivery audio format")
                total += source.getnframes()
                while True:
                    chunk = source.readframes(65536)
                    if not chunk:
                        break
                    output.writeframesraw(chunk)
    return total
