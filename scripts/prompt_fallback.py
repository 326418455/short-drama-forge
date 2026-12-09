#!/usr/bin/env python3
"""Deterministic H3 video-prompt builder & per-shot contract repair fallback.

Reads the project's ACTUAL canon, style_lock, script locations, character costumes,
and scene master plates (zero hardcoded era/location stubs). Used either as a full
fallback or to selectively repair only individual invalid LLM shot prompts without
discarding valid LLM-authored prompts.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pipeline_io import read_json
from stage_layout import artifact_path, glob_shows

SIZE_CN = {
    "extreme_close_up": "极特写",
    "close_up": "特写",
    "medium_close_up": "中近景",
    "medium_close": "中近景",
    "medium_shot": "中景",
    "medium": "中景",
    "two_shot": "双人中景",
    "full": "全景",
    "wide_shot": "全景",
    "wide": "全景",
    "extreme_wide_shot": "大远景",
    "over_the_shoulder": "过肩镜头",
    "insert": "局部插入特写",
}

MOVE_CN = {
    "static": "固定机位",
    "slow_push_in": "缓慢推近",
    "push_in": "推近",
    "pull_out": "缓慢拉远",
    "pan_left": "向左横移",
    "pan_right": "向右横移",
    "tilt_up": "向上摇",
    "tilt_down": "向下摇",
    "handheld": "轻微手持呼吸感",
}


def _character_lookup(canon: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    lookup: Dict[str, Dict[str, Any]] = {}
    raw = canon.get("characters")
    if isinstance(raw, dict):
        for cid, item in raw.items():
            if isinstance(item, dict):
                lookup[str(cid)] = item
                if item.get("asset_id"):
                    lookup[str(item["asset_id"])] = item
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                for k in ("asset_id", "id", "character_id"):
                    if item.get(k):
                        lookup[str(item[k])] = item
    return lookup


def _names_and_costumes(
    characters: List[str],
    canon: Dict[str, Any],
    shot_stylings: Optional[Dict[str, str]] = None,
) -> Tuple[List[str], List[str]]:
    lookup = _character_lookup(canon)
    stylings_map = shot_stylings if isinstance(shot_stylings, dict) else {}
    names: List[str] = []
    costumes: List[str] = []
    for cid in characters or []:
        key = str(cid)
        info = lookup.get(key)
        if not info:
            names.append(key)
            continue
        name = str(info.get("name") or key)
        names.append(name)
        req_style = str(stylings_map.get(key) or "").strip()
        outfit = ""
        if req_style and isinstance(info.get("stylings"), list):
            for st in info["stylings"]:
                if isinstance(st, dict) and (
                    str(st.get("styling_id") or "") == req_style
                    or str(st.get("name") or "") == req_style
                ):
                    outfit = str(st.get("costume") or st.get("styling") or st.get("description") or "").strip()
                    break
        if not outfit:
            raw_base = info.get("base_styling") or info.get("costume")
            if isinstance(raw_base, dict):
                outfit = str(raw_base.get("description") or raw_base.get("costume") or raw_base.get("styling") or "").strip()
            else:
                outfit = str(raw_base or "").strip()
        if outfit:
            costumes.append(f"{name}身穿{outfit}")
    return names, costumes


def _scene_phrase(
    scene_id: str,
    canon: Dict[str, Any],
    script: Optional[Dict[str, Any]] = None,
) -> str:
    # 1. Exact scene from episode script.json (location + setting + geo lighting)
    if isinstance(script, dict):
        for sc in script.get("scenes") or []:
            if isinstance(sc, dict) and str(sc.get("scene_id") or "") == scene_id:
                loc = str(sc.get("location") or "").strip()
                time_s = str(sc.get("time") or "").strip()
                geo = sc.get("geo") if isinstance(sc.get("geo"), dict) else {}
                light = str(geo.get("key_light") or "").strip()
                landmarks = str(geo.get("landmarks") or "").strip()
                parts = [p for p in (loc, time_s, landmarks, light) if p]
                if parts:
                    return "，".join(parts)

    # 2. Match against canon.scenes (supports asset_id / scene_id / id)
    raw_scenes = canon.get("scenes") or canon.get("locations") or []
    scene_list = list(raw_scenes.values()) if isinstance(raw_scenes, dict) else (raw_scenes if isinstance(raw_scenes, list) else [])
    for item in scene_list:
        if not isinstance(item, dict):
            continue
        ids = {str(item.get(k) or "") for k in ("asset_id", "scene_id", "id")}
        if scene_id and scene_id in ids:
            return str(item.get("description") or item.get("visual_anchor") or item.get("location") or item.get("name") or "").strip()
    if scene_list and isinstance(scene_list[0], dict):
        first = scene_list[0]
        return str(first.get("description") or first.get("visual_anchor") or first.get("location") or first.get("name") or "真实电影实景空间").strip()
    return "真实电影实景空间"


def build_prompt(
    shot: Dict[str, Any],
    canon: Dict[str, Any],
    *,
    project_meta: Optional[Dict[str, Any]] = None,
    style_lock: Optional[Dict[str, Any]] = None,
    script: Optional[Dict[str, Any]] = None,
    has_scene_ref: bool = True,
) -> str:
    scene_id = str(shot.get("scene_id") or "")
    size = SIZE_CN.get(str(shot.get("shot_size") or "").lower(), str(shot.get("shot_size") or "中景"))
    move = MOVE_CN.get(str(shot.get("camera_move") or "").lower(), str(shot.get("camera_move") or "缓慢推近"))
    scene = _scene_phrase(scene_id, canon, script=script)
    dialogue = [line for line in (shot.get("dialogue") or []) if isinstance(line, dict) and str(line.get("text") or "").strip()]
    characters = [str(c) for c in (shot.get("characters") or [])]
    names, costumes = _names_and_costumes(characters, canon, shot.get("character_stylings"))
    action = str(shot.get("primary_action") or "").strip()
    sound = str(shot.get("sound") or "").strip() or "现场环境底噪，轻微衣料摩擦"
    hand_desc = str(shot.get("hand_constraints") or "").strip()

    fmt = (project_meta or {}).get("format") if isinstance(project_meta, dict) else {}
    aspect = str((fmt or {}).get("aspect_ratio") or "9:16")
    look = ""
    if isinstance(style_lock, dict):
        look = str(style_lock.get("medium") or style_lock.get("look") or "").strip()
    if not look:
        look = str(canon.get("look") or "现代写实电影质感").strip()

    head = f"{aspect}竖屏，{look}，场景环境：{scene}，{size}，{move}。"
    if names:
        people = "、".join(names)
        if len(names) == 1:
            body = f"画面中只有{people}一人，保持参考图中的同一张脸与锁定造型。"
        else:
            body = f"画面中有{people}，多人同框但没有人说话。"
    else:
        body = "画面为实景环境或道具特写，没有人物入镜。"

    if costumes:
        body += "服装锁定：" + "；".join(costumes) + "。"
    if action:
        body += action.rstrip("。") + "。"
    if hand_desc:
        body += hand_desc.rstrip("。") + "。"

    if dialogue:
        speaker = str(dialogue[0].get("speaker") or (names[0] if names else "角色"))
        text = "".join(str(line.get("text") or "") for line in dialogue)
        spoken = "".join(ch for ch in text if ch not in "，。？！、…—")
        extra = (
            "No subtitles, no captions, no on-screen text, no watermark. "
            f"本镜全程是{speaker}的脸部近景或中近景：第0秒首帧起完整露出正脸，头部占画面高度约三分之一，正面或3/4侧脸，嘴部全程无遮挡，不切空景、不拉远。"
            f"画面中只有{speaker}一个人，没有第二个人，没有其他人在说话。"
            f"{speaker}随情绪自然开合嘴唇发声，完成约{len(spoken)}字的短句表达，0-0.2秒静默起幅、结束后0.3秒闭口收尾。"
            "纯净电影实拍画面，墙面牌匾与画面任意区域均不出现任何文字、字幕、英文或水印。"
        )
        body += extra
        sound = f"{speaker}说出那句话：{text}。{sound}"
    else:
        body += "画面中没有人说话。纯净电影实拍画面，背景与画面任意区域均不得出现任何文字、字幕、招牌字或水印。"

    if str(shot.get("route") or "ref2va").lower() == "ref2va":
        if has_scene_ref:
            body += (
                "人物面容与锁定服装严格参考 <Picture 1>；"
                "背景环境、陈设与光线严格参考 <Picture 2> 的真实实景空间，严禁使用纯灰棚拍背景或替换其他场景。"
            )
        else:
            body += "人物面容与锁定服装严格参考 <Picture 1>，背景为连贯真实电影实景空间，严禁纯灰棚拍纯色背景。"

    return (
        "integrated_multimodal_description: " + head + body + "\n"
        "overall_soundscape: " + sound + "\n"
        "non_diegetic_music: 无配乐，只保留现场同期声。\n"
        "画面中不得出现任何字幕、文字、招牌字或水印。"
    )


def build_prompts(project: Path) -> List[Dict[str, Any]]:
    canon = read_json(artifact_path(project, "canon"), {})
    project_meta = read_json(project / "project.json", {})
    style_lock = read_json(artifact_path(project, "style_lock"), {})
    has_scenes = bool(canon.get("scenes") or canon.get("locations"))
    prompts: List[Dict[str, Any]] = []
    for show_path in glob_shows(project, production=True):
        show = read_json(show_path, {})
        episode_id = str(show.get("episode_id") or show_path.parent.name)
        script = read_json(artifact_path(project, "script_json", ep=episode_id), {})
        for shot in show.get("shots") or []:
            if not isinstance(shot, dict):
                continue
            prompts.append({
                "episode_id": episode_id,
                "shot_id": str(shot.get("shot_id") or ""),
                "prompt": build_prompt(
                    shot, canon,
                    project_meta=project_meta,
                    style_lock=style_lock,
                    script=script,
                    has_scene_ref=has_scenes,
                ),
                "route": str(shot.get("route") or "ref2va"),
                "expected_duration": float(shot.get("duration") or 0),
            })
    return prompts


def repair_invalid_prompts(
    project: Path,
    existing_prompts: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Selectively repair only missing or contract-failing prompts, preserving valid LLM prompts."""
    from production_contracts import validate_prompt_contract

    canon = read_json(artifact_path(project, "canon"), {})
    project_meta = read_json(project / "project.json", {})
    style_lock = read_json(artifact_path(project, "style_lock"), {})
    has_scenes = bool(canon.get("scenes") or canon.get("locations"))

    by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for item in existing_prompts or []:
        if isinstance(item, dict) and item.get("shot_id"):
            by_key[(str(item.get("episode_id") or "EP001"), str(item["shot_id"]))] = dict(item)

    repaired: List[Dict[str, Any]] = []
    for show_path in glob_shows(project, production=True):
        show = read_json(show_path, {})
        ep = str(show.get("episode_id") or show_path.parent.name)
        script = read_json(artifact_path(project, "script_json", ep=ep), {})
        for shot in show.get("shots") or []:
            if not isinstance(shot, dict):
                continue
            sid = str(shot.get("shot_id") or "")
            cand = by_key.get((ep, sid))
            if cand is not None:
                errs = validate_prompt_contract([{"episode_id": ep, "shots": [shot]}], [cand])
                if not errs:
                    repaired.append(cand)
                    continue
            repaired.append({
                "episode_id": ep,
                "shot_id": sid,
                "prompt": build_prompt(
                    shot, canon,
                    project_meta=project_meta,
                    style_lock=style_lock,
                    script=script,
                    has_scene_ref=has_scenes,
                ),
                "route": str(shot.get("route") or "ref2va"),
                "expected_duration": float(shot.get("duration") or 0),
            })
    return repaired
