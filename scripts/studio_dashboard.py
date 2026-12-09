"""Offline single-file HTML Studio Dashboard + optional loopback read-only HTTP server.

Combines manju-laoli's zero-dependency single-file offline HTML board (`build_board_lite.py`)
with drama-skills' interactive read-only creator studio (`dashboard_server.py`):
- Automatically generated after Stage 6 (Script & Dialogue), Stage 11 (Storyboard, TTS &
  Voice F0), and Stage 16 (QA Frames, Grid/Motion, Lip-Sync, Loudness & Final Video).
- Double-clickable offline `.html` with embedded CSS/JS, dark/light toggle, search/filter,
  copyable prompts, inline `<audio>` players for TTS WAVs, QA frame gallery, and metrics.
- Optional `--serve` launches a loopback-only (`127.0.0.1`) read-only HTTP server so audio
  and video seeking works smoothly in any browser without CORS/file:// restrictions.
"""

from __future__ import annotations

import html as html_lib
import json
import os
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

from pipeline_io import read_json
from stage_layout import artifact_path, artifact_rel, glob_scripts, glob_shows


def _rel_link(target: Path, html_dir: Path) -> str:
    try:
        return os.path.relpath(target.resolve(), html_dir.resolve()).replace("\\", "/")
    except Exception:
        return target.as_posix()


