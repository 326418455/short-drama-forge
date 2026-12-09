"""Deterministic production contracts; never treats missing evidence as a pass."""

from __future__ import annotations

import difflib
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


REQUIRED_SHOT_FIELDS = (
    "shot_id", "scene_id", "duration", "shot_size", "camera_move", "primary_action",
    "characters", "props", "dialogue", "sound", "route", "acceptance",
)
ALLOWED_ROUTES = {"t2va", "i2va", "fl2va", "ref2va"}
ALLOWED_LIPSYNC_METHODS = {"wav2lip_full_frame", "musetalk_full_frame", "latentsync_full_frame"}
ALLOWED_EDIT_CUT_TYPES = {"hard_cut", "action_cut", "match_cut", "j_cut", "l_cut"}
ALLOWED_EDIT_MATCH_ON = {"action", "gesture", "eyeline", "prop", "light", "sound"}
ALLOWED_EDIT_ACTION_PHASE = {"start", "mid", "late"}
ALLOWED_SCREEN_DIRECTIONS = {"left_to_right", "right_to_left", "toward_camera",
                             "away_from_camera", "neutral"}
MAX_DIALOGUE_TEMPO = 1.02
DIALOGUE_TAIL_SECONDS = 0.5
MIN_SHOT_SECONDS = 3.0
MAX_SHOT_SECONDS = 15.0
MIN_EDIT_HANDLE_FRAMES = 6
EXCLUDED_DELIVERY_IMAGES = {"title.png", "end.png"}
PASS_STATUSES = {"PASS", "PASS_WITH_NOTES"}

DEFAULT_TTS_ENGINE = "IndexTTS-2.5"
FISH_TTS_ENGINE = "FishAudio S2-Pro"
VOICE_DESIGN_ENGINES = {"VoxCPM2", "Qwen3-TTS"}
LEGACY_TTS_ENGINES = {"CosyVoice3", "CosyVoice2", "FishAudio S2"}
ALLOWED_FISH_TAGS = ("[laugh]", "[whisper]", "[sigh]")
SFX_ENGINE = "MOSS-SoundEffect v2.0"
ALLOWED_SFX_ENGINES = {SFX_ENGINE, "MMAudio", "HunyuanVideo-Foley"}
SFX_KINDS = {"foley", "ambience", "effect"}
MAX_SFX_SECONDS = 30.0
SFX_SAMPLE_RATE = 48000


def normalized_tags(value: Any) -> List[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item).strip().lower() for item in value if str(item).strip()]


def normalize_voice_engine(value: Any) -> str:
    key = re.sub(r"[^a-z0-9]+", "", str(value or "").lower())
    if key in {"qwen3tts", "qwen3ttsvoicedesign", "qwen3ttsvoice"}:
        return "Qwen3-TTS"
    if key in {"voxcpm", "voxcpm2", "voxcpm2voicedesign"}:
        return "VoxCPM2"
    return str(value or "").strip()


def normalize_tts_engine(value: Any, tags: Sequence[str] = ()) -> str:
    """Map common engine spellings to the two dialogue engines in this skill."""
    key = re.sub(r"[^a-z0-9]+", "", str(value or "").lower())
    if key in {"fish", "fishaudio", "fishaudios2", "fishaudios2pro", "s2pro"}:
        return FISH_TTS_ENGINE
    if key in {"indextts", "indextts2", "indextts25", "indextts2p5"}:
        return DEFAULT_TTS_ENGINE
    if key in {"voxcpm", "voxcpm2", "voxcpm2voicedesign"}:
        return "VoxCPM2"
    if key in {"qwen3tts", "qwen3ttsvoicedesign", "qwen3ttsvoice"}:
        return "Qwen3-TTS"
    if not key:
        return FISH_TTS_ENGINE if tags else DEFAULT_TTS_ENGINE
    return str(value).strip()


def tts_route_errors(line: Dict[str, Any]) -> List[str]:
    """A dialogue line is either IndexTTS or Fish S2-Pro; voice design is not line TTS."""
    tts = line.get("tts") if isinstance(line.get("tts"), dict) else {}
    tags = normalized_tags(tts.get("tags"))
    errors: List[str] = []
    unknown = [tag for tag in tags if tag not in ALLOWED_FISH_TAGS]
    if unknown:
        errors.append("情绪标签只允许 [laugh]/[whisper]/[sigh]，发现 " + ", ".join(unknown))
    engine = normalize_tts_engine(tts.get("engine"), tags)
    if engine in VOICE_DESIGN_ENGINES:
        errors.append("VoxCPM2/Qwen3-TTS 只用于建角色音色库，不能直接配台词")
    elif engine not in {DEFAULT_TTS_ENGINE, FISH_TTS_ENGINE}:
        errors.append("tts.engine 必须是 IndexTTS-2.5 或 FishAudio S2-Pro")
    if tags and engine != FISH_TTS_ENGINE:
        errors.append("带 [laugh]/[whisper]/[sigh] 的台词必须走 FishAudio S2-Pro")
    return errors


def voice_library_errors(manifest: Any) -> List[str]:
    errors: List[str] = []
    if not isinstance(manifest, dict) or not isinstance(manifest.get("voices"), list):
        return ["音色库缺少 voices 数组"]
    if not manifest.get("voices"):
        return ["音色库 voices 为空"]
    seen = set()
    for index, item in enumerate(manifest.get("voices", []), 1):
        if not isinstance(item, dict):
            errors.append(f"voices[{index}] 不是对象")
            continue
        voice_id = str(item.get("voice_id") or "").strip()
        if not voice_id:
            errors.append(f"voices[{index}] 缺少 voice_id")
        elif voice_id in seen:
            errors.append("voice_id 重复: " + voice_id)
        else:
            seen.add(voice_id)
        if normalize_voice_engine(item.get("engine")) not in VOICE_DESIGN_ENGINES:
            errors.append(f"voices[{index}] engine 必须是 VoxCPM2 或 Qwen3-TTS")
        if not str(item.get("description") or "").strip():
            errors.append(f"voices[{index}] 缺少声线描述")
        if not str(item.get("path") or "").strip():
            errors.append(f"voices[{index}] 缺少 path")
    return errors


