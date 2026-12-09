"""Build episodes, captions and the full program on one frame/sample clock."""

from __future__ import annotations

import json
import math
import re
import shutil
from collections import OrderedDict
from pathlib import Path

from artifact_versions import prune_backups, publish_bundle, version_id
from audio_timeline import audio_duration, concatenate_pcm, effective_dialogue_lead, render_clip_audio
from compliance_scanner import scan_srt_text
from configuration import compliance_settings, postprocess_settings, tool_path
from pipeline_io import StageBlocked, atomic_write_text, read_json, write_json
from stage_layout import artifact_path, artifact_rel, glob_shows, production_episodes
from subtitles import line_cues, shift_cues, write_ass, write_srt


def _id(value, label: str, episode: bool = False) -> str:
    text = str(value or "")
    pattern = r"EP\d{3,}" if episode else r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}"
    if not re.fullmatch(pattern, text):
        raise StageBlocked(label + " 不合法", "使用不含路径分隔符的集号和镜头编号。")
    return text


def collect_shots(app, project: Path):
    """A missing/rejected shot blocks the entire requested delivery."""
    project_data = read_json(project / "project.json", {})
    episode_settings = project_data.get("episodes", {})
    shows = OrderedDict()
    for path in glob_shows(project, production=True):
        show = read_json(path, {})
        episode = _id(show.get("episode_id") or path.parent.name, "episode_id", True)
        if episode != path.parent.name or episode in shows:
            raise StageBlocked("分集路径与 episode_id 不一致", "修正 show.json 所属集号。")
        shows[episode] = show
    selected = production_episodes(project) or episode_settings.get("selected")
    if not selected:
        count = episode_settings.get("count")
        selected = ["EP%03d" % n for n in range(1, int(count) + 1)] if count else list(shows)
    selected = [_id(episode, "selected episode", True) for episode in selected]
    if not selected or len(set(selected)) != len(selected):
        raise StageBlocked("没有唯一的待制作集号", "完成分集和分镜后再运行后期。")
    qa_by_key = {}
    qa_shots_dir = artifact_path(project, "qa_shots_dir")
    for path in (sorted(qa_shots_dir.rglob("*.json")) if qa_shots_dir.is_dir() else []):
        qa = read_json(path, {})
        if not isinstance(qa, dict) or not qa.get("episode_id") or not qa.get("shot_id"):
            continue
        key = (str(qa["episode_id"]), str(qa["shot_id"]))
        if key in qa_by_key and qa_by_key[key] != qa:
            raise StageBlocked("重复且冲突的镜头 QA：" + "/".join(key), "清理旧版 QA 并重新质检该镜头。")
        qa_by_key[key] = qa
    accepted, errors = [], []
    for episode in selected:
        show = shows.get(episode)
        if not show or not isinstance(show.get("shots"), list) or not show["shots"]:
            errors.append(episode + ": 缺少当前合同的 show.shots")
            continue
        seen = set()
        for value in show["shots"]:
            if not isinstance(value, dict):
                errors.append(episode + ": 镜头卡不是对象")
                continue
            shot = dict(value, episode_id=episode)
            shot_id = _id(shot.get("shot_id"), "shot_id")
            key = episode + "/" + shot_id
            if shot_id in seen:
                errors.append(key + ": 本集镜头编号重复")
                continue
            seen.add(shot_id)
            qa = qa_by_key.get((episode, shot_id), {})
            if qa.get("status") not in ("PASS", "PASS_WITH_NOTES") or not qa.get("path"):
                errors.append(key + ": 镜头 QA 未通过或缺少源文件路径")
                continue
            source = app.project_asset_path(project, qa["path"], "QA 视频")
            if not source.is_file():
                errors.append(key + ": 源视频不存在")
                continue
            probe = qa.get("probe") if isinstance(qa.get("probe"), dict) else {}
            expected_hash = qa.get("video_sha256") or probe.get("video_sha256")
            if expected_hash and expected_hash != app.sha256_file(source):
                errors.append(key + ": QA 对应旧版本视频，需重新质检")
                continue
            accepted.append((shot, source))
    if errors:
        raise StageBlocked("分集素材不完整：" + "; ".join(errors[:12]), "补齐所有选中集的每个镜头，保留当前成片。")
    order = {episode: index for index, episode in enumerate(selected)}
    accepted.sort(key=lambda pair: (order[pair[0]["episode_id"]], app._edit_sort_key(pair[0])))
    return project_data, selected, accepted


