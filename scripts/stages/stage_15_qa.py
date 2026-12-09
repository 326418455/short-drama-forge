"""Stage 15: review generated shots and prepare failure recovery."""

from __future__ import annotations

import os
from pathlib import Path
from configuration import tool_path
from stage_layout import artifact_path, artifact_rel, glob_shows


def run(app, project):
    StageBlocked = app.StageBlocked
    write_json = app.write_json
    read_json = app.read_json

    ffprobe = app.command_path("ffprobe", tool_path("FFPROBE_BIN"))
    ffmpeg = app.command_path("ffmpeg", tool_path("FFMPEG_BIN"))
    if not ffprobe:
        raise StageBlocked("ffprobe 未配置", "设置 FFPROBE_BIN 或将 ffprobe 加入 PATH。")
    output_dir = app.h3_output_dir()
    records = app.materialize_batch_videos(project, output_dir)
    known = {record["path"].resolve() for record in records}
    videos_dir = artifact_path(project, "videos_dir")
    for path in (sorted(videos_dir.rglob("*.mp4")) if videos_dir.is_dir() else []):
        if path.is_file() and path.resolve() not in known:
            episode_id = path.parent.name if path.parent.name.startswith("EP") else None
            records.append({"path": path, "episode_id": episode_id, "shot_id": path.stem})
            known.add(path.resolve())
    if not records:
        raise StageBlocked("没有可质检的视频文件", "先完成阶段 14 或检查 H3 输出目录映射。")
    shows = [read_json(path, {}) for path in glob_shows(project, production=True)]
    by_shot, aliases = {}, {}
    for show in shows:
        episode = str(show.get("episode_id") or "")
        for shot in show.get("shots", []):
            if not isinstance(shot, dict):
                continue
            shot_id = str(shot.get("shot_id", ""))
            shot = dict(shot, episode_id=episode)
            by_shot[(episode, shot_id)] = (shot, show)
            aliases.setdefault(shot_id, []).append((shot, show))
    for shot_id, candidates in aliases.items():
        if len(candidates) == 1:
            by_shot[(None, shot_id)] = candidates[0]
    mapping = app.shot_map(project)
    policy = str(read_json(artifact_path(project, "smoke_receipt"), {}).get("audio_policy", "native"))
    results = []
    outputs = []
    failures = []
    for record in records:
        video = record["path"]
        shot_id = str(record.get("shot_id") or video.stem)
        expected = by_shot.get((record.get("episode_id"), shot_id)) or by_shot.get((None, shot_id))
        if expected is None:
            expected = mapping.get(video.parent.name + "-" + video.stem)
            if expected is None and len(aliases.get(shot_id, [])) <= 1:
                expected = mapping.get(video.stem) or mapping.get(video.stem.lower())
        if not expected:
            result = {"path": str(video.relative_to(project)), "status": "FAIL",
                      "errors": ["unmatched_shot_card"], "audio_policy": policy,
                      "checked_at": app.utc_now()}
        else:
            shot, show = expected
            result = app.media_shot_review(project, video, shot, policy)
            result["episode_id"] = show.get("episode_id")
            result["shot_id"] = shot.get("shot_id")
            result["source"] = record.get("source")
            # Run bundled h3lite-main h3_grid_check.py (128px grid) + action near-static MAD QA
            probe_info = result.get("probe") if isinstance(result.get("probe"), dict) else {}
            if ffmpeg and probe_info.get("media_ok", False):
                import grid_and_motion_qa
                label_gm = "%s-%s" % (result.get("episode_id") or video.parent.name,
                                      result.get("shot_id") or video.stem)
                is_action = str(shot.get("shot_category") or "").lower() == "action_combat"
                dur_sec = float(probe_info.get("duration") or shot.get("duration") or 5.0)
                gm_work = artifact_path(project, "qa_frames_dir", label=label_gm) / "grid_motion"
                gm = grid_and_motion_qa.run_video_grid_and_motion_qa(
                    video, ffmpeg, gm_work,
                    duration_seconds=dur_sec, is_action=is_action, ffprobe_bin=ffprobe,
                )
                gm_rel = artifact_rel(project, "grid_motion_qa", label=label_gm)
                write_json(project / gm_rel, gm)
                outputs.append(gm_rel)
                result["grid_motion_qa"] = gm
                if gm.get("warnings"):
                    result.setdefault("warnings", []).extend(gm["warnings"])
                motion_st = (gm.get("motion_check") or {}).get("status")
                if is_action and motion_st == "slow_motion_suspected":
                    result.setdefault("errors", []).append("action_slow_motion_suspected")
                    result["status"] = "FAIL"
                elif gm.get("status") == "WARN" and result.get("status") == "PASS":
                    result["status"] = "PASS_WITH_NOTES"

                # Automated visual defect gate: burned-in garbled AI subtitles & gray studio backdrop leak
                import video_visual_qa
                vqa_frames = video_visual_qa.sample_extra_frames_for_qa(
                    video, ffmpeg,
                    artifact_path(project, "qa_frames_dir", label=label_gm) / "visual_qa",
                    duration_seconds=dur_sec, count=5,
                )
                if not vqa_frames:
                    frames_dict = (result.get("frames") or {}).get("frames") or {}
                    vqa_frames = [Path(p) for p in frames_dict.values() if p and Path(p).is_file()]
                expect_real = bool(shot.get("scene_id"))
                vqa = video_visual_qa.run_shot_visual_qa(
                    vqa_frames,
                    expect_real_scene=expect_real,
                    block_on_subtitles=True,
                    block_on_gray_backdrop=True,
                )
                vqa_rel = artifact_rel(project, "qa_visual", label=label_gm)
                write_json(project / vqa_rel, vqa)
                outputs.append(vqa_rel)
                result["visual_qa"] = vqa
                if vqa.get("warnings"):
                    result.setdefault("warnings", []).extend(vqa["warnings"])
                if vqa.get("status") == "FAIL":
                    result.setdefault("errors", []).extend(vqa.get("errors") or ["visual_defect_detected"])
                    result["status"] = "FAIL"
        results.append(result)
        if result["status"] == "FAIL":
            failures.append(result)
        label = "%s-%s" % (result.get("episode_id") or video.parent.name,
                           result.get("shot_id") or video.stem)
        shot_qa_rel = artifact_rel(project, "qa_shot", label=label)
        write_json(project / shot_qa_rel, result)
        outputs.append(shot_qa_rel)
        if result.get("padding_receipt"):
            outputs.append(artifact_rel(project, "qa_padding", label=label))
    recovery_rel = artifact_rel(project, "recovery_log")
    recovery_path = project / recovery_rel
    recovery_path.parent.mkdir(parents=True, exist_ok=True)
    recovery_path.touch()
    for failure in failures:
        app.media_evidence.append_recovery(project, {
            "stage": 15, "kind": "shot_rejected", "path": failure.get("path"),
            "errors": failure.get("errors", []),
            "next_variable": "只改提示词、参考图、路线或参数中的一项，重跑单镜",
        })
    if failures:
        raise StageBlocked("镜头 QA 未通过：" + "; ".join(
            (item.get("path", "") + " " + "; ".join(item.get("errors", [])[:3]))
            for item in failures[:6]),
            "按镜头 QA 与 recovery-log 单变量重跑失败镜头；ASR 不足时改走 post_dub。")
    accepted_pairs = []
    for item in results:
        entry = by_shot.get((item.get("episode_id"), str(item.get("shot_id") or ""))) \
            or by_shot.get((None, str(item.get("shot_id") or "")))
        if entry:
            accepted_pairs.append((entry[0], project / str(item.get("path"))))
    accepted_pairs.sort(key=lambda pair: app._edit_sort_key(pair[0]))
    app._cut_evidence_review(project, accepted_pairs, block=False)
    cuts_dir = artifact_path(project, "qa_cuts_dir")
    cut_outputs = [path.relative_to(project).as_posix()
                   for path in (sorted(cuts_dir.rglob("*.json")) if cuts_dir.is_dir() else [])]
    # Run cross-shot voice F0 + spectral centroid audit via h3_voice_audit.py on dialogue shots
    extra_outputs = []
    voice_entries = []
    for shot, vpath in accepted_pairs:
        dlines = [d for d in (shot.get("dialogue") or []) if isinstance(d, dict) and d.get("text")]
        if dlines and vpath.is_file():
            speaker = str(dlines[0].get("speaker") or dlines[0].get("character") or "").strip()
            if speaker:
                voice_entries.append({
                    "character": speaker,
                    "wav_path": str(vpath),
                    "scene_id": str(shot.get("scene_id") or "GLOBAL"),
                    "line_id": str(dlines[0].get("line_id") or shot.get("shot_id") or ""),
                    "duration": float(shot.get("duration") or 5.0),
                })
    if voice_entries:
        import voice_f0_audit
        from configuration import voice_f0_settings
        f0_cfg = voice_f0_settings()
        f0_report = voice_f0_audit.audit_voice_consistency(
            voice_entries,
            max_same_char_semitones=float(f0_cfg.get("max_same_char_semitones", 2.0)),
            min_distinct_char_semitones=float(f0_cfg.get("min_distinct_char_semitones", 3.0)),
            min_distinct_hz=float(f0_cfg.get("min_distinct_hz", 25.0)),
            ffmpeg_bin=ffmpeg,
        )
        f0_rel = artifact_rel(project, "qa_voice_f0_audit")
        write_json(project / f0_rel, f0_report)
        extra_outputs.append(f0_rel)
    return [recovery_rel] + outputs + cut_outputs + extra_outputs
