"""Subtitle cues use measured TTS times and the same trim as the video/audio."""

from __future__ import annotations

import math
import platform
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List

from pipeline_io import atomic_write_text

_CLAUSE_SPLIT_RE = re.compile(r"[^。！？!?；;，,、……—]+[。！？!?；;，,、……—]*")
_WINDOWS_ONLY_FONTS = {"microsoft yahei", "simhei", "simsun", "kaiti", "fangsong"}


def visible_text(text: Any) -> str:
    return re.sub(r"\[(?:laugh|whisper|sigh)\]", "", str(text or ""), flags=re.IGNORECASE).strip()


def split_text_chunks(text: str, max_characters: int) -> List[str]:
    """Split an overlong line along natural punctuation so no caption floods the screen."""
    cleaned = str(text or "").strip()
    if max_characters <= 0 or len(cleaned) <= max_characters:
        return [cleaned] if cleaned else []
    clauses = [match.group(0).strip() for match in _CLAUSE_SPLIT_RE.finditer(cleaned) if match.group(0).strip()]
    if not clauses:
        clauses = [cleaned]
    pieces: List[str] = []
    for clause in clauses:
        if len(clause) <= max_characters:
            pieces.append(clause)
            continue
        # Hard-break an unpunctuated long clause into balanced chunks.
        parts = math.ceil(len(clause) / max_characters)
        step = math.ceil(len(clause) / parts)
        for offset in range(0, len(clause), step):
            chunk = clause[offset:offset + step].strip()
            if chunk:
                pieces.append(chunk)
    merged: List[str] = []
    for piece in pieces:
        if merged and len(merged[-1]) + len(piece) <= max_characters:
            merged[-1] += piece
        else:
            merged.append(piece)
    return merged


def wrap_caption_lines(text: str, line_max_characters: int) -> str:
    """Wrap a single subtitle line into balanced lines for narrow portrait frames."""
    cleaned = str(text or "").replace("\r", "").strip()
    if "\n" in cleaned or line_max_characters <= 0 or len(cleaned) <= line_max_characters:
        return cleaned
    chunks = split_text_chunks(cleaned, line_max_characters)
    return "\n".join(chunks)


def resolve_subtitle_font(settings: Dict[str, Any], system_name: str = "") -> str:
    """Pick a valid subtitle font, falling back cleanly off Windows-only fonts on Linux/macOS."""
    font = str(settings.get("subtitle_font", "Microsoft YaHei")).strip() or "Microsoft YaHei"
    os_name = (system_name or platform.system()).lower()
    if os_name != "windows" and font.lower() in _WINDOWS_ONLY_FONTS:
        fallbacks = settings.get("subtitle_font_fallbacks")
        if isinstance(fallbacks, list):
            for candidate in fallbacks:
                name = str(candidate or "").strip()
                if name and name.lower() not in _WINDOWS_ONLY_FONTS:
                    font = name
                    break
        if font.lower() in _WINDOWS_ONLY_FONTS:
            font = "Noto Sans CJK SC"
    if any(char in font for char in "\r\n,"):
        raise ValueError("subtitle font name contains a control character")
    return font


def srt_timestamp(seconds: float) -> str:
    millis = max(0, int(round(seconds * 1000)))
    hours, millis = divmod(millis, 3600000)
    minutes, millis = divmod(millis, 60000)
    whole, millis = divmod(millis, 1000)
    return "%02d:%02d:%02d,%03d" % (hours, minutes, whole, millis)


def ass_timestamp(seconds: float) -> str:
    ticks = max(0, int(round(seconds * 100)))
    hours, ticks = divmod(ticks, 360000)
    minutes, ticks = divmod(ticks, 6000)
    whole, ticks = divmod(ticks, 100)
    return "%d:%02d:%02d.%02d" % (hours, minutes, whole, ticks)