def emotion_library_errors(manifest: Any) -> List[str]:
    errors: List[str] = []
    if not isinstance(manifest, dict) or not isinstance(manifest.get("emotions"), list):
        return ["情绪库缺少 emotions 数组"]
    if not manifest.get("emotions"):
        return ["情绪库 emotions 为空"]
    seen = set()
    for index, item in enumerate(manifest.get("emotions", []), 1):
        if not isinstance(item, dict):
            errors.append(f"emotions[{index}] 不是对象")
            continue
        emotion_id = str(item.get("emotion_id") or "").strip()
        if not emotion_id:
            errors.append(f"emotions[{index}] 缺少 emotion_id")
        elif emotion_id in seen:
            errors.append("emotion_id 重复: " + emotion_id)
        else:
            seen.add(emotion_id)
        if not str(item.get("label") or "").strip():
            errors.append(f"emotions[{index}] 缺少 label")
        if not str(item.get("path") or "").strip():
            errors.append(f"emotions[{index}] 缺少 path")
    return errors


def sfx_plan_errors(plan: Any) -> List[str]:
    errors: List[str] = []
    if not isinstance(plan, dict) or not isinstance(plan.get("items"), list):
        return ["音效计划缺少 items 数组"]
    seen = set()
    for index, item in enumerate(plan.get("items", []), 1):
        if not isinstance(item, dict):
            errors.append(f"items[{index}] 不是对象")
            continue
        sfx_id = str(item.get("sfx_id") or "").strip()
        if not sfx_id:
            errors.append(f"items[{index}] 缺少 sfx_id")
        elif sfx_id in seen:
            errors.append("sfx_id 重复: " + sfx_id)
        else:
            seen.add(sfx_id)
        if not str(item.get("prompt") or "").strip():
            errors.append(f"items[{index}] 缺少中文音效提示词")
        duration = item.get("duration")
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) \
                or not math.isfinite(duration) or duration <= 0 or duration > MAX_SFX_SECONDS:
            errors.append(f"items[{index}] duration 必须为 0–{MAX_SFX_SECONDS:g} 秒")
        start = item.get("start_seconds", 0)
        if isinstance(start, bool) or not isinstance(start, (int, float)) \
                or not math.isfinite(start) or start < 0:
            errors.append(f"items[{index}] start_seconds 必须为非负数")
        gain = item.get("gain_db", -6)
        if isinstance(gain, bool) or not isinstance(gain, (int, float)) or not math.isfinite(gain):
            errors.append(f"items[{index}] gain_db 必须为有限数值")
        if "sample_rate" in item and item.get("sample_rate") != SFX_SAMPLE_RATE:
            errors.append(f"items[{index}] sample_rate 必须为 {SFX_SAMPLE_RATE}")
        if "kind" in item and item.get("kind") not in SFX_KINDS:
            errors.append(f"items[{index}] kind 必须是 foley/ambience/effect")
        engine = item.get("engine", SFX_ENGINE)
        if engine not in ALLOWED_SFX_ENGINES:
            errors.append(f"items[{index}] engine 必须是 {SFX_ENGINE}（或旧版回退模型）")
    return errors


def _simplified(value: Any) -> str:
    """Fold traditional characters to simplified before comparing.

    Whisper large-v3 often answers in traditional Chinese (你臉上寫著呢), and
    pypinyin reads 著 as ``zhu`` instead of ``zhe``, so the syllable recall
    dropped below the 0.90 gate even though the line was spoken correctly.
    """
    text = str(value or "")
    try:
        import zhconv
    except ImportError:  # pragma: no cover - optional dependency
        return text
    return zhconv.convert(text, "zh-cn")


_DIGIT_TO_ZH = str.maketrans("0123456789", "\u96f6\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d")


def normalized_asr_text(value: Any) -> str:
    return "".join(char.lower() for char in _simplified(value).translate(_DIGIT_TO_ZH) if char.isalnum())


_CJK_RANGE = "\u3400-\u4dbf\u4e00-\u9fff"


def asr_syllables(value: Any) -> List[str]:
    """Tone-insensitive pinyin for the CJK part of ``value`` (empty if absent)."""
    text = "".join(char for char in _simplified(value).translate(_DIGIT_TO_ZH) if "\u3400" <= char <= "\u4dbf"
                   or "\u4e00" <= char <= "\u9fff")
    if not text:
        return []
    try:
        from pypinyin import lazy_pinyin
    except ImportError:  # pragma: no cover - optional dependency
        return []
    return [item for item in lazy_pinyin(text, errors="ignore") if item]


_PARTICLE_GUARD = set("什么怎这那多甚为")


def normalize_question_particle(value: str) -> str:
    """Map clause-final 么/麼 to 吗/嗎, keeping fixed words like 什么 intact."""
    chars = list(str(value or ""))
    for index, char in enumerate(chars):
        if char not in "么麼":
            continue
        previous = chars[index - 1] if index else ""
        if previous not in _PARTICLE_GUARD:
            chars[index] = "吗" if char == "么" else "嗎"
    return "".join(chars)


def asr_similarity(expected: str, actual: str) -> float:
    """Score a transcript against the line, tolerating Chinese homophones.

    ASR returns the same sounds with different characters (钱店/前殿), so the
    character ratio alone would fail correct audio. Syllable recall measures how
    much of the spoken line was heard; extra hallucinated syllables on trailing
    silence do not lower it.
    """
    expected, actual = normalize_question_particle(expected), normalize_question_particle(actual)
    left, right = normalized_asr_text(expected), normalized_asr_text(actual)
    if not left or not right:
        return 0.0
    char_score = difflib.SequenceMatcher(None, left, right).ratio()
    left_syllables, right_syllables = asr_syllables(expected), asr_syllables(actual)
    if not left_syllables or not right_syllables:
        return round(char_score, 4)
    matcher = difflib.SequenceMatcher(None, left_syllables, right_syllables, autojunk=False)
    matched = sum(block.size for block in matcher.get_matching_blocks())
    recall = matched / float(len(left_syllables))
    return round(max(char_score, recall), 4)


