"""Compile the skill's business shot contract into H3's executable show contract."""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from pipeline_io import atomic_write_text, read_json, write_json
from stage_layout import artifact_path, artifact_rel, glob_shows, is_staged_layout


ROUTE_SETTINGS = {
    "t2va": ("t2v", "h3_c_t2va768"),
    "i2va": ("i2va", "h3_c_i2va768"),
    "fl2va": ("fl2va", "h3_c_fl2va768"),
    "ref2va": ("ref2va", "h3_c_ref2va768"),
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _group_map(value: Any) -> Dict[str, Dict[str, Any]]:
    if isinstance(value, dict):
        return {str(key): item for key, item in value.items() if isinstance(item, dict)}
    result = {}
    if isinstance(value, list):
        for index, item in enumerate(value, 1):
            if not isinstance(item, dict):
                continue
            key = (
                item.get("asset_id") or item.get("id") or item.get("character_id")
                or item.get("prop_id") or item.get("location_id") or item.get("scene_id")
                or item.get("voice_id") or f"ITEM-{index:03d}"
            )
            result[str(key)] = item
    return result


def _rel_from(base: Path, target: Path) -> str:
    return os.path.relpath(target.resolve(), base.resolve()).replace("\\", "/")


def _manifest(project: Path) -> Tuple[Dict[str, List[Dict[str, Any]]], List[Path]]:
    data = read_json(artifact_path(project, "asset_manifest"), {})
    by_asset: Dict[str, List[Dict[str, Any]]] = {}
    paths: List[Path] = []
    root = project.resolve()
    for item in data.get("assets", []):
        value = str(item.get("path", ""))
        path = (project / value).resolve()
        if path.name.lower() in {"title.png", "end.png"}:
            continue
        if str(item.get("status", "accepted")).lower() in {"candidate", "rejected", "failed"}:
            continue
        if root not in path.parents or not path.is_file():
            continue
        relative = path.relative_to(project.resolve()).as_posix()
        normalized = dict(item, path=relative)
        by_asset.setdefault(str(item.get("asset_id")), []).append(normalized)
        paths.append(path)
    return by_asset, sorted(set(paths))


def _identity(name: str, data: Dict[str, Any]) -> str:
    for key in ("identity", "description", "visual"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value
    anchors = data.get("identity_anchors")
    if isinstance(anchors, list) and anchors:
        return name + ": " + " ".join(str(item) for item in anchors)
    return name + ": consistent face, age, build, costume and hairstyle across all shots"


def _voice(character_id: str, data: Dict[str, Any], voices: Any) -> str:
    raw = data.get("voice")
    if isinstance(raw, str) and raw.strip() and raw != character_id:
        return raw
    if isinstance(raw, dict):
        return "; ".join(f"{key}: {value}" for key, value in raw.items())
    profile = None
    if isinstance(voices, dict):
        profile = voices.get(character_id) or voices.get(str(data.get("voice_id") or ""))
    elif isinstance(voices, list):
        for item in voices:
            if isinstance(item, dict) and (
                str(item.get("character_id") or "") == character_id
                or str(item.get("voice_id") or "") == str(data.get("voice_id") or "")
            ):
                profile = item
                break
    if isinstance(profile, str) and profile.strip():
        return profile
    if isinstance(profile, dict):
        return "; ".join(f"{key}: {value}" for key, value in profile.items())
    return "Natural Mandarin Chinese voice, consistent age, timbre and speaking pace across all shots"


def _is_body_ref(item: Dict[str, Any]) -> bool:
    role = str(item.get("reference_role") or "").lower()
    image_id = str(item.get("image_id") or "").lower()
    return role in {"body", "body_ref"} or image_id.endswith("__body_ref") or "-body-" in image_id or "_body_" in image_id


def _is_five_grid_ref(item: Dict[str, Any]) -> bool:
    role = str(item.get("reference_role") or "").lower()
    image_id = str(item.get("image_id") or "").lower()
    return role == "scene_five_grid" or "fivegrid" in image_id or "five_grid" in image_id


def _refs(ids: Iterable[str], assets: Dict[str, List[Dict[str, Any]]],
          skip_body: bool = False,
          character_stylings: Optional[Dict[str, str]] = None) -> List[str]:
    result: List[str] = []
    stylings_map = character_stylings if isinstance(character_stylings, dict) else {}
    for entity_id in ids:
        eid = str(entity_id)
        requested_styling = str(stylings_map.get(eid) or "").strip()
        entity_items = assets.get(eid, [])
        if requested_styling:
            matched_style = [
                item for item in entity_items
                if str(item.get("styling_id") or "") == requested_styling
                or str(item.get("image_id") or "") == f"{eid}__style_{requested_styling}"
            ]
            if matched_style:
                for item in matched_style:
                    if item["path"] not in result:
                        result.append(item["path"])
                for item in entity_items:
                    role = str(item.get("reference_role") or "").lower()
                    if role in ("face", "face_ref", "master_face") and item["path"] not in result:
                        result.append(item["path"])
                        break
                continue
        for item in entity_items:
            role = str(item.get("reference_role") or "").lower()
            # Never feed a 5-panel scene collage into H3 Ref2VA as a single-frame scene plate
            if _is_five_grid_ref(item):
                continue
            # A body reference is generated separately from the face reference,
            # so its face/costume can drift; hand H3 one locked face identity per character.
            if skip_body and _is_body_ref(item):
                continue
            # Skip non-requested styling variants so default shots stick to base look
            if role == "styling_variant":
                continue
            if item["path"] not in result:
                result.append(item["path"])
    return result[:9]


def _longest_common_substring(first: str, second: str) -> int:
    best = 0
    previous = [0] * (len(second) + 1)
    for left in first:
        current = [0] * (len(second) + 1)
        for index, right in enumerate(second, 1):
            if left == right:
                current[index] = previous[index - 1] + 1
                if current[index] > best:
                    best = current[index]
        previous = current
    return best


def _scene_locations(project: Path, episode_id: str, canon_scenes: Any) -> Dict[str, str]:
    """Map a script scene_id to a canon location asset_id from the location prose.

    Supports canon scene entries keyed by `asset_id`, `scene_id`, or `id`, and
    matches against `name`, `location`, and `description`. Falls back to the first
    canon scene plate when a script scene has no substring hit so H3 never loses
    its scene environment plate and falls back to a gray studio backdrop.
    """
    locations: List[Tuple[str, str]] = []
    values = canon_scenes.values() if isinstance(canon_scenes, dict) else canon_scenes
    for item in values or []:
        if not isinstance(item, dict):
            continue
        loc_id = str(item.get("asset_id") or item.get("scene_id") or item.get("id") or "").strip()
        if not loc_id:
            continue
        label = " ".join(str(item.get(k) or "") for k in ("name", "location", "description", "visual_anchor")).strip()
        locations.append((loc_id, label or loc_id))
    if not locations:
        return {}
    script = read_json(artifact_path(project, "script_json", ep=episode_id), {})
    mapping: Dict[str, str] = {}
    for scene in script.get("scenes", []) or []:
        if not isinstance(scene, dict):
            continue
        scene_id = str(scene.get("scene_id") or "")
        prose = " ".join(str(scene.get(key) or "") for key in ("location", "setting", "time"))
        if not scene_id:
            continue
        best_id, best_score = "", 0
        for location_id, label in locations:
            score = _longest_common_substring(prose, label) if prose.strip() else 0
            if score > best_score:
                best_id, best_score = location_id, score
        mapping[scene_id] = best_id if (best_id and best_score >= 2) else locations[0][0]
    return mapping


def _image_index(assets: Dict[str, List[Dict[str, Any]]]) -> Dict[str, str]:
    index: Dict[str, str] = {}
    for asset_id, items in assets.items():
        for item in items:
            for key in (item.get("image_id"), item.get("asset_id"), asset_id,
                        Path(str(item.get("path", ""))).stem):
                if key:
                    index.setdefault(str(key), str(item["path"]))
    return index


def _resolve_ref(value: Any, project: Path, index: Dict[str, str], label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}: reference must be a non-empty path or image_id")
    candidate = (project / value).resolve()
    try:
        if candidate.is_file() and project.resolve() in candidate.parents:
            return candidate.relative_to(project.resolve()).as_posix()
    except OSError:
        pass
    if value in index:
        return index[value]
    raise ValueError(f"{label}: cannot resolve reference {value!r} to a project asset")


def _resolve_refs(values: Any, project: Path, index: Dict[str, str], label: str) -> List[str]:
    if values in (None, ""):
        return []
    if not isinstance(values, list):
        raise ValueError(f"{label}: references must be a list")
    result: List[str] = []
    for position, value in enumerate(values, 1):
        resolved = _resolve_ref(value, project, index, f"{label}[{position}]")
        if Path(resolved).name.lower() in {"title.png", "end.png"}:
            continue
        if resolved not in result:
            result.append(resolved)
    return result


def _white_model(value: Any, project: Path, index: Dict[str, str], label: str) -> Any:
    if value in (None, {}):
        return None
    if not isinstance(value, dict):
        raise ValueError(f"{label}.white_model: must be an object with source/proxy paths")
    resolved = dict(value)
    for key in ("source", "proxy"):
        resolved[key] = _resolve_ref(value.get(key), project, index, f"{label}.white_model.{key}")
    return resolved


def compile_h3_spec(project: Path, show_path: Path) -> List[str]:
    show = read_json(show_path)
    episode_id = show.get("episode_id") or show_path.parent.name
    project_data = read_json(project / "project.json", {})
    canon_source_path = artifact_path(project, "canon")
    source_canon = read_json(canon_source_path, {})
    characters = _group_map(source_canon.get("characters"))
    voices = source_canon.get("voices", {})
    assets, all_asset_paths = _manifest(project)
    images = _image_index(assets)
    spec_dir = artifact_path(project, "h3_spec_dir")
    spec_dir.mkdir(parents=True, exist_ok=True)

    def spec_rel(project_relative: str) -> str:
        return _rel_from(spec_dir, project / project_relative)

    h3_canon = {
        "schema_version": 1,
        "look": source_canon.get("look", ""),
        "characters": {},
        "locations": source_canon.get("locations") or source_canon.get("scenes", {}),
        "props": source_canon.get("props", {}),
        "forbidden_drift": source_canon.get("forbidden_drift", [
            "no costume change", "no age change", "no additional cast members", "no extra fingers or duplicated hands",
        ]),
    }
    for character_id, data in characters.items():
        name = str(data.get("name", character_id))
        char_refs = _resolve_refs(data.get("ref_images"), project, images,
                                  f"canon.characters.{character_id}.ref_images") or _refs([character_id], assets)
        h3_canon["characters"][character_id] = {
            "name": name,
            "identity": _identity(name, data),
            "voice": _voice(character_id, data, voices),
            "ref_images": [spec_rel(item) for item in char_refs],
            "ref_audio": spec_rel(data["ref_audio"]) if isinstance(data.get("ref_audio"), str) and data["ref_audio"] else data.get("ref_audio"),
        }
    fmt = project_data.get("format", {})
    fps = fmt.get("fps", 24)
    width = int(fmt.get("width", 768))
    height = int(fmt.get("height", 1344))
    if width % 32 != 0 or height % 32 != 0:
        raise ValueError(f"H3 画布尺寸 {width}x{height} 必须满足 32 像素对齐约束（VAE 16px × DiT 2px）")
    resolution = f"{width}x{height}"
    shots = []
    prompt_index = read_json(artifact_path(project, "prompts_index"), [])
    prompt_by_id = {(item.get("episode_id"), item.get("shot_id")): item for item in prompt_index}
    scenes_by_id: Dict[str, Dict[str, Any]] = {}
    raw_scenes = source_canon.get("scenes")
    if isinstance(raw_scenes, dict):
        for k, v in raw_scenes.items():
            if isinstance(v, dict):
                scenes_by_id[str(k)] = v
                if v.get("scene_id"):
                    scenes_by_id[str(v["scene_id"])] = v
    elif isinstance(raw_scenes, list):
        for v in raw_scenes:
            if isinstance(v, dict) and v.get("scene_id"):
                scenes_by_id[str(v["scene_id"])] = v
    scene_locations = _scene_locations(project, str(episode_id), raw_scenes)
    for index, shot in enumerate(show.get("shots", []), 1):
        route = str(shot.get("route", "ref2va")).lower()
        if route not in ROUTE_SETTINGS:
            raise ValueError(f"{shot.get('shot_id')}: unsupported H3 route {route}")
        mode, template = ROUTE_SETTINGS[route]
        shot_id = str(shot["shot_id"])
        prompt = prompt_by_id.get((episode_id, shot_id), {})
        prompt_abs = artifact_path(project, "prompt_txt", ep=episode_id, shot_id=shot_id)
        if not prompt_abs.is_file():
            raise ValueError(f"{shot_id}: H3 prompt file is missing ({prompt_abs.relative_to(project).as_posix()})")
        label = f"{episode_id}/{shot_id}"
        ref_images = shot.get("ref_images")
        if ref_images is not None and mode != "ref2va":
            raise ValueError(f"{label}: ref_images are only valid on ref2va")
        if ref_images is None and mode == "ref2va":
            scene_info = scenes_by_id.get(str(shot.get("scene_id") or ""), {})
            loc_id = scene_info.get("location_id") if isinstance(scene_info, dict) else None
            if not loc_id:
                loc_id = scene_locations.get(str(shot.get("scene_id") or ""))
            extra_loc = [str(loc_id)] if loc_id else []
            # Slot order: <Picture 1> = locked speaker face/styling card (skip body_ref),
            # <Picture 2> = empty scene master plate (skip five_grid), <Picture 3+> = key props.
            ref_images = _refs(
                list(shot.get("characters", [])) + extra_loc + list(shot.get("props", [])),
                assets,
                skip_body=True,
                character_stylings=shot.get("character_stylings"),
            )
        else:
            ref_images = _resolve_refs(ref_images, project, images, f"{label}.ref_images")
        ref_audios = _resolve_refs(shot.get("ref_audios"), project, images, f"{label}.ref_audios") \
            if shot.get("ref_audios") else []
        if ref_audios and mode != "ref2va":
            raise ValueError(f"{label}: ref_audios are only valid on ref2va")
        if len(ref_images) > 9:
            raise ValueError(f"{label}: {len(ref_images)} reference images exceed the H3 limit of 9")
        length = max(1, int(round(float(shot["duration"]) * float(fps))))
        if length == 481:
            raise ValueError(f"{shot_id}: 严禁提交 481 帧（实测会触发 48W 自旋死锁）")
        if length > 362:
            raise ValueError(f"{shot_id}: {shot['duration']}s at {fps}fps ({length} frames) exceeds the 362-frame H3 segment limit")
        acceptance = shot.get("acceptance")
        notes = "; ".join(str(item) for item in acceptance) if isinstance(acceptance, list) else str(acceptance or "")
        first_frame = _resolve_ref(shot.get("first_frame"), project, images, f"{label}.first_frame") \
            if mode in {"i2va", "fl2va"} and shot.get("first_frame") not in (None, "") else None
        last_frame = _resolve_ref(shot.get("last_frame"), project, images, f"{label}.last_frame") \
            if mode in {"fl2va", "l2va"} and shot.get("last_frame") not in (None, "") else None
        if mode in {"i2va", "fl2va"} and not first_frame:
            raise ValueError(f"{label}: {mode} requires first_frame")
        if mode in {"fl2va", "l2va"} and not last_frame:
            raise ValueError(f"{label}: {mode} requires last_frame")
        white_model = _white_model(shot.get("white_model"), project, images, label) if mode == "ref2va" else None
        if isinstance(white_model, dict):
            for wm_key in ("source", "proxy"):
                wm_abs = (project / white_model[wm_key]).resolve()
                if wm_abs.is_file() and wm_abs not in all_asset_paths:
                    all_asset_paths.append(wm_abs)
            white_model = dict(white_model, source=spec_rel(white_model["source"]),
                               proxy=spec_rel(white_model["proxy"]))
        for ra in ref_audios:
            ra_abs = (project / ra).resolve()
            if ra_abs.is_file() and ra_abs not in all_asset_paths:
                all_asset_paths.append(ra_abs)
        shots.append({
            "id": shot_id,
            "prompt": _rel_from(spec_dir, prompt_abs),
            "mode": mode,
            "template": template,
            "length": length,
            "fps": fps,
            "seed": int(shot.get("seed", 20260000 + index)),
            "ref_images": [spec_rel(item) for item in ref_images] if mode == "ref2va" else [],
            "ref_audios": [spec_rel(item) for item in ref_audios],
            "first_frame": spec_rel(first_frame) if first_frame else None,
            "last_frame": spec_rel(last_frame) if last_frame else None,
            "white_model": white_model,
            "acceptance": {
                "identity": (shot.get("characters") or [None])[0],
                "requires_audio": True,
                "requires_dialogue": bool(shot.get("dialogue")),
                "min_action_events": (
                    max(5, len(shot.get("action_events") or []))
                    if str(shot.get("shot_category") or "").lower() == "action_combat" and float(shot.get("duration", 0)) >= 4.5
                    else len(shot.get("action_events") or [])
                ),
                "notes": notes or str(shot.get("primary_action", "")),
            },
            "hand_constraints": shot.get("hand_constraints", prompt.get("hand_constraints")),
        })
    duration = sum(float(shot.get("duration", 0)) for shot in show.get("shots", []))
    canon_rel = artifact_rel(project, "h3_canon", ep=episode_id)
    spec_rel_path = artifact_rel(project, "h3_show", ep=episode_id)
    refs_rel = artifact_rel(project, "h3_refs_sha")
    preview_dir_rel = _rel_from(spec_dir, artifact_path(project, "h3_preview_dir", ep=episode_id))
    spec = {
        "schema_version": 1,
        "project": f"{project_data.get('project_id', project.name)}-{episode_id}",
        "deliverable": {
            "duration_seconds": duration,
            "aspect": fmt.get("aspect_ratio", "9:16"),
            "resolution": resolution,
            "fps": fps,
            "audio": "native",
            "subtitles": None,
            # H3 previews are isolated by episode. Stage 16 publishes the
            # reviewed delivery only after synchronized audio/subtitle QA.
            "delivery_dir": preview_dir_rel,
            "cover": False,
        },
        "defaults": {
            "mode": "ref2va", "template": "h3_c_ref2va768", "component_set": "auto",
            "length": max(1, int(round(4 * float(fps)))), "fps": fps, "seed": 20260001, "resolution": resolution,
        },
        "canon": _rel_from(spec_dir, project / canon_rel),
        "version_lock": {
            "prompt_revision": "compiled-v1",
            "reference_pack_sha256": "",
            "white_model_version": "business-show-v1",
            "model_fingerprint": "set-c-2026-11-19",
            "source_show_sha256": sha256_file(show_path),
            "source_canon_sha256": sha256_file(canon_source_path) if canon_source_path.is_file() else "",
        },
        "audio_policy": show.get("audio_policy", "native_unverified"),
        "shots": shots,
        "post": {"concat": len(shots) > 1, "loudnorm": True, "subtitles": None, "cover": False},
    }
    write_json(project / canon_rel, h3_canon)
    write_json(project / spec_rel_path, spec)
    base_resolved = spec_dir.resolve()
    checksum_lines = []
    for path in all_asset_paths:
        resolved = path.resolve()
        if base_resolved in resolved.parents:
            key = resolved.relative_to(base_resolved).as_posix()
        else:
            key = resolved.name
        checksum_lines.append(f"{sha256_file(path)}  {key}\n")
    atomic_write_text(project / refs_rel, "".join(checksum_lines))
    spec["version_lock"]["reference_pack_sha256"] = sha256_file(project / refs_rel)
    write_json(project / spec_rel_path, spec)
    return [spec_rel_path, canon_rel, refs_rel]


def compile_h3_specs(project: Path) -> List[str]:
    outputs: List[str] = []
    for show_path in glob_shows(project, production=True):
        for output in compile_h3_spec(project, show_path):
            if output not in outputs:
                outputs.append(output)
    return outputs


def _rebase_spec_path(value: Any, old_base: Path, new_base: Path) -> Any:
    if not isinstance(value, str) or not value.strip():
        return value
    return _rel_from(new_base, (old_base / value).resolve())


def compile_h3_smoke(project: Path, episode_id: str, shot_id: str, duration: float) -> str:
    """Derive one isolated smoke spec without touching the business show or batch manifest."""
    source_path = artifact_path(project, "h3_show", ep=episode_id)
    spec = read_json(source_path)
    shot = next((item for item in spec.get("shots", []) if item.get("id") == shot_id), None)
    if shot is None:
        raise ValueError(f"compiled H3 spec has no shot {shot_id}")
    fps = float(spec.get("deliverable", {}).get("fps", 24))
    length = max(1, int(round(float(duration) * fps)))
    if length > 362:
        raise ValueError("smoke shot exceeds the 362-frame H3 limit")
    smoke_rel = artifact_rel(project, "h3_smoke_spec")
    smoke_path = project / smoke_rel
    smoke_path.parent.mkdir(parents=True, exist_ok=True)
    old_base, new_base = source_path.parent.resolve(), smoke_path.parent.resolve()
    smoke_shot = dict(shot, id="smoke", length=length, seed=int(shot.get("seed", 20261201)))
    if old_base != new_base:
        smoke_shot["prompt"] = _rebase_spec_path(smoke_shot.get("prompt"), old_base, new_base)
        smoke_shot["ref_images"] = [_rebase_spec_path(item, old_base, new_base)
                                    for item in (smoke_shot.get("ref_images") or [])]
        smoke_shot["ref_audios"] = [_rebase_spec_path(item, old_base, new_base)
                                    for item in (smoke_shot.get("ref_audios") or [])]
        if smoke_shot.get("first_frame"):
            smoke_shot["first_frame"] = _rebase_spec_path(smoke_shot["first_frame"], old_base, new_base)
        if smoke_shot.get("last_frame"):
            smoke_shot["last_frame"] = _rebase_spec_path(smoke_shot["last_frame"], old_base, new_base)
        if isinstance(smoke_shot.get("white_model"), dict):
            wm = dict(smoke_shot["white_model"])
            for field in ("source", "proxy"):
                if wm.get(field):
                    wm[field] = _rebase_spec_path(wm[field], old_base, new_base)
            smoke_shot["white_model"] = wm
    smoke = dict(spec)
    smoke["project"] = str(spec.get("project", project.name)) + "-smoke"
    if old_base != new_base and smoke.get("canon"):
        old_canon_path = (old_base / str(smoke["canon"])).resolve()
        if old_canon_path.is_file():
            rebased_canon = read_json(old_canon_path, {})
            if isinstance(rebased_canon, dict) and isinstance(rebased_canon.get("characters"), dict):
                chars = {}
                for cid, cdata in rebased_canon["characters"].items():
                    if isinstance(cdata, dict):
                        updated = dict(cdata)
                        if isinstance(updated.get("ref_images"), list):
                            updated["ref_images"] = [_rebase_spec_path(item, old_base, new_base)
                                                     for item in updated["ref_images"]]
                        if isinstance(updated.get("ref_audio"), str) and updated["ref_audio"]:
                            updated["ref_audio"] = _rebase_spec_path(updated["ref_audio"], old_base, new_base)
                        chars[cid] = updated
                    else:
                        chars[cid] = cdata
                rebased_canon = dict(rebased_canon, characters=chars)
            write_json(new_base / "h3-smoke.canon.json", rebased_canon)
            smoke["canon"] = "h3-smoke.canon.json"
        else:
            smoke["canon"] = _rebase_spec_path(smoke["canon"], old_base, new_base)
    smoke_delivery = "." if is_staged_layout(project) else "production/smoke"
    smoke["deliverable"] = dict(spec.get("deliverable", {}), duration_seconds=float(duration),
                                 delivery_dir=smoke_delivery)
    smoke["shots"] = [smoke_shot]
    smoke["post"] = dict(spec.get("post", {}), concat=False, cover=False, subtitles=None)
    smoke["version_lock"] = dict(spec.get("version_lock", {}),
                                 source_show_sha256=sha256_file(source_path), smoke=True)
    refs_source = artifact_path(project, "h3_refs_sha")
    if old_base != new_base and refs_source.is_file():
        shutil.copy2(refs_source, new_base / "refs.sha256")
    write_json(smoke_path, smoke)
    return smoke_rel