def _run(app, argv, message, timeout=3600):
    code, stdout, stderr = app.run_command(argv, timeout=timeout)
    if code != 0:
        raise StageBlocked(message + "：" + (stderr or stdout)[-1000:], "检查该步骤输入后重跑，当前交付保留。")


def _filter_filename(path: Path) -> str:
    return path.resolve().as_posix().replace(":", "\\:").replace("'", "'\\''")


def _clip_video(app, ffmpeg, source, output, trim, fps, ass_path, settings):
    output.parent.mkdir(parents=True, exist_ok=True)
    count = trim["out_frame"] - trim["in_frame"]
    filters = ["trim=start_frame=%d:end_frame=%d" % (trim["in_frame"], trim["out_frame"]),
               "setpts=N/(%.9f*TB)" % fps, "setsar=1"]
    if settings.get("burn_subtitles", True) and ass_path is not None:
        filters.append("ass=filename='%s'" % _filter_filename(ass_path))
    _run(app, [ffmpeg, "-y", "-v", "error", "-i", str(source), "-map", "0:v:0", "-an",
               "-vf", ",".join(filters), "-frames:v", str(count), "-r", str(fps),
               "-fps_mode", "cfr", "-c:v", "libx264", "-crf", str(settings.get("video_crf", 18)),
               "-preset", str(settings.get("video_preset", "medium")), "-pix_fmt", "yuv420p",
               "-video_track_timescale", "90000", str(output)], "镜头裁剪或字幕烧录失败")


def _concat_video(app, ffmpeg, videos, output):
    listing = output.with_suffix(".concat.txt")
    atomic_write_text(listing, "".join("file '%s'\n" % path.resolve().as_posix().replace("'", "'\\''")
                                     for path in videos))
    _run(app, [ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
               "-map", "0:v:0", "-an", "-c:v", "copy", str(output)], "分集视频拼接失败")


def _mix_pcm(app, project, ffmpeg, program, target, items, seconds, rate):
    if not items:
        return program
    command = [ffmpeg, "-y", "-v", "error", "-i", str(program)]
    filters, labels = [], ["[0:a]"]
    for index, item in enumerate(items, 1):
        source = app.project_asset_path(project, item.get("path"), "音效")
        start = float(item.get("start_seconds", 0))
        gain = float(item.get("gain_db", -6))
        if not source.is_file() or not math.isfinite(start) or start < 0 or start >= seconds \
                or not math.isfinite(gain):
            raise StageBlocked("音效路径或分集时间无效：" + str(item.get("sfx_id")), "修正分集音效计划。")
        command += ["-i", str(source)]
        chain = "aresample=%d" % rate
        if item.get("loop"):
            loop_frames = max(1, int(round(float(item.get("duration", 0)) * rate)))
            chain += ",aloop=loop=-1:size=%d" % loop_frames
        filters.append("[%d:a]%s,volume=%.3fdB,adelay=%dS:all=1[s%d]" % (
            index, chain, gain, int(round(start * rate)), index))
        labels.append("[s%d]" % index)
    # Avoid alimiter (verified to crush transients); preserve clean headroom
    # and leave final loudness targeting to the single end-of-chain two-pass loudnorm.
    filters.append("".join(labels) + "amix=inputs=%d:duration=first:dropout_transition=0:normalize=0," % len(labels)
                   + "apad,atrim=end_sample=%d[a]" % int(round(seconds * rate)))
    _run(app, command + ["-filter_complex", ";".join(filters), "-map", "[a]", "-ar", str(rate),
                        "-ac", "2", "-c:a", "pcm_s16le", str(target)], "分集音效混音失败")
    return target