def smoke_verdict(media_ok: bool, frames_ok: bool, similarity: Optional[float],
                  threshold: float = 0.80) -> Dict[str, Any]:
    """A visual-only failure blocks; an intelligibility failure selects post dub."""
    errors: List[str] = []
    if not media_ok:
        errors.append("media_container")
    if not frames_ok:
        errors.append("first_middle_last_frame_review")
    if similarity is None:
        errors.append("asr_evidence_missing")
    if errors:
        return {"status": "BLOCKED", "audio_policy": "native", "batch_allowed": False,
                "batch_native_allowed": False, "batch_post_dub_allowed": False, "errors": errors}
    if similarity < threshold:
        return {"status": "POST_DUB_REQUIRED", "audio_policy": "post_dub",
                "batch_allowed": True, "batch_native_allowed": False, "batch_post_dub_allowed": True,
                "errors": [], "warnings": ["native_dialogue_unintelligible"]}
    return {"status": "PASS", "audio_policy": "native", "batch_allowed": True,
            "batch_native_allowed": True, "batch_post_dub_allowed": False, "errors": [], "warnings": []}


def _canon_ids(canon: Dict[str, Any], group: str) -> set:
    value = canon.get(group, {})
    if isinstance(value, dict):
        return {str(key) for key in value}
    ids = set()
    if isinstance(value, list):
        for item in value:
            if not isinstance(item, dict):
                continue
            for key in ("asset_id", "id", group[:-1] + "_id"):
                if item.get(key):
                    ids.add(str(item[key]))
                    break
    return ids


def _script_scenes(script: Dict[str, Any]) -> Dict[str, List[Tuple[str, str]]]:
    scenes: Dict[str, List[Tuple[str, str]]] = {}
    for index, scene in enumerate(script.get("scenes", []), 1):
        if not isinstance(scene, dict):
            continue
        scene_id = str(scene.get("scene_id") or f"{script.get('episode_id', 'EP001')}-SC{index:03d}")
        dialogue: List[Tuple[str, str]] = []
        for beat in scene.get("beats", []):
            if not isinstance(beat, dict):
                continue
            for line in beat.get("dialogue", []):
                if isinstance(line, dict):
                    dialogue.append((str(line.get("speaker", "")), str(line.get("text", ""))))
        scenes[scene_id] = dialogue
    return scenes