def collect_project_snapshot(project: Path, html_out: Path) -> Dict[str, Any]:
    """Read project artifacts tolerantly (missing files degrade cleanly, never crash)."""
    root = Path(project).resolve()
    html_dir = html_out.resolve().parent

    meta = read_json(root / "project.json", {})
    state = read_json(root / "pipeline_state.json", {})
    benchmark = read_json(root / "00-benchmark" / "benchmark-card.json", {})
    premise = read_json(artifact_path(root, "premise_json"), {})
    style_lock = read_json(artifact_path(root, "style_lock"), {})
    canon = read_json(artifact_path(root, "canon"), {})
    diversity = read_json(artifact_path(root, "diversity_matrix"), {})
    asset_manifest = read_json(artifact_path(root, "asset_manifest"), {})
    f0_audit = read_json(artifact_path(root, "voice_f0_audit"), {})
    static_check = read_json(artifact_path(root, "prompt_static_check"), {})
    cost09 = read_json(artifact_path(root, "stage09_cost_preview"), {})
    cost13 = read_json(artifact_path(root, "stage13_cost_preview"), {})
    final_evidence = read_json(artifact_path(root, "final_evidence"), {})
    editing_sheet = read_json(artifact_path(root, "editing_sheet"), {})
    final_review = read_json(artifact_path(root, "final_review"), {})

    # Episodes: scripts + storyboards + lint + prompts
    scripts: List[Dict[str, Any]] = []
    for sp in glob_scripts(root):
        scr = read_json(sp, {})
        ep = str(scr.get("episode_id") or sp.parent.name)
        scripts.append({
            "episode_id": ep,
            "title": scr.get("title") or ep,
            "scenes": scr.get("scenes") or [],
            "dialogue_review": read_json(artifact_path(root, "dialogue_review", ep=ep), {}),
            "compliance": read_json(artifact_path(root, "script_compliance", ep=ep), {}),
        })

    # TTS manifest lookup by line_id
    tts_manifest = read_json(artifact_path(root, "tts_manifest"), {})
    tts_by_line: Dict[str, str] = {}
    for item in (tts_manifest.get("items") or []):
        if isinstance(item, dict) and item.get("line_id") and item.get("path"):
            p = root / str(item["path"])
            if p.is_file():
                tts_by_line[str(item["line_id"])] = _rel_link(p, html_dir)

    # Prompts index lookup
    prompts_index = read_json(artifact_path(root, "prompts_index"), [])
    prompt_by_ep_shot: Dict[str, str] = {}
    for item in (prompts_index if isinstance(prompts_index, list) else []):
        if isinstance(item, dict):
            key = f"{item.get('episode_id') or 'EP001'}/{item.get('shot_id')}"
            prompt_by_ep_shot[key] = str(item.get("prompt") or "")

    storyboards: List[Dict[str, Any]] = []
    for sp in glob_shows(root):
        show = read_json(sp, {})
        ep = str(show.get("episode_id") or sp.parent.name)
        enriched_shots = []
        for sh in show.get("shots") or []:
            if not isinstance(sh, dict):
                continue
            sid = str(sh.get("shot_id") or sh.get("id") or "")
            key = f"{ep}/{sid}"
            # Resolve TTS audio path
            audio_rel = None
            for dl in sh.get("dialogue") or []:
                if isinstance(dl, dict):
                    lid = str(dl.get("line_id") or "")
                    if lid in tts_by_line:
                        audio_rel = tts_by_line[lid]
                        break
                    tpath = (dl.get("tts") or {}).get("path") if isinstance(dl.get("tts"), dict) else None
                    if tpath and (root / str(tpath)).is_file():
                        audio_rel = _rel_link(root / str(tpath), html_dir)
                        break
            wm = sh.get("white_model") if isinstance(sh.get("white_model"), dict) else None
            wm_link = _rel_link(root / wm["proxy"], html_dir) if wm and wm.get("proxy") and (root / wm["proxy"]).is_file() else None
            enriched_shots.append({
                "shot_id": sid,
                "scene_id": sh.get("scene_id") or "",
                "duration": float(sh.get("duration") or 0.0),
                "shot_size": sh.get("shot_size") or "",
                "camera_move": sh.get("camera_move") or "",
                "context_id": sh.get("context_id") or "",
                "shot_category": sh.get("shot_category") or "drama",
                "route": sh.get("route") or "ref2va",
                "primary_action": sh.get("primary_action") or sh.get("visual") or "",
                "dialogue": sh.get("dialogue") or [],
                "screen_texts": sh.get("screen_texts") or [],
                "tts_audio": audio_rel,
                "whitemodel_proxy": wm_link,
                "prompt": prompt_by_ep_shot.get(key, ""),
            })
        storyboards.append({
            "episode_id": ep,
            "shots": enriched_shots,
            "shot_groups": show.get("shot_groups") or [],
            "lint": read_json(artifact_path(root, "script_lint", ep=ep), {}),
            "director_decision": read_json(artifact_path(root, "director_decision", ep=ep), {}),
        })

    # Assets with image links
    assets_list: List[Dict[str, Any]] = []
    for a in (asset_manifest.get("assets") or []):
        if not isinstance(a, dict):
            continue
        p = root / str(a.get("path") or "")
        assets_list.append({
            "asset_id": a.get("asset_id"),
            "image_id": a.get("image_id"),
            "kind": a.get("kind"),
            "reference_role": a.get("reference_role"),
            "styling_name": a.get("styling_name"),
            "face_anchor_image_id": a.get("face_anchor_image_id"),
            "status": a.get("status"),
            "img_src": _rel_link(p, html_dir) if p.is_file() else None,
        })

    # Stage 15 QA shot records + frames + grid/motion QA
    qa_shots: List[Dict[str, Any]] = []
    qa_dir = artifact_path(root, "qa_shots_dir")
    if qa_dir.is_dir():
        for qf in sorted(qa_dir.glob("*.json")):
            q = read_json(qf, {})
            if not isinstance(q, dict):
                continue
            frame_links = []
            frames_info = q.get("frames") if isinstance(q.get("frames"), dict) else {}
            for fp in (frames_info.get("files") or []):
                p = root / str(fp) if not Path(str(fp)).is_absolute() else Path(str(fp))
                if p.is_file():
                    frame_links.append(_rel_link(p, html_dir))
            qa_shots.append({
                "label": qf.stem,
                "episode_id": q.get("episode_id"),
                "shot_id": q.get("shot_id"),
                "status": q.get("status"),
                "errors": q.get("errors") or [],
                "warnings": q.get("warnings") or [],
                "grid_motion_qa": q.get("grid_motion_qa") or {},
                "lip_sync": q.get("lip_sync") or {},
                "frames": frame_links,
            })

    final_video = artifact_path(root, "final_video")
    final_video_link = _rel_link(final_video, html_dir) if final_video.is_file() else None
    jianying_dir = artifact_path(root, "jianying_draft_dir")
    jianying_zips = [
        {"name": z.name, "href": _rel_link(z, html_dir), "size_mb": round(z.stat().st_size / (1024 * 1024), 2)}
        for z in (sorted(jianying_dir.glob("*.zip")) if jianying_dir.is_dir() else [])
    ]

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "project": {
            "title": meta.get("title") or root.name,
            "project_id": meta.get("project_id") or root.name,
            "genre": meta.get("genre_track") or "drama",
            "director_style": meta.get("director_style") or "",
            "format": meta.get("format") or {},
        },
        "stages": state.get("stages") or [],
        "benchmark": benchmark,
        "premise": premise,
        "style_lock": style_lock,
        "canon_counts": {
            "characters": len(canon.get("characters") or []) if isinstance(canon, dict) else 0,
            "scenes": len(canon.get("scenes") or canon.get("locations") or []) if isinstance(canon, dict) else 0,
            "props": len(canon.get("props") or []) if isinstance(canon, dict) else 0,
        },
        "diversity": diversity,
        "assets": assets_list,
        "scripts": scripts,
        "storyboards": storyboards,
        "f0_audit": f0_audit,
        "static_check": static_check,
        "cost_previews": {"stage_09": cost09, "stage_13": cost13},
        "qa_shots": qa_shots,
        "final_evidence": final_evidence,
        "final_review": final_review,
        "editing_sheet": editing_sheet,
        "final_video": final_video_link,
        "jianying_zips": jianying_zips,
    }


