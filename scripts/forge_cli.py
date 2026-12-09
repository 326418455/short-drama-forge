#!/usr/bin/env python3
"""short-drama-forge unified CLI entry point.

Drives the standalone 18-stage recoverable short-drama pipeline with:
- Dual mode execution (--auto vs --review-gates + hash-bound approve tokens)
- Optional 00-benchmark quantitative reference breakdown
- Cross-provider independent review (REV-NNN issue cards + hook protection)
- Asset governance, 12-rule H3 visual/pacing lint, dialogue AI-smell & compliance
- Acoustic F0 voice audit, Blender 4.5.9 white-model proxies, two-pass -16 LUFS
  loudness verification, and --plan-only editing pre-check.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import approval_gates
import asset_governance
import compliance_scanner
import generation_budget
import h3_locator
import independent_review
import novel_to_drama as ntd
import postprocess
import script_lint
import voice_f0_audit
from configuration import (
    CONFIG_ENV,
    compliance_settings,
    config_path,
    load_configuration,
    voice_f0_settings,
)
from pipeline_io import read_json, write_json
from stage_layout import artifact_path, artifact_rel, glob_scripts, glob_shows


def _cmd_init(args: argparse.Namespace) -> int:
    rc = ntd.init_project(args)
    if rc != 0:
        return rc
    project = Path(args.project).resolve()
    meta_path = project / "project.json"
    meta = read_json(meta_path, {})
    meta["skill"] = "short-drama-forge"
    meta["genre_track"] = args.genre
    if getattr(args, "director_style", None):
        meta["director_style"] = args.director_style
    meta["review_gates"] = bool(args.review_gates)
    meta["skip_previz"] = bool(args.skip_previz)
    if args.lipsync_engine:
        meta["lipsync_engine"] = args.lipsync_engine
    write_json(meta_path, meta)
    return 0


def _cmd_approve(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    token = approval_gates.write_approval(
        project,
        stage_id=args.stage,
        approved_by=args.by,
        note=args.note or "",
        mode="human",
    )
    print(json.dumps({"status": "approved", "token": token}, ensure_ascii=False, indent=2))
    return 0


def _cmd_benchmark(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    videos = [Path(v) for v in (getattr(args, "video", None) or []) if v]
    if videos:
        import video_breakdown
        srts = [Path(s) for s in (getattr(args, "srt", None) or []) if s]
        res = video_breakdown.write_benchmark_from_videos(
            project,
            videos,
            title=args.title,
            srt_paths=srts,
            source_tier=args.source_tier,
            platform=args.platform,
            threshold=float(getattr(args, "threshold", 0.28) or 0.28),
            transferable=[p.strip() for p in (args.transferable or "").split(";") if p.strip()],
            non_transferable=[p.strip() for p in (args.non_transferable or "").split(";") if p.strip()],
            notes=args.notes or "",
            make_contact_sheet=not bool(getattr(args, "no_contact_sheet", False)),
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    card = {
        "schema_version": "2.0",
        "reference_title": args.title,
        "source_tier": args.source_tier,
        "target_platform": args.platform,
        "measurement_mode": "manual",
        "metrics": {
            "avg_shot_seconds": args.avg_shot_seconds,
            "first_hook_seconds": args.first_hook_seconds,
            "dialogue_chars_per_sec": args.dialogue_density,
        },
        "pacing_anchors": {
            "target_avg_shot_seconds": args.avg_shot_seconds,
            "avg_shot_tolerance_ratio": 0.35,
            "target_dialogue_chars_per_sec": args.dialogue_density,
        },
        "transferable_patterns": [p.strip() for p in (args.transferable or "").split(";") if p.strip()],
        "non_transferable_elements": [p.strip() for p in (args.non_transferable or "").split(";") if p.strip()],
        "notes": args.notes or "",
    }
    card_path = project / "00-benchmark" / "benchmark-card.json"
    md_path = project / "00-benchmark" / "benchmark-card.md"
    write_json(card_path, card)
    md_lines = [
        f"# 对标情报卡 · {card['reference_title']}",
        "",
        f"- 信源分级：{card['source_tier']}",
        f"- 目标平台：{card['target_platform']}",
        f"- 平均镜长：{card['metrics']['avg_shot_seconds']}s · 黄金钩子：{card['metrics']['first_hook_seconds']}s · 对白密度：{card['metrics']['dialogue_chars_per_sec']} 字/秒",
        "",
        "## 可迁移结构点",
        *([f"- {x}" for x in card["transferable_patterns"]] or ["- （待补充）"]),
        "",
        "## 不可迁移点（防照抄红线）",
        *([f"- {x}" for x in card["non_transferable_elements"]] or ["- （待补充）"]),
        "",
    ]
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    print(json.dumps({"status": "passed", "benchmark_card": str(card_path), "benchmark_md": str(md_path)}, ensure_ascii=False, indent=2))
    return 0


def _cmd_lint(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    report: Dict[str, Any] = {"project": str(project), "checks": {}}

    # 1. Premise gates
    premise_file = artifact_path(project, "premise_json")
    if premise_file.is_file():
        report["checks"]["premise"] = script_lint.validate_premise_gates(read_json(premise_file, {}))

    # 2. Asset governance
    canon_file = artifact_path(project, "canon")
    if canon_file.is_file():
        ep_cnt = int((read_json(project / "project.json", {}).get("episodes") or {}).get("count") or 1)
        report["checks"]["asset_governance"] = asset_governance.validate_asset_governance(
            read_json(canon_file, {}), episode_count=ep_cnt
        )

    # 3. Script compliance + dialogue AI-smell
    comp_cfg = compliance_settings()
    script_reports = []
    for sp in glob_scripts(project):
        scr = read_json(sp, {})
        ep = str(scr.get("episode_id") or sp.parent.name)
        script_reports.append({
            "episode_id": ep,
            "dialogue_lint": script_lint.lint_dialogue_naturalness(scr),
            "compliance": compliance_scanner.scan_script(scr, config=comp_cfg),
        })
    report["checks"]["scripts"] = script_reports

    # 4. Storyboard 12+ rule lint (with benchmark pacing anchors)
    bench_card = read_json(project / "00-benchmark" / "benchmark-card.json", None)
    sb_reports = []
    for sp in glob_shows(project):
        show = read_json(sp, {})
        ep = str(show.get("episode_id") or sp.parent.name)
        scr = read_json(artifact_path(project, "script_json", ep=ep), {})
        dec = read_json(artifact_path(project, "director_decision", ep=ep), {})
        sb_reports.append(script_lint.lint_storyboard(show, script=scr, director_decision=dec, benchmark_card=bench_card))
    report["checks"]["storyboards"] = sb_reports

    # 4b. Character Visual Diversity Anti-Cloning Matrix
    if canon_file.is_file():
        import director_rules
        canon_data = read_json(canon_file, {})
        raw_chars = canon_data.get("characters") or []
        char_list = list(raw_chars.values()) if isinstance(raw_chars, dict) else (raw_chars if isinstance(raw_chars, list) else [])
        if char_list:
            report["checks"]["character_diversity"] = director_rules.audit_character_diversity(char_list)

    # 4c. Pre-delivery C-series Prompt Static Check
    prompts_idx_file = artifact_path(project, "prompts_index")
    if prompts_idx_file.is_file():
        import director_rules
        import prompt_static_check
        meta = read_json(project / "project.json", {})
        fmt = meta.get("format") if isinstance(meta.get("format"), dict) else {}
        shots_lookup = {}
        for sp in glob_shows(project):
            sh = read_json(sp, {})
            ep_id = str(sh.get("episode_id") or sp.parent.name)
            for s in sh.get("shots") or []:
                if isinstance(s, dict) and s.get("shot_id"):
                    shots_lookup[(ep_id, str(s["shot_id"]))] = s
        preset = director_rules.get_director_style(
            style_id=meta.get("director_style"),
            genre=str(meta.get("genre_track") or "drama"),
        )
        report["checks"]["prompt_static_check"] = prompt_static_check.check_prompts_batch(
            read_json(prompts_idx_file, []),
            shots_lookup,
            aspect_ratio=str(fmt.get("aspect_ratio") or "9:16"),
            fps=float(fmt.get("fps") or 24.0),
            director_style=preset,
        )

    # 5. Voice F0 audit if TTS manifest exists
    tts_manifest = artifact_path(project, "tts_manifest")
    if tts_manifest.is_file():
        t_data = read_json(tts_manifest, {})
        entries = []
        for item in t_data.get("items") or []:
            if isinstance(item, dict) and item.get("path"):
                entries.append({
                    "character": item.get("speaker") or item.get("character") or "",
                    "wav_path": str(project / item["path"]),
                    "scene_id": item.get("scene_id") or "GLOBAL",
                    "line_id": item.get("line_id") or "",
                })
        f0_cfg = voice_f0_settings()
        report["checks"]["voice_f0"] = voice_f0_audit.audit_voice_consistency(
            entries,
            max_same_char_semitones=float(f0_cfg.get("max_same_char_semitones", 2.0)),
            min_distinct_char_semitones=float(f0_cfg.get("min_distinct_char_semitones", 3.0)),
            min_distinct_hz=float(f0_cfg.get("min_distinct_hz", 25.0)),
        )

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _cmd_plan_check(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    result = postprocess.plan_only_check(ntd, project)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "PASS" else 1


def _cmd_models_audit(args: argparse.Namespace) -> int:
    cfg = load_configuration()
    local = h3_locator.audit_local_tools(cfg)
    result: Dict[str, Any] = {
        "config_file": str(config_path()),
        "local_audit": local,
    }
    if not args.local_only:
        try:
            import remote_models
            result["remote_audit"] = remote_models.audit_remote()
        except Exception as exc:
            result["remote_audit_error"] = f"{type(exc).__name__}: {exc}"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    state = ntd.load_state(project)
    approvals = {}
    for st in approval_gates.REVIEW_GATE_STAGES:
        p = approval_gates.approval_path(project, st)
        if p.is_file():
            approvals[f"stage_{st:02d}"] = read_json(p, {})
    payload = {
        "project": str(project),
        "config_file": str(config_path()),
        "state": state,
        "approvals": approvals,
        "local_tools": h3_locator.audit_local_tools(),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_dashboard(args: argparse.Namespace) -> int:
    import studio_dashboard
    project = Path(args.project).resolve()
    if args.serve:
        studio_dashboard.serve_readonly_studio(project, port=args.port)
        return 0
    out = Path(args.out).resolve() if args.out else None
    res = studio_dashboard.build_studio_dashboard(project, stage_id=args.stage, out_path=out)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_export_jianying(args: argparse.Namespace) -> int:
    import jianying_export
    project = Path(args.project).resolve()
    out = Path(args.out).resolve() if args.out else None
    res = jianying_export.export_jianying_draft(project, out_zip=out, episode_id=args.episode)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_cost_preview(args: argparse.Namespace) -> int:
    import cost_preview
    project = Path(args.project).resolve()
    res = cost_preview.build_cost_preview(project, args.stage)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_confirm_cost(args: argparse.Namespace) -> int:
    import cost_preview
    project = Path(args.project).resolve()
    res = cost_preview.confirm_cost_preview(
        project, args.stage, args.code, confirmed_by=args.by, note=args.note or ""
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_static_check(args: argparse.Namespace) -> int:
    import director_rules
    import prompt_static_check
    project = Path(args.project).resolve()
    prompts_idx_file = artifact_path(project, "prompts_index")
    if not prompts_idx_file.is_file():
        print(json.dumps({"status": "FAIL", "error": "prompts_index_not_found"}, ensure_ascii=False, indent=2))
        return 1
    prompts = read_json(prompts_idx_file, [])
    meta = read_json(project / "project.json", {})
    fmt = meta.get("format") if isinstance(meta.get("format"), dict) else {}
    shots_lookup = {}
    for sp in glob_shows(project):
        sh = read_json(sp, {})
        ep_id = str(sh.get("episode_id") or sp.parent.name)
        for s in sh.get("shots") or []:
            if isinstance(s, dict) and s.get("shot_id"):
                shots_lookup[(ep_id, str(s["shot_id"]))] = s
    preset = director_rules.get_director_style(
        style_id=meta.get("director_style"),
        genre=str(meta.get("genre_track") or "drama"),
    )
    res = prompt_static_check.check_prompts_batch(
        prompts,
        shots_lookup,
        aspect_ratio=str(fmt.get("aspect_ratio") or "9:16"),
        fps=float(fmt.get("fps") or 24.0),
        director_style=preset,
        autofix=bool(args.autofix),
    )
    if args.autofix and res.get("autofix_applied_count"):
        write_json(prompts_idx_file, prompts)
        for item in prompts:
            if isinstance(item, dict) and item.get("shot_id"):
                ptxt = artifact_path(project, "prompt_txt", ep=item.get("episode_id", "EP001"), shot_id=item["shot_id"])
                ptxt.parent.mkdir(parents=True, exist_ok=True)
                ptxt.write_text(str(item.get("prompt") or ""), encoding="utf-8")
    write_json(artifact_path(project, "prompt_static_check"), res)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("status") != "FAIL" else 1


def _cmd_visual_qa(args: argparse.Namespace) -> int:
    import video_visual_qa
    project = Path(args.project).resolve()
    frames_root = artifact_path(project, "qa_frames_dir", label="__dummy__").parent
    reports = []
    if frames_root.is_dir():
        for shot_dir in sorted(p for p in frames_root.iterdir() if p.is_dir()):
            pngs = [shot_dir / n for n in ("first.png", "middle.png", "last.png") if (shot_dir / n).is_file()]
            if not pngs:
                pngs = sorted(shot_dir.glob("*.png"))[:5]
            if not pngs:
                continue
            rep = video_visual_qa.run_shot_visual_qa(pngs, expect_real_scene=True)
            rep["label"] = shot_dir.name
            reports.append(rep)
    failed = [r for r in reports if r.get("status") == "FAIL"]
    payload = {
        "project": str(project),
        "status": "FAIL" if failed else "PASS",
        "checked_shots": len(reports),
        "failed_shots": len(failed),
        "subtitle_hits": [r["label"] for r in reports if r.get("burned_in_subtitle_frames", 0) > 0],
        "gray_backdrop_hits": [r["label"] for r in reports if r.get("gray_backdrop_frames", 0) > 0],
        "shots": reports,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if not failed else 1


def _cmd_director_styles(args: argparse.Namespace) -> int:
    import director_rules
    if args.id:
        print(json.dumps(director_rules.get_director_style(style_id=args.id), ensure_ascii=False, indent=2))
    else:
        print(json.dumps({"styles": director_rules.list_director_styles()}, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="short-drama-forge：独立 18 阶段短剧全自动与精修双模流水线")
    parser.add_argument("--config", help="配置文件路径（默认读取本目录 config.local.jsonc）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="初始化项目")
    p_init.add_argument("--novel", required=True)
    p_init.add_argument("--project", required=True)
    p_init.add_argument("--title", required=True)
    p_init.add_argument("--episode-count", type=int)
    p_init.add_argument("--adaptation-mode", choices=("compress", "one-to-one"), default="compress")
    p_init.add_argument("--layout", choices=("staged", "legacy"), default="staged")
    p_init.add_argument("--target-seconds", type=int, default=90)
    p_init.add_argument("--aspect-ratio", default="9:16")
    p_init.add_argument("--width", type=int, default=768)
    p_init.add_argument("--height", type=int, default=1344)
    p_init.add_argument("--fps", type=int, default=24)
    p_init.add_argument("--language", default="zh-CN")
    p_init.add_argument("--overwrite", action="store_true")
    p_init.add_argument("--genre", choices=("drama", "action", "xuanhuan"), default="drama", help="主叙事/动作轨道")
    p_init.add_argument("--director-style", help="导演风格参数库预设ID（如 xu_ke / wong_kar_wai / lu_yang / short_drama_sharp / guoman_3d_epic）")
    p_init.add_argument("--review-gates", action="store_true", help="默认启用关键节点人工审批门")
    p_init.add_argument("--skip-previz", action="store_true", help="纯文戏项目跳过 Blender 白模渲染")
    p_init.add_argument("--lipsync-engine", choices=("wav2lip", "latentsync"), default="wav2lip")

    p_bench = sub.add_parser("benchmark", help="可选前置：创建 00-benchmark 对标情报卡（支持真实视频自动拉片测量）")
    p_bench.add_argument("--project", required=True)
    p_bench.add_argument("--title", required=True, help="对标剧名")
    p_bench.add_argument("--video", nargs="+", help="对标视频路径（提供后自动用 ffmpeg 拉片测镜长/切点/音频节奏/接触表）")
    p_bench.add_argument("--srt", nargs="+", help="可选：与 --video 对应的字幕文件（用于测真实对白字数密度）")
    p_bench.add_argument("--threshold", type=float, default=0.28, help="场景切点检测阈值（默认 0.28）")
    p_bench.add_argument("--no-contact-sheet", action="store_true", help="拉片时不生成分镜缩略图接触表")
    p_bench.add_argument("--source-tier", choices=("T1", "T1.5", "T2"), default="T1")
    p_bench.add_argument("--platform", default="抖音/红果")
    p_bench.add_argument("--avg-shot-seconds", type=float, default=3.2)
    p_bench.add_argument("--first-hook-seconds", type=float, default=3.0)
    p_bench.add_argument("--dialogue-density", type=float, default=3.5)
    p_bench.add_argument("--transferable", default="", help="可迁移点，分号分隔")
    p_bench.add_argument("--non-transferable", default="", help="不可迁移点，分号分隔")
    p_bench.add_argument("--notes", default="")

    p_run = sub.add_parser("run", help="运行流水线（支持 --auto 与 --review-gates 双模式）")
    p_run.add_argument("--project", required=True)
    p_run.add_argument("--auto", action="store_true", help="全自动模式（仍强制执行硬门禁与三次止损）")
    p_run.add_argument("--review-gates", action="store_true", help="精品精修模式：在 5/6/7/9/12/14/17 阶段暂停等待 approve")
    p_run.add_argument("--from-stage", type=int)
    p_run.add_argument("--to-stage", type=int)
    p_run.add_argument("--episodes", help="限定制作集号，如 EP001,EP002")
    p_run.add_argument("--force", action="store_true")
    p_run.add_argument("--skip-previz", action="store_true")

    p_app = sub.add_parser("approve", help="签署指定阶段的人工审批令牌（绑定产物 SHA-256）")
    p_app.add_argument("--project", required=True)
    p_app.add_argument("--stage", type=int, required=True, choices=approval_gates.REVIEW_GATE_STAGES)
    p_app.add_argument("--by", required=True, help="审阅人姓名/标识")
    p_app.add_argument("--note", default="", help="审批说明")

    p_lint = sub.add_parser("lint", help="独立运行资产治理、12 条节奏 lint、台词去 AI 味、合规与 F0 审计")
    p_lint.add_argument("--project", required=True)

    p_plan = sub.add_parser("plan-check", help="阶段 16 纸面剪辑预检（--plan-only）")
    p_plan.add_argument("--project", required=True)

    p_val = sub.add_parser("validate", help="校验项目契约")
    p_val.add_argument("--project", required=True)
    p_val.add_argument("--strict", action="store_true")

    p_st = sub.add_parser("status", help="查看进度、审批门与本地工具状态")
    p_st.add_argument("--project", required=True)

    p_ma = sub.add_parser("models-audit", help="巡检本地工具（H3LITE/Blender/ffmpeg）与 233 模型仓")
    p_ma.add_argument("--local-only", action="store_true", help="仅体检本机工具与配置，不连 SSH")

    p_exp = sub.add_parser("export", help="校验并导出成片与完整审计清单")
    p_exp.add_argument("--project", required=True)
    p_exp.add_argument("--out", required=True)

    p_dash = sub.add_parser("dashboard", help="生成离线单文件 HTML 创作台看板，或启动本地只读 HTTP 创作台")
    p_dash.add_argument("--project", required=True)
    p_dash.add_argument("--stage", type=int, choices=(6, 11, 16), help="按阶段目录输出看板（6/11/16）")
    p_dash.add_argument("--out", help="自定义 HTML 输出路径")
    p_dash.add_argument("--serve", action="store_true", help="启动 127.0.0.1 只读本地创作台 HTTP 服务")
    p_dash.add_argument("--port", type=int, default=8765)

    p_jy = sub.add_parser("export-jianying", help="零依赖导出剪映专业版草稿 ZIP 包（支持单集或整剧）")
    p_jy.add_argument("--project", required=True)
    p_jy.add_argument("--out", help="自定义 ZIP 输出路径（默认写入 18-delivery/jianying/）")
    p_jy.add_argument("--episode", help="可选：只导出指定集号，如 EP001")

    p_cp = sub.add_parser("cost-preview", help="生成阶段 9（生图）或阶段 14（视频）的成本与算力预览清单")
    p_cp.add_argument("--project", required=True)
    p_cp.add_argument("--stage", type=int, required=True, choices=(9, 13, 14))

    p_cc = sub.add_parser("confirm-cost", help="用内容绑定确认码签署成本预览回执")
    p_cc.add_argument("--project", required=True)
    p_cc.add_argument("--stage", type=int, required=True, choices=(9, 13, 14))
    p_cc.add_argument("--code", required=True, help="8 位确认码或完整 CONFIRM STAGE.. 字符串")
    p_cc.add_argument("--by", default="creator")
    p_cc.add_argument("--note", default="")

    p_sc = sub.add_parser("static-check", help="运行出稿前 C 系提示词静态机检（可选 --autofix 自动清洗否定词与工程词）")
    p_sc.add_argument("--project", required=True)
    p_sc.add_argument("--autofix", action="store_true")

    p_vqa = sub.add_parser("visual-qa", help="扫描阶段 15 抽帧，拦截 AI 内生乱码字幕与纯灰棚拍背景泄露")
    p_vqa.add_argument("--project", required=True)

    p_ds = sub.add_parser("director-styles", help="查看导演风格参数库预设（11 槽位）")
    p_ds.add_argument("--id", help="指定导演风格 ID 查看全部 11 槽位参数")

    return parser


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.config:
        os.environ[CONFIG_ENV] = str(Path(args.config).expanduser().resolve())
    if args.command == "init":
        return _cmd_init(args)
    if args.command == "benchmark":
        return _cmd_benchmark(args)
    if args.command == "run":
        return ntd.run_pipeline(args)
    if args.command == "approve":
        return _cmd_approve(args)
    if args.command == "lint":
        return _cmd_lint(args)
    if args.command == "plan-check":
        return _cmd_plan_check(args)
    if args.command == "validate":
        res = ntd.validate_project(Path(args.project).resolve(), strict=args.strict)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("status") == "PASS" else 1
    if args.command == "status":
        return _cmd_status(args)
    if args.command == "models-audit":
        return _cmd_models_audit(args)
    if args.command == "export":
        return ntd.export_project(Path(args.project).resolve(), Path(args.out).resolve())
    if args.command == "dashboard":
        return _cmd_dashboard(args)
    if args.command == "export-jianying":
        return _cmd_export_jianying(args)
    if args.command == "cost-preview":
        return _cmd_cost_preview(args)
    if args.command == "confirm-cost":
        return _cmd_confirm_cost(args)
    if args.command == "static-check":
        return _cmd_static_check(args)
    if args.command == "visual-qa":
        return _cmd_visual_qa(args)
    if args.command == "director-styles":
        return _cmd_director_styles(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