def _dialogue_lines(shot: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [line for line in shot.get("dialogue", []) if isinstance(line, dict)]


def _tts_seconds(line: Dict[str, Any]) -> Optional[float]:
    tts = line.get("tts") if isinstance(line.get("tts"), dict) else {}
    value = tts.get("duration")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return float(value)


def _canon_name(canon: Dict[str, Any], group: str, entity_id: str) -> str:
    value = canon.get(group, {})
    if isinstance(value, dict):
        record = value.get(entity_id)
        return str(record.get("name") or "") if isinstance(record, dict) else ""
    if isinstance(value, list):
        singular_key = group[:-1] + "_id"
        for item in value:
            if not isinstance(item, dict):
                continue
            item_id = item.get("asset_id") or item.get("id") or item.get(singular_key)
            if str(item_id) == entity_id:
                return str(item.get("name") or "")
    return ""


def _tempo_values(shot: Dict[str, Any], line: Dict[str, Any]) -> List[float]:
    values: List[float] = []
    for source in (line.get("tts"), shot.get("lip_sync")):
        if isinstance(source, dict):
            value = source.get("tempo")
            if isinstance(value, (int, float)) and not isinstance(value, bool) \
                    and math.isfinite(float(value)):
                values.append(float(value))
    return values


def validate_shot_contract(show: Dict[str, Any], script: Dict[str, Any],
                           canon: Dict[str, Any], strict: bool = True) -> List[str]:
    """Validate shot cards. ``strict=False`` downgrades legacy edit/tts/audio fields.

    Legacy projects without ``edit``/``tts`` receive WARNING entries so that a
    migration is visible; real contradictions (multi-face dialogue, bad IDs,
    truncated lines) still fail in both modes.
    """
    errors: List[str] = []
    warnings: List[str] = []
    shots = show.get("shots")
    if not isinstance(shots, list) or not shots:
        return [f"{show.get('episode_id', 'unknown')}: 镜头列表为空或不是数组"]
    character_ids, prop_ids = _canon_ids(canon, "characters"), _canon_ids(canon, "props")
    scenes = _script_scenes(script)
    seen = set()
    line_records: Dict[str, List[Dict[str, Any]]] = {}
    for index, shot in enumerate(shots, 1):
        label = str(shot.get("shot_id") or f"shot[{index}]") if isinstance(shot, dict) else f"shot[{index}]"
        if not isinstance(shot, dict):
            errors.append(label + ": 镜头不是 JSON 对象")
            continue
        for key in REQUIRED_SHOT_FIELDS:
            if key not in shot or shot[key] is None:
                errors.append(f"{label}: 缺少 {key}")
        shot_id = shot.get("shot_id")
        if not isinstance(shot_id, str) or not shot_id.strip():
            errors.append(label + ": shot_id 必须为非空文本")
        elif shot_id in seen:
            errors.append(label + ": shot_id 重复")
        else:
            seen.add(shot_id)
        for key in ("scene_id", "shot_size", "camera_move", "primary_action", "route"):
            if not isinstance(shot.get(key), str) or not shot[key].strip():
                errors.append(f"{label}: {key} 必须为非空文本")
        duration = shot.get("duration")
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) \
                or not math.isfinite(duration) or duration <= 0:
            errors.append(label + ": duration 必须为正数")
        elif not MIN_SHOT_SECONDS <= duration <= MAX_SHOT_SECONDS:
            errors.append(label + ": duration 必须为 3–15 秒，单段过长需拆镜")
        route = shot.get("route")
        if isinstance(route, str) and route.lower() not in ALLOWED_ROUTES:
            errors.append(label + ": route 不在允许范围")
        for key, valid_ids in (("characters", character_ids), ("props", prop_ids)):
            value = shot.get(key)
            if not isinstance(value, list):
                errors.append(f"{label}: {key} 必须为数组")
                continue
            for entity_id in value:
                if not isinstance(entity_id, str) or entity_id not in valid_ids:
                    errors.append(f"{label}: {key} 引用悬空 {entity_id}")
        if not isinstance(shot.get("acceptance"), list) or not shot.get("acceptance"):
            errors.append(label + ": acceptance 必须为非空数组")
        if not isinstance(shot.get("dialogue"), list):
            errors.append(label + ": dialogue 必须为数组")
            continue
        scene_id = shot.get("scene_id")
        if scene_id not in scenes:
            errors.append(f"{label}: scene_id 未在剧本中定义 {scene_id}")
            expected: List[Tuple[str, str]] = []
        else:
            expected = scenes[scene_id]
        lines = _dialogue_lines(shot)
        if lines:
            if len(lines) != 1:
                errors.append(f"{label}: 对白镜头必须恰好 1 条台词")
            if len(shot.get("characters") or []) != 1:
                errors.append(f"{label}: 对白镜头 characters 必须只有说话人")
            try:
                face_count = int(shot.get("face_count") or len(shot.get("characters") or []) or 0)
            except (TypeError, ValueError):
                face_count = len(shot.get("characters") or [])
            if face_count != 1:
                errors.append(f"{label}: 对白镜头 face_count 必须为 1（单人单脸）")
            if str(shot.get("speaker_visibility") or "").strip().lower() != "in_frame":
                errors.append(f"{label}: 对白镜头说话人必须在画内 speaker_visibility=in_frame")
            method = str(shot.get("lip_sync_method")
                         or (shot.get("lip_sync") or {}).get("method") or "").strip().lower() \
                if isinstance(shot.get("lip_sync"), dict) else str(shot.get("lip_sync_method") or "").strip().lower()
            if method not in ALLOWED_LIPSYNC_METHODS:
                errors.append(f"{label}: 对白镜头只允许整帧口型方法（默认 wav2lip_full_frame）")
            for line in lines:
                if not isinstance(line.get("speaker"), str) or not isinstance(line.get("text"), str) \
                        or not line.get("text"):
                    errors.append(label + ": dialogue 必须包含 speaker 和非空 text")
                    continue
                line_id = line.get("line_id")
                part_index, part_count = line.get("part_index"), line.get("part_count")
                if not line_id:
                    if strict:
                        errors.append(label + ": 缺少唯一 line_id")
                    else:
                        warnings.append(label + ": 旧项目缺少 line_id，迁移后需按句补 ID")
                else:
                    line_records.setdefault(str(line_id), []).append(
                        {"shot": label, "line": line, "expected": expected})
                pair = (line["speaker"], line["text"])
                if part_index is not None or part_count is not None:
                    if not isinstance(part_index, int) or not isinstance(part_count, int) \
                            or part_index < 1 or part_count < 1 or part_index > part_count:
                        errors.append(label + ": part_index/part_count 非法")
                    elif pair not in expected and not any(
                            speaker == line["speaker"] and line["text"] in text
                            for speaker, text in expected):
                        errors.append(label + ": 拆句片段与剧本不一致 " + line["text"])
                elif pair not in expected:
                    errors.append(label + ": 台词与剧本不一致或发生截断 " + line["text"])
                if len(shot.get("characters") or []) == 1:
                    expected_name = _canon_name(canon, "characters", str(shot["characters"][0]))
                    if expected_name and expected_name != line["speaker"]:
                        errors.append(label + ": 说话人与 characters 中的 canon 角色不一致")
                route_errors = tts_route_errors(line)
                tts_block = line.get("tts") if isinstance(line.get("tts"), dict) else {}
                if not strict and str(tts_block.get("engine") or "") in LEGACY_TTS_ENGINES:
                    warnings.append(label + ": 旧配音引擎 " + str(tts_block.get("engine"))
                                    + "，迁移到 IndexTTS-2.5 / FishAudio S2-Pro")
                    route_errors = []
                errors.extend(label + ": " + item for item in route_errors)
                tts_seconds = _tts_seconds(line)
                if tts_seconds is None:
                    if strict:
                        errors.append(label + ": 缺少 tts.duration，必须先跑 IndexTTS")
                    else:
                        warnings.append(label + ": 旧项目缺少 tts.duration，仍按 4.5 字/秒估算")
                    text = "".join(str(item.get("text", "")) for item in lines)
                    if isinstance(duration, (int, float)) and not isinstance(duration, bool) \
                            and duration > 0 and len(text) / 4.5 + 0.4 > duration + 0.25:
                        errors.append(label + ": 台词按 4.5 字/秒计时超过镜头时长，需拆镜或缩短台词")
                elif isinstance(duration, (int, float)) and not isinstance(duration, bool):
                    if duration < tts_seconds + DIALOGUE_TAIL_SECONDS - 1e-6:
                        errors.append(
                            f"{label}: duration {float(duration):.2f}s 小于 TTS {tts_seconds:.2f}s + 0.5s"
                        )
                for tempo in _tempo_values(shot, line):
                    if tempo > MAX_DIALOGUE_TEMPO:
                        errors.append(f"{label}: 对白 tempo {tempo:g} 超过 1.02，必须延长或拆镜")
        else:
            if shot.get("lip_sync"):
                errors.append(f"{label}: 无对白镜头不应写 lip_sync")
        action = str(shot.get("primary_action") or "")
        if any(token in action for token in ("手", "递", "接", "握", "拿", "放", "抚摸", "推开", "拉住")) \
                and not isinstance(shot.get("hand_constraints"), str):
            errors.append(label + ": 手部互动必须写 hand_constraints（可见手数量、归属和动作）")
    for line_id, records in line_records.items():
        if len(records) < 2:
            continue
        has_parts = all(record["line"].get("part_index") is not None
                        and record["line"].get("part_count") is not None for record in records)
        if not has_parts:
            errors.append("line_id 重复但没有 part_index/part_count: " + line_id)
            continue
        parts = sorted(records, key=lambda record: record["line"]["part_index"])
        counts = {int(record["line"]["part_count"]) for record in records}
        if counts != {len(parts)}:
            errors.append("line_id 拆句 part_count 不一致: " + line_id)
            continue
        combined = "".join(str(record["line"].get("text", "")) for record in parts)
        speaker = str(parts[0]["line"].get("speaker", ""))
        if (speaker, combined) not in parts[0]["expected"]:
            errors.append("line_id 拆句合并后与剧本不一致: " + line_id)
    errors.extend(validate_edit_contract(show, strict=strict))
    if not strict:
        errors.extend("WARNING: " + item for item in warnings)
    return errors