_DASHBOARD_HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__ · Short-Drama Forge 创作台</title>
<style>
:root {
  --bg: #0f1117; --panel: #171a23; --panel-2: #1f2430; --border: #2c3344;
  --text: #e6eaf2; --muted: #94a3b8; --accent: #38bdf8; --ok: #22c55e;
  --warn: #f59e0b; --fail: #ef4444; --pill: #232a3a;
}
[data-theme="light"] {
  --bg: #f8fafc; --panel: #ffffff; --panel-2: #f1f5f9; --border: #cbd5e1;
  --text: #0f172a; --muted: #475569; --accent: #0284c7; --ok: #16a34a;
  --warn: #d97706; --fail: #dc2626; --pill: #e2e8f0;
}
* { box-sizing: border-box; }
body { margin: 0; font-family: "Microsoft YaHei", "PingFang SC", system-ui, -apple-system, sans-serif;
       background: var(--bg); color: var(--text); line-height: 1.55; }
header { position: sticky; top: 0; z-index: 20; background: var(--panel); border-bottom: 1px solid var(--border);
         padding: 12px 20px; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; }
h1 { margin: 0; font-size: 18px; }
.meta { font-size: 12px; color: var(--muted); }
.tabs { display: flex; flex-wrap: wrap; gap: 6px; padding: 12px 20px 0; border-bottom: 1px solid var(--border); background: var(--panel); }
.tab { padding: 8px 14px; border: 1px solid transparent; border-bottom: none; border-radius: 8px 8px 0 0;
       cursor: pointer; background: transparent; color: var(--muted); font-size: 13px; font-weight: 600; }