def _parse_loudnorm_json(stderr_text: str) -> dict:
    """Extract the JSON stats block emitted by ffmpeg loudnorm=print_format=json."""
    matches = list(re.finditer(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr_text or "", flags=re.DOTALL))
    if not matches:
        return {}
    try:
        return json.loads(matches[-1].group(0))
    except json.JSONDecodeError:
        return {}


def _safe_float(val) -> float | None:
    try:
        num = float(val)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def measure_loudness(app, ffmpeg: str, media: Path, settings: dict) -> dict:
    """Measure integrated LUFS, true peak (dBTP) and LRA on an encoded media file."""
    target_i = float(settings.get("audio_lufs", -16))
    target_tp = float(settings.get("audio_true_peak_dbtp", -1.5))
    target_lra = float(settings.get("audio_lra", 11.0))
    code, stdout, stderr = app.run_command(
        [ffmpeg, "-hide_banner", "-i", str(media),
         "-af", f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json",
         "-f", "null", "-"],
        timeout=300,
    )
    raw = _parse_loudnorm_json(stderr or stdout)
    return {
        "method": "two_pass_loudnorm",
        "target_lufs": target_i,
        "target_true_peak_dbtp": target_tp,
        "target_lra": target_lra,
        "integrated_lufs": _safe_float(raw.get("input_i")),
        "true_peak_dbtp": _safe_float(raw.get("input_tp")),
        "lra": _safe_float(raw.get("input_lra")),
        "input_thresh": _safe_float(raw.get("input_thresh")),
        "target_offset": _safe_float(raw.get("target_offset")),
        "measure_returncode": code,
    }


def _mux(app, ffmpeg, video, audio, output, seconds, settings, normalize):
    rate = int(settings.get("audio_sample_rate", 48000))
    end_samples = int(round(seconds * rate))
    tail_filt = "aresample=%d,apad,atrim=end_sample=%d" % (rate, end_samples)
    filt = tail_filt
    if normalize:
        target_i = float(settings.get("audio_lufs", -16))
        target_tp = float(settings.get("audio_true_peak_dbtp", -1.5))
        target_lra = float(settings.get("audio_lra", 11.0))
        # Pass 1: measure source PCM loudness
        measured = measure_loudness(app, ffmpeg, Path(audio), settings)
        in_i = measured.get("integrated_lufs")
        in_tp = measured.get("true_peak_dbtp")
        in_lra = measured.get("lra")
        in_th = measured.get("input_thresh")
        offset = measured.get("target_offset")
        if (in_i is not None and in_i > -60.0 and in_tp is not None
                and in_lra is not None and in_th is not None):
            # Pass 2: linear two-pass loudnorm; reserve small TP headroom for AAC overshoot
            encode_tp = min(target_tp, -1.5)
            filt = (
                f"loudnorm=I={target_i}:TP={encode_tp}:LRA={target_lra}"
                f":measured_I={in_i}:measured_TP={in_tp}:measured_LRA={in_lra}"
                f":measured_thresh={in_th}:offset={offset if offset is not None else 0.0}"
                f":linear=true,{tail_filt}"
            )
        else:
            filt = f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra},{tail_filt}"
    output.parent.mkdir(parents=True, exist_ok=True)
    _run(app, [ffmpeg, "-y", "-v", "error", "-i", str(video), "-i", str(audio),
               "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-af", filt,
               "-c:a", "aac", "-b:a", str(settings.get("audio_bitrate", "192k")), "-ar", str(rate),
               "-t", "%.9f" % seconds, "-movflags", "+faststart", str(output)], "成片音视频合成失败")


