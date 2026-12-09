"""Versioned per-line lip sync using the exact delivery dialogue timeline."""

from __future__ import annotations

import hashlib
import json
import math
import shlex
import shutil
from pathlib import Path

from artifact_versions import prune_backups, publish_bundle, version_id
from audio_timeline import aligned_voice, audio_duration, effective_dialogue_lead
from configuration import command_template, load_configuration, postprocess_settings, tool_path
from pipeline_io import StageBlocked, read_json, write_json
from stage_layout import artifact_path, artifact_rel


def input_fingerprint(app, source: Path, audio: Path, fps: float, settings: dict, template: str) -> str:
    dependencies = {}
    for part in shlex.split(template):
        path = Path(part)
        if path.suffix == ".py" and path.is_file():
            dependencies[path.name] = app.sha256_file(path)
            if path.name == "remote_media.py":
                worker = path.with_name("remote_media_worker.py")
                if worker.is_file():
                    dependencies[worker.name] = app.sha256_file(worker)
    values = {"source": app.sha256_file(source), "audio": app.sha256_file(audio), "fps": float(fps),
              "settings": settings, "adapter": template, "adapter_dependencies": dependencies,
              "model_revision": load_configuration().get("remote_media", {}).get("model_revision", ""),
              "model_sha256": load_configuration().get("remote_media", {}).get("model_sha256", {})}
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode("utf-8")).hexdigest()


def geometry_errors(original: dict, generated: dict, fps: float) -> list:
    errors = []
    if not original.get("media_ok") or not generated.get("media_ok"):
        errors.append("口型输入或输出视频不可读取")
    for field in ("width", "height", "actual_frames"):
        if generated.get(field) != original.get(field):
            errors.append("口型输出改变了 " + field)
    for probe in (original, generated):
        value = probe.get("fps", 0)
        if not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value - fps) > 0.01:
            errors.append("口型视频帧率与项目时间轴不一致")
    return errors


def _quality_errors(metadata: dict, settings: dict) -> list:
    errors = []
    if settings.get("mouth_only_blend", True) and metadata.get("mouth_only_blend_applied") is not True:
        errors.append("缺少逐帧嘴部回贴证据；配置提供嘴部定位的口型适配器")
    quality = metadata.get("mouth_quality")
    if settings.get("mouth_only_blend", True) or quality is not None:
        if not isinstance(quality, dict) or quality.get("status") != "PASS" \
                or not quality.get("method") or not quality.get("samples"):
            errors.append("嘴部清晰度没有通过真实区域测量")
        else:
            ratios = [sample.get("detail_ratio") for sample in quality["samples"] if isinstance(sample, dict)]
            minimum = float(settings.get("minimum_mouth_detail_ratio", 0.55))
            max_soft_fraction = max(0.0, float(settings.get("mouth_quality_max_soft_fail_fraction", 0.0)))
            soft_floor = float(settings.get("mouth_quality_soft_floor", 0.50))
            if not ratios or any(isinstance(x, bool) or not isinstance(x, (int, float))
                                 or not math.isfinite(x) for x in ratios):
                errors.append("嘴部细节比例包含无效数值")
            else:
                below_min = [x for x in ratios if x < minimum]
                if below_min:
                    hard_fail = max_soft_fraction <= 0.0 or any(x < soft_floor for x in below_min) \
                        or (len(below_min) / float(len(ratios))) > max_soft_fraction
                    if hard_fail:
                        errors.append("嘴部细节比例低于配置阈值")
    return errors