.tab.active { background: var(--bg); color: var(--accent); border-color: var(--border); }
main { max-width: 1380px; margin: 0 auto; padding: 18px 20px 60px; }
section.pane { display: none; }
section.pane.active { display: block; }
.grid { display: grid; gap: 14px; grid-template-columns: repeat(auto-fill, minmax(310px, 1fr)); }
.card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 14px; }
.card h3 { margin: 0 0 8px; font-size: 15px; display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; background: var(--pill); color: var(--text); }
.badge.PASS, .badge.passed { background: rgba(34,197,94,.18); color: var(--ok); }
.badge.WARN, .badge.residual { background: rgba(245,158,11,.18); color: var(--warn); }
.badge.FAIL, .badge.blocked, .badge.failed, .badge.suspected { background: rgba(239,68,68,.18); color: var(--fail); }
.stage-bar { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 16px; }
.stage-chip { font-size: 11px; padding: 4px 8px; border-radius: 6px; background: var(--panel-2); border: 1px solid var(--border); }
.timeline { display: flex; gap: 4px; overflow-x: auto; padding: 10px; background: var(--panel); border: 1px solid var(--border); border-radius: 10px; margin-bottom: 16px; }
.tl-shot { min-width: 72px; padding: 6px 8px; border-radius: 6px; background: var(--panel-2); border-left: 3px solid var(--accent); font-size: 11px; }
.tl-shot.action { border-left-color: var(--warn); }
pre.prompt { white-space: pre-wrap; word-break: break-word; background: var(--panel-2); padding: 10px; border-radius: 8px;
             font-size: 12px; max-height: 220px; overflow-y: auto; border: 1px solid var(--border); }
.btn { padding: 5px 10px; border-radius: 6px; border: 1px solid var(--border); background: var(--panel-2);
       color: var(--text); cursor: pointer; font-size: 12px; }
.btn:hover { border-color: var(--accent); color: var(--accent); }
table { width: 100%; border-collapse: collapse; font-size: 12px; }
th, td { text-align: left; padding: 7px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }
th { color: var(--muted); font-weight: 600; }
img.thumb { width: 100%; max-height: 220px; object-fit: cover; border-radius: 8px; background: #000; margin-bottom: 8px; }
.qa-frames { display: flex; gap: 6px; margin: 8px 0; }
.qa-frames img { width: 32%; border-radius: 6px; border: 1px solid var(--border); }
audio, video { width: 100%; margin-top: 6px; border-radius: 8px; }
.empty { padding: 24px; text-align: center; color: var(--muted); background: var(--panel); border: 1px dashed var(--border); border-radius: 10px; }
</style>
</head>
<body>
<header>
  <div>
    <h1>Short-Drama Forge · __TITLE__</h1>
    <div class="meta" id="header-meta"></div>
  </div>
  <div style="display:flex;gap:8px;align-items:center">
    <input id="search-box" type="search" placeholder="筛选镜头/台词/角色..." style="padding:6px 10px;border-radius:6px;border:1px solid var(--border);background:var(--panel-2);color:var(--text);font-size:12px">
    <button class="btn" onclick="toggleTheme()">切换明/暗色</button>
  </div>
</header>
<nav class="tabs">
  <button class="tab active" data-tab="overview">总览 &amp; 基准</button>
  <button class="tab" data-tab="scripts">剧本 &amp; 对白 (Stage 6)</button>
  <button class="tab" data-tab="assets">资产 &amp; 多造型 (Stage 7-9)</button>
  <button class="tab" data-tab="storyboard">分镜 &amp; TTS &amp; 提示词 (Stage 10-12)</button>
  <button class="tab" data-tab="qa">QA 抽帧 &amp; 口型 &amp; 成片 (Stage 15-18)</button>
</nav>
<main>
  <section id="pane-overview" class="pane active"></section>
  <section id="pane-scripts" class="pane"></section>
  <section id="pane-assets" class="pane"></section>
  <section id="pane-storyboard" class="pane"></section>
  <section id="pane-qa" class="pane"></section>
</main>
<script>
const DATA = __DATA_JSON__;

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function badge(st) {
  const s = String(st || "pending");
  return `<span class="badge ${esc(s)}">${esc(s)}</span>`;
}
function toggleTheme() {
  const cur = document.documentElement.getAttribute("data-theme");
  document.documentElement.setAttribute("data-theme", cur === "light" ? "dark" : "light");
}
function copyText(btn, text) {
  navigator.clipboard && navigator.clipboard.writeText(text).then(() => {
    const old = btn.textContent; btn.textContent = "已复制"; setTimeout(() => btn.textContent = old, 1200);
  });
}

document.querySelectorAll(".tab").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".pane").forEach(p => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById("pane-" + btn.dataset.tab).classList.add("active");
  });
});

