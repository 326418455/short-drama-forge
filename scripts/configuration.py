"""Read the single commented local configuration without exposing credentials."""

from __future__ import annotations

import copy
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


SKILL_ROOT = Path(__file__).resolve().parents[1]
CONFIG_ENV = "STORY2DRAMA_CONFIG"
COMMAND_KEYS = {
    "STORY2DRAMA_VOICE_COMMAND": "voice_design",
    "STORY2DRAMA_INDEXTTS_COMMAND": "indextts",
    "STORY2DRAMA_FISH_COMMAND": "fish",
    "STORY2DRAMA_TTS_COMMAND": "tts",
    "STORY2DRAMA_SFX_COMMAND": "sfx",
    "STORY2DRAMA_MUSIC_COMMAND": "music",
    "STORY2DRAMA_ASR_COMMAND": "asr",
    "STORY2DRAMA_FACE_REVIEW_COMMAND": "face_review",
    "STORY2DRAMA_WAV2LIP_COMMAND": "wav2lip",
    "STORY2DRAMA_LATENTSYNC_COMMAND": "latentsync",
    "STORY2DRAMA_UPSCALE_COMMAND": "upscale",
    "STORY2DRAMA_FACE_RESTORE_COMMAND": "face_restore",
    "STORY2DRAMA_REMOTE_IMAGE_COMMAND": "remote_image",
}

DEFAULT_REMOTE_MODELS_ROOT = "/home/models"
DEFAULT_REMOTE_MODELS_LAYOUT: Dict[str, str] = {
    "comfyui": "comfyui",
    "voice": "voice",
    "cosyvoice": "cosyvoice",
    "llm": "llm",
    "ollama": "ollama",
    "whisper": "whisper",
    "lipsync": "lipsync",
    "wav2lip": "lipsync/wav2lip",
    "latentsync": "lipsync/latentsync",
    "musetalk": "lipsync/musetalk",
    "face": "face",
    "upscale": "upscale",
    "caches": "caches",
}


class ConfigurationError(ValueError):
    """An actionable configuration error, containing no configuration values."""


def strip_json_comments(text: str) -> str:
    """Remove // and /* */ comments while preserving URLs and quoted strings."""
    result = []
    quoted = escaped = False
    index = 0
    while index < len(text):
        char = text[index]
        if quoted:
            result.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            index += 1
            continue
        if char == '"':
            quoted = True
        elif text.startswith("//", index):
            end = text.find("\n", index)
            end = len(text) if end < 0 else end
            result.extend(" " * (end - index))
            index = end
            continue
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            if end < 0:
                raise ConfigurationError("配置文件存在未结束的块注释")
            result.extend("\n" if c == "\n" else " " for c in text[index:end + 2])
            index = end + 2
            continue
        result.append(char)
        index += 1
    return "".join(result)


def _read(path: Path) -> Dict[str, Any]:
    try:
        value = json.loads(strip_json_comments(path.read_text(encoding="utf-8-sig")))
    except json.JSONDecodeError as exc:
        raise ConfigurationError(
            "配置文件 %s 第 %d 行、第 %d 列不是有效 JSONC" % (path.name, exc.lineno, exc.colno)
        ) from None
    except OSError:
        raise ConfigurationError("无法读取配置文件：" + str(path)) from None
    if not isinstance(value, dict):
        raise ConfigurationError("配置文件顶层必须是对象：" + path.name)
    return value


