"""Stage 13: structural preflight and native H3 contract validation."""

from __future__ import annotations

import sys

from configuration import tool_path
from stage_layout import artifact_rel, glob_h3_specs


def run(app, project):
    StageBlocked = app.StageBlocked
    write_json = app.write_json
    run_command = app.run_command

    result = app.validate_project(project, strict=True)
    preflight_rel = artifact_rel(project, "preflight_json")
    h3_preflight_rel = artifact_rel(project, "h3_preflight_json")
    write_json(project / preflight_rel, result)
    if result["status"] != "PASS":
        raise StageBlocked("生成前校验失败：" + "; ".join(result["errors"][:8]),
                           "修复 %s 中的结构错误后重跑阶段 13。" % preflight_rel, result["warnings"])
    try:
        compiled = app.compile_h3_specs(project)
    except (ValueError, KeyError, TypeError) as exc:
        raise StageBlocked("H3 合同编译失败：" + str(exc),
                           "修复镜头 route/duration/提示词路径或参考资产后重跑阶段 11–13。") from exc
    validator = app.h3_tool("h3_show_validate.py")
    if not validator:
        raise StageBlocked("h3_show_validate.py 未找到", "设置 H3LITE_ROOT 并确认 h3lite 安装完整。")
    ffprobe = app.command_path("ffprobe", tool_path("FFPROBE_BIN"))
    reports = []
    for spec in glob_h3_specs(project, production=True):
        command = [sys.executable, str(validator), "--spec", str(spec),
                   "--strict", "--check-sha", "--json"]
        if ffprobe:
            command += ["--ffprobe", ffprobe]
        code, stdout, stderr = run_command(command, timeout=120)
        reports.append({"spec": spec.relative_to(project).as_posix(), "returncode": code,
                        "stdout": stdout[-8000:], "stderr": stderr[-4000:]})
    preflight = {"status": "PASS" if reports and all(item["returncode"] == 0 for item in reports) else "FAIL",
                 "compiled": compiled, "reports": reports, "checked_at": app.utc_now()}
    write_json(project / h3_preflight_rel, preflight)
    if not reports:
        raise StageBlocked("没有可校验的 H3 合同", "先完成阶段 11–12，生成分镜 show.json 和提示词。")
    if preflight["status"] != "PASS":
        raise StageBlocked("H3 原生合同校验失败：" + "; ".join(
            item["spec"] + ": " + (item["stderr"] or item["stdout"])[-500:]
            for item in reports if item["returncode"]),
            "按 %s 修复模板、参考图、帧数或提示词字段后重跑阶段 13。" % h3_preflight_rel)
    return [preflight_rel, h3_preflight_rel] + compiled
