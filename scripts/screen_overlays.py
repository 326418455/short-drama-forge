"""GROUP-* multi-shot delivery & Remotion / Pillow+FFmpeg screen-text overlays.

Absorbs two high-leverage capabilities from drama-skills:
1. `GROUP-*` Multi-Shot Group Delivery:
   - Allows `show.json` to declare `shot_groups` (`GROUP-EP001-01`) spanning contiguous
     member shots (`members: ["S001", "S002"]`) for single-pass multi-shot generation
     and unified edit coverage (adopting or rejecting a `GROUP-*` accounts for all
     its member shots without false-positive missing-shot errors).
2. Screen-Text & Graphic Overlays (`caption`, `card`, `system`, `task`, `corner`, `phone_msg`):
   - Emits Remotion-compatible `OverlayProps` JSON (`cues`, `screenTexts`, `width`,
     `height`, `fps`, `durationInSeconds`) for external Remotion / custom alpha renderers.
   - Provides a built-in zero-Node fallback renderer using Pillow RGBA PNG cards +
     FFmpeg timed `overlay=enable='between(t,start,end)'` compositing, solving high-frequency
     web-novel short-drama needs (系统面板、任务弹窗、手机聊天消息、属性卡、时间地点角标)
     out of the box!
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pipeline_io import write_json

VALID_OVERLAY_STYLES = ("caption", "card", "system", "task", "corner", "phone_msg")
RARITY_COLORS = {
    "传说": (245, 178, 42, 255),
    "史诗": (184, 108, 255, 255),
    "稀有": (64, 182, 255, 255),
}


# ---------------------------------------------------------------------------
# 1. GROUP-* Multi-Shot Group Validation & Coverage Resolution
# ---------------------------------------------------------------------------

def validate_shot_groups(show: Dict[str, Any], fps: float = 24.0) -> Dict[str, Any]:
    """Validate `shot_groups` (`GROUP-*`) continuity, frame budget (<=362), and member uniqueness."""
    shots = [s for s in (show.get("shots") or []) if isinstance(s, dict)]
    groups = [g for g in (show.get("shot_groups") or []) if isinstance(g, dict)]
    if not groups:
        return {"status": "PASS", "group_count": 0, "errors": [], "warnings": [], "member_map": {}}

    shot_order = {str(s.get("shot_id") or s.get("id")): idx for idx, s in enumerate(shots)}
    shot_by_id = {str(s.get("shot_id") or s.get("id")): s for s in shots}
    errors: List[str] = []
    warnings: List[str] = []
    member_to_group: Dict[str, str] = {}

    for idx, grp in enumerate(groups, 1):
        gid = str(grp.get("group_id") or "").strip()
        if not gid.startswith("GROUP-"):
            errors.append(f"合生分组 #{idx} 的 group_id '{gid}' 必须以 'GROUP-' 开头")
        members = [str(m).strip() for m in (grp.get("members") or []) if str(m).strip()]
        if len(members) < 2:
            errors.append(f"合生分组 {gid or idx} 至少需要 2 个成员镜头（当前 {len(members)} 个）")
            continue
        indices = []
        total_dur = 0.0
        for m in members:
            if m not in shot_order:
                errors.append(f"合生分组 {gid} 引用了不存在的成员镜头 '{m}'")
                continue
            if m in member_to_group:
                errors.append(f"镜头 '{m}' 被重复归入多个合生分组：{member_to_group[m]} 与 {gid}")
            member_to_group[m] = gid
            indices.append(shot_order[m])
            total_dur += float(shot_by_id[m].get("duration") or 0.0)
        if len(indices) >= 2 and indices != list(range(min(indices), max(indices) + 1)):
            errors.append(f"合生分组 {gid} 的成员镜头 {members} 在分镜表中不连续，禁止跨镜合生")

        declared_dur = float(grp.get("duration") or total_dur)
        frames = int(round(declared_dur * float(fps or 24.0)))
        if frames == 481:
            errors.append(f"合生分组 {gid} 为 481 帧，触发 H3 死锁禁令")
        elif frames > 362:
            errors.append(f"合生分组 {gid} 总时长 {declared_dur:.2f}s（{frames} 帧）超过 H3 362 帧单段硬上限")
        if total_dur > 0 and abs(declared_dur - total_dur) > 0.5:
            warnings.append(f"合生分组 {gid} 声明时长 {declared_dur:.2f}s 与成员之和 {total_dur:.2f}s 偏差 >0.5s")

        # Validate group-level ref_images (optional, max 9)
        refs = grp.get("ref_images")
        if isinstance(refs, list) and len(refs) > 9:
            errors.append(f"合生分组 {gid} 组级参考图 {len(refs)} 张超过 9 张上限")

    return {
        "status": "FAIL" if errors else ("WARN" if warnings else "PASS"),
        "group_count": len(groups),
        "errors": errors,
        "warnings": warnings,
        "member_map": member_to_group,
    }


def expand_covered_shot_ids(
    adopted_ids: Sequence[str],
    shot_groups: Sequence[Dict[str, Any]],
) -> List[str]:
    """Expand any adopted/rejected `GROUP-*` ID into all of its member shot IDs (EDT-11)."""
    group_map = {
        str(g.get("group_id")): [str(m) for m in (g.get("members") or []) if m]
        for g in (shot_groups or []) if isinstance(g, dict) and g.get("group_id")
    }
    covered: List[str] = []
    for item_id in adopted_ids or []:
        sid = str(item_id).strip()
        if sid in group_map:
            for m in group_map[sid]:
                if m not in covered:
                    covered.append(m)
        elif sid and sid not in covered:
            covered.append(sid)
    return covered


# ---------------------------------------------------------------------------
# 2. Remotion OverlayProps Schema & Built-in Pillow+FFmpeg Overlay Renderer
# ---------------------------------------------------------------------------

def normalize_screen_texts(
    raw_items: Sequence[Dict[str, Any]],
    time_offset: float = 0.0,
    max_duration: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Normalize screen_texts entries into Remotion-compatible ScreenText objects."""
    normalized: List[Dict[str, Any]] = []
    for raw in raw_items or []:
        if not isinstance(raw, dict):
            continue
        style = str(raw.get("style") or "caption").strip().lower()
        if style not in VALID_OVERLAY_STYLES:
            style = "caption"
        start = max(0.0, float(raw.get("start", 0.0)) + time_offset)
        end = float(raw.get("end", start + float(raw.get("duration") or 2.5))) + time_offset
        if max_duration is not None:
            end = min(end, time_offset + max_duration)
        if end <= start:
            continue
        items_out: List[Dict[str, Any]] = []
        raw_rows = raw.get("items")
        if isinstance(raw_rows, list) and raw_rows:
            for r in raw_rows:
                if isinstance(r, dict) and str(r.get("text") or "").strip():
                    items_out.append({
                        "text": str(r["text"]).strip(),
                        "rarity": r.get("rarity") if r.get("rarity") in RARITY_COLORS else None,
                    })
                elif isinstance(r, str) and r.strip():
                    items_out.append({"text": r.strip(), "rarity": None})
        elif str(raw.get("text") or "").strip():
            items_out.append({
                "text": str(raw["text"]).strip(),
                "rarity": raw.get("rarity") if raw.get("rarity") in RARITY_COLORS else None,
            })
        if not items_out:
            continue
        normalized.append({
            "start": round(start, 3),
            "end": round(end, 3),
            "style": style,
            "title": str(raw.get("title") or "").strip(),
            "sender": str(raw.get("sender") or "").strip(),
            "items": items_out,
            "countdown": raw.get("countdown"),
        })
    return normalized