def validate_edit_contract(show: Dict[str, Any], strict: bool = True) -> List[str]:
    """Validate coverage/edit cut points, handles, axis direction and 30° rule."""
    errors: List[str] = []
    warnings: List[str] = []
    shots = [shot for shot in show.get("shots", []) if isinstance(shot, dict)]
    scene_sequences: Dict[str, List[int]] = {}
    for index, shot in enumerate(shots):
        label = str(shot.get("shot_id") or f"shot[{index + 1}]")
        edit = shot.get("edit")
        if not isinstance(edit, dict):
            if strict:
                errors.append(label + ": 缺少 edit 切点合同")
            else:
                warnings.append(label + ": 旧项目缺少 edit 切点合同，迁移后需补 coverage plan")
            continue
        for key in ("role", "sequence", "cut_in", "cut_out", "screen_direction",
                    "axis_id", "audio_bridge", "ambience"):
            if edit.get(key) in (None, ""):
                errors.append(f"{label}: edit 缺少 {key}")
        for key in ("cut_in", "cut_out"):
            cut = edit.get(key)
            if not isinstance(cut, dict):
                errors.append(f"{label}: edit.{key} 必须是对象")
                continue
            if cut.get("type") not in ALLOWED_EDIT_CUT_TYPES:
                errors.append(f"{label}: edit.{key}.type 非法")
            if cut.get("match_on") not in ALLOWED_EDIT_MATCH_ON:
                errors.append(f"{label}: edit.{key}.match_on 非法")
            if cut.get("action_phase") not in ALLOWED_EDIT_ACTION_PHASE:
                errors.append(f"{label}: edit.{key}.action_phase 非法")
            handle = cut.get("handle_frames")
            if isinstance(handle, bool) or not isinstance(handle, int) \
                    or handle < MIN_EDIT_HANDLE_FRAMES:
                errors.append(f"{label}: edit.{key}.handle_frames 必须≥{MIN_EDIT_HANDLE_FRAMES}")
        if edit.get("screen_direction") not in ALLOWED_SCREEN_DIRECTIONS:
            errors.append(f"{label}: edit.screen_direction 非法")
        sequence = edit.get("sequence")
        if isinstance(sequence, int) and not isinstance(sequence, bool):
            scene_sequences.setdefault(str(shot.get("scene_id")), []).append(sequence)
        else:
            errors.append(f"{label}: edit.sequence 必须为整数")
        if strict and shot.get("camera_angle_deg") is None:
            errors.append(f"{label}: 缺少 camera_angle_deg，无法验证 30° 规则")
        if index:
            previous = shots[index - 1]
            previous_edit = previous.get("edit") if isinstance(previous.get("edit"), dict) else {}
            if previous_edit and previous.get("scene_id") == shot.get("scene_id"):
                same_size = previous.get("shot_size") == shot.get("shot_size")
                try:
                    gap = abs(float(shot.get("camera_angle_deg") or 0)
                              - float(previous.get("camera_angle_deg") or 0))
                except (TypeError, ValueError):
                    gap = 0.0
                if same_size and gap < 30:
                    errors.append(f"{label}: 相邻镜头同景别同角度，需≥30°或换景别")
                if (previous_edit.get("screen_direction")
                        and previous_edit.get("screen_direction") != edit.get("screen_direction")
                        and not edit.get("reverse_angle")):
                    errors.append(f"{label}: 屏幕方向翻转必须标 reverse_angle")
    for scene_id, sequences in scene_sequences.items():
        ordered = sorted(sequences)
        if len(set(ordered)) != len(ordered) or any(
                right - left != 1 for left, right in zip(ordered, ordered[1:])):
            errors.append(f"{scene_id}: edit.sequence 在同一场景内不连续")
    if not strict:
        errors.extend("WARNING: " + item for item in warnings)
    return errors


def validate_coverage_contract(plan: Any, show: Dict[str, Any]) -> List[str]:
    """Check that a coverage plan covers every scene and shot with valid cuts."""
    errors: List[str] = []
    if not isinstance(plan, dict) or not isinstance(plan.get("scenes"), list):
        return ["coverage-plan.json 缺少 scenes 数组"]
    by_scene = {str(item.get("scene_id")): item for item in plan.get("scenes", [])
                if isinstance(item, dict) and item.get("scene_id")}
    show_scenes: Dict[str, List[str]] = {}
    for shot in show.get("shots", []):
        if isinstance(shot, dict):
            show_scenes.setdefault(str(shot.get("scene_id")), []).append(str(shot.get("shot_id")))
    for scene_id, shot_ids in show_scenes.items():
        record = by_scene.get(scene_id)
        if not record:
            errors.append(f"coverage-plan 缺少场景 {scene_id}")
            continue
        planned = [str(item.get("shot_id")) for item in record.get("shots", [])
                   if isinstance(item, dict)]
        if planned != shot_ids:
            errors.append(f"{scene_id}: coverage-plan 镜头顺序与 show.json 不一致")
        master = str(record.get("master_shot") or "")
        if not master or master not in shot_ids:
            errors.append(f"{scene_id}: master_shot 未指向本场景镜头")
        if not isinstance(record.get("axis_id"), str) or not record.get("axis_id"):
            errors.append(f"{scene_id}: coverage-plan 缺少 axis_id")
        for cut in record.get("cuts", []) if isinstance(record.get("cuts"), list) else []:
            if not isinstance(cut, dict):
                errors.append(f"{scene_id}: coverage cut 不是对象")
                continue
            if cut.get("from") not in shot_ids or cut.get("to") not in shot_ids:
                errors.append(f"{scene_id}: coverage cut 引用了场景外镜头")
            if cut.get("type") not in ALLOWED_EDIT_CUT_TYPES:
                errors.append(f"{scene_id}: coverage cut.type 非法")
            if cut.get("match_on") not in ALLOWED_EDIT_MATCH_ON:
                errors.append(f"{scene_id}: coverage cut.match_on 非法")
            handle = cut.get("handle_frames")
            if isinstance(handle, bool) or not isinstance(handle, int) \
                    or handle < MIN_EDIT_HANDLE_FRAMES:
                errors.append(f"{scene_id}: coverage cut handle_frames 必须≥{MIN_EDIT_HANDLE_FRAMES}")
    return errors


