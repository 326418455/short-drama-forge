"""Stage 18: write the delivery manifest and checksums."""

from __future__ import annotations

import shutil
from pathlib import Path
from artifact_versions import publish_bundle, version_id
from stage_layout import artifact_path, artifact_rel


def run(app, project):
    StageBlocked = app.StageBlocked
    write_json = app.write_json
    read_json = app.read_json

    final_review = read_json(artifact_path(project, "final_review"), {})
    if final_review.get("status") not in ("PASS", "PASS_WITH_NOTES"):
        raise StageBlocked("最终审查未通过", "先通过阶段 17。")
    video = artifact_path(project, "final_video")
    if not video.is_file() or final_review.get("video_sha256") != app.sha256_file(video):
        raise StageBlocked("最终审查与当前成片哈希不一致", "成片替换后重新执行阶段 17。")
    delivery = artifact_path(project, "delivery_media_dir")
    files = [path for path in (delivery.rglob("*") if delivery.is_dir() else [])
             if path.is_file() and path.name not in ("manifest.json", "checksums.sha256")
             and not app.is_excluded_image_name(path.name)]
    checksums = "".join("%s  %s\n" % (app.sha256_file(path),
                                     path.relative_to(project).as_posix())
                        for path in sorted(files))
    work = project / ".postprocess-work" / version_id()
    work.mkdir(parents=True)
    app.atomic_write_text(work / "checksums.sha256", checksums)
    manifest = {
        "schema_version": "1.2",
        "project": read_json(project / "project.json", {}),
        "final_review": final_review,
        "pipeline_state_requirement": {"current_stage": 18, "all_stages": "passed"},
        "files": [{"path": path.relative_to(project).as_posix(),
                   "sha256": app.sha256_file(path)} for path in files],
        "exported_at": app.utc_now(),
    }
    manifest_rel = artifact_rel(project, "delivery_manifest")
    checksums_rel = artifact_rel(project, "delivery_checksums")
    try:
        write_json(work / "manifest.json", manifest)
        errors = app.delivery_errors(project, manifest_file=work / "manifest.json", checksums_file=work / "checksums.sha256")
        if errors:
            raise StageBlocked("交付清单不一致：" + "; ".join(errors[:8]), "确保所有文件都已列出且哈希一致。")
        publish_bundle(project, [(work / "manifest.json", project / manifest_rel),
                                 (work / "checksums.sha256", project / checksums_rel)])
    finally:
        shutil.rmtree(work)

    # Automatically export zero-dependency JianyingPro draft ZIP into 18-delivery/jianying/
    try:
        import jianying_export
        jianying_export.export_jianying_draft(project)
    except Exception:
        # Never block Stage 18 manifest publication if optional draft packaging skips
        pass
    return [manifest_rel, checksums_rel]