const fmt = DATA.project.format || {};
document.getElementById("header-meta").textContent =
  `题材: ${DATA.project.genre || "drama"} | 画幅: ${fmt.aspect_ratio || "9:16"} (${fmt.width || 768}x${fmt.height || 1344} @ ${fmt.fps || 24}fps) | 导演风格: ${DATA.project.director_style || "默认"} | 生成时间: ${DATA.generated_at}`;

function renderOverview() {
  const stages = (DATA.stages || []).map(s =>
    `<span class="stage-chip">S${String(s.id).padStart(2,'0')} ${esc(s.name || '')} ${badge(s.status)}</span>`
  ).join("");
  const bm = DATA.benchmark || {};
  const anchors = bm.pacing_anchors || bm.metrics || {};
  const c09 = (DATA.cost_previews && DATA.cost_previews.stage_09) || {};
  const c13 = (DATA.cost_previews && DATA.cost_previews.stage_13) || {};
  document.getElementById("pane-overview").innerHTML = `
    <div class="stage-bar">${stages || '<span class="meta">暂无阶段记录</span>'}</div>
    <div class="grid">
      <div class="card">
        <h3>对标拉片锚点 (00-benchmark) ${bm.reference_title ? badge("已配置") : badge("可选")}</h3>
        <div class="meta">对标剧：${esc(bm.reference_title || "未配置")}</div>
        <table>
          <tr><th>平均镜长</th><td>${esc(anchors.target_avg_shot_seconds || anchors.avg_shot_seconds || "—")}s</td></tr>
          <tr><th>黄金前3s切镜</th><td>${esc(anchors.opening_3s_min_cuts || anchors.opening_3s_cuts || "—")}</td></tr>
          <tr><th>对白密度</th><td>${esc(anchors.target_dialogue_chars_per_sec || anchors.dialogue_chars_per_sec || "—")} 字/秒</td></tr>
        </table>
      </div>
      <div class="card">
        <h3>资产与静态机检概览</h3>
        <table>
          <tr><th>角色 / 场景 / 道具</th><td>${DATA.canon_counts.characters} / ${DATA.canon_counts.scenes} / ${DATA.canon_counts.props}</td></tr>
          <tr><th>角色防撞脸审计</th><td>${badge((DATA.diversity && DATA.diversity.status) || "未运行")}</td></tr>
          <tr><th>C系提示词静态检查</th><td>${badge((DATA.static_check && DATA.static_check.status) || "未运行")} (错 ${DATA.static_check.error_count || 0} / 警 ${DATA.static_check.warning_count || 0})</td></tr>
          <tr><th>跨镜声学 F0 审计</th><td>${badge((DATA.f0_audit && DATA.f0_audit.status) || "未运行")}</td></tr>
        </table>
      </div>
      <div class="card">
        <h3>生成成本预览</h3>
        <table>
          <tr><th>Stage 9 生图预估</th><td>${c09.summary ? `${c09.summary.pending_images} 张待生 · $${c09.summary.estimated_cost_usd} (确认码 ${esc(c09.confirm_code)})` : "未生成"}</td></tr>
          <tr><th>Stage 14 视频预估</th><td>${c13.summary ? `${c13.summary.total_shots} 镜 / ${c13.summary.total_video_seconds}s · 约 ${c13.summary.estimated_gpu_minutes} GPU分 · $${c13.summary.estimated_cost_usd}` : "未生成"}</td></tr>
          <tr><th>剪映草稿包</th><td>${(DATA.jianying_zips || []).map(z => `<a href="${esc(z.href)}" download>${esc(z.name)} (${z.size_mb}MB)</a>`).join("<br>") || "阶段 18 自动生成"}</td></tr>
        </table>
      </div>
    </div>`;
}