def _verify(app, project, video, expected_text, policy, evidence_root, frames, fps,
            ffmpeg=None, settings=None, check_loudness=False):
    evidence = app.final_video_evidence(project, video, expected_text, policy, evidence_root=evidence_root)
    probe = evidence.get("media_probe", {}).get("probe", {})
    if probe.get("actual_frames") != frames or abs(float(probe.get("fps", 0)) - fps) > 0.01:
        evidence["status"] = "FAIL"
        evidence["timeline_error"] = "成片帧数或帧率与剪辑时间轴不一致"
    streams = [stream for stream in probe.get("probe", {}).get("streams", []) if stream.get("codec_type") == "audio"]
    audio_tolerance = max(1.0 / fps, 0.05)
    if len(streams) != 1 or abs(float(streams[0].get("duration", 0)) - frames / fps) > audio_tolerance:
        evidence["status"] = "FAIL"
        evidence["timeline_error"] = "成片对白音轨与视频时长不一致"
    if ffmpeg and settings is not None:
        loud = measure_loudness(app, ffmpeg, Path(video), settings)
        evidence["loudness"] = loud
        if check_loudness:
            in_i = loud.get("integrated_lufs")
            in_tp = loud.get("true_peak_dbtp")
            target_i = float(settings.get("audio_lufs", -16))
            tol = float(settings.get("audio_lufs_tolerance_db", 0.7))
            max_tp = float(settings.get("audio_max_true_peak_dbtp", -1.0))
            # Only enforce loudness delta on non-silent mixes (> -60 LUFS)
            if in_i is not None and in_i > -60.0:
                if abs(in_i - target_i) > tol:
                    evidence["status"] = "FAIL"
                    evidence["loudness_error"] = (
                        f"实测综合响度 {in_i:.2f} LUFS 超出目标 {target_i:.1f}±{tol:.1f} LUFS"
                    )
                if in_tp is not None and in_tp > max_tp:
                    evidence["status"] = "FAIL"
                    evidence["loudness_error"] = (
                        f"实测真峰值 {in_tp:.2f} dBTP 超过上限 {max_tp:.1f} dBTP"
                    )
    write_json(evidence_root / "evidence.json", evidence)
    if evidence.get("status") != "PASS":
        reason = evidence.get("timeline_error") or evidence.get("loudness_error") \
            or evidence.get("asr_review", {}).get("error") or "对白 ASR 低于 0.88 或媒体不可读"
        raise StageBlocked("成片检查未通过：" + video.name + " " + str(reason), "查看后期证据并修复，当前交付保留。")
    return evidence


def plan_only_check(app, project: Path) -> dict:
    """Paper-only Stage 16 pre-check before video files exist (--plan-only)."""
    project = Path(project).resolve()
    findings: list = []
    warnings: list = []
    shows = glob_shows(project, production=True)
    if not shows:
        findings.append("缺少分镜合同 show.json，无法执行纸面剪辑预检")
    total_shots = 0
    for sp in shows:
        show = read_json(sp, {})
        ep = str(show.get("episode_id") or sp.parent.name)
        shots = show.get("shots") or []
        seen = set()
        for s in shots:
            if not isinstance(s, dict):
                findings.append(f"{ep}: 存在非对象镜头卡")
                continue
            total_shots += 1
            sid = str(s.get("shot_id") or "")
            if not sid or sid in seen:
                findings.append(f"{ep}: 镜头编号缺失或重复 ({sid})")
            seen.add(sid)
            dur = float(s.get("duration") or 0.0)
            if dur < 3.0 or dur > 15.0:
                findings.append(f"{ep}/{sid}: 镜长 {dur}s 超出 H3 合法区间 [3, 15]")
            edit = s.get("edit")
            if isinstance(edit, dict):
                for edge in ("cut_in", "cut_out"):
                    block = edit.get(edge)
                    if isinstance(block, dict) and int(block.get("handle_frames", 6)) < 6:
                        findings.append(f"{ep}/{sid}: {edge}.handle_frames < 6")
            video_rel = artifact_rel(project, "video_shot", ep=ep, shot_id=sid)
            if not (project / video_rel).is_file():
                warnings.append(f"{ep}/{sid}: 视频素材尚未生成（纸面预检仅降级为提醒：{video_rel}）")
    result = {
        "mode": "plan_only",
        "status": "FAIL" if findings else "PASS",
        "shot_count": total_shots,
        "findings": findings,
        "warnings": warnings,
    }
    write_json(artifact_path(project, "plan_only_check"), result)
    return result


