"""Zero-dependency JianyingPro (剪映专业版) draft ZIP exporter for Stage 18.

Absorbed and adapted from huobao-drama's jianying-export.ts:
- Pure Python stdlib (`zipfile.ZIP_STORED` — H.264/AAC MP4s are already compressed,
  so Store mode avoids wasted CPU and produces an instant, standard ZIP archive).
- Emits real JianyingPro draft structure:
  - `<draft_folder>/draft_content.json` (version 360000, video + audio + subtitle tracks)
  - `<draft_folder>/draft_meta_info.json`
  - `<draft_folder>/Resources/...` (shot clips / episode video / SFX / reference plates)
  - `<draft_folder>/subtitles.srt`
  - `<draft_folder>/README-导入剪映说明.txt`
"""

from __future__ import annotations

import json
import re
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pipeline_io import read_json
from stage_layout import artifact_path, artifact_rel

DRAFT_PLACEHOLDER = "##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##"


def _upper_uuid() -> str:
    return str(uuid.uuid4()).upper()


def _sec_to_us(seconds: float, minimum_us: int = 100_000) -> int:
    return max(minimum_us, int(round(float(seconds or 0.0) * 1_000_000)))


def _safe_folder_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", str(name or "ShortDrama").strip()).strip("_")
    return cleaned[:64] or "ShortDrama"


def _parse_srt(srt_text: str) -> List[Dict[str, Any]]:
    """Parse standard SRT text into [{start, end, text}] cues."""
    cues: List[Dict[str, Any]] = []
    blocks = re.split(r"\r?\n\s*\r?\n", str(srt_text or "").strip())
    ts_re = re.compile(
        r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
    )
    for block in blocks:
        lines = [l.strip() for l in block.splitlines() if l.strip()]
        if len(lines) < 2:
            continue
        ts_idx = 1 if ts_re.search(lines[1]) else (0 if ts_re.search(lines[0]) else -1)
        if ts_idx < 0:
            continue
        m = ts_re.search(lines[ts_idx])
        if not m:
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = [int(x) for x in m.groups()]
        start = h1 * 3600 + m1 * 60 + s1 + ms1 / 1000.0
        end = h2 * 3600 + m2 * 60 + s2 + ms2 / 1000.0
        body = "\n".join(lines[ts_idx + 1:]).strip()
        if body and end > start:
            cues.append({"start": start, "end": end, "text": body})
    return cues