function renderScripts(filter) {
  if (!DATA.scripts || !DATA.scripts.length) {
    document.getElementById("pane-scripts").innerHTML = '<div class="empty">阶段 6 尚未产出分集剧本。</div>';
    return;
  }
  const f = (filter || "").toLowerCase();
  let html = "";
  for (const ep of DATA.scripts) {
    const scenesHtml = (ep.scenes || []).map((sc, i) => {
      const lines = (sc.dialogue || []).map(d =>
        `<div><strong>${esc(d.speaker || d.character || "")}</strong>：${esc(d.text || "")}</div>`
      ).join("");
      const blockText = `${sc.scene_id || ""} ${sc.location || ""} ${sc.action || ""} ${lines}`.toLowerCase();
      if (f && !blockText.includes(f)) return "";
      return `<div class="card" style="margin-bottom:10px">
        <h3>${esc(sc.scene_id || ("SC" + (i+1)))} · ${esc(sc.location || "")}</h3>
        <div class="meta">${esc(sc.action || sc.summary || "")}</div>
        <div style="margin-top:6px">${lines || '<span class="meta">（无台词动作场）</span>'}</div>
      </div>`;
    }).join("");
    html += `<h2>${esc(ep.episode_id)} · ${esc(ep.title)} ${badge((ep.compliance && ep.compliance.status) || "PASS")}</h2>${scenesHtml}`;
  }
  document.getElementById("pane-scripts").innerHTML = html || '<div class="empty">无匹配剧本内容。</div>';
}

function renderAssets(filter) {
  const f = (filter || "").toLowerCase();
  const cards = (DATA.assets || []).filter(a => !f || JSON.stringify(a).toLowerCase().includes(f)).map(a => `
    <div class="card">
      ${a.img_src ? `<img class="thumb" src="${esc(a.img_src)}" alt="${esc(a.image_id)}">` : '<div class="empty" style="padding:16px;margin-bottom:8px">待出图</div>'}
      <h3>${esc(a.image_id || a.asset_id)} ${badge(a.reference_role || a.kind)}</h3>
      <div class="meta">资产ID: ${esc(a.asset_id)} ${a.styling_name ? `| 造型: ${esc(a.styling_name)}` : ""} ${a.face_anchor_image_id ? `| 锁脸参考: ${esc(a.face_anchor_image_id)}` : ""}</div>
    </div>`).join("");
  const divRows = ((DATA.diversity && DATA.diversity.matrix) || []).map(r =>
    `<tr><td>${esc(r.name)}</td><td>${esc(r.face_shape_bucket)}</td><td>${esc(r.costume_color_bucket)}</td><td>${r.has_unique_anchor ? "✓" : "⚠ 缺记忆点"}</td><td>${esc((r.cliche_hits || []).join("、") || "—")}</td></tr>`
  ).join("");
  document.getElementById("pane-assets").innerHTML = `
    ${divRows ? `<div class="card" style="margin-bottom:16px"><h3>全剧角色视觉差异矩阵（防网红脸排异） ${badge(DATA.diversity.status)}</h3>
      <table><thead><tr><th>角色</th><th>骨相档</th><th>主色相</th><th>面部记忆点</th><th>套话告警</th></tr></thead><tbody>${divRows}</tbody></table></div>` : ""}
    <div class="grid">${cards || '<div class="empty">阶段 9 尚未生成资产图片。</div>'}</div>`;
}