def _remap(value, replacements):
    if isinstance(value, dict):
        return {key: _remap(item, replacements) for key, item in value.items()}
    if isinstance(value, list):
        return [_remap(item, replacements) for item in value]
    if isinstance(value, str):
        for source, target in replacements:
            value = value.replace(str(source), str(target)).replace(source.as_posix(), target.as_posix())
    return value


def run(app, project: Path):
    project = project.resolve()
    ffmpeg = app.command_path("ffmpeg", tool_path("FFMPEG_BIN"))
    ffprobe = app.command_path("ffprobe", tool_path("FFPROBE_BIN"))
    if not ffmpeg or not ffprobe:
        raise StageBlocked("ffmpeg/ffprobe 未配置", "在配置文件 tool_paths 中填写工具路径。")
    project_data, selected, accepted = collect_shots(app, project)
    settings = postprocess_settings()
    fps = float(project_data.get("format", {}).get("fps", 24))
    rate = int(settings.get("audio_sample_rate", 48000))
    if not math.isfinite(fps) or fps <= 0 or rate <= 0:
        raise StageBlocked("帧率或采样率无效", "修正项目和后期配置。")
    has_edit = [isinstance(shot.get("edit"), dict) for shot, _ in accepted]
    if any(has_edit) and not all(has_edit):
        raise StageBlocked("部分镜头缺少 edit 合同", "补齐同一项目所有镜头的剪辑合同。")
    lip_map, problems = app._stage16_lipsync(project, accepted, fps)
    if problems:
        raise StageBlocked("逐句口型未就绪：" + "; ".join(problems[:8]), "配置口型适配器并只重跑失败镜头。")
    problems = app._refresh_lipsync_evidence(project, accepted, lip_map)
    problems += app._stage16_evidence(project, accepted, require_cuts=any(has_edit))
    if problems:
        raise StageBlocked("口型或剪辑证据未通过：" + "; ".join(problems[:8]), "补齐真实逐镜口型及剪口证据。")
    sfx = app.ensure_sfx_assets(project)
    policy = str(read_json(artifact_path(project, "smoke_receipt"), {}).get("audio_policy", "native"))
    delivery_rel = artifact_rel(project, "delivery_media_dir")
    evidence_rel = artifact_rel(project, "post_evidence_dir")
    final_evidence_rel = artifact_rel(project, "final_evidence")
    intermediates_rel = artifact_rel(project, "post_intermediates")
    sfx_manifest_rel = artifact_rel(project, "sfx_manifest")
    run_id = version_id()
    work = project / ".postprocess-work" / run_id
    delivery, intermediates, qa_root = work / "delivery", work / "intermediates", work / "qa"
    delivery.mkdir(parents=True)
    try:
        episodes = OrderedDict((episode, {"clips": [], "audio": [], "cues": [], "screen_texts": [], "frames": 0, "text": ""})
                               for episode in selected)
        edit_shots, trim_records, geometry = [], {}, None
        for shot, raw in accepted:
            episode, shot_id = shot["episode_id"], shot["shot_id"]
            key = episode + "/" + shot_id
            source = lip_map.get(key, raw)
            probe = app.media_evidence.probe_video(source, ffprobe)
            dimensions = (probe.get("width"), probe.get("height"))
            if not probe.get("media_ok") or abs(float(probe.get("fps", 0)) - fps) > 0.01:
                raise StageBlocked(key + ": 源视频格式无效", "恢复正确帧率的源视频。")
            if geometry is None:
                geometry = dimensions
            if dimensions != geometry:
                raise StageBlocked(key + ": 镜头画幅不一致", "按同一画幅重新生成，保留嘴部细节。")
            trim = app._shot_trim(project, shot, source, fps)
            if not trim.get("ok"):
                raise StageBlocked(key + ": 剪辑入出点无效", "检查 edit.cut_in/cut_out 的帧号。")
            frames = trim["out_frame"] - trim["in_frame"]
            seconds = frames / fps
            trim_records[key] = trim
            state = episodes[episode]
            text = app.dialogue_text(shot)
            cues, audio_source = [], source
            if text.strip():
                line = next(line for line in shot["dialogue"] if isinstance(line, dict) and line.get("text"))
                voice = app.project_asset_path(project, line.get("tts", {}).get("path"), "逐句 TTS")
                spoken_seconds = audio_duration(app, voice)
                base_lead = float(settings.get("dialogue_lead_seconds", 0.2))
                lead_seconds = effective_dialogue_lead(
                    shot, fps, base_lead, spoken=spoken_seconds,
                    total_seconds=trim.get("total_frames", frames) / fps,
                )
                try:
                    cues = line_cues(line, spoken_seconds, lead_seconds, trim["in_seconds"], seconds,
                                     int(settings.get("subtitle_max_characters", 22)))
                except ValueError as exc:
                    raise StageBlocked(key + ": " + str(exc), "调整剪口，保留整句配音。") from exc
                audio_source = app.project_asset_path(project, artifact_rel(project, "tts_aligned", key=key), "对齐配音")
                has_audio = True
            else:
                has_audio = bool(probe.get("has_audio")) and policy == "native"
            base = intermediates / "clips" / episode
            caption = base / (shot_id + ".ass") if cues else None
            if caption:
                write_ass(caption, cues, geometry[0], geometry[1], settings)
            video_out, audio_out = base / (shot_id + ".mp4"), base / (shot_id + ".wav")
            _clip_video(app, ffmpeg, source, video_out, trim, fps, caption, settings)
            rendered = app.media_evidence.probe_video(video_out, ffprobe)
            if not rendered.get("media_ok") or rendered.get("actual_frames") != frames:
                raise StageBlocked(key + ": 裁剪后帧数不一致", "按剪辑帧号重新渲染。")
            render_clip_audio(app, ffmpeg, audio_source, audio_out, trim["in_seconds"], seconds, rate, has_audio,
                              target_mean_db=(float(settings.get("dialogue_speech_db", -21.0))
                                              if text.strip()
                                              else float(settings.get("native_target_mean_db", -25.0))),
                              active_only=bool(text.strip()))
            state["clips"].append(video_out)
            state["audio"].append(audio_out)
            state["cues"].extend(shift_cues(cues, state["frames"] / fps))
            if shot.get("screen_texts"):
                from screen_overlays import normalize_screen_texts
                state["screen_texts"].extend(
                    normalize_screen_texts(shot.get("screen_texts"), time_offset=state["frames"] / fps, max_duration=seconds)
                )
            edit_shots.append({"episode_id": episode, "shot_id": shot_id, "key": key,
                               "source": source.relative_to(project).as_posix(), "edit": shot.get("edit"),
                               "start_seconds": state["frames"] / fps, "duration": seconds,
                               "dialogue_audio": audio_source.relative_to(project).as_posix() if text.strip() else None,
                               "subtitles": cues, "screen_texts": shot.get("screen_texts") or []})
            state["frames"] += frames
            state["text"] += text
        all_clips, all_audio, all_cues, all_screen_texts, episode_rows = [], [], [], [], []
        total_frames, expected_text = 0, ""
        overlay_mode = str(settings.get("screen_text_mode", "auto"))
        overlay_cmd = settings.get("overlay_renderer_command") or None
        for episode, state in episodes.items():
            seconds = state["frames"] / fps
            base = intermediates / "episodes" / episode
            base.mkdir(parents=True)
            video, pcm = base / "video.mp4", base / "dialogue.wav"
            _concat_video(app, ffmpeg, state["clips"], video)
            if state["screen_texts"] and overlay_mode != "off" and geometry:
                from screen_overlays import apply_screen_overlays
                overlaid = base / "video-overlaid.mp4"
                ov_res = apply_screen_overlays(
                    ffmpeg, video, overlaid, state["screen_texts"],
                    width=int(geometry[0]), height=int(geometry[1]),
                    fps=fps, duration_seconds=seconds,
                    work_dir=base / "overlays", cues=state["cues"],
                    mode=overlay_mode, overlay_renderer_cmd=overlay_cmd,
                )
                if ov_res.get("applied") and overlaid.is_file():
                    video = overlaid
            samples = concatenate_pcm(state["audio"], pcm, rate)
            if abs(samples - round(seconds * rate)) > len(state["audio"]):
                raise StageBlocked(episode + ": 分集采样数不一致", "检查源视频帧率和逐镜 PCM。")
            items = [item for item in sfx.get("items", []) if str(item.get("episode_id") or "EP001") == episode]
            mixed = _mix_pcm(app, project, ffmpeg, pcm, base / "mixed.wav", items, seconds, rate)
            episode_video = delivery / "episodes" / (episode + ".mp4")
            ep_normalized = bool(state["text"].strip() or items)
            _mux(app, ffmpeg, video, mixed, episode_video, seconds, settings, ep_normalized)
            write_srt(delivery / "subtitles" / (episode + ".srt"), state["cues"])
            _verify(app, project, episode_video, state["text"], policy, qa_root / "episodes" / episode,
                    state["frames"], fps, ffmpeg=ffmpeg, settings=settings, check_loudness=ep_normalized)
            episode_rows.append({"episode_id": episode, "video": delivery_rel + "/episodes/" + episode + ".mp4",
                                 "subtitles": delivery_rel + "/subtitles/" + episode + ".srt", "duration": seconds,
                                 "actual_frames": state["frames"], "start_seconds": total_frames / fps,
                                 "final_evidence": evidence_rel + "/episodes/" + episode + "/evidence.json"})
            all_cues.extend(shift_cues(state["cues"], total_frames / fps))
            for st_item in state["screen_texts"]:
                shifted = dict(st_item)
                shifted["start"] = round(float(st_item["start"]) + total_frames / fps, 3)
                shifted["end"] = round(float(st_item["end"]) + total_frames / fps, 3)
                all_screen_texts.append(shifted)
            all_clips.extend(state["clips"])
            all_audio.append(mixed)
            total_frames += state["frames"]
            expected_text += state["text"]
        final_video = intermediates / "program-video.mp4"
        final_audio = intermediates / "program-audio.wav"
        _concat_video(app, ffmpeg, all_clips, final_video)
        overlay_summary = {"status": "skipped", "mode": overlay_mode, "overlay_count": len(all_screen_texts)}
        if all_screen_texts and geometry:
            from screen_overlays import apply_screen_overlays
            final_overlaid = intermediates / "program-video-overlaid.mp4"
            overlay_summary = apply_screen_overlays(
                ffmpeg, final_video, final_overlaid, all_screen_texts,
                width=int(geometry[0]), height=int(geometry[1]),
                fps=fps, duration_seconds=total_frames / fps,
                work_dir=qa_root / "overlays", cues=all_cues,
                mode=overlay_mode, overlay_renderer_cmd=overlay_cmd,
            )
            if overlay_summary.get("applied") and final_overlaid.is_file():
                final_video = final_overlaid
            props_src = qa_root / "overlays" / "overlay-props.json"
            if props_src.is_file():
                write_json(qa_root / "overlay-props.json", read_json(props_src, {}))
        concatenate_pcm(all_audio, final_audio, rate)
        final_normalized = bool(expected_text.strip() or sfx.get("items"))
        _mux(app, ffmpeg, final_video, final_audio, delivery / "final.mp4", total_frames / fps, settings,
             final_normalized)
        final_srt_path = delivery / "final.srt"
        write_srt(final_srt_path, all_cues)
        # Stage 16 compliance scan on final subtitles (default WARN)
        sub_comp = scan_srt_text(final_srt_path.read_text(encoding="utf-8"), label="final.srt",
                                 config=compliance_settings())
        write_json(qa_root / "subtitle-compliance.json", sub_comp)
        if sub_comp.get("status") == "FAIL":
            raise StageBlocked("成片字幕命中强制合规禁词，已阻止发布", "检查 subtitle-compliance.json 并替换违规词或写入审批豁免。")
        evidence = _verify(app, project, delivery / "final.mp4", expected_text, policy,
                           qa_root / "final", total_frames, fps, ffmpeg=ffmpeg, settings=settings,
                           check_loudness=final_normalized)
        sheet = {"schema_version": "1.3", "video": delivery_rel + "/final.mp4", "subtitles": delivery_rel + "/final.srt",
                 "episodes": episode_rows, "shots": edit_shots, "trim": trim_records, "fps": fps,
                 "actual_frames": total_frames, "duration": total_frames / fps, "audio_policy": policy,
                 "dialogue_source": "aligned_per_line_tts", "dialogue_lead_seconds": settings.get("dialogue_lead_seconds", 0.2),
                 "burn_subtitles": bool(settings.get("burn_subtitles", True)), "strict_edit": all(has_edit),
                 "loudness": "loudnorm I=%s" % settings.get("audio_lufs", -16),
                 "loudness_measured": evidence.get("loudness"),
                 "subtitle_compliance": sub_comp.get("status"),
                 "audio_routing": {"dialogue_primary": app.DEFAULT_TTS_ENGINE, "dialogue_expressive": app.FISH_TTS_ENGINE,
                                   "voice_design": "VoxCPM2/Qwen3-TTS", "foley": app.SFX_ENGINE},
                 "sfx_manifest": sfx_manifest_rel if sfx.get("items") else None,
                 "native_audio_role": "reference" if policy == "post_dub" else "non_dialogue_ambience",
                 "final_evidence": final_evidence_rel, "updated_at": app.utc_now()}
        write_json(delivery / "editing-sheet.json", sheet)
        atomic_write_text(delivery / "README.md", "# 成片\n\n按集播放 `episodes/EPxxx.mp4`，整剧播放 `final.mp4`。\n\n"
                          + "分集字幕在 `subtitles/`，合集字幕为 `final.srt`。字幕烧录："
                          + ("开启" if settings.get("burn_subtitles", True) else "关闭") + "。\n")
        delivery_target = project / delivery_rel
        intermediates_target = project / intermediates_rel
        evidence_target = project / evidence_rel
        final_evidence_target = project / final_evidence_rel
        replacements = [(delivery, delivery_target), (intermediates, intermediates_target),
                        (qa_root, evidence_target)]
        for path in qa_root.rglob("*.json"):
            write_json(path, _remap(read_json(path, {}), replacements))
        bundle_entries = [(delivery, delivery_target), (intermediates, intermediates_target),
                          (qa_root, evidence_target)]
        if evidence_target.resolve() in final_evidence_target.resolve().parents:
            write_json(qa_root / final_evidence_target.resolve().relative_to(evidence_target.resolve()),
                       _remap(evidence, replacements))
        else:
            legacy_evidence = work / "final-evidence.json"
            write_json(legacy_evidence, _remap(evidence, replacements))
            bundle_entries.append((legacy_evidence, final_evidence_target))
        publish_bundle(project, bundle_entries, run_id)
        prune_backups(project, keep=int(settings.get("backup_keep_versions", 10)))
        outputs = [delivery_rel + "/final.mp4", delivery_rel + "/final.srt",
                   delivery_rel + "/editing-sheet.json", final_evidence_rel]
        for row in episode_rows:
            outputs.extend([row["video"], row["subtitles"], row["final_evidence"]])
        if sfx.get("items"):
            outputs.append(sfx_manifest_rel)
        return outputs
    finally:
        if work.exists():
            shutil.rmtree(work)
