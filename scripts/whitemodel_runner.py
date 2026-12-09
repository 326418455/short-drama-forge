"""Two-phase Blender 4.5.9 white-model previz & 12fps Ref2VA motion proxy runner.

Fixes baseline H2 (stage 10 ran before stage 11 had show.json and never invoked
Blender):
- Stage 10 (``build_spatial_layouts``): builds per-episode 3D spatial blocking
  layouts from Stage 6 scripts + Stage 7 canon and verifies Blender/h3-whitemodel.
- Stage 11 post-hook (``render_action_proxies``): for shots flagged with
  ``needs_whitemodel_proxy=True`` (or ``shot_category == "action_combat"``),
  invokes local Blender 4.5.9 headless to render a 24fps master + 12fps 864x480
  SAR 1:1 motion proxy, records SHA-256 & version, and binds ``shot["white_model"]``
  for Stage 12 Ref2VA compilation.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from configuration import tool_path
from h3_locator import find_h3_script
from pipeline_io import read_json, write_json
from stage_layout import artifact_path, artifact_rel, glob_scripts

ACTION_SCENE_HINTS = (
    "打斗", "交手", "拔剑", "出刀", "挥刀", "劈砍", "格挡", "翻滚", "追逐",
    "搏斗", "厮杀", "飞踢", "闪避", "撞破", "剑气", "冲撞", "对决",
    "combat", "fight", "duel", "sword", "chase", "strike", "parry",
)


# Minimal self-contained Blender 4.5.9 headless blockout script (used when
# custom h3-whitemodel scripts are unavailable or for parameterized action proxies).
_BLENDER_BLOCKOUT_PY = r"""
import json, math, os, sys
import bpy
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
cfg_path = argv[0]
with open(cfg_path, "r", encoding="utf-8") as fh:
    cfg = json.load(fh)

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = "BLENDER_WORKBENCH"
scene.render.resolution_x = int(cfg.get("width", 864))
scene.render.resolution_y = int(cfg.get("height", 480))
scene.render.resolution_percentage = 100
scene.render.fps = int(cfg.get("fps", 12))
scene.frame_start = 1
scene.frame_end = max(2, int(cfg.get("frames", 60)))
scene.render.image_settings.file_format = "PNG"

# Ground plane
bpy.ops.mesh.primitive_plane_add(size=14.0, location=(0.0, 0.0, 0.0))

# Simple capsule-like humanoid blockout actors (1 or 2 actors)
actor_count = max(1, min(3, int(cfg.get("actor_count", 2))))
actors = []
for idx in range(actor_count):
    x0 = -1.2 + idx * 2.4
    bpy.ops.mesh.primitive_cylinder_add(radius=0.25, depth=1.65, location=(x0, 0.0, 0.825))
    body = bpy.context.active_object
    body.name = f"Actor_{idx+1}"
    actors.append((body, x0))

cam_data = bpy.data.cameras.new("Cam")
cam_data.lens = float(cfg.get("lens", 35.0))
cam = bpy.data.objects.new("Cam", cam_data)
scene.collection.objects.link(cam)
scene.camera = cam

out_dir = cfg["frames_dir"]
os.makedirs(out_dir, exist_ok=True)
total = scene.frame_end
orbit_deg = float(cfg.get("orbit_deg", 60.0))
radius = float(cfg.get("radius", 5.2))
height = float(cfg.get("cam_height", 1.9))
target = Vector((0.0, 0.0, 1.1))

for frame in range(1, total + 1):
    u = (frame - 1) / max(1, total - 1)
    # Actor motion along combat/blocking axis
    for idx, (obj, x0) in enumerate(actors):
        direction = 1.0 if idx % 2 == 0 else -1.0
        obj.location.x = x0 + direction * 0.7 * math.sin(u * math.pi)
        obj.location.y = 0.25 * math.sin(u * 2.0 * math.pi + idx)
    theta = math.radians(-90.0 + orbit_deg * u)
    cam.location = Vector((radius * math.cos(theta), radius * math.sin(theta), height))
    cam.rotation_mode = "QUATERNION"
    cam.rotation_quaternion = (target - cam.location).to_track_quat("-Z", "Y")
    scene.frame_set(frame)
    scene.render.filepath = os.path.join(out_dir, f"f_{frame:04d}.png")
    bpy.ops.render.render(write_still=True)