function renderStoryboard(filter) {
  const f = (filter || "").toLowerCase();
  if (!DATA.storyboards || !DATA.storyboards.length) {
    document.getElementById("pane-storyboard").innerHTML = '<div class="empty">阶段 11 尚未产出分镜表。</div>';
    return;
  }
  let html = "";
  for (const sb of DATA.storyboards) {
    const tl = (sb.shots || []).map(sh =>
      `<div class="tl-shot ${sh.shot_category === 'action_combat' ? 'action' : ''}" style="flex:${Math.max(1, sh.duration)}">
        <div><strong>${esc(sh.shot_id)}</strong> ${sh.duration}s</div>
        <div class="meta">${esc(sh.context_id || sh.shot_size)}</div>
      </div>`
    ).join("");
    const cards = (sb.shots || []).filter(sh => !f || JSON.stringify(sh).toLowerCase().includes(f)).map(sh => {
      const dlg = (sh.dialogue || []).map(d => `<div><strong>${esc(d.speaker || "")}</strong>：${esc(d.text || "")}</div>`).join("");
      const ov = (sh.screen_texts || []).map(o => `<span class="badge">${esc(o.style)}: ${esc((o.items && o.items[0] && o.items[0].text) || o.text || "")}</span>`).join(" ");
      return `<div class="card">
        <h3>${esc(sh.shot_id)} (${sh.duration}s · ${esc(sh.route)}) <span>${sh.context_id ? badge(sh.context_id) : ""} ${badge(sh.shot_category)}</span></h3>
        <div class="meta">${esc(sh.shot_size)} | ${esc(sh.camera_move)} | ${esc(sh.scene_id)}</div>
        <p style="font-size:13px;margin:6px 0">${esc(sh.primary_action)}</p>
        ${dlg}
        ${ov ? `<div style="margin-top:6px">叠层：${ov}</div>` : ""}
        ${sh.tts_audio ? `<audio controls preload="none" src="${esc(sh.tts_audio)}"></audio>` : ""}
        ${sh.whitemodel_proxy ? `<div class="meta" style="margin-top:6px">12fps 白模 Motion Proxy：</div><video controls muted preload="none" src="${esc(sh.whitemodel_proxy)}"></video>` : ""}
        ${sh.prompt ? `<details style="margin-top:8px"><summary class="meta" style="cursor:pointer">展开 H3 提示词</summary>
          <pre class="prompt">${esc(sh.prompt)}</pre>
          <button class="btn" onclick='copyText(this, ${JSON.stringify(sh.prompt)})'>复制提示词</button></details>` : ""}
      </div>`;
    }).join("");
    html += `<h2>${esc(sb.episode_id)} (${sb.shots.length} 镜${sb.shot_groups.length ? ` · ${sb.shot_groups.length} 组 GROUP-* 合生` : ""})</h2>
      <div class="timeline">${tl}</div>
      <div class="grid">${cards}</div>`;
  }
  document.getElementById("pane-storyboard").innerHTML = html;
}

