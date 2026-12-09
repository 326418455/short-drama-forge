"""Detect and remove legacy project artifacts incompatible with the current contract."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List

from artifact_versions import contained_path
from pipeline_io import read_json
from stage_layout import artifact_path, is_staged_layout

_LEGACY_DELIVERY_EPISODE_RE = re.compile(r"^EP\d{3,}_.+\.(?:mp4|srt)$", re.IGNORECASE)
_DEPRECATED_DELIVERY_FILES = (
    "delivery/final-native.mp4",
    "delivery/final-with-sfx.mp4",
    "delivery/concat.txt",
    "delivery/audio/dub.wav",
    "delivery/audio/dub-manifest.json",
)
_DEPRECATED_PRODUCTION_DIRS = (
    "production/ep001-test",
    "production/packs",
    "production/plan",
)
_EXCLUDED_IMAGE_NAMES = {"title.png", "end.png"}


def _safe_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None


def _version_tuple(value: Any) -> tuple:
    parts = re.findall(r"\d+", str(value or ""))
    return tuple(int(part) for part in parts) if parts else (0,)


def _entry(project: Path, path: Path, reason: str) -> Dict[str, Any]:
    relative = path.relative_to(project).as_posix()
    kind = "dir" if path.is_dir() else "file"
    size = 0 if path.is_dir() else path.stat().st_size
    return {"path": relative, "kind": kind, "bytes": size, "reason": reason}


def scan_legacy_artifacts(project: Path) -> List[Dict[str, Any]]:
    """Return every legacy artifact in ``project`` that contradicts the v1.4 contract.

    Never flags source novels, valid screenplay outputs, ``backup/`` or ``archive/``.
    """
    root = project.resolve()
    project_data = read_json(root / "project.json", {}) if (root / "project.json").is_file() else {}
    expected_count = (project_data.get("episodes") or {}).get("count") if isinstance(project_data, dict) else None
    found: Dict[str, Dict[str, Any]] = {}

    def record(path: Path, reason: str) -> None:
        if not path.exists() or path.is_symlink():
            return
        contained = contained_path(root, path)
        relative = contained.relative_to(root).as_posix()
        if relative.startswith(("source/", "03-init/", "backup/", "archive/")):
            return
        found.setdefault(relative, _entry(root, contained, reason))

    # 1. Legacy H3-native specs stored inside episodes/EPxxx/.
    for ep_dir in sorted(root.glob("episodes/EP*")):
        if not ep_dir.is_dir():
            continue
        show_path = ep_dir / "show.json"
        if show_path.is_file():
            data = _safe_json(show_path)
            shots = data.get("shots") if isinstance(data, dict) else None
            if isinstance(data, dict) and (
                "deliverable" in data
                or (isinstance(shots, list) and shots and isinstance(shots[0], dict)
                    and "id" in shots[0] and "shot_id" not in shots[0])
            ):
                record(show_path, "旧原生 H3 分镜合同位于 episodes 目录，非当前 shot_id/duration 业务合同")
        shot_list = ep_dir / "shot-list.json"
        if shot_list.is_file():
            data = _safe_json(shot_list)
            if isinstance(data, list) and data and isinstance(data[0], dict) \
                    and "id" in data[0] and "shot_id" not in data[0]:
                record(shot_list, "旧版 shot-list 使用 id/length 字段，不兼容当前合同")
        ep_canon = ep_dir / "canon.json"
        if ep_canon.is_file():
            record(ep_canon, "旧版分集内 canon.json；当前合同正本位于项目根 canon.json 及 h3-EPxxx.canon.json")

    # 2. Legacy QA records (flat shots, old cut schema, flat lipsync, old final review).
    for path in sorted(root.glob("qa/shots/**/*.json")):
        data = _safe_json(path)
        if not isinstance(data, dict) or not data.get("episode_id") or not data.get("path"):
            record(path, "旧版镜头 QA 缺少 episode_id 或 path 字段")

    for path in sorted(root.glob("qa/cuts/**/*.json")):
        data = _safe_json(path)
        if not isinstance(data, dict) or not data.get("episode_id") \
                or "from_shot" not in data or "to_shot" not in data \
                or not isinstance(data.get("screen_direction"), dict):
            record(path, "旧版切点 QA 缺少 episode_id/from_shot/to_shot 或结构化 screen_direction")

    lipsync_qa_dir = root / "qa/lipsync"
    if lipsync_qa_dir.is_dir():
        for path in sorted(lipsync_qa_dir.glob("*.json")):
            record(path, "旧版扁平 qa/lipsync/*.json；当前合同要求按集存放在 qa/lipsync/EPxxx/")

    final_evidence = root / "qa/final-evidence.json"
    if final_evidence.is_file():
        data = _safe_json(final_evidence)
        if not isinstance(data, dict) or any(k not in data for k in ("media_probe", "frame_review", "asr_review")):
            record(final_evidence, "旧版 qa/final-evidence.json 缺少 media_probe/frame_review/asr_review 合同字段")

    final_review = root / "qa/final-review.json"
    if final_review.is_file():
        data = _safe_json(final_review)
        if not isinstance(data, dict) or any(k not in data for k in ("structural", "evidence", "video_sha256")):
            record(final_review, "旧版 qa/final-review.json 缺少 structural/evidence/video_sha256 绑定字段")

    # 3. Legacy delivery artifacts.
    for relative in _DEPRECATED_DELIVERY_FILES:
        record(root / relative, "旧版后期流程产物，已被当前分集 PCM/字幕管线替代")

    delivery_dir = root / "delivery"
    if delivery_dir.is_dir():
        for path in sorted(delivery_dir.rglob("*")):
            if path.is_file() and path.name.lower() in _EXCLUDED_IMAGE_NAMES:
                record(path, "交付合同明确排除 title.png / end.png")
        for path in sorted(delivery_dir.iterdir()):
            if path.is_file() and _LEGACY_DELIVERY_EPISODE_RE.match(path.name):
                record(path, "旧命名交付文件；当前合同要求 delivery/episodes/EPxxx.mp4 与 delivery/subtitles/EPxxx.srt")

        manifest_path = delivery_dir / "manifest.json"
        legacy_manifest = False
        if manifest_path.is_file():
            data = _safe_json(manifest_path)
            if not isinstance(data, dict) or not isinstance(data.get("project"), dict):
                legacy_manifest = True
                record(manifest_path, "旧版 delivery/manifest.json 缺少项目对象")
            else:
                manifest_count = (data["project"].get("episodes") or {}).get("count")
                files = data.get("files") if isinstance(data.get("files"), list) else []
                bad_files = any(not isinstance(item, dict) or "path" not in item for item in files)
                if _version_tuple(data.get("schema_version")) < (1, 2) or bad_files \
                        or (expected_count is not None and manifest_count != expected_count):
                    legacy_manifest = True
                    record(manifest_path, "旧版 delivery/manifest.json 版本、集数或文件字段与当前合同不符")
        if legacy_manifest and (delivery_dir / "checksums.sha256").is_file():
            record(delivery_dir / "checksums.sha256", "与旧版 delivery/manifest.json 配对的旧校验和文件")

        sheet_path = delivery_dir / "editing-sheet.json"
        if sheet_path.is_file():
            data = _safe_json(sheet_path)
            if not isinstance(data, dict) or _version_tuple(data.get("schema_version")) < (1, 2) \
                    or not isinstance(data.get("episodes"), list):
                record(sheet_path, "旧版 delivery/editing-sheet.json 缺少 schema_version 1.2 或分集时间轴")

    # 4. Legacy production layouts, unreceipted old lipsync clips, and orphaned .work dirs.
    for relative in _DEPRECATED_PRODUCTION_DIRS:
        candidate = root / relative
        if candidate.is_dir():
            record(candidate, "旧版临时/手工制作目录，不符合当前标准目录合同")

    videos_dir = root / "production/videos"
    if videos_dir.is_dir():
        for path in sorted(videos_dir.glob("*.mp4")):
            record(path, "旧版扁平视频文件；当前合同要求按集存放在 production/videos/EPxxx/")

    lipsync_dir = root / "production/lipsync"
    if lipsync_dir.is_dir():
        for path in sorted(lipsync_dir.glob("EP*/*.mp4")):
            if not path.with_suffix(".json").is_file():
                record(path, "旧版无回执口型视频（缺少配对 .json 指纹与清晰度测量回执）")

    for work_parent in (
        root / ".postprocess-work",
        root / "production/lipsync/.work",
        root / "production/videos/.work",
        root / "16-postprocess/lipsync/.work",
        root / "14-generation/videos/.work",
    ):
        if work_parent.is_dir():
            for child in sorted(work_parent.iterdir()):
                record(child, "中断任务遗留的临时工作目录")

    if is_staged_layout(root):
        staged_delivery = artifact_path(root, "delivery_media_dir")
        if staged_delivery.is_dir():
            for path in sorted(staged_delivery.rglob("*")):
                if path.is_file() and path.name.lower() in _EXCLUDED_IMAGE_NAMES:
                    record(path, "交付合同明确排除 title.png / end.png")
        staged_lipsync = root / "16-postprocess/lipsync"
        if staged_lipsync.is_dir():
            for path in sorted(staged_lipsync.glob("EP*/*.mp4")):
                if not path.with_suffix(".json").is_file():
                    record(path, "无配对 .json 回执的孤立口型视频")

    return [found[key] for key in sorted(found)]


def clean_legacy_artifacts(project: Path, apply: bool = False) -> Dict[str, Any]:
    """Scan (and optionally delete) legacy artifacts incompatible with the current contract."""
    root = project.resolve()
    items = scan_legacy_artifacts(root)
    deleted: List[Dict[str, Any]] = []
    if apply:
        for item in items:
            target = contained_path(root, root / item["path"])
            if not target.exists():
                continue
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            deleted.append(item)
    return {
        "project": str(root),
        "applied": bool(apply),
        "count": len(items),
        "deleted_count": len(deleted),
        "items": items,
    }