def prepare_lipsync(app, project: Path, accepted, fps: float):
    mapping, errors = {}, []
    settings = postprocess_settings()
    # Allow explicit lipsync_engine switch ("wav2lip" default vs "latentsync" A/B)
    # while preserving explicit env-var override semantics.
    engine_pref = str(settings.get("lipsync_engine") or "wav2lip").strip().lower()
    latentsync_tpl = command_template("STORY2DRAMA_LATENTSYNC_COMMAND")
    wav2lip_tpl = command_template("STORY2DRAMA_WAV2LIP_COMMAND")
    if engine_pref == "latentsync" and latentsync_tpl:
        template = latentsync_tpl
        active_engine = "LatentSync"
    elif latentsync_tpl and not wav2lip_tpl:
        template = latentsync_tpl
        active_engine = "LatentSync"
    else:
        template = wav2lip_tpl or latentsync_tpl
        active_engine = "Wav2Lip" if (wav2lip_tpl or not latentsync_tpl) else "LatentSync"
    ffprobe = app.command_path("ffprobe", tool_path("FFPROBE_BIN"))
    batch_run_id = version_id()
    published_any = False
    for shot, source in accepted:
        if not app.dialogue_text(shot).strip():
            continue
        key = app._ep_shot_key(shot, source)
        lines = [line for line in shot.get("dialogue", []) if isinstance(line, dict) and line.get("text")]
        if len(lines) != 1:
            errors.append(key + ": 对白镜头必须有且只有一句台词")
            continue
        work = None
        try:
            probe = app.media_evidence.probe_video(source, ffprobe)
            if not probe.get("media_ok") or not probe.get("actual_frames"):
                raise StageBlocked("口型源视频帧数无法核验", "修复该镜头源视频。")
            if abs(float(probe.get("fps", 0)) - fps) > 0.01:
                raise StageBlocked("源视频帧率与项目不一致", "按项目帧率重新生成源镜头。")
            seconds = probe["actual_frames"] / fps
            tts_block = lines[0].get("tts") if isinstance(lines[0].get("tts"), dict) else {}
            tts_source = app.project_asset_path(project, tts_block.get("path"), "逐句配音")
            spoken = audio_duration(app, tts_source) if tts_source.is_file() else 0.0
            lead_seconds = effective_dialogue_lead(
                shot, fps, float(settings.get("dialogue_lead_seconds", 0.2)),
                spoken=spoken, total_seconds=seconds,
            )
            audio = aligned_voice(app, project, shot, source, seconds,
                                  lead_seconds,
                                  int(settings.get("audio_sample_rate", 48000)),
                                  run_id=batch_run_id)
            output = app.project_asset_path(project, artifact_rel(project, "lipsync_mp4", key=key), "口型输出")
            receipt_path = output.with_suffix(".json")
            fingerprint = input_fingerprint(app, source, audio, fps, settings, template)
            fallback_tpl = latentsync_tpl if (active_engine == "Wav2Lip" and latentsync_tpl) else ""
            fallback_fp = input_fingerprint(app, source, audio, fps, settings, fallback_tpl) if fallback_tpl else ""
            receipt = read_json(receipt_path, {})
            valid_fps = {fp for fp in (fingerprint, fallback_fp) if fp}
            if output.is_file() and receipt.get("fingerprint") in valid_fps \
                    and receipt.get("video_sha256") == app.sha256_file(output) \
                    and not _quality_errors(receipt, settings):
                generated = app.media_evidence.probe_video(output, ffprobe)
                if not geometry_errors(probe, generated, fps):
                    mapping[key] = output
                    continue
            if not template:
                raise StageBlocked(f"缺少匹配当前源视频和对齐配音的 {active_engine} 口型输出 " + key,
                                   "配置 commands.wav2lip 或 commands.latentsync；旧口型不能用于新的对白时间轴。")
            work = app.project_asset_path(project, artifact_rel(project, "lipsync_work_dir", token=version_id()), "口型临时目录")
            work.mkdir(parents=True, exist_ok=True)
            staged = work / (str(shot["shot_id"]) + ".mp4")
            values = {"{face}": str(source), "{audio}": str(audio), "{out}": str(staged),
                      "{shot}": str(shot["shot_id"]), "{episode}": app._shot_episode(shot, source),
                      "{key}": key, "{fps}": str(fps)}

            def _run_lipsync_tpl(tpl_str: str):
                if staged.exists():
                    staged.unlink()
                if staged.with_suffix(".json").exists():
                    staged.with_suffix(".json").unlink()
                cmd = []
                for part in shlex.split(tpl_str):
                    for placeholder, value in values.items():
                        part = part.replace(placeholder, value)
                    cmd.append(part)
                return app.run_command(cmd, timeout=3600)

            used_fp = fingerprint
            code, stdout, stderr = _run_lipsync_tpl(template)
            # Per-shot HD fallback: if 96x96 Wav2Lip fails mouth quality, auto-escalate ONLY this shot to 512x512 LatentSync
            if (code != 0 or not staged.is_file() or staged.stat().st_size == 0) \
                    and fallback_tpl and "mouth quality FAIL" in ((stderr or "") + (stdout or "")):
                code, stdout, stderr = _run_lipsync_tpl(fallback_tpl)
                used_fp = fallback_fp
            if staged.with_suffix(".json").is_file():
                write_json(artifact_path(project, "lipsync_build", key=key),
                           read_json(staged.with_suffix(".json"), {}))
            if code != 0 or not staged.is_file() or staged.stat().st_size == 0:
                raise StageBlocked("口型适配器失败：" + (stderr or stdout)[-800:], "只重跑该镜头。")
            generated = app.media_evidence.probe_video(staged, ffprobe)
            metadata = read_json(staged.with_suffix(".json"), {})
            issues = geometry_errors(probe, generated, fps) + _quality_errors(metadata, settings)
            if issues:
                raise StageBlocked("; ".join(issues), "保持原画幅、帧率与帧数并检查嘴部定位及恢复参数。")
            metadata.update(fingerprint=used_fp, source_sha256=app.sha256_file(source),
                            audio_sha256=app.sha256_file(audio), video_sha256=app.sha256_file(staged),
                            aligned_audio=audio.relative_to(project).as_posix(),
                            source=source.relative_to(project).as_posix(),
                            episode_id=app._shot_episode(shot, source), shot_id=str(shot["shot_id"]),
                            settings=settings, fps=fps, actual_frames=probe["actual_frames"],
                            updated_at=app.utc_now())
            write_json(staged.with_suffix(".json"), metadata)
            publish_bundle(project, [(staged, output), (staged.with_suffix(".json"), receipt_path)],
                           run_id=batch_run_id)
            published_any = True
            mapping[key] = output
        except (StageBlocked, ValueError) as exc:
            errors.append(key + ": " + str(exc))
        finally:
            if work is not None and work.exists():
                shutil.rmtree(work)
    if published_any:
        prune_backups(project, keep=int(settings.get("backup_keep_versions", 10)))
    return mapping, errors