function renderQA() {
  const videoHtml = DATA.final_video ? `
    <div class="card" style="margin-bottom:16px">
      <h3>最终成片审看 ${badge((DATA.final_review && DATA.final_review.status) || "已生成")}</h3>
      <video controls style="max-height:520px;background:#000" src="${esc(DATA.final_video)}"></video>
      <div class="meta" style="margin-top:8px">响度实测: ${esc(JSON.stringify((DATA.final_evidence && DATA.final_evidence.loudness) || {}))}</div>
    </div>` : "";
  const qaCards = (DATA.qa_shots || []).map(q => {
    const gm = q.grid_motion_qa || {};
    const gc = gm.grid_check || {};
    const mc = gm.motion_check || {};
    const ls = (q.lip_sync && q.lip_sync.evidence) || {};
    const frames = (q.frames || []).map(src => `<img src="${esc(src)}" alt="frame">`).join("");
    return `<div class="card">
      <h3>${esc(q.label)} ${badge(q.status)}</h3>
      ${frames ? `<div class="qa-frames">${frames}</div>` : ""}
      <div class="meta">128px网格: ${badge(gc.status || "—")} | 动作静止度: ${badge(mc.status || "—")} | 口型: ${badge(ls.status || "—")}</div>
      ${q.errors.length ? `<div style="color:var(--fail);font-size:12px;margin-top:6px">错误: ${esc(q.errors.join("; "))}</div>` : ""}
      ${q.warnings.length ? `<div style="color:var(--warn);font-size:12px;margin-top:4px">告警: ${esc(q.warnings.join("; "))}</div>` : ""}
    </div>`;
  }).join("");
  document.getElementById("pane-qa").innerHTML = `${videoHtml}<div class="grid">${qaCards || '<div class="empty">阶段 15/16 尚未生成 QA 证据。</div>'}</div>`;
}

function renderAll(q) {
  renderOverview();
  renderScripts(q);
  renderAssets(q);
  renderStoryboard(q);
  renderQA();
}
renderAll("");
document.getElementById("search-box").addEventListener("input", e => renderAll(e.target.value));
</script>
</body>
</html>
"""


def build_studio_dashboard(
    project: Path,
    *,
    stage_id: Optional[int] = None,
    out_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Compile a self-contained offline single-file HTML studio dashboard."""
    root = Path(project).resolve()
    if out_path is not None:
        target = Path(out_path).resolve()
    elif stage_id == 6:
        target = artifact_path(root, "dashboard_stage06")
    elif stage_id == 11:
        target = artifact_path(root, "dashboard_stage11")
    elif stage_id == 16:
        target = artifact_path(root, "dashboard_stage16")
    else:
        target = root / "studio-dashboard.html"

    target.parent.mkdir(parents=True, exist_ok=True)
    snapshot = collect_project_snapshot(root, target)
    title = html_lib.escape(str(snapshot["project"]["title"]))
    # Prevent </script> injection inside embedded JSON
    safe_json = json.dumps(snapshot, ensure_ascii=False).replace("</", "<\\/")
    html_text = _DASHBOARD_HTML_TEMPLATE.replace("__TITLE__", title).replace("__DATA_JSON__", safe_json)
    target.write_text(html_text, encoding="utf-8")

    # Also refresh convenient root dashboard when stage-specific dashboard is emitted
    if stage_id in (6, 11, 16) and out_path is None:
        root_html = root / "studio-dashboard.html"
        root_snap = collect_project_snapshot(root, root_html)
        root_json = json.dumps(root_snap, ensure_ascii=False).replace("</", "<\\/")
        root_html.write_text(
            _DASHBOARD_HTML_TEMPLATE.replace("__TITLE__", title).replace("__DATA_JSON__", root_json),
            encoding="utf-8",
        )

    rel = target.relative_to(root).as_posix() if root in target.parents else str(target)
    return {"status": "built", "html_path": str(target), "relative_path": rel}


def serve_readonly_studio(project: Path, port: int = 8765) -> None:
    """Serve the project directory read-only on 127.0.0.1 for smooth audio/video review."""
    root = Path(project).resolve()
    build_studio_dashboard(root)

    class _ReadOnlyHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(root), **kwargs)

        def do_POST(self):  # pragma: no cover
            self.send_error(405, "Read-only studio server")

        def do_PUT(self):  # pragma: no cover
            self.send_error(405, "Read-only studio server")

        def do_DELETE(self):  # pragma: no cover
            self.send_error(405, "Read-only studio server")

    server = ThreadingHTTPServer(("127.0.0.1", int(port)), _ReadOnlyHandler)
    url = f"http://127.0.0.1:{server.server_address[1]}/studio-dashboard.html"
    print(f"[short-drama-forge studio] Read-only dashboard listening on {url} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