"""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_blender_bin() -> Optional[str]:
    configured = tool_path("BLENDER_BIN")
    if configured and Path(configured).is_file():
        return configured
    import shutil
    return shutil.which("blender")


def convert_to_motion_proxy(
    master_video: Path,
    proxy_output: Path,
    *,
    ffmpeg_bin: Optional[str] = None,
    ffprobe_bin: Optional[str] = None,
    fps: int = 12,
    width: int = 864,
    height: int = 480,
    duration: Optional[float] = None,
) -> Dict[str, Any]:
    """Invoke h3lite-main `make_motion_proxy.py` to build & verify a 12fps 864x480 SAR 1:1 proxy."""
    src = Path(master_video).resolve()
    out = Path(proxy_output).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = ffmpeg_bin or tool_path("FFMPEG_BIN") or shutil.which("ffmpeg")
    ffprobe = ffprobe_bin or tool_path("FFPROBE_BIN") or shutil.which("ffprobe")
    proxy_script = find_h3_script("make_motion_proxy.py")

    if proxy_script and proxy_script.is_file() and ffmpeg and ffprobe:
        cmd = [
            sys.executable, str(proxy_script),
            "--input", str(src),
            "--output", str(out),
            "--fps", str(int(fps)),
            "--width", str(int(width)),
            "--height", str(int(height)),
            "--ffmpeg", str(ffmpeg),
            "--ffprobe", str(ffprobe),
            "--force",
        ]
        if duration is not None and duration > 0:
            cmd += ["--duration", f"{float(duration):.3f}"]
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=240
        )
        if proc.returncode == 0 and out.is_file():
            report = json.loads(proc.stdout or "{}")
            return {
                "status": "passed",
                "engine": "make_motion_proxy.py",
                "output": str(out),
                "output_sha256": report.get("output_sha256") or _sha256_file(out),
                "output_video": report.get("output_video") or {},
                "expected_frames": report.get("expected_frames"),
            }

    # Direct ffmpeg fallback if make_motion_proxy.py or ffprobe unavailable
    if not ffmpeg:
        return {"status": "failed", "error": "ffmpeg_not_found"}
    enc = subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-i", str(src), "-an", "-sn",
         "-vf", f"fps={int(fps)},scale={int(width)}:{int(height)}:flags=lanczos,setsar=1",
         "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
         "-movflags", "+faststart", str(out)],
        capture_output=True, text=True, timeout=180,
    )
    if enc.returncode != 0 or not out.is_file():
        return {"status": "failed", "error": enc.stderr[-800:]}
    return {
        "status": "passed",
        "engine": "ffmpeg_fallback",
        "output": str(out),
        "output_sha256": _sha256_file(out),
    }


def _scene_is_action(scene: Dict[str, Any]) -> bool:
    blob = " ".join(
        str(scene.get(k) or "")
        for k in ("action", "summary", "visual", "description", "scene_type", "genre")
    ).lower()
    return any(h in blob for h in ACTION_SCENE_HINTS)


def build_spatial_layouts(
    project: Path,
    skip_previz: bool = False,
    render_action_scenes: bool = False,
) -> Dict[str, Any]:
    """Stage 10: Build per-episode 3D spatial layouts from Stage 6 scripts + Stage 7 canon.

    When `render_action_scenes=True` (or enabled via env `STORY2DRAMA_STAGE10_RENDER=1`)
    and Blender + ffmpeg are installed, immediately renders 12fps motion proxies via
    `h3_runtime/whitemodel_video.py` + `make_motion_proxy.py` for detected action scenes.
    """
    import os
    root = Path(project)
    blender = resolve_blender_bin()
    h3_wm = find_h3_script("whitemodel_video.py") or find_h3_script("whitemodel.py")
    proxy_script = find_h3_script("make_motion_proxy.py")
    ffmpeg = tool_path("FFMPEG_BIN") or shutil.which("ffmpeg")
    ffprobe = tool_path("FFPROBE_BIN") or shutil.which("ffprobe")
    do_render = (render_action_scenes or os.environ.get("STORY2DRAMA_STAGE10_RENDER") == "1") and not skip_previz

    if skip_previz:
        mode = "skipped_by_flag"
        status = "skipped"
    elif blender and h3_wm and proxy_script:
        mode = "h3_whitemodel_blender_ready"
        status = "ready"
    elif blender:
        mode = "blender_ready"
        status = "ready"
    elif h3_wm:
        mode = "h3_whitemodel_ready"
        status = "ready"
    else:
        mode = "layout_proxy"
        status = "planned"

    canon = read_json(artifact_path(root, "canon"), {})
    scene_index = {
        str(s.get("id") or s.get("scene_id") or s.get("name")): s
        for s in (canon.get("scenes") or canon.get("locations") or [])
        if isinstance(s, dict)
    }

    manifest: Dict[str, Any] = {
        "schema_version": "2.1",
        "mode": mode,
        "status": status,
        "skip_previz": bool(skip_previz),
        "blender_bin": blender,
        "h3_whitemodel_script": str(h3_wm) if h3_wm else None,
        "make_motion_proxy_script": str(proxy_script) if proxy_script else None,
        "episodes": [],
        "proxies": [],
        "warnings": [],
    }
    if not skip_previz and not blender:
        manifest["warnings"].append("未检测到本地 Blender，Stage 10 仅建立 3D 空间站位坐标布局，动作镜将走文字/关键帧模式。")

    outputs: List[str] = []
    for script_file in glob_scripts(root, production=True):
        script = read_json(script_file, {})
        ep = str(script.get("episode_id") or script_file.parent.name)
        layout_scenes: List[Dict[str, Any]] = []
        for idx, sc in enumerate(script.get("scenes") or [], start=1):
            if not isinstance(sc, dict):
                continue
            sid = str(sc.get("scene_id") or f"{ep}-SC{idx:03d}")
            loc_id = str(sc.get("location_id") or sc.get("location") or sid)
            canon_sc = scene_index.get(loc_id, {})
            chars = list(dict.fromkeys(
                [str(c) for c in (sc.get("characters") or []) if c]
                + [str(d.get("speaker") or d.get("character")) for d in (sc.get("dialogue") or []) if isinstance(d, dict) and (d.get("speaker") or d.get("character"))]
            ))
            is_action = _scene_is_action(sc)
            positions = [
                {"character": ch, "xyz": [round(-1.2 + i * 2.4, 2), 0.0, 0.0], "facing": "right" if i % 2 == 0 else "left"}
                for i, ch in enumerate(chars)
            ]
            scene_entry: Dict[str, Any] = {
                "scene_id": sid,
                "location": canon_sc.get("location") or sc.get("location") or loc_id,
                "is_action_scene": is_action,
                "axis_180_camera_side": "-Y",
                "camera_bounds": {"min_radius": 2.5, "max_radius": 7.5, "default_height": 1.65},
                "initial_positions": positions,
            }
            if is_action and do_render and blender and ffmpeg:
                proxy_res = render_whitemodel_proxy_for_shot(
                    root, ep,
                    {"shot_id": sid, "duration": 3.0, "characters": chars, "shot_category": "action_combat"},
                    ffmpeg_bin=ffmpeg, ffprobe_bin=ffprobe, blender_bin=blender,
                )
                if proxy_res.get("status") == "passed":
                    scene_entry["white_model"] = proxy_res["white_model"]
                    manifest["proxies"].append({"episode_id": ep, "scene_id": sid, **proxy_res["white_model"]})
                    outputs.append(proxy_res["white_model"]["proxy"])
            layout_scenes.append(scene_entry)

        layout_rel = artifact_rel(root, "spatial_layout", ep=ep)
        write_json(root / layout_rel, {
            "episode_id": ep,
            "mode": mode,
            "scenes": layout_scenes,
        })
        legacy_rel = artifact_rel(root, "previz_layout", ep=ep)
        write_json(root / legacy_rel, {
            "episode_id": ep,
            "mode": mode,
            "scenes": layout_scenes,
            "shots": [],
        })
        manifest["episodes"].append({"episode_id": ep, "spatial_layout": layout_rel, "previz_layout": legacy_rel})
        outputs.extend([layout_rel, legacy_rel])

    manifest_rel = artifact_rel(root, "previz_manifest")
    write_json(root / manifest_rel, manifest)
    return {"manifest_rel": manifest_rel, "outputs": [manifest_rel] + outputs, "manifest": manifest}


def render_whitemodel_proxy_for_shot(
    project: Path,
    episode_id: str,
    shot: Dict[str, Any],
    ffmpeg_bin: str,
    blender_bin: Optional[str] = None,
    version: str = "v1",
    ffprobe_bin: Optional[str] = None,
    use_h3_whitemodel_video: bool = True,
) -> Dict[str, Any]:
    """Render 24fps Blender white-model master + verified 12fps 864x480 SAR 1:1 Ref2VA motion proxy.

    Uses bundled h3lite-main `whitemodel_video.py` (articulated humanoid rig) +
    `make_motion_proxy.py` when available, falling back cleanly to parameterized blockout.
    """
    root = Path(project)
    blender = blender_bin or resolve_blender_bin()
    sid = str(shot.get("shot_id") or shot.get("id") or "S001")
    if not blender or not Path(blender).is_file():
        return {"status": "skipped", "reason": "blender_not_found", "shot_id": sid}

    proxies_dir = artifact_path(root, "whitemodel_proxies_dir")
    proxies_dir.mkdir(parents=True, exist_ok=True)
    work_dir = proxies_dir / f".work_{episode_id}_{sid}"
    frames_dir = work_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    duration = max(3.0, min(15.0, float(shot.get("duration") or 5.0)))
    master_fps = 24
    proxy_fps = 12
    master_frames = int(round(duration * master_fps))

    h3_wm_video = find_h3_script("whitemodel_video.py") if use_h3_whitemodel_video else None
    engine_used = "blender_blockout"
    frame_pattern = frames_dir / "f_%04d.png"

    if h3_wm_video and h3_wm_video.is_file():
        proc = subprocess.run(
            [
                blender, "--background", "--python", str(h3_wm_video), "--",
                "--outdir", str(frames_dir),
                "--res", "864x480",
                "--fps", str(master_fps),
                "--frames", str(master_frames),
            ],
            capture_output=True, text=True, timeout=600,
        )
        pngs = sorted(frames_dir.glob("*.png"))
        if proc.returncode == 0 and len(pngs) >= 2:
            engine_used = "h3_whitemodel_video.py"
            # Normalize filename pattern for ffmpeg
            if (frames_dir / "frame_0001.png").is_file():
                frame_pattern = frames_dir / "frame_%04d.png"
            elif (frames_dir / "0001.png").is_file():
                frame_pattern = frames_dir / "%04d.png"
            else:
                for i, p in enumerate(pngs, 1):
                    target_p = frames_dir / f"seq_{i:04d}.png"
                    if p != target_p:
                        p.rename(target_p)
                frame_pattern = frames_dir / "seq_%04d.png"
        else:
            h3_wm_video = None

    if engine_used != "h3_whitemodel_video.py":
        chars = shot.get("characters") or []
        cfg = {
            "width": 864,
            "height": 480,
            "fps": proxy_fps,
            "frames": int(round(duration * proxy_fps)),
            "actor_count": max(1, len(chars)) if isinstance(chars, list) else 2,
            "orbit_deg": 90.0 if "orbit" in str(shot.get("camera_move") or "").lower() or "环绕" in str(shot.get("camera_move") or "") else 35.0,
            "frames_dir": str(frames_dir),
        }
        cfg_file = work_dir / "blockout_cfg.json"
        script_file = work_dir / "render_blockout.py"
        write_json(cfg_file, cfg)
        script_file.write_text(_BLENDER_BLOCKOUT_PY, encoding="utf-8")
        proc = subprocess.run(
            [blender, "-b", "--python", str(script_file), "--", str(cfg_file)],
            capture_output=True, text=True, timeout=600,
        )
        if proc.returncode != 0:
            return {"status": "failed", "shot_id": sid, "error": proc.stderr[-1000:] or proc.stdout[-1000:]}
        master_fps = proxy_fps
        frame_pattern = frames_dir / "f_%04d.png"

    # Encode master MP4, then run h3_runtime/make_motion_proxy.py for verified 12fps SAR 1:1 proxy
    master_rel = f"{artifact_rel(root, 'whitemodel_proxies_dir')}/{episode_id}_{sid}_master.mp4"
    master_path = root / master_rel
    master_path.parent.mkdir(parents=True, exist_ok=True)
    enc = subprocess.run(
        [ffmpeg_bin, "-y", "-v", "error", "-framerate", str(master_fps),
         "-i", str(frame_pattern),
         "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", "-an", str(master_path)],
        capture_output=True, text=True, timeout=180,
    )
    if enc.returncode != 0 or not master_path.is_file():
        return {"status": "failed", "shot_id": sid, "error": enc.stderr[-1000:]}

    proxy_rel = artifact_rel(root, "whitemodel_proxy", ep=episode_id, shot_id=sid)
    proxy_path = root / proxy_rel
    conv = convert_to_motion_proxy(
        master_path, proxy_path,
        ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin,
        fps=proxy_fps, width=864, height=480, duration=duration,
    )
    if conv.get("status") != "passed":
        return {"status": "failed", "shot_id": sid, "error": conv.get("error", "motion_proxy_failed")}

    wm_record = {
        "source": master_rel,
        "proxy": proxy_rel,
        "version": version,
        "engine": engine_used,
        "proxy_engine": conv.get("engine"),
        "fps": proxy_fps,
        "resolution": "864x480",
        "sar": "1:1",
        "frames": int(round(duration * proxy_fps)),
        "proxy_sha256": conv["output_sha256"],
    }
    return {"status": "passed", "shot_id": sid, "white_model": wm_record}


def render_action_proxies_for_shows(
    project: Path,
    shows: Sequence[Dict[str, Any]],
    ffmpeg_bin: Optional[str],
    skip_previz: bool = False,
) -> Dict[str, Any]:
    """Stage 11 post-hook: render motion proxies for shots requiring white-model guidance."""
    root = Path(project)
    if skip_previz or not ffmpeg_bin:
        return {"rendered": [], "skipped": True, "warnings": []}

    blender = resolve_blender_bin()
    if not blender:
        return {"rendered": [], "skipped": True, "warnings": ["未检测到 Blender，跳过动作镜白模 proxy 渲染"]}

    rendered: List[Dict[str, Any]] = []
    warnings: List[str] = []
    for show in shows:
        ep = str(show.get("episode_id") or "EP001")
        for shot in show.get("shots") or []:
            if not isinstance(shot, dict):
                continue
            needs = bool(shot.get("needs_whitemodel_proxy"))
            if not needs:
                continue
            res = render_whitemodel_proxy_for_shot(root, ep, shot, ffmpeg_bin=ffmpeg_bin, blender_bin=blender)
            if res.get("status") == "passed":
                shot["white_model"] = res["white_model"]
                rendered.append({"episode_id": ep, "shot_id": res["shot_id"], **res["white_model"]})
            else:
                warnings.append(f"{ep}/{res.get('shot_id')} 白模渲染未完成：{res.get('error') or res.get('reason')}")

    # Update previz-manifest.json with generated proxies
    manifest_path = artifact_path(root, "previz_manifest")
    manifest = read_json(manifest_path, {"episodes": [], "proxies": [], "warnings": []})
    manifest["proxies"] = rendered
    if rendered:
        manifest["status"] = "rendered"
    write_json(manifest_path, manifest)
    return {"rendered": rendered, "skipped": False, "warnings": warnings}