def validate_prompt_contract(shows: Sequence[Dict[str, Any]], prompts: Any) -> List[str]:
    errors: List[str] = []
    shots = [shot for show in shows for shot in show.get("shots", [])]
    if not isinstance(prompts, list):
        return ["提示词结果必须为数组"]
    if len(prompts) != len(shots):
        errors.append(f"提示词数量 {len(prompts)} 与本集镜头数 {len(shots)} 不一致")
    expected = {(show.get("episode_id"), shot.get("shot_id")): shot
                for show in shows for shot in show.get("shots", [])}
    seen = set()
    for item in prompts:
        if not isinstance(item, dict):
            errors.append("提示词记录不是 JSON 对象")
            continue
        key = (item.get("episode_id"), item.get("shot_id"))
        if key not in expected:
            errors.append(f"提示词引用未知镜头 {key}")
            continue
        if key in seen:
            errors.append(f"提示词镜头重复 {key}")
        seen.add(key)
        prompt = item.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            errors.append(f"{key}: prompt 为空")
            continue
        shot = expected[key]
        lines = _dialogue_lines(shot)
        for line in lines:
            if line["text"] not in prompt:
                errors.append(f"{key}: H3 提示词缺少完整台词 {line['text']}")
        if "切到" in prompt or "切回" in prompt:
            errors.append(f"{key}: H3 提示词不得在片段内部切机位")
        if lines:
            if "没有第二个人" not in prompt:
                errors.append(f"{key}: 对白镜头提示词必须写明没有第二个人")
            speakers = {str(line.get("speaker", "")) for line in lines}
            if len(speakers) == 1 and next(iter(speakers)) not in prompt:
                errors.append(f"{key}: 对白镜头提示词必须点名唯一说话人")
    for key in set(expected) - seen:
        errors.append(f"镜头缺少 H3 提示词 {key}")
    return errors


def frame_padding_tolerance(expected_frames: int) -> int:
    """H3 may add natural padding; allow -2 to max(2, min(16, ceil(expected*0.08)))."""
    if expected_frames <= 0:
        return 2
    return max(2, min(16, math.ceil(expected_frames * 0.08)))


def _padding_receipt_ok(receipt: Optional[Dict[str, Any]], expected_frames: int,
                        actual_frames: int) -> bool:
    if not isinstance(receipt, dict):
        return False
    if receipt.get("status") not in PASS_STATUSES:
        return False
    try:
        return int(receipt["expected_frames"]) == expected_frames \
            and int(receipt["actual_frames"]) == actual_frames
    except (KeyError, TypeError, ValueError):
        return False


