"""Self-contained H3 runtime & local workstation tool locator.

Resolves bundled runtime scripts under ``scripts/h3_runtime`` (or an explicit
user-configured ``H3LITE_ROOT``) without depending on external sibling projects,
and reports active/standby/missing capability status with explicit warnings.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from configuration import SKILL_ROOT, command_template, load_configuration, tool_path


BUNDLED_H3_RUNTIME = SKILL_ROOT / "scripts" / "h3_runtime"

# Relative sub-paths to search under any candidate H3 runtime root.
_H3_SCRIPT_SEARCH_DIRS = (
    ".",
    "scripts",
    "scripts/h3_runtime",
)


def candidate_h3_roots() -> List[Tuple[str, Path]]:
    """Return ordered (source_label, Path) candidates for H3 runtime discovery."""
    candidates: List[Tuple[str, Path]] = []
    seen = set()

    def add(label: str, raw: Optional[str | Path]) -> None:
        if not raw:
            return
        try:
            resolved = Path(raw).expanduser().resolve()
        except OSError:
            return
        key = str(resolved).lower()
        if key not in seen:
            seen.add(key)
            candidates.append((label, resolved))

    add("config_tool_path", tool_path("H3LITE_ROOT"))
    add("env_H3LITE_ROOT", os.environ.get("H3LITE_ROOT"))
    add("bundled_runtime", BUNDLED_H3_RUNTIME)
    return candidates


def resolve_h3_root() -> Dict[str, Any]:
    """Locate a valid H3 runtime root and emit explicit warnings if configured path is broken."""
    configured = tool_path("H3LITE_ROOT")
    warnings: List[str] = []
    configured_missing = False
    if configured and not Path(configured).is_dir():
        configured_missing = True
        warnings.append(
            "配置的 H3LITE_ROOT 不存在：%s（已自动回退至内置 scripts/h3_runtime）" % configured
        )

    for label, root in candidate_h3_roots():
        if not root.is_dir():
            continue
        if find_h3_script("h3_show_validate.py", root) or find_h3_script("h3_doctor.py", root):
            return {
                "root": str(root),
                "source": label,
                "configured_path": configured,
                "configured_missing": configured_missing,
                "warnings": warnings,
            }

    if not warnings:
        warnings.append("未发现可用的本地 H3 运行时脚本目录，本地校验与体检将不可用（可依赖 233 远端 H3）")
    return {
        "root": None,
        "source": None,
        "configured_path": configured,
        "configured_missing": configured_missing,
        "warnings": warnings,
    }


def find_h3_script(script_name: str, root: Optional[str | Path] = None) -> Optional[Path]:
    """Find an H3 runtime script inside the bundled runtime or configured root."""
    if root is None:
        info = resolve_h3_root()
        if not info.get("root"):
            return None
        base = Path(info["root"])
    else:
        base = Path(root)
    if not base.is_dir():
        return None
    for sub in _H3_SCRIPT_SEARCH_DIRS:
        candidate = (base / script_name) if sub == "." else (base / sub / script_name)
        if candidate.is_file():
            return candidate
    return None


def _resolve_bin(name: str, configured: Optional[str]) -> Optional[str]:
    if configured:
        p = Path(configured)
        if p.is_file():
            return str(p)
    return shutil.which(name)


def audit_local_tools(configuration: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return active / standby / missing status for all configured local & remote tools."""
    cfg = configuration if configuration is not None else load_configuration()
    h3_info = resolve_h3_root()
    warnings: List[str] = list(h3_info.get("warnings") or [])

    ffmpeg = _resolve_bin("ffmpeg", tool_path("FFMPEG_BIN"))
    ffprobe = _resolve_bin("ffprobe", tool_path("FFPROBE_BIN"))
    blender = _resolve_bin("blender", tool_path("BLENDER_BIN"))
    nvidia = shutil.which("nvidia-smi")

    tools: Dict[str, Dict[str, Any]] = {
        "ffmpeg": {"status": "active" if ffmpeg else "missing", "path": ffmpeg},
        "ffprobe": {"status": "active" if ffprobe else "missing", "path": ffprobe},
        "blender": {"status": "active" if blender else "standby", "path": blender},
        "nvidia_smi": {"status": "active" if nvidia else "standby", "path": nvidia},
        "h3_runtime": {
            "status": "active" if h3_info.get("root") else "missing",
            "path": h3_info.get("root"),
            "source": h3_info.get("source"),
            "scripts": {
                name: (str(p) if (p := find_h3_script(name, h3_info.get("root"))) else None)
                for name in (
                    "h3_doctor.py",
                    "h3_plan.py",
                    "h3_preflight.py",
                    "h3_show_validate.py",
                    "h3_showrunner.py",
                    "h3_voice_audit.py",
                    "h3_grid_check.py",
                    "whitemodel.py",
                    "whitemodel_video.py",
                    "make_motion_proxy.py",
                )
            },
        },
    }

    cmd_checks = [
        ("voice_design", "STORY2DRAMA_VOICE_COMMAND", "VoxCPM2 / Qwen3-TTS"),
        ("indextts", "STORY2DRAMA_INDEXTTS_COMMAND", "IndexTTS-2.5"),
        ("fish", "STORY2DRAMA_FISH_COMMAND", "FishAudio S2-Pro"),
        ("sfx", "STORY2DRAMA_SFX_COMMAND", "MOSS-SoundEffect v2.0"),
        ("asr", "STORY2DRAMA_ASR_COMMAND", "Whisper large-v3"),
        ("face_review", "STORY2DRAMA_FACE_REVIEW_COMMAND", "Face Landmarker"),
        ("wav2lip", "STORY2DRAMA_WAV2LIP_COMMAND", "Wav2Lip + GFPGANv1.4"),
        ("latentsync", "STORY2DRAMA_LATENTSYNC_COMMAND", "LatentSync 1.6 (optional)"),
        ("music", "STORY2DRAMA_MUSIC_COMMAND", "ACE-Step 1.5 (optional)"),
        ("upscale", "STORY2DRAMA_UPSCALE_COMMAND", "SeedVR2 (optional)"),
    ]
    optional_keys = {"latentsync", "music", "upscale"}
    capabilities: Dict[str, Dict[str, Any]] = {}
    remote_media = cfg.get("remote_media", {}) if isinstance(cfg.get("remote_media"), dict) else {}
    for key, env_name, label in cmd_checks:
        tpl = command_template(env_name)
        if tpl:
            status = "active"
        elif key in optional_keys:
            status = "standby"
        else:
            status = "missing"
            warnings.append("核心媒体命令未配置：%s（%s）" % (key, label))
        entry: Dict[str, Any] = {"status": status, "label": label, "command_configured": bool(tpl)}
        if key == "latentsync" and remote_media.get("latentsync_checkpoint"):
            entry["remote_checkpoint_declared"] = True
        capabilities[key] = entry

    if not ffmpeg or not ffprobe:
        warnings.append("ffmpeg 或 ffprobe 缺失，后期渲染与响度实测将不可用")

    return {
        "tools": tools,
        "capabilities": capabilities,
        "warnings": warnings,
    }