def _format_srt(cues: Sequence[Dict[str, Any]]) -> str:
    def _ts(sec: float) -> str:
        ms_total = max(0, int(round(float(sec) * 1000)))
        h = ms_total // 3_600_000
        m = (ms_total % 3_600_000) // 60_000
        s = (ms_total % 60_000) // 1000
        ms = ms_total % 1000
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    blocks = []
    for idx, cue in enumerate(cues, 1):
        blocks.append(f"{idx}\n{_ts(cue['start'])} --> {_ts(cue['end'])}\n{cue['text']}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def _collect_clip_sources(
    project: Path,
    episode_id: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    """Collect video clips, audio overlays, subtitle cues, and canvas settings from project."""
    root = Path(project).resolve()
    meta = read_json(root / "project.json", {})
    fmt = meta.get("format") if isinstance(meta.get("format"), dict) else {}
    canvas = {
        "width": int(fmt.get("width") or 768),
        "height": int(fmt.get("height") or 1344),
        "fps": float(fmt.get("fps") or 24.0),
        "ratio": str(fmt.get("aspect_ratio") or "9:16"),
        "title": str(meta.get("title") or meta.get("project_id") or root.name),
    }

    sheet = read_json(artifact_path(root, "editing_sheet"), {})
    clips: List[Dict[str, Any]] = []
    audios: List[Dict[str, Any]] = []
    cues: List[Dict[str, Any]] = []

    # 1. Prefer shot-level clips from editing-sheet.json for genuine NLE fine-editing
    sheet_shots = sheet.get("shots") if isinstance(sheet, dict) else []
    if isinstance(sheet_shots, list) and sheet_shots:
        filtered = [
            s for s in sheet_shots
            if isinstance(s, dict) and (not episode_id or str(s.get("episode_id")) == episode_id)
        ]
        # Prefer per-shot rendered intermediates if present, else fall back to source mp4
        intermediates_root = artifact_path(root, "post_intermediates")
        for idx, sh in enumerate(filtered, 1):
            ep = str(sh.get("episode_id") or "EP001")
            sid = str(sh.get("shot_id") or f"S{idx:03d}")
            dur = float(sh.get("duration") or 4.0)
            start_sec = float(sh.get("start_seconds") or 0.0)
            cand_clip = intermediates_root / "clips" / ep / f"{sid}.mp4"
            src_rel = str(sh.get("source") or "")
            src_path = cand_clip if cand_clip.is_file() else (root / src_rel if src_rel else None)
            if src_path and src_path.is_file():
                clips.append({
                    "name": f"{ep}_{sid}",
                    "path": src_path,
                    "duration": dur,
                    "has_audio": True,
                })
            # Dialogue aligned WAV as separate editable audio track if available
            da_rel = sh.get("dialogue_audio")
            if isinstance(da_rel, str) and da_rel and (root / da_rel).is_file():
                audios.append({
                    "name": f"{ep}_{sid}_dialogue",
                    "path": root / da_rel,
                    "start": start_sec,
                    "duration": dur,
                    "volume": 1.0,
                })
            for cue in sh.get("subtitles") or []:
                if isinstance(cue, dict) and str(cue.get("text") or "").strip():
                    c_start = start_sec + float(cue.get("start") or 0.0)
                    c_end = start_sec + float(cue.get("end") or dur)
                    if c_end > c_start:
                        cues.append({"start": c_start, "end": c_end, "text": str(cue["text"]).strip()})

    # 2. Fall back to episode/final delivered MP4 + SRT when shot clips aren't on disk
    if not clips:
        delivery_dir = artifact_path(root, "delivery_media_dir")
        if episode_id:
            ep_mp4 = delivery_dir / "episodes" / f"{episode_id}.mp4"
            ep_srt = delivery_dir / "subtitles" / f"{episode_id}.srt"
            if ep_mp4.is_file():
                dur = 0.0
                for row in (sheet.get("episodes") or []):
                    if isinstance(row, dict) and row.get("episode_id") == episode_id:
                        dur = float(row.get("duration") or 0.0)
                clips.append({"name": episode_id, "path": ep_mp4, "duration": dur or 5.0, "has_audio": True})
            if ep_srt.is_file() and not cues:
                cues = _parse_srt(ep_srt.read_text(encoding="utf-8", errors="replace"))
        if not clips:
            final_mp4 = artifact_path(root, "final_video")
            if final_mp4.is_file():
                total_dur = sum(float(r.get("duration") or 0.0) for r in (sheet.get("episodes") or []) if isinstance(r, dict))
                clips.append({"name": "final", "path": final_mp4, "duration": total_dur or 5.0, "has_audio": True})
            final_srt = artifact_path(root, "final_srt")
            if final_srt.is_file() and not cues:
                cues = _parse_srt(final_srt.read_text(encoding="utf-8", errors="replace"))

    # 3. Also pull SFX WAVs if present
    sfx_manifest = read_json(artifact_path(root, "sfx_manifest"), {})
    for item in (sfx_manifest.get("items") or []):
        if not isinstance(item, dict):
            continue
        if episode_id and str(item.get("episode_id") or "") != episode_id:
            continue
        rel = str(item.get("path") or "")
        p = root / rel if rel else None
        if p and p.is_file():
            audios.append({
                "name": str(item.get("sfx_id") or p.stem),
                "path": p,
                "start": float(item.get("start_seconds") or 0.0),
                "duration": float(item.get("duration") or 2.0),
                "volume": 0.75,
            })

    return clips, audios, cues, canvas


def export_jianying_draft(
    project: Path,
    out_zip: Optional[Path] = None,
    *,
    episode_id: Optional[str] = None,
    include_refs: bool = True,
) -> Dict[str, Any]:
    """Export a zero-dependency JianyingPro draft ZIP for the project (or one episode)."""
    root = Path(project).resolve()
    clips, audios, cues, canvas = _collect_clip_sources(root, episode_id=episode_id)
    if not clips:
        raise FileNotFoundError(f"项目 {root} 中没有可用于导出剪映草稿的视频文件（请先完成阶段 16）")

    suffix = f"_{episode_id}" if episode_id else "_FULL"
    draft_folder = _safe_folder_name(f"{canvas['title']}{suffix}")
    if out_zip is None:
        draft_dir = artifact_path(root, "jianying_draft_dir")
        draft_dir.mkdir(parents=True, exist_ok=True)
        out_path = draft_dir / f"{draft_folder}_jianying_draft.zip"
    else:
        out_path = Path(out_zip).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)

    draft_id = _upper_uuid()
    video_materials: List[Dict[str, Any]] = []
    video_segments: List[Dict[str, Any]] = []
    audio_materials: List[Dict[str, Any]] = []
    audio_segments: List[Dict[str, Any]] = []
    text_materials: List[Dict[str, Any]] = []
    text_segments: List[Dict[str, Any]] = []
    file_entries: List[Tuple[str, Path]] = []

    timeline_us = 0
    for idx, clip in enumerate(clips, 1):
        src: Path = clip["path"]
        ext = src.suffix or ".mp4"
        res_rel = f"Resources/shot_{idx:03d}_{_safe_folder_name(clip['name'])}{ext}"
        file_entries.append((f"{draft_folder}/{res_rel}", src))
        mat_id = _upper_uuid()
        dur_us = _sec_to_us(clip["duration"])
        video_materials.append({
            "id": mat_id,
            "type": "video",
            "path": f"{DRAFT_PLACEHOLDER}/{res_rel}",
            "material_name": clip["name"],
            "width": canvas["width"],
            "height": canvas["height"],
            "duration": dur_us,
            "has_audio": bool(clip.get("has_audio", True)),
        })
        video_segments.append({
            "id": _upper_uuid(),
            "material_id": mat_id,
            "visible": True,
            "volume": 1.0,
            "source_timerange": {"start": 0, "duration": dur_us},
            "target_timerange": {"start": timeline_us, "duration": dur_us},
        })
        timeline_us += dur_us

    # Optional independent audio track (dialogue WAVs + SFX)
    for idx, aud in enumerate(audios, 1):
        src = aud["path"]
        ext = src.suffix or ".wav"
        res_rel = f"Resources/audio_{idx:03d}_{_safe_folder_name(aud['name'])}{ext}"
        file_entries.append((f"{draft_folder}/{res_rel}", src))
        mat_id = _upper_uuid()
        start_us = max(0, int(round(float(aud.get("start") or 0.0) * 1_000_000)))
        dur_us = _sec_to_us(aud.get("duration") or 1.0)
        audio_materials.append({
            "id": mat_id,
            "type": "extract_music",
            "path": f"{DRAFT_PLACEHOLDER}/{res_rel}",
            "name": aud["name"],
            "duration": dur_us,
        })
        audio_segments.append({
            "id": _upper_uuid(),
            "material_id": mat_id,
            "visible": True,
            "volume": float(aud.get("volume", 1.0)),
            "source_timerange": {"start": 0, "duration": dur_us},
            "target_timerange": {"start": start_us, "duration": dur_us},
        })

    # Subtitle text track
    for cue in cues:
        text_str = str(cue.get("text") or "").strip()
        if not text_str:
            continue
        mat_id = _upper_uuid()
        start_us = max(0, int(round(float(cue["start"]) * 1_000_000)))
        dur_us = _sec_to_us(float(cue["end"]) - float(cue["start"]), minimum_us=200_000)
        text_materials.append({
            "id": mat_id,
            "type": "subtitle",
            "content": json.dumps({
                "text": text_str,
                "styles": [{
                    "fill": {"content": {"solid": {"color": [1, 1, 1]}}},
                    "size": 8,
                    "strokes": [{"content": {"solid": {"color": [0, 0, 0]}}, "width": 0.08}],
                    "range": [0, len(text_str)],
                }],
            }, ensure_ascii=False),
        })
        text_segments.append({
            "id": _upper_uuid(),
            "material_id": mat_id,
            "visible": True,
            "target_timerange": {"start": start_us, "duration": dur_us},
            "clip": {"transform": {"x": 0, "y": -0.78}},
        })

    # Optionally bundle accepted character/scene reference plates for NLE color/continuity ref
    ref_count = 0
    if include_refs:
        asset_manifest = read_json(artifact_path(root, "asset_manifest"), {})
        for asset in (asset_manifest.get("assets") or [])[:24]:
            if not isinstance(asset, dict):
                continue
            rel = str(asset.get("path") or "")
            p = root / rel if rel else None
            if p and p.is_file() and p.name.lower() not in {"title.png", "end.png"}:
                file_entries.append((f"{draft_folder}/Resources/refs/{p.name}", p))
                ref_count += 1

    tracks: List[Dict[str, Any]] = [
        {"id": _upper_uuid(), "type": "video", "attribute": 0, "flag": 0, "segments": video_segments}
    ]
    if audio_segments:
        tracks.append({"id": _upper_uuid(), "type": "audio", "attribute": 0, "flag": 0, "segments": audio_segments})
    if text_segments:
        tracks.append({"id": _upper_uuid(), "type": "text", "attribute": 0, "flag": 0, "segments": text_segments})

    draft_content = {
        "id": draft_id,
        "version": 360000,
        "fps": float(canvas["fps"]),
        "duration": timeline_us,
        "canvas_config": {
            "width": canvas["width"],
            "height": canvas["height"],
            "ratio": canvas["ratio"],
        },
        "materials": {
            "videos": video_materials,
            "texts": text_materials,
            "audios": audio_materials,
            "stickers": [],
        },
        "tracks": tracks,
    }

    now_us = int(time.time() * 1_000_000)
    draft_meta_info = {
        "draft_id": draft_id,
        "draft_name": draft_folder,
        "draft_fold_path": "",
        "tm_draft_create": now_us,
        "tm_draft_modified": now_us,
        "tm_duration": timeline_us,
        "draft_materials": [{"type": 0, "value": []}],
    }

    readme = "\n".join([
        f"【{draft_folder} — 剪映专业版草稿导入说明（Short-Drama Forge 导出）】",
        "",
        f"1. 解压本压缩包，得到草稿文件夹：{draft_folder}",
        "2. 将整个文件夹复制到剪映专业版的本地草稿目录：",
        "   - Windows: C:\\Users\\<用户名>\\AppData\\Local\\JianyingPro\\User Data\\Projects\\com.lveditor.draft\\",
        "   - macOS:   ~/Movies/JianyingPro/User Data/Projects/com.lveditor.draft/",
        "3. 重启或刷新剪映专业版首页，即可直接打开本草稿；视频轨、独立配音/音效轨、台词字幕轨均已按时间轴自动对齐。",
        "4. 如需手动导入字幕，包内同步附带标准 subtitles.srt；Resources/refs/ 内附角色/场景定妆参考图供调色核对。",
        "",
    ])

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(f"{draft_folder}/draft_content.json", json.dumps(draft_content, ensure_ascii=False, indent=2))
        zf.writestr(f"{draft_folder}/draft_meta_info.json", json.dumps(draft_meta_info, ensure_ascii=False, indent=2))
        if cues:
            zf.writestr(f"{draft_folder}/subtitles.srt", _format_srt(cues))
        zf.writestr(f"{draft_folder}/README-导入剪映说明.txt", readme)
        seen_names = set()
        for arcname, src in file_entries:
            if arcname in seen_names:
                continue
            seen_names.add(arcname)
            zf.write(src, arcname=arcname)

    return {
        "status": "exported",
        "draft_id": draft_id,
        "draft_folder": draft_folder,
        "zip_path": str(out_path),
        "video_clips": len(video_segments),
        "audio_clips": len(audio_segments),
        "subtitle_cues": len(text_segments),
        "reference_images": ref_count,
        "duration_seconds": round(timeline_us / 1_000_000.0, 3),
    }