def evaluate_timing(expected_duration: float, expected_fps: float, actual_duration: float,
                    actual_frames: Optional[int], has_audio: bool,
                    visual_errors: Optional[Iterable[str]] = None,
                    padding_receipt: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    errors: List[str] = list(visual_errors or [])
    warnings: List[str] = []
    if expected_duration <= 0 or expected_fps <= 0 or actual_duration <= 0:
        errors.append("duration_unverified")
    expected_frames = int(round(expected_duration * expected_fps)) \
        if expected_duration > 0 and expected_fps > 0 else 0
    tolerance_frames = frame_padding_tolerance(expected_frames)
    if actual_frames is None or actual_frames <= 0:
        errors.append("frames_unverified")
        extra_frames = None
        frames_ok = False
    else:
        extra_frames = actual_frames - expected_frames
        frames_ok = True
        if extra_frames < -2:
            errors.append("natural_frame_short_beyond_2")
            frames_ok = False
        elif extra_frames > tolerance_frames:
            errors.append("natural_frame_padding_exceeds_tolerance")
            frames_ok = False
        elif extra_frames > 0:
            warnings.append("natural_frame_padding_within_tolerance")
            if not _padding_receipt_ok(padding_receipt, expected_frames, actual_frames):
                errors.append("natural_padding_receipt_missing")
                frames_ok = False
    tolerance = (tolerance_frames + 2) / expected_fps if expected_fps > 0 else 0.0
    duration_ok = expected_duration > 0 and actual_duration > 0 \
        and abs(actual_duration - expected_duration) <= tolerance + 0.05
    if expected_duration > 0 and actual_duration > 0 and not duration_ok:
        errors.append("duration_mismatch")
    if not has_audio:
        errors.append("audio_stream_missing")
    status = "FAIL" if errors else ("PASS_WITH_NOTES" if warnings else "PASS")
    return {"status": status, "duration_ok": duration_ok, "frames_ok": frames_ok,
            "extra_frames": extra_frames, "expected_frames": expected_frames,
            "frame_tolerance": tolerance_frames, "frame_short_tolerance": 2,
            "duration_tolerance_seconds": tolerance, "errors": errors, "warnings": warnings}


def lip_sync_errors(face_count: int, speaker_count: int, method: str) -> List[str]:
    """Dialogue is only legal on a single face, single speaker, full-frame lip sync."""
    if speaker_count <= 0:
        return []
    if face_count != 1 or speaker_count != 1:
        return ["对白镜头必须单人单脸单说话人"]
    if str(method or "").strip().lower() not in ALLOWED_LIPSYNC_METHODS:
        return ["对白镜头只允许 wav2lip_full_frame / musetalk_full_frame / latentsync_full_frame"]
    return []


def lipsync_evidence_errors(evidence: Any, require_asr: bool = True) -> List[str]:
    """Require per-line full-frame lip-sync evidence; a missing file is never a pass.

    Stage 15 can set ``require_asr=False`` because Wav2Lip/ASR runs in stage 16;
    the final cut must still call this with the default ``True``.
    """
    if not isinstance(evidence, dict):
        return ["缺少 qa/lipsync 证据"]
    errors: List[str] = []
    if evidence.get("status") not in PASS_STATUSES:
        errors.append("qa/lipsync 未通过")
    if str(evidence.get("method") or "").strip().lower() not in ALLOWED_LIPSYNC_METHODS:
        errors.append("qa/lipsync.method 必须为 wav2lip_full_frame（或已支持的整帧口型方法）")
    if evidence.get("face_count_min") != 1 or evidence.get("face_count_max") != 1:
        errors.append("口型检测必须全程恰好 1 张脸")
    for key, threshold in (("mouth_visibility", 0.90), ("asr_similarity", 0.90)):
        if key == "asr_similarity" and not require_asr:
            continue
        value = evidence.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < threshold:
            errors.append(f"qa/lipsync.{key} 必须≥{threshold:.2f}")
    tempo = evidence.get("tempo", 1.0)
    if isinstance(tempo, bool) or not isinstance(tempo, (int, float)) or tempo > MAX_DIALOGUE_TEMPO:
        errors.append("qa/lipsync.tempo 必须≤1.02")
    if evidence.get("identity") not in PASS_STATUSES:
        errors.append("qa/lipsync 身份漂移未通过")
    artifacts = evidence.get("artifacts")
    if not isinstance(artifacts, list) or artifacts:
        errors.append("qa/lipsync 嘴唇撕裂或伪影未清空")
    quality = evidence.get("mouth_quality")
    if quality is not None:
        if not isinstance(quality, dict) or quality.get("status") != "PASS":
            errors.append("qa/lipsync 嘴部清晰度检测未通过")
        elif not quality.get("method") or not quality.get("samples"):
            errors.append("qa/lipsync 嘴部清晰度缺少真实测量样本")
    return errors


def cut_evidence_errors(record: Any) -> List[str]:
    """Require a passing cut record: handles, axis, eyeline, prop and audio seam."""
    if not isinstance(record, dict):
        return ["缺少 qa/cuts 证据"]
    errors: List[str] = []
    if record.get("status") not in PASS_STATUSES:
        errors.append("qa/cuts 未通过")
    if not record.get("from_shot") or not record.get("to_shot"):
        errors.append("qa/cuts 缺少 from_shot/to_shot")
    for key in ("handle_in_frames", "handle_out_frames"):
        value = record.get(key)
        if isinstance(value, bool) or not isinstance(value, int) \
                or value < MIN_EDIT_HANDLE_FRAMES:
            errors.append(f"qa/cuts.{key} 必须≥{MIN_EDIT_HANDLE_FRAMES}")
    for key in ("screen_direction", "eyeline", "light", "prop_state"):
        value = record.get(key)
        if not isinstance(value, dict) or value.get("ok") is not True:
            errors.append(f"qa/cuts.{key} 未通过")
    audio = record.get("audio")
    if not isinstance(audio, dict) or audio.get("room_tone_continuous") is not True:
        errors.append("qa/cuts 环境声不连续")
    if isinstance(audio, dict):
        if not isinstance(audio.get("click"), bool) or audio.get("click") is True:
            errors.append("qa/cuts 存在音频 click 或缺少结论")
        if "gap_frames" not in audio:
            errors.append("qa/cuts 缺少 gap_frames")
        else:
            gap = audio.get("gap_frames")
            if isinstance(gap, bool) or not isinstance(gap, int) or gap > 12:
                errors.append("qa/cuts 声音断档超过 12 帧")
    return errors


def smoke_candidate(shows: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Pick one 3–5 s shot with one character, one speaker and Chinese dialogue."""
    fallback: Optional[Dict[str, Any]] = None
    for show in shows:
        for shot in show.get("shots", []):
            if not isinstance(shot, dict):
                continue
            duration = shot.get("duration")
            if not isinstance(duration, (int, float)) or isinstance(duration, bool) \
                    or not 3.0 <= float(duration) <= 5.0:
                continue
            characters = shot.get("characters") or []
            dialogue = shot.get("dialogue") or []
            if len(characters) != 1 or not dialogue:
                continue
            if shot.get("face_count") not in (None, 1):
                continue
            speakers = {str(line.get("speaker", "")) for line in dialogue if isinstance(line, dict)}
            text = "".join(str(line.get("text", "")) for line in dialogue if isinstance(line, dict))
            if len(speakers) != 1 or not text.strip():
                continue
            if not re.search(r"[\u4e00-\u9fff]", text):
                continue
            if len(text) / 4.5 + 0.4 > float(duration):
                continue
            candidate = {"episode_id": str(show.get("episode_id") or ""),
                         "shot_id": str(shot.get("shot_id") or ""),
                         "duration": round(float(duration), 2), "dialogue": text,
                         "characters": characters}
            acceptance = shot.get("acceptance")
            if isinstance(acceptance, list) and "smoke_candidate" in acceptance:
                return candidate
            if fallback is None:
                fallback = candidate
    return fallback


def smoke_candidate_errors(shows: Sequence[Dict[str, Any]]) -> List[str]:
    """Require at least one marked shot that actually qualifies as the smoke test."""
    errors: List[str] = []
    marked = 0
    for show in shows:
        for shot in show.get("shots", []):
            if not isinstance(shot, dict):
                continue
            if "smoke_candidate" not in (shot.get("acceptance") or []):
                continue
            marked += 1
            label = "%s/%s" % (show.get("episode_id", ""), shot.get("shot_id", ""))
            duration = shot.get("duration")
            if not isinstance(duration, (int, float)) or isinstance(duration, bool) \
                    or not 3.0 <= float(duration) <= 5.0:
                errors.append(label + ": 样片镜头必须为 3–5 秒")
                continue
            characters = shot.get("characters") or []
            dialogue = shot.get("dialogue") or []
            speakers = {str(line.get("speaker", "")) for line in dialogue if isinstance(line, dict)}
            text = "".join(str(line.get("text", "")) for line in dialogue if isinstance(line, dict))
            if len(characters) != 1:
                errors.append(label + ": 样片镜头只能有一个角色")
            if shot.get("face_count") not in (None, 1):
                errors.append(label + ": 样片镜头只能有一张脸")
            if len(speakers) != 1:
                errors.append(label + ": 样片镜头只能有一个说话人")
            if not text.strip() or not re.search(r"[\u4e00-\u9fff]", text):
                errors.append(label + ": 样片镜头必须有中文对白")
            elif len(text) / 4.5 + 0.4 > float(duration):
                errors.append(label + ": 样片台词按 4.5 字/秒放不进 3–5 秒")
    if not marked:
        errors.append("缺少 acceptance 含 smoke_candidate 的镜头")
    return errors


def asset_qa_errors(manifest: Dict[str, Any], qa: Dict[str, Any]) -> List[str]:
    errors: List[str] = []
    records = qa.get("assets") if isinstance(qa, dict) else None
    if not isinstance(records, list):
        return ["资产内容 QA 缺少 assets 数组"]
    by_id = {str(item.get("image_id") or item.get("asset_id")): item
             for item in records if isinstance(item, dict)}
    for asset in manifest.get("assets", []):
        asset_id = str(asset.get("image_id") or asset.get("asset_id"))
        if asset_id.lower() in EXCLUDED_DELIVERY_IMAGES \
                or asset_id.lower() + ".png" in EXCLUDED_DELIVERY_IMAGES:
            continue
        record = by_id.get(asset_id)
        if not record:
            errors.append(asset_id + ": 缺少内容级 QA")
            continue
        if record.get("single_subject") is not True:
            errors.append(asset_id + ": 参考图必须只有一个主体承担一个角色/用途")
        checks = record.get("checks")
        if not isinstance(checks, dict):
            errors.append(asset_id + ": 缺少 checks")
            continue
        for key in ("identity", "shape", "no_text_watermark", "hands"):
            if key not in checks:
                errors.append(f"{asset_id}: 缺少检查项 {key}")
        if checks.get("no_text_watermark") != "PASS":
            errors.append(asset_id + ": 文字/水印必须先裁除，不能直接进入 H3 参考包")
        approved = record.get("approved_deviations", [])
        approved_keys = {str(item.get("check")) for item in approved if isinstance(item, dict)
                         and item.get("approved_by") and item.get("reason")}
        for key in ("identity", "shape", "hands"):
            value = checks.get(key)
            if value not in {"PASS", "NOT_APPLICABLE"} and key not in approved_keys:
                errors.append(f"{asset_id}: {key} 未通过且没有显式批准偏差")
        if str(asset.get("kind", "")).lower() in {"scene", "location", "scenery"} \
                and checks.get("scene_no_people") != "PASS":
            errors.append(asset_id + ": 场景参考图不得有人")
    return errors


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _delivery_relative(value: str, prefix: str = "delivery") -> str:
    normalized = value.replace("\\", "/").lstrip("./")
    head = prefix.rstrip("/") + "/"
    return normalized[len(head):] if normalized.startswith(head) else normalized


def delivery_errors(project: Path, require_complete_state: bool = False,
                    manifest_file: Optional[Path] = None, checksums_file: Optional[Path] = None) -> List[str]:
    from stage_layout import artifact_path, artifact_rel

    errors: List[str] = []
    media_rel = artifact_rel(project, "delivery_media_dir")
    delivery = project / media_rel
    manifest_path = manifest_file or artifact_path(project, "delivery_manifest")
    checksums_path = checksums_file or artifact_path(project, "delivery_checksums")
    if not manifest_path.is_file() or not checksums_path.is_file():
        return ["缺少交付 manifest.json 或 checksums.sha256"]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return ["交付 manifest 无法读取: " + str(exc)]
    if not isinstance(manifest, dict):
        return ["交付 manifest 顶层必须是对象"]
    if not isinstance(manifest.get("project"), dict):
        errors.append("交付 manifest.project 必须是项目对象；旧版清单需要重建")
    if not isinstance(manifest.get("files"), list):
        return errors + ["交付 manifest.files 必须是数组"]
    actual = {media_rel + "/" + path.relative_to(delivery).as_posix(): path
              for path in (delivery.rglob("*") if delivery.is_dir() else []) if path.is_file()
              and path.name not in {"manifest.json", "checksums.sha256"}
              and path.name.lower() not in EXCLUDED_DELIVERY_IMAGES}
    listed: Dict[str, str] = {}
    for item in manifest.get("files", []):
        if not isinstance(item, dict) or not item.get("path") or not item.get("sha256"):
            errors.append("manifest 存在无效文件记录")
            continue
        relative = media_rel + "/" + _delivery_relative(str(item["path"]), media_rel)
        if relative in listed:
            errors.append("manifest 重复列出 " + relative)
        listed[relative] = str(item["sha256"])
    for relative in sorted(set(actual) - set(listed)):
        errors.append("交付目录含未列出文件 " + relative)
    for relative in sorted(set(listed) - set(actual)):
        errors.append("manifest 列出但文件不存在 " + relative)
    for relative in sorted(set(actual) & set(listed)):
        digest = _sha256(actual[relative])
        if digest != listed[relative]:
            errors.append("manifest 哈希不一致 " + relative)
    checksum_rows: Dict[str, str] = {}
    for line in checksums_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split("  ", 1)
        if len(parts) != 2:
            errors.append("checksums 行格式无效: " + line)
            continue
        digest, path = parts
        checksum_rows[media_rel + "/" + _delivery_relative(path, media_rel)] = digest
    if set(checksum_rows) != set(actual):
        errors.append("checksums 文件集合与交付目录不一致")
    for relative in sorted(set(actual) & set(checksum_rows)):
        if checksum_rows[relative] != _sha256(actual[relative]):
            errors.append("checksums 哈希不一致 " + relative)
    if set(checksum_rows) != set(listed):
        errors.append("manifest 与 checksums 文件集合不一致")
    if require_complete_state:
        try:
            state = json.loads((project / "pipeline_state.json").read_text(encoding="utf-8"))
            stages = {int(item["id"]): item.get("status") for item in state.get("stages", [])}
            if state.get("current_stage") != 18 or any(stages.get(stage) != "passed" for stage in range(1, 19)):
                errors.append("pipeline_state.json 尚未显示 18 阶段全部通过")
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            errors.append("pipeline_state.json 无法核对: " + str(exc))
        try:
            project_data = json.loads((project / "project.json").read_text(encoding="utf-8"))
            project_meta = manifest.get("project") if isinstance(manifest.get("project"), dict) else {}
            if project_meta.get("project_id") != project_data.get("project_id"):
                errors.append("manifest 与 project.json 的项目 ID 不一致")
        except (OSError, json.JSONDecodeError) as exc:
            errors.append("project.json 无法核对: " + str(exc))
    return errors


def final_evidence_errors(evidence: Dict[str, Any]) -> List[str]:
    errors: List[str] = []
    for key in ("media_probe", "frame_review", "asr_review"):
        value = evidence.get(key)
        if not isinstance(value, dict) or value.get("status") not in PASS_STATUSES:
            errors.append(f"缺少可复核证据 {key}")
    similarity = evidence.get("asr_review", {}).get("similarity")
    if isinstance(similarity, bool) or not isinstance(similarity, (int, float)):
        errors.append("最终 ASR 证据缺少相似度")
    elif similarity < 0.88:
        errors.append("最终 ASR 相似度低于 0.88")
    return errors
