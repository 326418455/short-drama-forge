"""Stage 14: run the H3 showrunner after the single-shot smoke gate."""

from __future__ import annotations

import sys
from pathlib import Path

from configuration import tool_path
from stage_layout import artifact_path, artifact_rel, glob_h3_specs, glob_shows


def run(app, project):
    StageBlocked = app.StageBlocked
    write_json = app.write_json
    read_json = app.read_json
    run_command = app.run_command

    showrunner = app.h3_tool("h3_showrunner.py")
    from remote_h3 import remote_h3_configured, run_remote_showrunner
    use_remote_h3 = not (showrunner and showrunner.exists() and (app.local_h3_ready() or not remote_h3_configured()))
    if use_remote_h3:
        if not remote_h3_configured():
            raise StageBlocked("本地 ComfyUI 不可用且未配置远程 233 H3", "启动本地 ComfyUI 或配置 ssh_233。")
    shows = [read_json(path, {}) for path in glob_shows(project, production=True)]
    if not shows:
        raise StageBlocked("没有 show.json", "先完成阶段 11。")
    smoke = app.run_smoke_gate(project, shows)
    policy = str(smoke.get("audio_policy", "native"))
    output_dir = app.h3_output_dir()
    ffprobe = app.command_path("ffprobe", tool_path("FFPROBE_BIN"))
    records = []
    shot_records = []
    specs = glob_h3_specs(project, production=True)
    if not specs:
        raise StageBlocked("没有已编译的 H3 合同", "先通过阶段 13。")
    show_manifest_rel = artifact_rel(project, "show_manifest")
    run_root = artifact_path(project, "h3_runs")
    for spec in specs:
        manifest_path = artifact_path(project, "show_manifest_spec", stem=spec.stem)
        if use_remote_h3:
            ep = app._episode_from_spec(spec)
            code, stdout, stderr = run_remote_showrunner(
                project, spec, manifest_path, run_root,
                smoke=False, episode_id=ep, resume=True, timeout=3600,
            )
        else:
            command = [sys.executable, str(showrunner), "--spec", str(spec),
                       "--project-root", str(spec.parent), "--manifest", str(manifest_path),
                       "--run-root", str(run_root),
                       "--resume", "--strict", "--check-sha", "--json", "--timeout", "3600"]
            if output_dir:
                command += ["--output-dir", str(output_dir)]
            if ffprobe:
                command += ["--ffprobe", ffprobe]
            code, stdout, stderr = run_command(command, timeout=7200)
        record = {"spec": spec.relative_to(project).as_posix(), "returncode": code,
                  "manifest": manifest_path.relative_to(project).as_posix(),
                  "stdout": stdout[-8000:], "stderr": stderr[-4000:]}
        records.append(record)
        manifest = read_json(manifest_path, {})
        for shot_id, entry in (manifest.get("shots") or {}).items():
            if isinstance(entry, dict):
                shot_records.append({"spec": spec.name, "shot_id": shot_id, **entry})
        if code != 0:
            write_json(project / show_manifest_rel, {
                "status": "failed", "audio_policy": policy, "smoke": smoke.get("status"),
                "runs": records, "shots": shot_records, "updated_at": app.utc_now()})
            raise StageBlocked("H3 生成失败", "查看 %s 和 run manifest，只重跑失败镜头。" % show_manifest_rel)
    write_json(project / show_manifest_rel, {
        "status": "completed", "audio_policy": policy, "smoke": smoke.get("status"),
        "native_audio_role": "reference" if policy == "post_dub" else "delivery",
        "runs": records, "shots": shot_records, "updated_at": app.utc_now()})
    return [show_manifest_rel]