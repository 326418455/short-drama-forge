"""Stage 17: structural and content review before delivery."""

from __future__ import annotations

import json

from artifact_versions import backup_existing, version_id
from stage_layout import artifact_path, artifact_rel


def run(app, project):
    StageBlocked = app.StageBlocked
    write_json = app.write_json
    read_json = app.read_json
    run_id = version_id()

    structural = app.validate_project(project)
    evidence = app.final_media_evidence(project)
    review_errors = list(structural["errors"]) + app.final_evidence_errors(evidence)
    content_review_path = artifact_path(project, "content_review")
    content_review = read_json(content_review_path, {})
    video = artifact_path(project, "final_video")
    video_hash = app.sha256_file(video) if video.is_file() else ""
    evidence_hash = evidence.get("media_probe", {}).get("probe", {}).get("video_sha256")
    if not video_hash or evidence_hash != video_hash:
        review_errors.append("成片媒体证据与当前视频哈希不一致")
    if content_review.get("status") not in ("PASS", "PASS_WITH_NOTES") \
            or not video_hash or content_review.get("video_sha256") != video_hash:
        try:
            content_review = app.llm_json(
                project,
                "审查当前短剧项目。输出 {status, findings, continuity, story, media, delivery_notes}。"
                "status 只能是 PASS、PASS_WITH_NOTES 或 REVISE。只指出有证据的问题，不虚构未提供的媒体观察。",
                app.stage_content(project, 17) + "\n" + json.dumps(
                    {"structural": structural, "evidence": evidence}, ensure_ascii=False),
            )
            content_review["video_sha256"] = video_hash
            if content_review_path.exists():
                backup_existing(project, content_review_path, run_id)
            write_json(content_review_path, content_review)
        except StageBlocked as exc:
            content_review = {"status": "PENDING_MODEL_REVIEW", "notes": [exc.reason]}
            review_errors.append("模型审查失败且没有已通过的代理内容审查")
    status = content_review.get("status") if not review_errors else "BLOCKED"
    if status not in ("PASS", "PASS_WITH_NOTES"):
        review_errors.append("内容审查不是 PASS/PASS_WITH_NOTES")
    review = {"status": status, "video_sha256": video_hash, "structural": structural, "content_review": content_review,
              "evidence": evidence, "errors": list(dict.fromkeys(review_errors)),
              "reviewed_at": app.utc_now()}
    final_review_rel = artifact_rel(project, "final_review")
    final_review_path = project / final_review_rel
    if final_review_path.exists():
        backup_existing(project, final_review_path, run_id)
    write_json(final_review_path, review)
    if status not in ("PASS", "PASS_WITH_NOTES"):
        raise StageBlocked("最终审查未通过：" + "; ".join(review["errors"][:8]),
                           "补齐首/中/尾抽帧、ASR 文本比对、ffprobe 和可复核内容审查；"
                           "PENDING_MODEL_REVIEW 不能导出。")
    return [final_review_rel]