def _merge(base: Dict[str, Any], values: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in values.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def config_path(path: Optional[Path] = None) -> Path:
    configured = path or os.environ.get(CONFIG_ENV)
    if configured:
        return Path(configured).expanduser().resolve()
    return SKILL_ROOT / "config.local.jsonc"


def load_configuration(path: Optional[Path] = None) -> Dict[str, Any]:
    """Environment-selected local config overrides the credential-free example."""
    template = SKILL_ROOT / "config.example.jsonc"
    defaults = _read(template) if template.is_file() else {}
    selected = config_path(path)
    if selected.is_file():
        return _merge(defaults, _read(selected))
    if path is not None or CONFIG_ENV in os.environ:
        raise ConfigurationError("指定的配置文件不存在：" + str(selected))
    return defaults


def _expand_command_placeholders(template: str) -> str:
    """Resolve portable {python} and {skill_root} tokens inside command templates."""
    if not template:
        return ""
    return (
        template.replace("{python}", Path(sys.executable).as_posix())
        .replace("{skill_root}", SKILL_ROOT.as_posix())
    )


def command_template(env_name: str) -> str:
    if env_name in os.environ:
        return _expand_command_placeholders(os.environ[env_name].strip())
    key = COMMAND_KEYS.get(env_name, env_name)
    return _expand_command_placeholders(str(load_configuration().get("commands", {}).get(key) or "").strip())


def tool_path(env_name: str) -> Optional[str]:
    from_env = env_name in os.environ
    if from_env:
        value = os.environ[env_name]
    else:
        value = load_configuration().get("tool_paths", {}).get(env_name, "")
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    if from_env:
        # Bare command names in env vars (e.g. FFMPEG_BIN=ffmpeg) should resolve via PATH,
        # and relative env paths should resolve against CWD rather than the skill directory.
        if not path.is_absolute() and len(path.parts) == 1 and not path.exists():
            return shutil.which(raw) or raw
        return str(path.resolve())
    if not path.is_absolute():
        path = config_path().parent / path
    return str(path.resolve())


def remote_passwords(configuration: Optional[Dict[str, Any]] = None) -> List[str]:
    """Return ordered SSH password candidates; explicit env password disables alternates."""
    if "STORY2DRAMA_REMOTE_PASSWORD" in os.environ:
        value = os.environ["STORY2DRAMA_REMOTE_PASSWORD"]
        return [value] if value else []
    config = configuration if configuration is not None else load_configuration()
    remote = config.get("ssh_233", {}) if isinstance(config.get("ssh_233"), dict) else {}
    primary = str(remote.get("password") or "")
    alternates = remote.get("alternate_passwords") or remote.get("alternate_passwords_from_111_txt") or []
    candidates = [primary] + [str(item) for item in (alternates if isinstance(alternates, list) else [])]
    return [item for item in dict.fromkeys(candidates) if item]


def fish_credentials(configuration: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """Read FishAudio S2-Pro API settings from config with environment overrides."""
    config = configuration if configuration is not None else load_configuration()
    voice = config.get("voice_audio", {}) if isinstance(config.get("voice_audio"), dict) else {}
    dialogue = voice.get("dialogue", {}) if isinstance(voice.get("dialogue"), dict) else {}
    return {
        "api_base": os.environ.get("STORY2DRAMA_FISH_API_BASE", str(dialogue.get("fish_api_base") or "")).rstrip("/"),
        "api_key": os.environ.get("STORY2DRAMA_FISH_API_KEY", str(dialogue.get("fish_api_key") or "")),
    }


def ssh_options(**overrides: Any) -> Dict[str, Any]:
    """Compatibility for existing production helpers; credentials live in JSONC."""
    remote = load_configuration().get("ssh_233", {})
    if not isinstance(remote, dict):
        remote = {}
    port_raw = os.environ.get("STORY2DRAMA_REMOTE_PORT", remote.get("port", 22))
    try:
        port = int(port_raw)
    except (TypeError, ValueError):
        raise ConfigurationError("ssh_233.port 必须是有效整数端口") from None
    result = {
        "hostname": os.environ.get("STORY2DRAMA_REMOTE_HOST", str(remote.get("host") or "")),
        "username": os.environ.get("STORY2DRAMA_REMOTE_USER", str(remote.get("username") or "")),
        "password": os.environ.get("STORY2DRAMA_REMOTE_PASSWORD", str(remote.get("password") or "")),
        "port": port,
        "timeout": 30,
        "allow_agent": False,
        "look_for_keys": False,
    }
    result.update(overrides)
    return result


def postprocess_settings() -> Dict[str, Any]:
    value = load_configuration().get("postprocess", {})
    return value if isinstance(value, dict) else {}


def compliance_settings() -> Dict[str, Any]:
    value = load_configuration().get("compliance", {})
    return value if isinstance(value, dict) else {}


def budget_settings() -> Dict[str, Any]:
    value = load_configuration().get("generation_budget", {})
    return value if isinstance(value, dict) else {}


def review_settings() -> Dict[str, Any]:
    value = load_configuration().get("review", {})
    return value if isinstance(value, dict) else {}


def voice_f0_settings() -> Dict[str, Any]:
    value = load_configuration().get("voice_f0", {})
    return value if isinstance(value, dict) else {}


def lint_settings() -> Dict[str, Any]:
    value = load_configuration().get("lint", {})
    return value if isinstance(value, dict) else {}


def remote_models_config(configuration: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return the unified 233 model repository layout (default /home/models)."""
    config = configuration if configuration is not None else load_configuration()
    section = config.get("remote_models", {}) if isinstance(config.get("remote_models"), dict) else {}
    media = config.get("remote_media", {}) if isinstance(config.get("remote_media"), dict) else {}
    raw_root = os.environ.get(
        "STORY2DRAMA_REMOTE_MODELS_ROOT",
        str(section.get("root") or media.get("models_root") or DEFAULT_REMOTE_MODELS_ROOT),
    ).strip()
    root = raw_root.rstrip("/") or DEFAULT_REMOTE_MODELS_ROOT
    custom_layout = section.get("layout") if isinstance(section.get("layout"), dict) else {}
    layout: Dict[str, str] = {}
    for key, relative in DEFAULT_REMOTE_MODELS_LAYOUT.items():
        value = str(custom_layout.get(key) or relative).strip()
        layout[key] = value if value.startswith("/") else (root + "/" + value.lstrip("/"))
    for key, value in custom_layout.items():
        if key not in layout and isinstance(value, str) and value.strip():
            text = value.strip()
            layout[key] = text if text.startswith("/") else (root + "/" + text.lstrip("/"))
    scan_roots = section.get("scan_roots") if isinstance(section.get("scan_roots"), list) else [
        root,
        "/home/shortdrama_studio",
        "/home/ai_studio",
        "/home/node/ComfyUI/models",
        "/home/node/camoufox/ComfyUI/models",
        "/opt/h3lite",
        "/root/shortdrama-postprocess",
        "/root/.cache",
    ]
    return {
        "root": root,
        "layout": layout,
        "scan_roots": [str(item).rstrip("/") or "/" for item in scan_roots if str(item).strip()],
        "symlink_legacy_paths": bool(section.get("symlink_legacy_paths", True)),
    }