def build_remotion_overlay_props(
    cues: Sequence[Dict[str, Any]],
    screen_texts: Sequence[Dict[str, Any]],
    *,
    width: int,
    height: int,
    fps: float,
    duration_seconds: float,
) -> Dict[str, Any]:
    """Build exact drama-skills Remotion `OverlayProps` payload for external/Remotion rendering."""
    return {
        "cues": [
            {
                "start": round(float(c.get("start") or 0.0), 3),
                "end": round(float(c.get("end") or 0.0), 3),
                "text": str(c.get("text") or ""),
                "kind": str(c.get("kind") or "line"),
                "keys": list(c.get("keys") or []),
            }
            for c in (cues or [])
            if isinstance(c, dict) and str(c.get("text") or "").strip()
        ],
        "screenTexts": list(screen_texts or []),
        "width": int(width),
        "height": int(height),
        "fps": float(fps),
        "durationInSeconds": round(float(duration_seconds), 3),
    }


def _load_cjk_font(size: int):
    from PIL import ImageFont
    candidates = (
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    )
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def render_overlay_card_png(
    spec: Dict[str, Any],
    width: int,
    height: int,
    out_png: Path,
) -> Path:
    """Render one transparent RGBA overlay card (system/task/phone_msg/card/corner/caption)."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    style = str(spec.get("style") or "caption")
    items = spec.get("items") or []
    title_font = _load_cjk_font(max(20, int(height * 0.024)))
    body_font = _load_cjk_font(max(18, int(height * 0.022)))
    small_font = _load_cjk_font(max(15, int(height * 0.017)))

    margin_x = int(width * 0.07)
    box_w = width - 2 * margin_x
    line_h = max(32, int(height * 0.032))

    if style == "corner":
        # Top-left pill tag (time/location stamp)
        text = items[0]["text"]
        pad_x, pad_y = 20, 12
        bbox = draw.textbbox((0, 0), text, font=body_font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        x0, y0 = margin_x, int(height * 0.06)
        draw.rounded_rectangle([x0, y0, x0 + tw + 2 * pad_x, y0 + th + 2 * pad_y], radius=14,
                               fill=(16, 20, 28, 205), outline=(220, 230, 255, 160), width=2)
        draw.text((x0 + pad_x, y0 + pad_y - 2), text, font=body_font, fill=(245, 248, 255, 255))

    elif style == "phone_msg":
        # Mobile notification / WeChat-style popup card near upper third
        sender = spec.get("sender") or spec.get("title") or "微信消息"
        y0 = int(height * 0.12)
        box_h = 56 + len(items) * line_h + 24
        draw.rounded_rectangle([margin_x, y0, margin_x + box_w, y0 + box_h], radius=22,
                               fill=(248, 250, 252, 235), outline=(200, 210, 224, 240), width=2)
        # Green notification dot + sender header
        draw.ellipse([margin_x + 22, y0 + 20, margin_x + 40, y0 + 38], fill=(34, 197, 94, 255))
        draw.text((margin_x + 52, y0 + 16), sender, font=small_font, fill=(55, 65, 81, 255))
        draw.text((margin_x + box_w - 64, y0 + 16), "刚刚", font=small_font, fill=(107, 114, 128, 255))
        cy = y0 + 54
        for row in items:
            draw.text((margin_x + 24, cy), row["text"], font=body_font, fill=(17, 24, 39, 255))
            cy += line_h

    elif style in ("system", "task"):
        # Sci-fi / web-novel translucent system or task panel with glowing border
        header = spec.get("title") or ("【系统提示】" if style == "system" else "【新任务】")
        accent = (56, 189, 248, 235) if style == "system" else (245, 158, 11, 235)
        bg = (10, 18, 34, 220) if style == "system" else (26, 18, 10, 222)
        y0 = int(height * 0.16)
        extra_h = 34 if spec.get("countdown") is not None else 0
        box_h = 64 + len(items) * (line_h + 6) + extra_h + 26
        draw.rounded_rectangle([margin_x, y0, margin_x + box_w, y0 + box_h], radius=18,
                               fill=bg, outline=accent, width=3)
        draw.line([(margin_x + 18, y0 + 54), (margin_x + box_w - 18, y0 + 54)], fill=accent, width=2)
        draw.text((margin_x + 24, y0 + 16), header, font=title_font, fill=accent)
        cy = y0 + 68
        for row in items:
            rarity = row.get("rarity")
            color = RARITY_COLORS.get(rarity, (241, 245, 249, 255))
            prefix = f"[{rarity}] " if rarity else "▸ "
            draw.text((margin_x + 24, cy), prefix + row["text"], font=body_font, fill=color)
            cy += line_h + 6
        if spec.get("countdown") is not None:
            draw.text((margin_x + 24, cy + 4), f"倒计时：{spec['countdown']}s", font=small_font, fill=(252, 165, 165, 255))

    elif style == "card":
        # Center-upper dark sleek info / stat card
        header = spec.get("title") or ""
        y0 = int(height * 0.20)
        head_h = 48 if header else 16
        box_h = head_h + len(items) * line_h + 28
        draw.rounded_rectangle([margin_x, y0, margin_x + box_w, y0 + box_h], radius=16,
                               fill=(18, 20, 26, 218), outline=(148, 163, 184, 190), width=2)
        cy = y0 + 18
        if header:
            draw.text((margin_x + 24, cy), header, font=title_font, fill=(250, 204, 21, 255))
            cy += 42
        for row in items:
            draw.text((margin_x + 24, cy), row["text"], font=body_font, fill=(248, 250, 252, 255))
            cy += line_h

    else:
        # caption: clean high-contrast center-top floating title text
        y0 = int(height * 0.14)
        for row in items:
            txt = row["text"]
            bbox = draw.textbbox((0, 0), txt, font=title_font)
            tw = bbox[2] - bbox[0]
            tx = max(margin_x, (width - tw) // 2)
            # Dark stroke for legibility
            for dx, dy in ((-2, 0), (2, 0), (0, -2), (0, 2)):
                draw.text((tx + dx, y0 + dy), txt, font=title_font, fill=(0, 0, 0, 230))
            draw.text((tx, y0), txt, font=title_font, fill=(255, 255, 255, 255))
            y0 += line_h + 8

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png)
    return out_png


def apply_screen_overlays(
    ffmpeg_bin: str,
    input_video: Path,
    output_video: Path,
    screen_texts: Sequence[Dict[str, Any]],
    *,
    width: int,
    height: int,
    fps: float,
    duration_seconds: float,
    work_dir: Path,
    cues: Sequence[Dict[str, Any]] = (),
    mode: str = "auto",
    overlay_renderer_cmd: Optional[str] = None,
) -> Dict[str, Any]:
    """Composite screen-text overlays onto a rendered video.

    - Writes `overlay-props.json` (Remotion OverlayProps schema).
    - If `mode == "off"` or no `screen_texts`, skips compositing cleanly.
    - If `overlay_renderer_cmd` is configured (e.g. Remotion alpha renderer), invokes it
      with `overlay-props.json` and composites the alpha video via ffmpeg.
    - Otherwise uses the built-in zero-Node Pillow+FFmpeg RGBA card compositor!
    """
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    items = list(screen_texts or [])
    props = build_remotion_overlay_props(
        cues, items, width=width, height=height, fps=fps, duration_seconds=duration_seconds
    )
    props_path = work / "overlay-props.json"
    write_json(props_path, props)

    eff_mode = str(mode or "auto").strip().lower()
    if eff_mode == "off" or not items:
        return {
            "status": "skipped",
            "mode": eff_mode,
            "overlay_count": len(items),
            "props_path": str(props_path),
            "applied": False,
        }

    # Optional external Remotion / alpha overlay renderer route
    if overlay_renderer_cmd and eff_mode in ("auto", "remotion"):
        alpha_mov = work / "remotion-overlay.webm"
        proc = subprocess.run(
            f"{overlay_renderer_cmd} --props \"{props_path}\" --out \"{alpha_mov}\"",
            shell=True, capture_output=True, text=True, timeout=600,
        )
        if proc.returncode == 0 and alpha_mov.is_file():
            comp = subprocess.run(
                [ffmpeg_bin, "-y", "-v", "error", "-i", str(input_video), "-i", str(alpha_mov),
                 "-filter_complex", "[0:v][1:v]overlay=0:0:shortest=1[v]",
                 "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                 "-c:a", "copy", str(output_video)],
                capture_output=True, text=True, timeout=600,
            )
            if comp.returncode == 0 and output_video.is_file():
                return {
                    "status": "applied",
                    "mode": "remotion",
                    "overlay_count": len(items),
                    "props_path": str(props_path),
                    "applied": True,
                }

    # Built-in zero-Node Pillow RGBA PNG + FFmpeg timed overlay compositing
    pngs: List[Tuple[Path, float, float]] = []
    for idx, spec in enumerate(items, 1):
        png_path = work / f"overlay_{idx:03d}_{spec['style']}.png"
        render_overlay_card_png(spec, width, height, png_path)
        pngs.append((png_path, float(spec["start"]), float(spec["end"])))

    cmd: List[str] = [ffmpeg_bin, "-y", "-v", "error", "-i", str(input_video)]
    for png_path, _, _ in pngs:
        cmd.extend(["-i", str(png_path)])

    filter_parts: List[str] = []
    prev_label = "[0:v]"
    for idx, (_, st, en) in enumerate(pngs, 1):
        out_label = f"[ov{idx}]"
        filter_parts.append(f"{prev_label}[{idx}:v]overlay=0:0:enable='between(t,{st:.3f},{en:.3f})'{out_label}")
        prev_label = out_label

    cmd.extend([
        "-filter_complex", ";".join(filter_parts),
        "-map", prev_label, "-map", "0:a?",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", str(fps),
        "-c:a", "copy", str(output_video),
    ])
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0 or not output_video.is_file():
        raise RuntimeError(f"FFmpeg screen overlay compositing failed: {proc.stderr[-800:]}")

    return {
        "status": "applied",
        "mode": "pillow_ffmpeg",
        "overlay_count": len(pngs),
        "props_path": str(props_path),
        "applied": True,
    }
