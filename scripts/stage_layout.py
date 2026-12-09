"""Per-stage numbered directory layout (v2) with seamless legacy (v1) compatibility.

Every new project initialized with ``init`` writes each stage's generated files
exclusively into its own numbered stage directory (``01-environment/`` through
``18-delivery/``), keeping only ``project.json``, ``pipeline_state.json``,
``backup/`` and ``archive/`` at the project root. Pre-existing v1 projects
without ``layout_version: "2.0"`` continue reading and writing their legacy
paths without breaking.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from pipeline_io import read_json

LAYOUT_VERSION_STAGED = "2.0"
LAYOUT_VERSION_LEGACY = "1.0"

STAGE_DIRS: Dict[int, str] = {
    1: "01-environment",
    2: "02-toolchain",
    3: "03-init",
    4: "04-source-analysis",
    5: "05-episode-planning",
    6: "06-script",
    7: "07-visual-setup",
    8: "08-asset-prompts",
    9: "09-asset-images",
    10: "10-previs",
    11: "11-storyboard",
    12: "12-video-prompts",
    13: "13-preflight",
    14: "14-generation",
    15: "15-qa",
    16: "16-postprocess",
    17: "17-review",
    18: "18-delivery",
}

_LEGACY_MARKERS = (
    "source",
    "source-analysis",
    "story",
    "episodes",
    "assets",
    "prompts",
    "production",
    "qa",
    "delivery",
    "runtime",
    "canon.json",
)

# Map logical artifact key -> (stage_id, staged_rel_template, legacy_rel_template)
ARTIFACT_MAP: Dict[str, Tuple[int, str, str]] = {
    # Stage 01
    "environment": (1, "01-environment/environment.json", "runtime/environment.json"),
    # Stage 02
    "toolchain": (2, "02-toolchain/toolchain.json", "runtime/toolchain.json"),
    # Stage 03
    "source_novel": (3, "03-init/source/novel.txt", "source/novel.txt"),
    "source_index": (3, "03-init/source-index.json", "source-analysis/_index.json"),
    "source_chapters_dir": (3, "03-init/chapters", "source-analysis/chapters"),
    "source_chapter": (3, "03-init/chapters/ch-{seq:03d}.json", "source-analysis/chapters/ch-{seq:03d}.json"),
    # Stage 04
    "chapter_analysis": (4, "04-source-analysis/chapters/ch-{seq:03d}-analysis.json",
                         "source-analysis/chapters/ch-{seq:03d}-analysis.json"),
    "chapter_analysis_dir": (4, "04-source-analysis/chapters", "source-analysis/chapters"),
    "novel_analysis": (4, "04-source-analysis/novel-analysis.json", "source-analysis/novel-analysis.json"),
    "story_units": (4, "04-source-analysis/story-units.json", "source-analysis/story-units.json"),
    "source_characters": (4, "04-source-analysis/characters.json", "source-analysis/characters.json"),
    "source_world": (4, "04-source-analysis/world.json", "source-analysis/world.json"),
    "adaptation_triage": (4, "04-source-analysis/adaptation-triage.json", "source-analysis/adaptation-triage.json"),
    "capacity_assessment": (4, "04-source-analysis/capacity-assessment.json", "source-analysis/capacity-assessment.json"),
    "stage04_cache_dir": (4, "04-source-analysis/cache", "runtime/screenplay-planning"),
    # Stage 05
    "story_bible": (5, "05-episode-planning/story-bible.json", "story/story-bible.json"),
    "production_bible": (5, "05-episode-planning/production-bible.json", "story/production-bible.json"),
    "adaptation_strategy": (5, "05-episode-planning/adaptation-strategy.json", "story/adaptation-strategy.json"),
    "episode_budget": (5, "05-episode-planning/episode-budget.json", "story/episode-budget.json"),
    "episode_map": (5, "05-episode-planning/episode-map.jsonl", "story/episode-map.jsonl"),
    "premise_json": (5, "05-episode-planning/premise.json", "story/premise.json"),
    "stage05_cache_dir": (5, "05-episode-planning/cache", "runtime/screenplay-planning"),
    # Stage 06
    "script_ep_dir": (6, "06-script/{ep}", "episodes/{ep}"),
    "script_json": (6, "06-script/{ep}/script.json", "episodes/{ep}/script.json"),
    "script_md": (6, "06-script/{ep}/script.md", "episodes/{ep}/script.md"),
    "continuity_json": (6, "06-script/{ep}/continuity.json", "episodes/{ep}/continuity.json"),
    "viewer_review_json": (6, "06-script/{ep}/viewer-review.json", "episodes/{ep}/viewer-review.json"),
    "dialogue_review": (6, "06-script/{ep}/dialogue-review.json", "episodes/{ep}/dialogue-review.json"),
    "script_compliance": (6, "06-script/{ep}/compliance.json", "qa/compliance/{ep}-script.json"),
    "continuity_ledger": (6, "06-script/continuity-ledger.json", "story/continuity-ledger.json"),
    "writing_cache_dir": (6, "06-script/cache/{ep}", "runtime/screenplay-writing/{ep}"),
    "dashboard_stage06": (6, "06-script/dashboard-stage06.html", "dashboard-stage06.html"),
    # Stage 07
    "canon": (7, "07-visual-setup/canon.json", "canon.json"),
    "asset_catalog": (7, "07-visual-setup/catalog.json", "assets/catalog.json"),
    "style_lock": (7, "07-visual-setup/style-lock.json", "assets/style-lock.json"),
    "style_lock_image": (7, "07-visual-setup/style-lock-confirm.png", "assets/style-lock-confirm.png"),
    "asset_governance_report": (7, "07-visual-setup/governance-report.json", "assets/governance-report.json"),
    "visual_bible": (7, "07-visual-setup/{ep}/visual-bible.json", "episodes/{ep}/visual-bible.json"),
    # Stage 08
    "asset_prompts_dir": (8, "08-asset-prompts", "assets/prompts"),
    "asset_prompts": (8, "08-asset-prompts/assets.jsonl", "assets/prompts/assets.jsonl"),
    "diversity_matrix": (8, "08-asset-prompts/diversity-matrix.json", "assets/prompts/diversity-matrix.json"),
    # Stage 09
    "asset_images_dir": (9, "09-asset-images/images", "assets/generated"),
    "asset_image": (9, "09-asset-images/images/{image_id}.png", "assets/generated/{image_id}.png"),
    "asset_manifest": (9, "09-asset-images/manifest.json", "assets/generated/manifest.json"),
    "asset_content_qa": (9, "09-asset-images/content-qa.json", "assets/generated/content-qa.json"),
    "asset_content_review": (9, "09-asset-images/asset-content-review.json", "qa/asset-content-review.json"),
    "fallback_queue": (9, "09-asset-images/fallback-queue.jsonl", "runtime/fallback-queue.jsonl"),
    "remote_image_dispatch": (9, "09-asset-images/remote-image-dispatch.json", "runtime/remote-image-dispatch.json"),
    "stage09_cost_preview": (9, "09-asset-images/cost-preview.json", "assets/generated/cost-preview.json"),
    "stage09_cost_confirm": (9, "09-asset-images/cost-confirm.json", "assets/generated/cost-confirm.json"),
    # Stage 10
    "previz_manifest": (10, "10-previs/previz-manifest.json", "production/previz/previz-manifest.json"),
    "previz_layout": (10, "10-previs/{ep}/previz-layout.json", "episodes/{ep}/previz-layout.json"),
    "spatial_layout": (10, "10-previs/{ep}/spatial-layout.json", "episodes/{ep}/spatial-layout.json"),
    "whitemodel_proxies_dir": (10, "10-previs/proxies", "production/previz/proxies"),
    "whitemodel_proxy": (10, "10-previs/proxies/{ep}_{shot_id}_proxy.mp4", "production/previz/proxies/{ep}_{shot_id}_proxy.mp4"),
    # Stage 11
    "storyboard_ep_dir": (11, "11-storyboard/{ep}", "episodes/{ep}"),
    "director_decision": (11, "11-storyboard/{ep}/director-decision.json", "episodes/{ep}/director-decision.json"),
    "shot_list": (11, "11-storyboard/{ep}/shot-list.json", "episodes/{ep}/shot-list.json"),
    "coverage_plan": (11, "11-storyboard/{ep}/coverage-plan.json", "episodes/{ep}/coverage-plan.json"),
    "show_json": (11, "11-storyboard/{ep}/show.json", "episodes/{ep}/show.json"),
    "script_lint": (11, "11-storyboard/{ep}/script-lint.json", "qa/lint/{ep}.json"),
    "voice_f0_audit": (11, "11-storyboard/voices/f0-audit.json", "qa/voice-f0-audit.json"),
    "voices_plan": (11, "11-storyboard/voices/plan.json", "production/voices/plan.json"),
    "voices_manifest": (11, "11-storyboard/voices/manifest.json", "production/voices/manifest.json"),
    "voices_wav": (11, "11-storyboard/voices/{voice_id}.wav", "production/voices/{voice_id}.wav"),
    "emotion_manifest": (11, "11-storyboard/emotion-refs/manifest.json", "production/emotion-refs/manifest.json"),
    "emotion_wav": (11, "11-storyboard/emotion-refs/{emotion_id}.wav", "production/emotion-refs/{emotion_id}.wav"),
    "tts_manifest": (11, "11-storyboard/tts/manifest.json", "production/tts/manifest.json"),
    "tts_wav": (11, "11-storyboard/tts/{ep}/{line_id}.wav", "production/tts/{ep}/{line_id}.wav"),
    "sfx_plan": (11, "11-storyboard/sfx/plan.json", "production/sfx/plan.json"),
    "music_plan": (11, "11-storyboard/music/plan.json", "production/music/plan.json"),
    "stage11_contract": (11, "11-storyboard/contract-check.json", "qa/stage-11-contract.json"),
    "dashboard_stage11": (11, "11-storyboard/dashboard-stage11.html", "dashboard-stage11.html"),
    # Stage 12
    "prompts_dir": (12, "12-video-prompts", "prompts"),
    "prompt_ep_dir": (12, "12-video-prompts/{ep}", "prompts/{ep}"),
    "prompt_txt": (12, "12-video-prompts/{ep}/{shot_id}.txt", "prompts/{ep}/{shot_id}.txt"),
    "prompts_index": (12, "12-video-prompts/index.json", "prompts/index.json"),
    "prompt_compliance": (12, "12-video-prompts/compliance.json", "qa/compliance/prompts.json"),
    "prompt_static_check": (12, "12-video-prompts/static-check.json", "qa/prompt-static-check.json"),
    "h3_spec_dir": (12, "12-video-prompts", "."),
    "h3_show": (12, "12-video-prompts/h3-{ep}.show.json", "h3-{ep}.show.json"),
    "h3_canon": (12, "12-video-prompts/h3-{ep}.canon.json", "h3-{ep}.canon.json"),
    "h3_refs_sha": (12, "12-video-prompts/refs.sha256", "refs.sha256"),
    "stage12_contract": (12, "12-video-prompts/contract-check.json", "qa/stage-12-contract.json"),
    # Stage 13
    "preflight_json": (13, "13-preflight/preflight.json", "qa/preflight.json"),
    "h3_preflight_json": (13, "13-preflight/h3-preflight.json", "qa/h3-preflight.json"),
    "generation_budget": (13, "13-preflight/generation-budget.json", "production/generation-budget.json"),
    "stage13_cost_preview": (13, "13-preflight/cost-preview.json", "production/cost-preview.json"),
    "stage13_cost_confirm": (13, "13-preflight/cost-confirm.json", "production/cost-confirm.json"),
    # Stage 14
    "shot_score": (14, "14-generation/shot-score.json", "production/shot-score.json"),
    "h3_smoke_spec": (14, "14-generation/smoke/h3-smoke.show.json", "h3-smoke.show.json"),
    "smoke_dir": (14, "14-generation/smoke", "production/smoke"),
    "smoke_receipt": (14, "14-generation/smoke/receipt.json", "production/smoke/receipt.json"),
    "smoke_manifest": (14, "14-generation/smoke/show_manifest.json", "production/smoke/show_manifest.json"),
    "smoke_runs": (14, "14-generation/smoke/runs", "production/smoke/runs"),
    "smoke_frames": (14, "14-generation/smoke/frames", "production/smoke/frames"),
    "smoke_asr": (14, "14-generation/smoke/asr", "production/smoke/asr"),
    "smoke_recovery_log": (14, "14-generation/smoke/recovery-log.jsonl", "qa/recovery-log.jsonl"),
    "h3_runs": (14, "14-generation/runs", "production/runs"),
    "h3_preview_dir": (14, "14-generation/h3-preview/{ep}", "production/h3-preview/{ep}"),
    "show_manifest_dir": (14, "14-generation", "production"),
    "show_manifest": (14, "14-generation/show_manifest.json", "production/show_manifest.json"),
    "show_manifest_spec": (14, "14-generation/show_manifest-{stem}.json", "production/show_manifest-{stem}.json"),
    "videos_dir": (14, "14-generation/videos", "production/videos"),
    "video_shot": (14, "14-generation/videos/{ep}/{shot_id}.mp4", "production/videos/{ep}/{shot_id}.mp4"),
    # Stage 15
    "qa_shots_dir": (15, "15-qa/shots", "qa/shots"),
    "qa_shot": (15, "15-qa/shots/{label}.json", "qa/shots/{label}.json"),
    "qa_frames_dir": (15, "15-qa/frames/{label}", "qa/frames/{label}"),
    "qa_padding": (15, "15-qa/padding/{label}.json", "qa/padding/{label}.json"),
    "qa_asr_dir": (15, "15-qa/asr/{label}", "qa/asr/{label}"),
    "qa_lipsync": (15, "15-qa/lipsync/{key}.json", "qa/lipsync/{key}.json"),
    "qa_lipsync_review": (15, "15-qa/lipsync-review/{key}.json", "qa/lipsync-review/{key}.json"),
    "qa_cuts_dir": (15, "15-qa/cuts", "qa/cuts"),
    "qa_cut": (15, "15-qa/cuts/{ep}/{from_id}-to-{to_id}.json", "qa/cuts/{ep}/{from_id}-to-{to_id}.json"),
    "hand_review": (15, "15-qa/hand-review.json", "qa/hand-review.json"),
    "grid_motion_qa": (15, "15-qa/grid-motion/{label}.json", "qa/grid-motion/{label}.json"),
    "qa_visual": (15, "15-qa/visual-qa/{label}.json", "qa/visual-qa/{label}.json"),
    "qa_voice_f0_audit": (15, "15-qa/voice-f0-audit.json", "qa/voice-f0-audit.json"),
    "lip_sync_policy": (15, "15-qa/lip-sync-policy.json", "qa/lip-sync-policy.json"),
    "recovery_log": (15, "15-qa/recovery-log.jsonl", "qa/recovery-log.jsonl"),
    # Stage 16
    "subtitle_compliance": (16, "16-postprocess/evidence/subtitle-compliance.json", "qa/compliance/subtitles.json"),
    "plan_only_check": (16, "16-postprocess/evidence/plan-only-check.json", "qa/postprocess/plan-only-check.json"),
    "overlay_props": (16, "16-postprocess/evidence/overlay-props.json", "qa/postprocess/overlay-props.json"),
    "dashboard_stage16": (16, "16-postprocess/dashboard-stage16.html", "dashboard-stage16.html"),
    "tts_aligned": (16, "16-postprocess/tts-aligned/{key}.wav", "production/tts-aligned/{key}.wav"),
    "lipsync_mp4": (16, "16-postprocess/lipsync/{key}.mp4", "production/lipsync/{key}.mp4"),
    "lipsync_work_dir": (16, "16-postprocess/lipsync/.work/{token}", "production/lipsync/.work/{token}"),
    "lipsync_build": (16, "16-postprocess/lipsync-build/{key}.json", "qa/lipsync-build/{key}.json"),
    "lipsync_asr": (16, "16-postprocess/lipsync-asr/{key}", "qa/lipsync-asr/{key}"),
    "post_lipsync_qa": (16, "16-postprocess/lipsync-qa/{key}.json", "qa/lipsync/{key}.json"),
    "sfx_manifest": (16, "16-postprocess/sfx/manifest.json", "production/sfx/manifest.json"),
    "sfx_wav": (16, "16-postprocess/sfx/{ep}/{sfx_id}.wav", "production/sfx/{ep}/{sfx_id}.wav"),
    "post_intermediates": (16, "16-postprocess/intermediates", "production/postprocess"),
    "post_evidence_dir": (16, "16-postprocess/evidence", "qa/postprocess"),
    "final_evidence": (16, "16-postprocess/evidence/final-evidence.json", "qa/final-evidence.json"),
    "delivery_media_dir": (16, "16-postprocess/delivery", "delivery"),
    "final_video": (16, "16-postprocess/delivery/final.mp4", "delivery/final.mp4"),
    "final_srt": (16, "16-postprocess/delivery/final.srt", "delivery/final.srt"),
    "editing_sheet": (16, "16-postprocess/delivery/editing-sheet.json", "delivery/editing-sheet.json"),
    # Stage 17
    "content_review": (17, "17-review/content-review.json", "qa/content-review.json"),
    "final_review": (17, "17-review/final-review.json", "qa/final-review.json"),
    "review_ep_md": (17, "17-review/{ep}-review.md", "review/{ep}-review.md"),
    # Stage 18
    "delivery_package_dir": (18, "18-delivery", "delivery"),
    "delivery_manifest": (18, "18-delivery/manifest.json", "delivery/manifest.json"),
    "delivery_checksums": (18, "18-delivery/checksums.sha256", "delivery/checksums.sha256"),
    "jianying_draft_dir": (18, "18-delivery/jianying", "jianying-drafts"),
}


def is_staged_layout(project: Path) -> bool:
    """Return True when ``project`` uses the numbered per-stage directory layout (v2)."""
    root = Path(project)
    meta_path = root / "project.json"
    if meta_path.is_file():
        try:
            meta = read_json(meta_path, {})
        except Exception:
            meta = {}
        if isinstance(meta, dict):
            version = str(meta.get("layout_version") or "").strip()
            if version == LAYOUT_VERSION_STAGED:
                return True
            if version == LAYOUT_VERSION_LEGACY:
                return False
    if any((root / folder).exists() for folder in STAGE_DIRS.values()):
        return True
    if any((root / marker).exists() for marker in _LEGACY_MARKERS):
        return False
    return False


def stage_dir_name(stage_id: int) -> str:
    if int(stage_id) not in STAGE_DIRS:
        raise ValueError("unknown stage_id: %s" % stage_id)
    return STAGE_DIRS[int(stage_id)]


def stage_dir(project: Path, stage_id: int) -> Path:
    return Path(project) / stage_dir_name(stage_id)


def stage_result_rel(project: Path, stage_id: int) -> str:
    if is_staged_layout(project):
        return "%s/stage-result.json" % stage_dir_name(stage_id)
    return "stage-%02d-result.json" % int(stage_id)


def stage_result_path(project: Path, stage_id: int) -> Path:
    return Path(project) / stage_result_rel(project, stage_id)


def artifact_rel(project: Path, name: str, **kwargs) -> str:
    if name not in ARTIFACT_MAP:
        raise KeyError("unknown artifact layout key: " + name)
    _, staged_tpl, legacy_tpl = ARTIFACT_MAP[name]
    template = staged_tpl if is_staged_layout(project) else legacy_tpl
    return template.format(**kwargs) if kwargs else template


def artifact_path(project: Path, name: str, **kwargs) -> Path:
    rel = artifact_rel(project, name, **kwargs)
    return Path(project) if rel == "." else Path(project) / rel


def production_episodes(project: Path) -> Optional[List[str]]:
    """Optional episode subset for stages 7-18 (e.g. produce EP001 after full-series stages 1-6)."""
    env_val = os.environ.get("STORY2DRAMA_EPISODES", "").strip()
    if env_val:
        items = [part.strip() for part in env_val.split(",") if part.strip()]
        if items:
            return items
    state_path = Path(project) / "pipeline_state.json"
    if state_path.is_file():
        try:
            state = read_json(state_path, {})
        except Exception:
            state = {}
        if isinstance(state, dict) and isinstance(state.get("production_episodes"), list):
            items = [str(item).strip() for item in state["production_episodes"] if str(item).strip()]
            if items:
                return items
    return None


def _filter_by_episodes(paths: List[Path], allowed: Optional[List[str]], is_spec: bool = False) -> List[Path]:
    if not allowed:
        return paths
    allowed_set = set(allowed)
    result = []
    for path in paths:
        if is_spec:
            name = path.name
            ep = name[len("h3-"):-len(".show.json")] if name.startswith("h3-") and name.endswith(".show.json") else ""
        else:
            ep = path.parent.name
        if ep in allowed_set:
            result.append(path)
    return result


def glob_scripts(project: Path, production: bool = False) -> List[Path]:
    root = Path(project)
    pattern = "06-script/EP*/script.json" if is_staged_layout(root) else "episodes/*/script.json"
    paths = sorted(root.glob(pattern))
    return _filter_by_episodes(paths, production_episodes(root)) if production else paths


def glob_shows(project: Path, production: bool = False) -> List[Path]:
    root = Path(project)
    pattern = "11-storyboard/EP*/show.json" if is_staged_layout(root) else "episodes/*/show.json"
    paths = sorted(root.glob(pattern))
    return _filter_by_episodes(paths, production_episodes(root)) if production else paths


def glob_h3_specs(project: Path, production: bool = False) -> List[Path]:
    root = Path(project)
    if is_staged_layout(root):
        paths = [p for p in sorted(root.glob("12-video-prompts/h3-*.show.json"))
                 if p.name != "h3-smoke.show.json"]
    else:
        paths = [p for p in sorted(root.glob("h3-*.show.json")) if p.name != "h3-smoke.show.json"]
    return _filter_by_episodes(paths, production_episodes(root), is_spec=True) if production else paths


def ensure_initial_dirs(project: Path, staged: bool = True) -> None:
    root = Path(project)
    if staged:
        for folder in STAGE_DIRS.values():
            (root / folder).mkdir(parents=True, exist_ok=True)
        for sub in ("03-init/source", "03-init/chapters", "archive"):
            (root / sub).mkdir(parents=True, exist_ok=True)
    else:
        for directory in [
            "source", "source-analysis/chapters", "story", "episodes",
            "assets/prompts", "assets/generated", "production/previz",
            "production/videos", "prompts", "qa/shots", "runtime", "delivery", "archive",
        ]:
            (root / directory).mkdir(parents=True, exist_ok=True)


def planning_cache_path(project: Path, task: str, key: str) -> Path:
    """Place stage-4 vs stage-5 screenplay caches inside their respective stage dirs."""
    if is_staged_layout(project):
        stage_key = "stage05_cache_dir" if task in ("season", "outline") else "stage04_cache_dir"
        return artifact_path(project, stage_key) / task / (key + ".json")
    return Path(project) / "runtime/screenplay-planning" / task / (key + ".json")


def archive_targets_from_stage(project: Path, first_stage: int) -> List[str]:
    """Return every project-relative path/dir to archive when rebuilding from ``first_stage``."""
    if is_staged_layout(project):
        return [STAGE_DIRS[stage_id] for stage_id in range(first_stage, 19)]
    names = ["episodes", "canon.json", "assets/catalog.json", "assets/prompts",
             "assets/generated", "prompts", "production", "qa", "delivery"]
    if first_stage == 4:
        names.append("source-analysis")
    names.append("story" if first_stage <= 5 else "story/continuity-ledger.json")
    names.extend("stage-%02d-result.json" % stage_id for stage_id in range(first_stage, 19))
    return names


def stage_contract_path(project: Path, stage_id: int) -> Path:
    if stage_id == 11:
        return artifact_path(project, "stage11_contract")
    if stage_id == 12:
        return artifact_path(project, "stage12_contract")
    return stage_dir(project, stage_id) / "contract-check.json" if is_staged_layout(project) \
        else Path(project) / ("qa/stage-%02d-contract.json" % stage_id)
