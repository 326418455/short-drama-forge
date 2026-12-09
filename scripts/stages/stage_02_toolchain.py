"""Stage 2: publish the text, image, video and audio routing table."""

from __future__ import annotations

import os

from configuration import command_template, remote_models_config
from stage_layout import artifact_rel


def run(app, project):
    config = app.provider_config()
    image_fallback = list(config.get("image_fallback_models") or ["Qwen-Image 2.1", "Z-Image Turbo", "FLUX.1-dev"])
    remote_models = config.get("remote_models") or remote_models_config()
    toolchain = {
        "updated_at": app.utc_now(),
        "llm": {
            "provider_order": ["opencode", "aili", "chatgpt"],
            "routes": app.public_text_routes(config),
            "request_policy": {"ordinary_timeout_seconds": app.DEFAULT_TEXT_TIMEOUT,
                               "long_timeout_seconds": app.DEFAULT_LONG_TEXT_TIMEOUT,
                               "long_reasoning_effort": os.environ.get(
                                   "STORY2DRAMA_TEXT_LONG_REASONING_EFFORT",
                                   app.DEFAULT_LONG_TEXT_REASONING_EFFORT)},
        },
        "remote_text": {
            "provider": "ollama-on-233",
            "host": config["remote_host"],
            "user": config["remote_user"],
            "model": config["remote_text_model"],
            "ollama_url": config["remote_ollama_url"],
        },
        "image": {
            "provider_order": ["chatgpt-primary", "legacy"],
            "routes": app.public_image_routes(config),
            "fallback_provider": "ssh-233",
            "fallback_models": image_fallback,
        },
        "remote_image": {
            "host": config["remote_host"],
            "user": config["remote_user"],
            "model_priority": image_fallback,
            "command_configured": bool(config["remote_image_command"]),
        },
        "remote_models": remote_models,
        "video": {"provider": "minimax-h3", "fallback": ["Wan 2.2 I2V 14B"],
                  "s2v": ["Wan 2.2 S2V 14B"], "models_root": remote_models.get("root", "/home/models"),
                  "h3lite_root": app.h3lite_root(),
                  "comfyui": os.environ.get("H3LITE_COMFYUI")},
        "audio": {
            "voice_design": ["VoxCPM2", "Qwen3-TTS VoiceDesign"],
            "dialogue": [app.DEFAULT_TTS_ENGINE, app.FISH_TTS_ENGINE],
            "foley": ["MOSS-SoundEffect v2.0", "MMAudio", "HunyuanVideo-Foley"],
            "music": ["ACE-Step 1.5"],
            "commands": {
                "voice": bool(command_template("STORY2DRAMA_VOICE_COMMAND")),
                "indextts": bool(command_template("STORY2DRAMA_INDEXTTS_COMMAND")
                                 or command_template("STORY2DRAMA_TTS_COMMAND")),
                "fish": bool(command_template("STORY2DRAMA_FISH_COMMAND")
                             or command_template("STORY2DRAMA_TTS_COMMAND")),
                "sfx": bool(command_template("STORY2DRAMA_SFX_COMMAND")),
                "music": bool(command_template("STORY2DRAMA_MUSIC_COMMAND")),
                "asr": bool(command_template("STORY2DRAMA_ASR_COMMAND")),
                "face_review": bool(command_template("STORY2DRAMA_FACE_REVIEW_COMMAND")),
                "wav2lip": bool(command_template("STORY2DRAMA_WAV2LIP_COMMAND")),
                "latentsync": bool(command_template("STORY2DRAMA_LATENTSYNC_COMMAND")),
            },
        },
    }
    target_rel = artifact_rel(project, "toolchain")
    app.write_json(project / target_rel, toolchain)
    return [target_rel]