def line_cues(line: Dict[str, Any], voice_seconds: float, lead_seconds: float,
              trim_start: float, clip_seconds: float, max_characters: int = 22) -> List[Dict[str, Any]]:
    text = visible_text(line.get("text"))
    if not text:
        return []
    if not math.isfinite(voice_seconds) or voice_seconds <= 0:
        raise ValueError("subtitle timing requires a measured positive TTS duration")
    start = lead_seconds - trim_start
    end = start + voice_seconds
    if start < -0.025 or end > clip_seconds + 0.025:
        raise ValueError("edit cut removes part of a spoken line")
    tts = line.get("tts") if isinstance(line.get("tts"), dict) else {}
    words = tts.get("words")
    cues: List[Dict[str, Any]] = []
    if isinstance(words, list) and words:
        group = []
        previous_end = 0.0
        for word in words:
            if not isinstance(word, dict):
                raise ValueError("TTS words must contain timestamp objects")
            word_text = visible_text(word.get("text", word.get("word")))
            a, b = float(word["start"]), float(word["end"])
            if not word_text or not all(math.isfinite(t) for t in (a, b)) \
                    or a < previous_end - 0.025 or b <= a or b > voice_seconds + 0.025:
                raise ValueError("TTS word timestamps are outside the measured voice")
            if group and len("".join(x[0] for x in group)) + len(word_text) > max_characters:
                cues.append({"start": start + group[0][1], "end": start + group[-1][2],
                             "text": "".join(x[0] for x in group), "timing_source": "tts-words"})
                group = []
            group.append((word_text, a, b))
            previous_end = b
        if group:
            cues.append({"start": start + group[0][1], "end": start + group[-1][2],
                         "text": "".join(x[0] for x in group), "timing_source": "tts-words"})
        if re.sub(r"\s", "", "".join(cue["text"] for cue in cues)) != re.sub(r"\s", "", text):
            raise ValueError("TTS word text does not match the screenplay line")
    else:
        clamped_start = max(0.0, start)
        clamped_end = min(clip_seconds, end)
        chunks = split_text_chunks(text, max_characters)
        if len(chunks) <= 1:
            cues = [{"start": clamped_start, "end": clamped_end,
                     "text": text, "timing_source": "measured-tts-duration"}]
        else:
            span = clamped_end - clamped_start
            if span <= 0:
                raise ValueError("subtitle cue is empty after trimming")
            weights = [max(1, len(re.sub(r"\s+", "", chunk))) for chunk in chunks]
            total_weight = float(sum(weights))
            cursor = clamped_start
            cues = []
            for idx, (chunk, weight) in enumerate(zip(chunks, weights)):
                next_cursor = clamped_end if idx == len(chunks) - 1 else cursor + span * (weight / total_weight)
                cues.append({"start": cursor, "end": next_cursor,
                             "text": chunk, "timing_source": "measured-tts-duration-split"})
                cursor = next_cursor
    for cue in cues:
        cue["start"] = max(0.0, cue["start"])
        cue["end"] = min(clip_seconds, cue["end"])
        cue["line_id"] = str(line.get("line_id") or "")
        if cue["end"] <= cue["start"]:
            raise ValueError("subtitle cue is empty after trimming")
    return cues


def shift_cues(cues: Iterable[Dict[str, Any]], seconds: float) -> List[Dict[str, Any]]:
    return [dict(cue, start=cue["start"] + seconds, end=cue["end"] + seconds) for cue in cues]


def write_srt(path: Path, cues: Iterable[Dict[str, Any]]) -> None:
    rows = []
    previous_end = 0.0
    for index, cue in enumerate(cues, 1):
        if cue["start"] < previous_end - 0.025 or cue["end"] <= cue["start"]:
            raise ValueError("subtitle cues overlap or have an invalid interval")
        text = str(cue["text"]).replace("\r", "").replace("\n\n", "\n")
        rows.append("%d\n%s --> %s\n%s\n" % (
            index, srt_timestamp(cue["start"]), srt_timestamp(cue["end"]), text))
        previous_end = cue["end"]
    atomic_write_text(path, "\n".join(rows))


def write_ass(path: Path, cues: Iterable[Dict[str, Any]], width: int, height: int,
              settings: Dict[str, Any]) -> None:
    font = resolve_subtitle_font(settings)
    font_size = max(12, int(settings.get("subtitle_font_size", 40)))
    margin = max(0, int(settings.get("subtitle_margin_v", 96)))
    default_line_limit = 16 if height > width else int(settings.get("subtitle_max_characters", 22))
    line_limit = int(settings.get("subtitle_line_max_characters", default_line_limit))
    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: %d\nPlayResY: %d\nWrapStyle: 0\n"
        "\n[V4+ Styles]\n"
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,"
        "Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,"
        "Alignment,MarginL,MarginR,MarginV,Encoding\n"
        "Style: Default,%s,%d,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,"
        "0,0,0,0,100,100,0,0,1,2,0,2,32,32,%d,1\n"
        "\n[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    ) % (width, height, font, font_size, margin)
    rows = []
    for cue in cues:
        wrapped = wrap_caption_lines(str(cue["text"]), line_limit)
        # In ASS, { and } open/close override tags; escape them and prevent accidental \N/\n/\h sequences.
        text = wrapped.replace("{", r"\{").replace("}", r"\}")
        text = re.sub(r"\\([Nnh])", lambda match: "\\⁠" + match.group(1), text)
        text = text.replace("\r", "").replace("\n", r"\N")
        rows.append("Dialogue: 0,%s,%s,Default,,0,0,0,,%s\n" % (
            ass_timestamp(cue["start"]), ass_timestamp(cue["end"]), text))
    atomic_write_text(path, header + "".join(rows))
