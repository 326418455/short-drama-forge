#!/usr/bin/env python3
"""Orchestrate the 18-stage short-drama-forge pipeline.

The script owns project state, manifests, hashes, deterministic checks, and
provider hand-offs. Creative generation tries the configured cloud text
providers in priority order, with the 233 machine's Qwen3-32B Ollama service as
the last-resort text fallback. Media generation is delegated to the configured
image service, the SSH 233 fallback queue, bundled H3 runtime tools, ffmpeg, and
Blender. Missing providers block the current stage instead of creating
fabricated media.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from pipeline_io import StageBlocked, atomic_write_text, read_json, write_json
from configuration import (ConfigurationError, command_template, fish_credentials,
                           load_configuration, postprocess_settings, remote_models_config,
                           remote_passwords, tool_path)
from artifact_versions import backup_existing, publish_file, version_id
from h3_contract import compile_h3_smoke, compile_h3_specs
from legacy_cleanup import clean_legacy_artifacts
import media_evidence
from production_contracts import (
    ALLOWED_LIPSYNC_METHODS, DEFAULT_TTS_ENGINE, FISH_TTS_ENGINE, MAX_SFX_SECONDS, SFX_ENGINE, SFX_SAMPLE_RATE,
    asset_qa_errors, cut_evidence_errors, delivery_errors,
    emotion_library_errors, evaluate_timing, lip_sync_errors,
    final_evidence_errors, lipsync_evidence_errors, normalize_tts_engine,
    normalize_voice_engine, normalized_tags, sfx_plan_errors,
    smoke_candidate, smoke_candidate_errors, smoke_verdict, tts_route_errors,
    validate_coverage_contract, validate_prompt_contract, validate_shot_contract,
    voice_library_errors,
)
from screenplay_planning import plan_episodes, plan_source
from screenplay_writing import write_episodes
from stage_layout import (
    LAYOUT_VERSION_LEGACY, LAYOUT_VERSION_STAGED, STAGE_DIRS,
    archive_targets_from_stage, artifact_path, artifact_rel, ensure_initial_dirs,
    glob_scripts, glob_shows, is_staged_layout, production_episodes,
    stage_contract_path, stage_result_path,
)

MINIMUM_PYTHON = (3, 9)
SCREENPLAY_WORKFLOW = "write-screenplay-v6.3-1"
SKILL_VERSION = "1.4.0"
EXCLUDED_IMAGE_FILENAMES = {"title.png", "end.png"}

# Provider defaults supplied for this skill. Runtime/project artifacts never
# receive credentials. All host/credential values come from config.local.jsonc
# or environment variables.
DEFAULT_TEXT_REASONING_EFFORT = "max"
DEFAULT_TEXT_TIMEOUT = 240
DEFAULT_LONG_TEXT_TIMEOUT = 600
DEFAULT_LONG_TEXT_REASONING_EFFORT = "high"
DEFAULT_IMAGE_MODEL = "gpt-image-2.6"
DEFAULT_REMOTE_IMAGE_MODEL = "Qwen-Image 2.1"

STAGES = [
    (1, "环境与模型准备"),
    (2, "设置模型或工具"),
    (3, "初始化设置"),
    (4, "原著分析与选材"),
    (5, "故事开发与分集 / 集纲"),
    (6, "单集剧本"),
    (7, "视觉设定与资产盘点"),
    (8, "资产提示词"),
    (9, "资产图生成"),
    (10, "3D 白模 / 预演"),
    (11, "分镜 / 镜头表"),
    (12, "视频提示词"),
    (13, "生成前校验"),
    (14, "视频生成"),
    (15, "质检与失败恢复"),
    (16, "后期：剪辑 / 声音 / 字幕"),
    (17, "审查 / 验收"),
    (18, "导出与交付"),
]

STAGE_OUTPUTS = {
    1: ["01-environment/environment.json"],
    2: ["02-toolchain/toolchain.json"],
    3: ["project.json", "pipeline_state.json", "03-init/source-index.json"],
    4: ["04-source-analysis/novel-analysis.json"],
    5: ["05-episode-planning/story-bible.json", "05-episode-planning/episode-map.jsonl"],
    6: ["06-script/continuity-ledger.json"],
    7: ["07-visual-setup/catalog.json", "07-visual-setup/canon.json"],
    8: ["08-asset-prompts/assets.jsonl"],
    9: ["09-asset-images/manifest.json"],
    10: ["10-previs/previz-manifest.json"],
    11: ["11-storyboard"],
    12: ["12-video-prompts/index.json"],
    13: ["13-preflight/preflight.json", "13-preflight/h3-preflight.json"],
    14: ["14-generation/show_manifest.json"],
    15: ["15-qa/recovery-log.jsonl"],
    16: ["16-postprocess/delivery/editing-sheet.json"],
    17: ["17-review/final-review.json"],
    18: ["18-delivery/manifest.json", "18-delivery/checksums.sha256"],
}


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def h3_frame_grid(fps: float, minimum_seconds: float = 3.0,
                  maximum_seconds: float = 15.0) -> List[int]:
    """Return the H3 native segment lengths (17k+5 frames) inside the shot range.

    Observed on the 233 ComfyUI H3 Ref2VA graph: a requested length is rounded
    up to the next 17k+5 frame count (76->90, 91->107, 204->209). Requesting a
    grid value keeps output frames equal to the expected frames, so the strict
    frame-padding check passes without widening tolerances.
    """
    low = int(math.ceil(minimum_seconds * fps))
    high = int(maximum_seconds * fps)
    frames = []
    k = 0
    while True:
        value = 17 * k + 5
        k += 1
        if value < low:
            continue
        if value > high:
            break
        frames.append(value)
    return frames


def quantize_shot_durations(episodes: Sequence[Dict[str, Any]], fps: float = 24.0) -> None:
    """Snap every shot duration onto the H3 frame grid before writing show.json."""
    grid = h3_frame_grid(fps)
    if not grid:
        return
    for episode in episodes or []:
        if not isinstance(episode, dict):
            continue
        for shot in episode.get("shots") or []:
            if not isinstance(shot, dict):
                continue
            try:
                duration = float(shot.get("duration") or 0)
            except (TypeError, ValueError):
                continue
            if duration <= 0:
                continue
            target = next((value for value in grid if value >= duration * fps), grid[-1])
            shot["duration"] = round(target / fps, 4)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_paths(root: Path, paths: Iterable[Path]) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths, key=lambda item: item.as_posix()):
        if path.is_file():
            digest.update(path.relative_to(root).as_posix().encode("utf-8"))
            digest.update(sha256_file(path).encode("ascii"))
    return digest.hexdigest()


def project_snapshot_hash(project: Path) -> str:
    paths = []
    for path in project.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(project).as_posix()
        if relative.startswith(("archive/", "backup/", ".postprocess-work/")) \
                or "/.work/" in "/" + relative \
                or "/__pycache__/" in "/" + relative or relative == "pipeline_state.json":
            continue
        paths.append(path)
    return sha256_paths(project, paths)


def project_path(project: Path, relative: str) -> Path:
    candidate = (project / relative).resolve()
    root = project.resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError("path escapes project root: %s" % relative)
    return candidate


def project_asset_path(project: Path, value: Any, label: str) -> Path:
    """Resolve a model-authored media path and block traversal/symlink escapes."""
    text = str(value or "").strip()
    if not text:
        raise StageBlocked(label + " 缺少路径", "为该项目产物写入项目内的相对路径后重跑。")
    try:
        return project_path(project, text)
    except ValueError:
        raise StageBlocked(
            label + " 路径越界：" + text,
            "所有媒体路径必须位于项目目录内且不能是符号链接，改用项目内相对路径后重跑。",
        )


def is_excluded_image_name(name: str) -> bool:
    """True only for the title/end cards, not for arbitrary files called ``end.*``."""
    base = Path(str(name)).name.lower()
    if base in EXCLUDED_IMAGE_FILENAMES:
        return True
    stem, dot, suffix = base.partition(".")
    if stem not in {"title", "end"}:
        return False
    return suffix == "" or ("." + suffix) in EXCLUDED_IMAGE_FILENAMES \
        or suffix in {"png", "jpg", "jpeg", "webp", "bmp"}


def command_path(name: str, configured: Optional[str] = None) -> Optional[str]:
    if configured:
        return configured if Path(configured).exists() else None
    return shutil.which(name)


def h3lite_root() -> Optional[str]:
    import h3_locator
    return h3_locator.resolve_h3_root().get("root")


def run_command(command: Sequence[str], cwd: Optional[Path] = None, timeout: int = 120,
                env: Optional[Dict[str, str]] = None) -> Tuple[int, str, str]:
    try:
        run_env = dict(os.environ, **env) if env else None
        result = subprocess.run(
            list(command), cwd=str(cwd) if cwd else None, env=run_env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        return result.returncode, result.stdout, result.stderr
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, "", str(exc)


def parse_json_response(text: str) -> Dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("model response did not contain a JSON object")
    value = json.loads(cleaned[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("model response must be a JSON object")
    return value


def http_json(url: str, payload: Dict[str, Any], headers: Optional[Dict[str, str]] = None, timeout: int = 180) -> Any:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def build_request() -> urllib.request.Request:
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            req.add_header(key, value)
        return req

    try:
        with urllib.request.urlopen(build_request(), timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, OSError):
        # Retry direct with a fresh Request (ProxyHandler mutates Request.set_proxy in place).
        if not urllib.request.getproxies():
            raise
        direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with direct_opener.open(build_request(), timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))


def provider_headers(bearer: str, api_key: str) -> Dict[str, str]:
    headers: Dict[str, str] = {}
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    if api_key:
        # Different OpenAI-compatible gateways use one of these spellings.
        headers["api_key"] = api_key
        headers["api-key"] = api_key
        headers["X-API-Key"] = api_key
    return headers


def openai_chat_completions_url(base_url: str) -> str:
    suffix = "/chat/completions" if base_url.endswith("/v1") else "/v1/chat/completions"
    return base_url + suffix


def text_route_headers(route: Dict[str, Any], project: Path) -> Dict[str, str]:
    headers = provider_headers(route["api_key"], "")
    headers["User-Agent"] = "short-drama-forge/" + SKILL_VERSION
    if route["provider"] == "opencode":
        session_id = hashlib.sha256(str(project.resolve()).encode("utf-8")).hexdigest()[:32]
        headers["x-opencode-session"] = "short-drama-forge-" + session_id
    return headers


def load_skill_credentials() -> Dict[str, Any]:
    try:
        return load_configuration()
    except ConfigurationError as exc:
        raise StageBlocked(str(exc), "Check config.local.jsonc or STORY2DRAMA_CONFIG.") from None


def text_provider_routes(credentials: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Build the ordered OpenCode -> aili -> ChatGPT text failover chain."""
    routes: List[Dict[str, Any]] = []
    effort_override = os.environ.get("STORY2DRAMA_TEXT_REASONING_EFFORT")
    for provider in credentials.get("text_providers", []):
        if not isinstance(provider, dict):
            continue
        name = str(provider.get("name", "")).strip().lower()
        if not name:
            continue
        prefix = "STORY2DRAMA_" + re.sub(r"[^A-Z0-9]+", "_", name.upper())
        base_url = os.environ.get(prefix + "_BASE_URL", str(provider.get("base_url", ""))).rstrip("/")
        api_key = os.environ.get(prefix + "_API_KEY", str(provider.get("api_key", "")))
        configured_models = provider.get("models", [])
        model_override = os.environ.get(prefix + "_MODELS")
        if model_override is not None:
            configured_models = [{"id": item.strip()} for item in model_override.split(",") if item.strip()]
        models: List[Dict[str, str]] = []
        for item in configured_models:
            if isinstance(item, str):
                item = {"id": item}
            if not isinstance(item, dict) or not item.get("id"):
                continue
            models.append({
                "id": str(item["id"]),
                "reasoning_effort": effort_override or str(item.get("reasoning_effort", DEFAULT_TEXT_REASONING_EFFORT)),
            })
        routes.append({"provider": name, "base_url": base_url, "api_key": api_key, "models": models})
    return routes


def public_text_routes(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return route metadata without credentials for project manifests."""
    return [{
        "provider": route["provider"],
        "base_url": route["base_url"],
        "models": route["models"],
        "configured": bool(route["base_url"] and route["api_key"] and route["models"]),
    } for route in config["text_routes"]]


def public_image_routes(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return ordered image-route metadata without credentials."""
    return [{
        "provider": route["provider"],
        "generation_url": route["generation_url"],
        "models": route["models"],
        "configured": bool(route["generation_url"] and (route["bearer"] or route["api_key"]) and route["models"]),
    } for route in config["image_routes"]]


def provider_config() -> Dict[str, Any]:
    credentials = load_skill_credentials()
    api_credentials = credentials.get("api") if isinstance(credentials.get("api"), dict) else {}
    ssh_credentials = credentials.get("ssh_233") if isinstance(credentials.get("ssh_233"), dict) else {}
    remote_text = credentials.get("remote_text") if isinstance(credentials.get("remote_text"), dict) else {}
    api_base = os.environ.get("STORY2DRAMA_API_BASE", str(api_credentials.get("base_url") or "")).rstrip("/")
    api_docs = os.environ.get("STORY2DRAMA_API_DOCS", str(api_credentials.get("docs_url") or "")).rstrip("/")
    bearer = os.environ.get("STORY2DRAMA_API_BEARER", str(api_credentials.get("authorization_bearer") or ""))
    api_key = os.environ.get("STORY2DRAMA_API_KEY", str(api_credentials.get("api_key") or ""))
    text_routes = text_provider_routes(credentials)
    image_base = os.environ.get("STORY2DRAMA_IMAGE_BASE", api_base).rstrip("/")
    image_key = os.environ.get("STORY2DRAMA_IMAGE_KEY", api_key)
    image_bearer = os.environ.get("STORY2DRAMA_IMAGE_BEARER", bearer)
    image_primary = credentials.get("image_primary") if isinstance(credentials.get("image_primary"), dict) else {}
    primary_url = os.environ.get("STORY2DRAMA_IMAGE_PRIMARY_URL", str(image_primary.get("generation_url") or "")).rstrip("/")
    primary_key = os.environ.get("STORY2DRAMA_IMAGE_PRIMARY_API_KEY", str(image_primary.get("api_key") or ""))
    primary_quality = os.environ.get("STORY2DRAMA_IMAGE_PRIMARY_QUALITY")
    configured_primary_models = image_primary.get("models", [])
    primary_model_override = os.environ.get("STORY2DRAMA_IMAGE_PRIMARY_MODELS")
    if primary_model_override is not None:
        configured_primary_models = [{"id": item.strip()} for item in primary_model_override.split(",") if item.strip()]
    primary_models: List[Dict[str, str]] = []
    for item in configured_primary_models:
        if isinstance(item, str):
            item = {"id": item}
        if not isinstance(item, dict) or not item.get("id"):
            continue
        quality = item.get("quality", "max")
        primary_models.append({
            "id": str(item["id"]),
            "quality": primary_quality or (str(quality) if quality else ""),
        })
    legacy_model = os.environ.get("STORY2DRAMA_IMAGE_MODEL", DEFAULT_IMAGE_MODEL)
    image_routes = [
        {
            "provider": "chatgpt-primary",
            "generation_url": primary_url,
            "bearer": primary_key,
            "api_key": "",
            "models": primary_models,
        },
        {
            "provider": "legacy",
            "generation_url": image_base + "/images/generations" if image_base else "",
            "bearer": image_bearer,
            "api_key": image_key,
            "models": [{"id": legacy_model, "quality": ""}] if legacy_model else [],
        },
    ]
    fish = fish_credentials(credentials)
    remote_port_raw = os.environ.get("STORY2DRAMA_REMOTE_PORT", ssh_credentials.get("port", 22))
    try:
        remote_port = int(remote_port_raw)
    except (TypeError, ValueError):
        remote_port = 22
    alternates = ssh_credentials.get("alternate_passwords") or ssh_credentials.get("alternate_passwords_from_111_txt") or []
    usage = credentials.get("usage") if isinstance(credentials.get("usage"), dict) else {}
    raw_fallback = usage.get("image_fallback")
    image_fallback_models = (
        [str(item).strip() for item in raw_fallback if str(item).strip()]
        if isinstance(raw_fallback, list) and raw_fallback
        else ["Qwen-Image 2.1", "Z-Image Turbo", "FLUX.1-dev"]
    )
    return {
        "api_base": api_base,
        "api_docs": api_docs,
        "bearer": bearer,
        "api_key": api_key,
        "text_routes": text_routes,
        "image_routes": image_routes,
        "image_base": image_base,
        "image_key": image_key,
        "image_bearer": image_bearer,
        "remote_host": os.environ.get("STORY2DRAMA_REMOTE_HOST", str(ssh_credentials.get("host") or "")),
        "remote_user": os.environ.get("STORY2DRAMA_REMOTE_USER", str(ssh_credentials.get("username") or "")),
        "remote_port": remote_port,
        "remote_password": os.environ.get("STORY2DRAMA_REMOTE_PASSWORD", str(ssh_credentials.get("password") or "")),
        "remote_password_alternates": alternates if isinstance(alternates, list) else [],
        "remote_passwords": remote_passwords(credentials),
        "remote_text_model": os.environ.get("STORY2DRAMA_REMOTE_TEXT_MODEL", str(remote_text.get("model") or "qwen3:32b")),
        "remote_ollama_url": os.environ.get("STORY2DRAMA_REMOTE_OLLAMA_URL", str(remote_text.get("ollama_url") or "http://127.0.0.1:11434/api/chat")),
        "remote_image_model": os.environ.get("STORY2DRAMA_REMOTE_IMAGE_MODEL", image_fallback_models[0] if image_fallback_models else DEFAULT_REMOTE_IMAGE_MODEL),
        "image_fallback_models": image_fallback_models,
        "remote_image_command": command_template("STORY2DRAMA_REMOTE_IMAGE_COMMAND"),
        "remote_models": remote_models_config(credentials),
        "fish_api_base": fish["api_base"],
        "fish_api_key": fish["api_key"],
    }


def remote_ollama_json(config: Dict[str, Any], payload: Dict[str, Any]) -> Any:
    """Call the Ollama API on the configured remote host through SSH."""
    try:
        import paramiko  # type: ignore
    except ImportError as exc:
        raise RuntimeError("paramiko is required for the remote text-model fallback") from exc

    if not config.get("remote_host") or not config.get("remote_user"):
        raise RuntimeError("remote SSH host/username is not configured in ssh_233")
    encoded = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
    python_code = (
        "import base64,json,urllib.request; "
        "p=json.loads(base64.b64decode(%s)); "
        "r=urllib.request.Request(p['url'],data=json.dumps(p['payload'],ensure_ascii=False).encode('utf-8'),"
        "headers={'Content-Type':'application/json'},method='POST'); "
        "print(urllib.request.urlopen(r,timeout=180).read().decode('utf-8'))"
    ) % repr(encoded)
    command = "python3 -c " + shlex.quote(python_code)
    passwords = list(config.get("remote_passwords") or [])
    if not passwords:
        primary = str(config.get("remote_password") or "")
        alternates = [str(item) for item in config.get("remote_password_alternates", []) if str(item) != primary]
        passwords = [item for item in ([primary] + alternates) if item]
    if not passwords:
        raise RuntimeError("remote SSH password is not configured in ssh_233")
    last_error: Optional[Exception] = None
    for password in passwords:
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname=config["remote_host"],
                username=config["remote_user"],
                password=password,
                port=int(config.get("remote_port", 22)),
                timeout=20,
                banner_timeout=20,
                auth_timeout=20,
                look_for_keys=False,
                allow_agent=False,
            )
            _, stdout, stderr = client.exec_command(command, timeout=220)
            output = stdout.read().decode("utf-8", errors="replace").strip()
            error = stderr.read().decode("utf-8", errors="replace").strip()
            if not output:
                raise RuntimeError(error or "remote Ollama returned no output")
            return json.loads(output)
        except Exception as exc:  # paramiko exposes several connection/auth exception classes
            last_error = exc
        finally:
            client.close()
    raise RuntimeError("remote text model unavailable: " + str(last_error))


def text_request_profile(instruction: str, context: str) -> Dict[str, Any]:
    long_request = instruction.startswith("[screenplay/season]") or len(context) >= 50000
    if instruction.startswith("[screenplay/outline]"):
        try:
            data = json.loads(context)
            long_request = long_request or int(data.get("project", {}).get("episodes", {}).get("count", 0)) > 20
        except (json.JSONDecodeError, TypeError, ValueError):
            long_request = True
    return {
        "long_request": long_request,
        "timeout": DEFAULT_LONG_TEXT_TIMEOUT if long_request else DEFAULT_TEXT_TIMEOUT,
        "reasoning_effort": os.environ.get("STORY2DRAMA_TEXT_LONG_REASONING_EFFORT",
                                            DEFAULT_LONG_TEXT_REASONING_EFFORT) if long_request else None,
    }


def llm_json(project: Path, instruction: str, context: str) -> Dict[str, Any]:
    config = provider_config()
    request_profile = text_request_profile(instruction, context)
    messages = [
        {"role": "system", "content": "你是短剧制作总监。只返回严格 JSON，不要 Markdown，不要解释。原著事实、改编判断、原创补写和待确认项必须分开。"},
        {"role": "user", "content": instruction + "\n\n输入材料：\n" + context},
    ]
    errors: List[str] = []
    for route in config["text_routes"]:
        label = route["provider"]
        if not route["base_url"] or not route["api_key"] or not route["models"]:
            errors.append(label + ": provider is not configured")
            continue
        headers = text_route_headers(route, project)
        for model in route["models"]:
            model_label = label + "/" + model["id"]
            payload = {
                "model": model["id"],
                "messages": messages,
                "response_format": {"type": "json_object"},
            }
            effort = model["reasoning_effort"]
            if request_profile["reasoning_effort"] and not os.environ.get("STORY2DRAMA_TEXT_REASONING_EFFORT"):
                effort = request_profile["reasoning_effort"]
            if effort:
                payload["reasoning_effort"] = effort
            url = openai_chat_completions_url(route["base_url"])

            def attempt(body: Dict[str, Any]) -> Dict[str, Any]:
                response = http_json(url, body, headers=headers, timeout=request_profile["timeout"])
                return parse_json_response(response["choices"][0]["message"]["content"])

            try:
                return attempt(payload)
            except urllib.error.HTTPError as exc:
                # Some OpenAI-compatible gateways reject reasoning_effort even
                # though the model runs at its highest effort. Retry the same
                # model without the field before failing over to the next route.
                if "reasoning_effort" not in payload or exc.code not in (400, 422):
                    errors.append(model_label + ": " + str(exc))
                    continue
                retry_payload = {key: value for key, value in payload.items() if key != "reasoning_effort"}
                try:
                    return attempt(retry_payload)
                except (KeyError, IndexError, TypeError, AttributeError, ValueError, OSError,
                        urllib.error.URLError, json.JSONDecodeError) as retry_exc:
                    errors.append(model_label + ": " + str(retry_exc))
            except (KeyError, IndexError, TypeError, AttributeError, ValueError, OSError,
                    urllib.error.URLError, json.JSONDecodeError) as exc:
                errors.append(model_label + ": " + str(exc))

    remote_payload = {
        "url": config["remote_ollama_url"],
        "payload": {"model": config["remote_text_model"], "stream": False, "format": "json", "messages": messages},
    }
    try:
        response = remote_ollama_json(config, remote_payload)
        return parse_json_response(response["message"]["content"])
    except (KeyError, ValueError, OSError, urllib.error.URLError, json.JSONDecodeError, RuntimeError) as exc:
        raise StageBlocked(
            "OpenCode/aili/ChatGPT 文本模型不可用：" + "; ".join(errors) + "; 233 Qwen3-32B：" + str(exc),
            "检查 OpenCode、aili、ChatGPT API 地址、凭据和额度，或确认 233 的 SSH、Ollama 和 qwen3:32b 可用后重试。",
        )


def chapter_index(text: str) -> List[Dict[str, Any]]:
    lines = text.splitlines()
    pattern = re.compile(r"^\s*(第\s*[0-9０-９零〇一二两三四五六七八九十百千万]+\s*[章节回集幕篇部]|Chapter\s+\d+)", re.IGNORECASE)
    matches = [index for index, line in enumerate(lines) if pattern.search(line)]
    if not matches:
        return [{"sequence": 1, "title": "全文", "line_start": 1, "line_end": len(lines), "source_number": None}]
    result = []
    for position, start in enumerate(matches):
        end = matches[position + 1] - 1 if position + 1 < len(matches) else len(lines) - 1
        heading = lines[start].strip()
        # Keep the prologue with the first chapter without shifting existing chapter numbers.
        line_start = 1 if position == 0 else start + 1
        result.append({"sequence": position + 1, "title": heading, "line_start": line_start, "line_end": end + 1, "source_number": heading})
    return result


def index_source(project: Path) -> Dict[str, Any]:
    source = artifact_path(project, "source_novel")
    text = source.read_text(encoding="utf-8-sig", errors="replace")
    if not text.strip():
        raise ValueError("小说原文为空")
    chapters = chapter_index(text)
    lines = text.splitlines()
    for chapter in chapters:
        body = "\n".join(lines[chapter["line_start"] - 1 : chapter["line_end"]])
        path = artifact_path(project, "source_chapter", seq=chapter["sequence"])
        record = {"chapter": chapter, "text": body}
        if read_json(path) != record:
            write_json(path, record)
    digest = sha256_file(source)
    write_json(artifact_path(project, "source_index"), {"source_sha256": digest, "chapters": chapters, "warnings": []})
    return {"path": artifact_rel(project, "source_novel"), "sha256": digest, "chapters": len(chapters)}


def init_project(args: argparse.Namespace) -> int:
    novel = Path(args.novel).resolve()
    project = Path(args.project).resolve()
    if not novel.is_file():
        raise SystemExit("小说文件不存在: %s" % novel)
    mode = getattr(args, "adaptation_mode", "compress")
    staged = getattr(args, "layout", "staged") != "legacy"
    count = args.episode_count
    if mode == "one-to-one":
        chapter_count = len(chapter_index(novel.read_text(encoding="utf-8-sig", errors="replace")))
        if count is not None and count != chapter_count:
            raise SystemExit("逐章转译需要每章一集：识别到 %d 章，指定了 %d 集。" % (chapter_count, count))
        count = chapter_count
    if count is None:
        count = 1
    if count < 1 or args.target_seconds < 1:
        raise SystemExit("集数和目标时长必须为正整数")
    if project.exists() and any(project.iterdir()) and not args.overwrite:
        raise SystemExit("项目目录非空，使用 --overwrite 才能初始化: %s" % project)
    project.mkdir(parents=True, exist_ok=True)
    ensure_initial_dirs(project, staged=staged)
    project_data: Dict[str, Any] = {
        "schema_version": "1.0",
        "layout_version": LAYOUT_VERSION_STAGED if staged else LAYOUT_VERSION_LEGACY,
        "project_id": "shortdrama-" + hashlib.sha1((args.title + str(time.time())).encode()).hexdigest()[:12],
        "title": args.title,
        "source": {},
        "format": {"aspect_ratio": args.aspect_ratio, "width": args.width, "height": args.height, "fps": args.fps, "language": args.language},
        "adaptation_mode": mode,
        "episodes": {"count": count, "target_seconds": args.target_seconds, "selected": ["EP%03d" % i for i in range(1, count + 1)]},
        "production_profile": {"video_model": "minimax-h3", "prompt_language": args.language, "reference_mode": "fl2va"},
        "assumptions": ["未提供的类型、风格和节奏由模型依据原文提出并记录"],
        "created_at": utc_now(), "updated_at": utc_now(),
    }
    if staged:
        project_data["stage_dirs"] = {f"{stage_id:02d}": folder for stage_id, folder in STAGE_DIRS.items()}
    write_json(project / "project.json", project_data)
    source = artifact_path(project, "source_novel")
    source.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(novel, source)
    source_info = index_source(project)
    project_data["source"] = source_info
    write_json(project / "project.json", project_data)
    state = {"schema_version": "1.0", "screenplay_workflow": SCREENPLAY_WORKFLOW, "current_stage": 1, "stages": [{"id": i, "name": n, "status": "pending", "attempts": 0, "input_sha256": "", "output_sha256": "", "reason": "", "next_action": ""} for i, n in STAGES], "updated_at": utc_now()}
    write_json(project / "pipeline_state.json", state)
    print(json.dumps({"project": str(project), "layout_version": project_data["layout_version"], "chapters": source_info["chapters"], "source_sha256": source_info["sha256"]}, ensure_ascii=False, indent=2))
    return 0


def discover_runtime(project: Path) -> Dict[str, Any]:
    config = provider_config()
    ffmpeg = command_path("ffmpeg", tool_path("FFMPEG_BIN"))
    ffprobe = command_path("ffprobe", tool_path("FFPROBE_BIN"))
    nvidia = command_path("nvidia-smi")
    report: Dict[str, Any] = {
        "timestamp": utc_now(), "platform": platform.platform(), "python": sys.version, "cwd": str(project),
        "tools": {"python": sys.executable, "ffmpeg": ffmpeg, "ffprobe": ffprobe, "nvidia_smi": nvidia},
        "disk_free_bytes": shutil.disk_usage(project).free,
        "h3lite_root": h3lite_root(), "comfyui": os.environ.get("H3LITE_COMFYUI"),
        "providers": {
            "text": {"routes": public_text_routes(config)},
            "image": {"routes": public_image_routes(config)},
            "remote_image": {"host": config["remote_host"], "user": config["remote_user"],
                             "models": list(config.get("image_fallback_models") or ["Qwen-Image 2.1", "Z-Image Turbo", "FLUX.1-dev"])},
        },
        "remote_models": config.get("remote_models") or remote_models_config(),
        "warnings": [],
    }
    if os.environ.get("STORY2DRAMA_PROBE_REMOTE") == "1":
        try:
            import remote_models
            report["remote_probe"] = remote_models.audit_remote()
        except Exception as exc:
            report["warnings"].append("233 远程模型巡检失败：" + type(exc).__name__ + ": " + str(exc))
    if nvidia:
        code, stdout, stderr = run_command([nvidia, "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader"], timeout=20)
        report["gpu"] = {"returncode": code, "stdout": stdout.strip(), "stderr": stderr.strip()}
    else:
        report["warnings"].append("nvidia-smi 未找到，当前机器的 H3 检测不可用；233 远程 H3 仍需单独检查")
    if not ffmpeg or not ffprobe:
        report["warnings"].append("ffmpeg/ffprobe 未完整配置，后期或质检将阻塞")
    h3_root = h3lite_root()
    import h3_locator
    local_audit = h3_locator.audit_local_tools()
    report["local_capabilities"] = local_audit.get("capabilities", {})
    report["h3_locator"] = local_audit.get("tools", {}).get("h3lite", {})
    for w in local_audit.get("warnings", []):
        if w not in report["warnings"]:
            report["warnings"].append(w)
    if h3_root:
        doctor = h3_locator.find_h3_script("h3_doctor.py", h3_root)
        if doctor and doctor.is_file():
            code, stdout, stderr = run_command([sys.executable, str(doctor), "--json", "--root", str(project)], timeout=120)
            try:
                report["h3_doctor"] = json.loads(stdout)
            except json.JSONDecodeError:
                report["h3_doctor"] = {"returncode": code, "stdout": stdout[-4000:], "stderr": stderr[-4000:]}
    return report


def write_stage_result(project: Path, stage_id: int, status: str, outputs: List[str], warnings: List[str], reason: str = "", next_action: str = "") -> None:
    result = {"stage": stage_id, "name": dict(STAGES)[stage_id], "status": status, "outputs": outputs, "warnings": warnings, "reason": reason, "next_action": next_action, "completed_at": utc_now()}
    write_json(stage_result_path(project, stage_id), result)


def stage_content(project: Path, stage_id: int) -> str:
    keys = ["source_index"]
    if stage_id >= 5:
        keys += ["novel_analysis"]
    if stage_id >= 6:
        keys += ["story_bible", "episode_map"]
    if stage_id in (7, 11):
        keys += ["production_bible", "continuity_ledger"]
    if stage_id > 7:
        keys += ["canon", "asset_catalog"]
    paths = [project / "project.json"] if (project / "project.json").exists() else []
    benchmark_card = project / "00-benchmark" / "benchmark-card.json"
    if benchmark_card.is_file() and stage_id in (5, 6, 11, 12):
        paths.append(benchmark_card)
    for key in keys:
        path = artifact_path(project, key)
        if path.exists():
            paths.append(path)
    paths.extend(glob_scripts(project, production=stage_id >= 7))
    if stage_id >= 12:
        paths.extend(glob_shows(project, production=True))
    sections = []
    if stage_id in (7, 8, 11, 12):
        import director_rules
        meta = read_json(project / "project.json", {})
        preset = director_rules.get_director_style(
            style_id=meta.get("director_style"),
            genre=str(meta.get("genre_track") or "drama"),
        )
        sections.append(
            "director_style_preset.json\n" + json.dumps(preset, ensure_ascii=False, indent=2)
        )
    active = production_episodes(project)
    for path in paths:
        if path.name == "continuity-ledger.json" and active:
            # 只生产部分集数时，账本里其他集的累积状态会把上下文撑爆。
            # 仅保留当前生产集的逐集增量。
            scoped = {"episodes": [], "closing_state": {}}
            for eid in active:
                cont = artifact_path(project, "continuity_json", ep=eid)
                if cont.is_file():
                    changes = read_json(cont, {}).get("changes")
                    if isinstance(changes, dict):
                        scoped["episodes"].append({"episode_id": eid, "changes": changes})
            value = json.dumps(scoped, ensure_ascii=False)
        else:
            value = path.read_text(encoding="utf-8", errors="replace")
        # Pass complete scripts and continuity records to asset breakdown and storyboarding.
        screenplay_input = path.name in ("script.json", "production-bible.json", "continuity-ledger.json")
        if stage_id not in (7, 11) or not screenplay_input:
            value = value[:20000]
        sections.append(path.relative_to(project).as_posix() + "\n" + value)
    return "\n".join(sections)


def ensure_episode_dirs(project: Path, episode_ids: Iterable[str]) -> None:
    for episode_id in episode_ids:
        artifact_path(project, "storyboard_ep_dir", ep=episode_id).mkdir(parents=True, exist_ok=True)
        if not is_staged_layout(project):
            artifact_path(project, "prompt_ep_dir", ep=episode_id).mkdir(parents=True, exist_ok=True)


def _probe_audio_duration(path: Path) -> Optional[float]:
    ffprobe = command_path("ffprobe", tool_path("FFPROBE_BIN"))
    if not ffprobe:
        return None
    code, stdout, _ = run_command([
        ffprobe, "-v", "error", "-show_entries", "format=duration", "-of",
        "default=nw=1:nk=1", str(path),
    ], timeout=60)
    try:
        return float(stdout.strip()) if code == 0 else None
    except ValueError:
        return None


def _manifest_assets(project: Path, relative: str, group: str,
                     key: str) -> Dict[str, Dict[str, Any]]:
    data = read_json(project / relative, {})
    items = data.get(group, []) if isinstance(data, dict) else []
    return {str(item.get(key)): item for item in items
            if isinstance(item, dict) and item.get(key)}


def _canon_voice(canon: Dict[str, Any], shot: Dict[str, Any], speaker: Any) -> Dict[str, Any]:
    voices = canon.get("voices") if isinstance(canon, dict) else {}
    keys = [str(item) for item in (shot.get("characters") or [])] + [str(speaker or "")]
    if isinstance(voices, dict):
        for key in keys:
            value = voices.get(key)
            if isinstance(value, dict):
                return value
    elif isinstance(voices, list):
        for key in keys:
            for item in voices:
                if isinstance(item, dict) and str(item.get("character_id") or item.get("voice_id") or item.get("id") or "") == key:
                    return item
    return {}


def _tts_template(engine: str) -> str:
    if engine == FISH_TTS_ENGINE:
        return command_template("STORY2DRAMA_FISH_COMMAND").strip() \
            or command_template("STORY2DRAMA_TTS_COMMAND").strip()
    return command_template("STORY2DRAMA_INDEXTTS_COMMAND").strip() \
        or command_template("STORY2DRAMA_TTS_COMMAND").strip()


def ensure_voice_assets(project: Path) -> Dict[str, Any]:
    """Build the character voice library with VoxCPM2 / Qwen3-TTS VoiceDesign.

    A ``production/voices/plan.json`` describes each fixed character voice in
    natural language; the configured ``STORY2DRAMA_VOICE_COMMAND`` renders the
    base dry voice. The manifest is the frozen library consumed by stage 11.
    """
    plan = read_json(artifact_path(project, "voices_plan"), {})
    manifest = read_json(artifact_path(project, "voices_manifest"), {})
    source = plan or manifest
    if not source:
        return {"status": "SKIPPED", "voices": []}
    issues = voice_library_errors(source)
    if issues:
        raise StageBlocked("角色音色库计划不合格：" + "; ".join(issues[:8]),
                           "补齐 voice_id、engine（VoxCPM2/Qwen3-TTS）、description 和 path 后重跑阶段 11。")
    template = command_template("STORY2DRAMA_VOICE_COMMAND").strip()
    records: List[Dict[str, Any]] = []
    for item in source.get("voices", []):
        voice_id = str(item.get("voice_id") or "")
        engine = normalize_voice_engine(item.get("engine") or "VoxCPM2")
        raw_path = str(item.get("path") or "").replace("\\", "/").strip()
        if is_staged_layout(project) and not raw_path.startswith("11-storyboard/"):
            output_value = artifact_rel(project, "voices_wav", voice_id=voice_id)
        else:
            output_value = raw_path or artifact_rel(project, "voices_wav", voice_id=voice_id)
        output = project_asset_path(project, output_value, "角色基准干声")
        if not output.is_file():
            if not template:
                raise StageBlocked(
                    "阶段 11 缺少角色基准干声 %s" % output_value,
                    "配置 STORY2DRAMA_VOICE_COMMAND（支持 {description}/{out}/{voice_id}/"
                    "{engine}/{character} 占位符），或先用 VoxCPM2/Qwen3-TTS 生成并放入项目。",
                )
            command = [part.replace("{description}", str(item.get("description", "")))
                       .replace("{out}", str(output))
                       .replace("{voice_id}", voice_id)
                       .replace("{engine}", engine)
                       .replace("{character}", str(item.get("character_id", "")))
                       .replace("{text}", str(item.get("reference_text", "")))
                       for part in shlex.split(template)]
            output.parent.mkdir(parents=True, exist_ok=True)
            code, stdout, stderr = run_command(command, timeout=1800)
            if code != 0 or not output.is_file():
                raise StageBlocked(engine + " 建音色失败：" + (stderr or stdout)[-1200:],
                                   "检查声线描述和参考文本，只重跑该角色基准干声。")
        records.append({
            "voice_id": voice_id,
            "character_id": str(item.get("character_id") or ""),
            "engine": engine,
            "description": str(item.get("description") or ""),
            "path": output_value,
            "reference_text": str(item.get("reference_text") or ""),
            "contrast_group": str(item.get("contrast_group") or ""),
            "status": "READY",
        })
    result = {"status": "READY", "design_engine": "VoxCPM2/Qwen3-TTS",
              "voices": records, "updated_at": utc_now()}
    write_json(artifact_path(project, "voices_manifest"), result)
    return result


def ensure_emotion_assets(project: Path) -> Dict[str, Any]:
    """Ensure emotion reference clips exist, synthesizing missing ones via VOICE_COMMAND."""
    manifest_path = artifact_path(project, "emotion_manifest")
    source = read_json(manifest_path, {})
    if not source or not isinstance(source.get("emotions"), list):
        return {"status": "SKIPPED", "emotions": []}
    template = command_template("STORY2DRAMA_VOICE_COMMAND").strip()
    records: List[Dict[str, Any]] = []
    for item in source.get("emotions", []):
        if not isinstance(item, dict):
            continue
        emotion_id = str(item.get("emotion_id") or "")
        label = str(item.get("label") or emotion_id)
        description = str(item.get("description") or label)
        raw_path = str(item.get("path") or "").replace("\\", "/").strip()
        if is_staged_layout(project) and not raw_path.startswith("11-storyboard/"):
            output_value = artifact_rel(project, "emotion_wav", emotion_id=emotion_id)
        else:
            output_value = raw_path or artifact_rel(project, "emotion_wav", emotion_id=emotion_id)
        output = project_asset_path(project, output_value, "情绪参考音频")
        if not output.is_file():
            if not template:
                raise StageBlocked(
                    "阶段 11 情绪参考文件缺失：%s" % output_value,
                    "配置 STORY2DRAMA_VOICE_COMMAND 或先导出情绪参考音频后重跑阶段 11。",
                )
            ref_text = str(item.get("reference_text") or (label + "。" + description))[:80]
            command = [part.replace("{description}", label + "，" + description)
                       .replace("{out}", str(output))
                       .replace("{voice_id}", emotion_id)
                       .replace("{engine}", "VoxCPM2")
                       .replace("{character}", "EMOTION")
                       .replace("{text}", ref_text)
                       for part in shlex.split(template)]
            output.parent.mkdir(parents=True, exist_ok=True)
            code, stdout, stderr = run_command(command, timeout=1800)
            if code != 0 or not output.is_file():
                raise StageBlocked("情绪参考生成失败：" + (stderr or stdout)[-1200:],
                                   "检查情绪描述并重跑该条情绪参考。")
        updated = dict(item)
        updated["path"] = output_value
        updated["status"] = "READY"
        records.append(updated)
    result = dict(source)
    result["emotions"] = records
    result["status"] = "READY"
    result["updated_at"] = utc_now()
    write_json(manifest_path, result)
    return result


def ensure_tts_assets(project: Path, episodes: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Route each line to IndexTTS-2.5 or Fish S2-Pro and freeze real durations.

    Voice design (VoxCPM2 / Qwen3-TTS) builds the character library; it never
    speaks a line directly. IndexTTS-2.5 handles ordinary and subtitle-timed
    dialogue with an optional emotion reference. Fish S2-Pro handles lines with
    ``[laugh]`` / ``[whisper]`` / ``[sigh]`` paralinguistic tags.
    """
    records: List[Dict[str, Any]] = []
    canon = read_json(artifact_path(project, "canon"), {})
    voice_manifest_rel = artifact_rel(project, "voices_manifest")
    emotion_manifest_rel = artifact_rel(project, "emotion_manifest")
    voice_library = _manifest_assets(project, voice_manifest_rel, "voices", "voice_id")
    emotion_library = _manifest_assets(project, emotion_manifest_rel, "emotions", "emotion_id")
    voice_manifest = read_json(project / voice_manifest_rel, {})
    if voice_manifest:
        issues = voice_library_errors(voice_manifest)
        if issues:
            raise StageBlocked("音色库不合格：" + "; ".join(issues[:6]),
                               "修复 %s 的 engine、description 或 path 后重跑阶段 11。" % voice_manifest_rel)
    emotion_manifest = read_json(project / emotion_manifest_rel, {})
    if emotion_manifest:
        issues = emotion_library_errors(emotion_manifest)
        if issues:
            raise StageBlocked("情绪库不合格：" + "; ".join(issues[:6]),
                               "修复 %s 的 label 或 path 后重跑阶段 11。" % emotion_manifest_rel)
    for episode in episodes:
        episode_id = str(episode.get("episode_id") or "EP001")
        for shot in episode.get("shots", []):
            for line in shot.get("dialogue", []) if isinstance(shot, dict) else []:
                if not isinstance(line, dict) or not isinstance(line.get("tts"), dict):
                    continue
                tts = line["tts"]
                line_id = str(line.get("line_id") or "")
                if not line_id:
                    raise StageBlocked(
                        "阶段 11 台词缺少 line_id，无法生成逐句 TTS",
                        "为每句补唯一 line_id；拆句用 Lxxa/Lxxb 并写 part_index/part_count，禁止空 ID。",
                    )
                tags = normalized_tags(tts.get("tags"))
                engine = normalize_tts_engine(tts.get("engine"), tags)
                route_issues = tts_route_errors(line)
                if route_issues:
                    raise StageBlocked(
                        "阶段 11 台词音频路由非法：" + "; ".join(route_issues[:4]),
                        "普通台词走 IndexTTS-2.5；带 [laugh]/[whisper]/[sigh] 的台词改走 FishAudio S2-Pro；"
                        "VoxCPM2/Qwen3-TTS 只用于建角色音色库。",
                    )
                canon_voice = _canon_voice(canon, shot, line.get("speaker"))
                voice_id = str(tts.get("voice_id") or canon_voice.get("voice_id") or "").strip()
                voice_source = "none"
                voice_value = str(tts.get("ref") or canon_voice.get("ref") or "").strip()
                if voice_value:
                    voice_source = "ref"
                if voice_id:
                    entry = voice_library.get(voice_id)
                    if not entry:
                        raise StageBlocked(
                            "阶段 11 引用了不存在的 voice_id：%s" % voice_id,
                            "先在 production/voices/manifest.json 建立该音色，或删除 tts.voice_id 改用 ref。",
                        )
                    voice_value = str(entry.get("path") or "").strip()
                    voice_source = str(entry.get("engine") or "voice-library")
                if voice_value:
                    voice_file = project_asset_path(project, voice_value, "TTS 音色参考")
                    if not voice_file.is_file():
                        raise StageBlocked(
                            "阶段 11 音色参考文件缺失：%s" % voice_value,
                            "用 VoxCPM2 或 Qwen3-TTS VoiceDesign 重新生成该基准干声，"
                            "或修正 tts.ref 后只重跑该句。",
                        )
                    voice_arg = str(voice_file)
                else:
                    voice_arg = ""
                emotion_ref = str(tts.get("emotion_ref") or "").strip()
                emotion_value = ""
                if emotion_ref:
                    entry = emotion_library.get(emotion_ref)
                    if not entry:
                        raise StageBlocked(
                            "阶段 11 引用了不存在的 emotion_ref：%s" % emotion_ref,
                            "先在 production/emotion-refs/manifest.json 建立通用演技情绪库，或删除该引用。",
                        )
                    emotion_value = str(entry.get("path") or "")
                    emotion_file = project_asset_path(project, emotion_value, "情绪参考")
                    if not emotion_file.is_file():
                        raise StageBlocked(
                            "阶段 11 情绪参考文件缺失：%s" % emotion_value,
                            "重新导出情绪参考音频并更新 manifest；情绪参考只影响表演，不改变角色音色。",
                        )
                raw_tts_path = str(tts.get("path") or "").replace("\\", "/").strip()
                if is_staged_layout(project) and not raw_tts_path.startswith("11-storyboard/"):
                    path_value = artifact_rel(project, "tts_wav", ep=episode_id, line_id=line_id)
                else:
                    path_value = raw_tts_path or artifact_rel(project, "tts_wav", ep=episode_id, line_id=line_id)
                tts["path"] = path_value
                path = project_asset_path(project, path_value, "TTS 音频")
                tts_sig = hashlib.sha256(
                    f"{engine}|{voice_id}|{emotion_ref}|{line.get('text', '')}".encode("utf-8")
                ).hexdigest()
                sig_file = path.with_suffix(".sig")
                stale_tts = path.is_file() and sig_file.is_file() and sig_file.read_text(encoding="utf-8").strip() != tts_sig
                if stale_tts:
                    path.unlink(missing_ok=True)
                if not path.is_file():
                    template = _tts_template(engine)
                    if not template:
                        env_name = "STORY2DRAMA_FISH_COMMAND" if engine == FISH_TTS_ENGINE \
                            else "STORY2DRAMA_INDEXTTS_COMMAND"
                        raise StageBlocked(
                            "阶段 11 缺少 %s 的逐句音频 %s" % (engine, path_value),
                            "配置 %s（支持 {text}/{out}/{ref}/{voice}/{emotion}/{tags}/"
                            "{speaker}/{line_id}/{engine} 占位符），或先手工生成 wav 并写入 shot card。" % env_name,
                        )
                    command = [part.replace("{text}", str(line.get("text", "")))
                               .replace("{out}", str(path))
                               .replace("{ref}", voice_arg)
                               .replace("{voice}", voice_arg)
                               .replace("{voice_id}", voice_id)
                               .replace("{emotion}", str(project / emotion_value) if emotion_value else "")
                               .replace("{emotion_ref}", emotion_ref)
                               .replace("{tags}", " ".join(tags))
                               .replace("{speaker}", str(line.get("speaker", "")))
                               .replace("{line_id}", line_id)
                               .replace("{engine}", engine) for part in shlex.split(template)]
                    path.parent.mkdir(parents=True, exist_ok=True)
                    tts_env: Optional[Dict[str, str]] = None
                    if engine == FISH_TTS_ENGINE:
                        fish = fish_credentials()
                        tts_env = {}
                        if fish["api_base"]:
                            tts_env["STORY2DRAMA_FISH_API_BASE"] = fish["api_base"]
                        if fish["api_key"]:
                            tts_env["STORY2DRAMA_FISH_API_KEY"] = fish["api_key"]
                    code, stdout, stderr = run_command(command, timeout=600, env=tts_env or None)
                    if code != 0 or not path.is_file():
                        raise StageBlocked(engine + " 生成失败：" + (stderr or stdout)[-1200:],
                                           "检查声线/情绪参考和 TTS 命令，只重跑失败句，不伪造时长。")
                    sig_file.write_text(tts_sig, encoding="utf-8")
                duration = _probe_audio_duration(path)
                if duration is None or duration <= 0:
                    raise StageBlocked("无法读取 TTS 音频时长：" + path_value,
                                       "确认 ffprobe 可用且 wav 可读且时长大于 0；镜头时长必须以真实音频为准。")
                tts["engine"] = engine
                tts["path"] = path_value
                tts["duration"] = round(duration, 4)
                tts.setdefault("tempo", 1.0)
                min_shot_dur = round(max(3.0, math.ceil((duration + 0.55) * 20.0) / 20.0), 2)
                cur_dur = shot.get("duration")
                if not isinstance(cur_dur, (int, float)) or isinstance(cur_dur, bool) or float(cur_dur) < min_shot_dur:
                    shot["duration"] = min_shot_dur
                if voice_id:
                    tts["voice_id"] = voice_id
                if voice_source != "none":
                    tts["voice_source"] = voice_source
                if emotion_ref:
                    tts["emotion_ref"] = emotion_ref
                if tags:
                    tts["tags"] = tags
                records.append({
                    "episode_id": episode_id, "shot_id": shot.get("shot_id"),
                    "line_id": line_id, "speaker": line.get("speaker"),
                    "text": line.get("text"), "engine": engine,
                    "voice_id": voice_id or None, "voice_source": voice_source,
                    "emotion_ref": emotion_ref or None, "tags": tags,
                    "duration": tts["duration"], "tempo": tts.get("tempo"), "path": path_value,
                })
    manifest = {
        "status": "READY",
        "engine": DEFAULT_TTS_ENGINE,
        "secondary_engine": FISH_TTS_ENGINE,
        "voice_design_engine": "VoxCPM2/Qwen3-TTS",
        "routing": "per-line",
        "voice_library": voice_manifest_rel if voice_library else None,
        "emotion_library": emotion_manifest_rel if emotion_library else None,
        "lines": records,
        "updated_at": utc_now(),
    }
    if records:
        write_json(artifact_path(project, "tts_manifest"), manifest)
    return manifest


def ensure_sfx_assets(project: Path) -> Dict[str, Any]:
    """Generate MOSS-SoundEffect v2.0 foley/ambience from a Chinese prompt plan."""
    plan = read_json(artifact_path(project, "sfx_plan"), {})
    if not plan:
        return {"status": "SKIPPED", "items": []}
    issues = sfx_plan_errors(plan)
    if issues:
        raise StageBlocked("音效计划不合格：" + "; ".join(issues[:8]),
                           "修复 %s 的 sfx_id、prompt、duration（≤30 秒）"
                           "或 sample_rate=48000 后重跑阶段 16。" % artifact_rel(project, "sfx_plan"))
    template = command_template("STORY2DRAMA_SFX_COMMAND").strip()
    items: List[Dict[str, Any]] = []
    for item in plan.get("items", []):
        episode_id = str(item.get("episode_id") or "EP001")
        sfx_id = str(item.get("sfx_id") or "")
        output_value = str(item.get("path") or artifact_rel(project, "sfx_wav", ep=episode_id, sfx_id=sfx_id))
        output = project_asset_path(project, output_value, "MOSS 音效")
        if not output.is_file():
            if not template:
                raise StageBlocked(
                    "阶段 16 缺少音效 %s" % output_value,
                    "配置 STORY2DRAMA_SFX_COMMAND（MOSS-SoundEffect v2.0，支持 "
                    "{prompt}/{out}/{duration}/{sfx_id}/{episode} 占位符），或先生成 wav。",
                )
            command = [part.replace("{prompt}", str(item.get("prompt", "")))
                       .replace("{out}", str(output))
                       .replace("{duration}", str(item.get("duration", "")))
                       .replace("{sfx_id}", sfx_id)
                       .replace("{episode}", episode_id) for part in shlex.split(template)]
            output.parent.mkdir(parents=True, exist_ok=True)
            code, stdout, stderr = run_command(command, timeout=1800)
            if code != 0 or not output.is_file():
                raise StageBlocked("MOSS-SoundEffect 生成失败：" + (stderr or stdout)[-1200:],
                                   "检查中文提示词、时长（≤30 秒）和输出目录后只重跑该条音效。")
        measured = _probe_audio_duration(output)
        if measured is not None and measured > MAX_SFX_SECONDS + 0.5:
            raise StageBlocked("音效超过 30 秒：" + output_value,
                               "缩短提示词或裁剪该音效；MOSS-SoundEffect v2.0 最长 30 秒。")
        items.append({
            "sfx_id": sfx_id, "episode_id": episode_id,
            "scene_id": str(item.get("scene_id") or ""),
            "kind": str(item.get("kind") or "effect"),
            "prompt": str(item.get("prompt") or ""),
            "engine": str(item.get("engine") or SFX_ENGINE),
            "sample_rate": int(item.get("sample_rate") or SFX_SAMPLE_RATE),
            "start_seconds": float(item.get("start_seconds", 0) or 0),
            "gain_db": float(item.get("gain_db", -6)),
            "duration": float(item.get("duration")),
            # Ambience beds are shorter than the scene they cover; the mixer
            # loops them so a scene never loses room tone halfway through.
            "loop": bool(item.get("loop", False)),
            "cover_seconds": float(item.get("cover_seconds") or item.get("duration")),
            "path": output_value, "status": "READY",
        })
    manifest = {"status": "READY", "engine": SFX_ENGINE, "sample_rate": SFX_SAMPLE_RATE,
                "max_seconds": MAX_SFX_SECONDS, "items": items, "updated_at": utc_now()}
    write_json(artifact_path(project, "sfx_manifest"), manifest)
    return manifest


def _mix_sfx(project: Path, video: Path, ffmpeg: str,
             manifest: Dict[str, Any]) -> Tuple[Path, List[str]]:
    """Mix ready SFX onto the program audio; dialogue stays the anchor track."""
    items = [item for item in manifest.get("items", [])
             if isinstance(item, dict) and item.get("status") == "READY" and item.get("path")]
    if not items:
        return video, []
    probe = media_evidence.probe_video(video, command_path("ffprobe", tool_path("FFPROBE_BIN")))
    command = [ffmpeg, "-y", "-i", str(video)]
    filters: List[str] = []
    if probe.get("has_audio"):
        labels = ["[0:a]"]
        first_sfx_index = 1
    else:
        # A silent native cut still needs foley/ambience; build a silent bed.
        command += ["-f", "lavfi", "-i", "anullsrc=r=%d:cl=stereo" % SFX_SAMPLE_RATE]
        labels = ["[1:a]"]
        first_sfx_index = 2
    for index, item in enumerate(items, first_sfx_index):
        try:
            path = project_asset_path(project, item.get("path"), "音效")
        except StageBlocked as exc:
            return video, ["sfx_path_invalid:" + str(item.get("sfx_id") or index) + " " + exc.reason]
        if not path.is_file():
            return video, ["sfx_missing:" + str(item.get("sfx_id"))]
        command += ["-i", str(path)]
        delay = max(0, int(round(float(item.get("start_seconds", 0) or 0) * 1000)))
        gain = float(item.get("gain_db", -6))
        filters.append("[%d:a]aresample=%d,volume=%sdB,adelay=delays=%d:all=1[s%d]"
                       % (index, SFX_SAMPLE_RATE, gain, delay, index))
        labels.append("[s%d]" % index)
    filters.append("".join(labels)
                   + "amix=inputs=%d:duration=first:dropout_transition=0:normalize=0"
                     ",alimiter=limit=0.95:level=0:latency=1[a]"
                   % len(labels))
    target = project / "delivery/final-with-sfx.mp4"
    command += ["-filter_complex", ";".join(filters), "-map", "0:v:0", "-map", "[a]",
                "-c:v", "copy", "-c:a", "aac", "-movflags", "+faststart", "-shortest", str(target)]
    code, stdout, stderr = run_command(command, timeout=3600)
    if code != 0 or not target.is_file():
        return video, ["sfx_mix_failed:" + (stderr or stdout)[-600:]]
    return target, []


def run_screenplay_stage(project: Path, stage_id: int) -> List[str]:
    guide_names = {
        4: ["chapter-cards"],
        5: ["episode-planning"],
        6: ["director-script", "viewer-read"],
    }[stage_id]
    directory = Path(__file__).resolve().parents[1] / "references/write-screenplay"
    guides = {name: (directory / (name + ".md")).read_text(encoding="utf-8") for name in guide_names}

    def ask(instruction: str, context: str) -> Dict[str, Any]:
        guide = guides[guide_names[0]]
        if instruction.startswith("[观众盲读]"):
            guide = guides["viewer-read"]
        elif instruction.startswith(("[本集原文回读]", "[本集证据归并]")):
            guide = ""  # This call records source evidence, not a dramatization.
        if guide:
            instruction += ("\n\nwrite-screenplay 编剧参考（按项目题材、语言和时长选用。"
                            "示例数字、文件名与排版仅作参考，以本次任务的 JSON 字段为准）。\n" + guide)
        return llm_json(project, instruction, context)

    attempts = read_json(project / "pipeline_state.json", {}).get("screenplay_attempts", {})
    version = SCREENPLAY_WORKFLOW + attempts.get(str(stage_id), "") + "".join(guides.values())
    ask.cache_salt = hashlib.sha256(version.encode("utf-8")).hexdigest()
    if stage_id == 4:
        # Re-index pre-existing projects too, including any text before their first chapter.
        source_info = index_source(project)
        metadata = read_json(project / "project.json")
        if metadata.get("source") != source_info:
            metadata["source"] = source_info
            write_json(project / "project.json", metadata)
        return plan_source(project, ask)
    if stage_id == 5:
        return plan_episodes(project, ask)
    return write_episodes(project, ask)


def validate_stage_media_contract(project: Path, stage_id: int, result: Dict[str, Any]) -> None:
    errors: List[str] = []
    if stage_id == 11:
        scripts = glob_scripts(project, production=True)
        episodes = result.get("episodes")
        if not isinstance(episodes, list):
            errors.append("episodes 必须为数组")
            episodes = []
        by_id: Dict[str, Dict[str, Any]] = {}
        for episode in episodes:
            if not isinstance(episode, dict) or not episode.get("episode_id"):
                errors.append("分镜结果缺少 episode_id")
                continue
            episode_id = str(episode["episode_id"])
            if episode_id in by_id:
                errors.append("分镜结果重复 " + episode_id)
            by_id[episode_id] = episode
        if len(episodes) != len(scripts):
            errors.append(f"分镜集数 {len(episodes)} 与剧本集数 {len(scripts)} 不一致")
        canon = read_json(artifact_path(project, "canon"), {})
        for script_path in scripts:
            episode_id = script_path.parent.name
            episode = by_id.get(episode_id)
            if not episode:
                errors.append("缺少本集分镜 " + episode_id)
                continue
            show = {"episode_id": episode_id, "shots": episode.get("shots", [])}
            errors.extend(validate_shot_contract(show, read_json(script_path, {}), canon))
            errors.extend(validate_coverage_contract(episode.get("coverage_plan"), show))
        errors.extend(smoke_candidate_errors(episodes))
    elif stage_id == 12:
        shows = [read_json(path, {}) for path in glob_shows(project, production=True)]
        errors.extend(validate_prompt_contract(shows, result.get("prompts")))
    report = {"stage": stage_id, "status": "FAIL" if errors else "PASS", "errors": errors, "checked_at": utc_now()}
    contract_path = stage_contract_path(project, stage_id)
    write_json(contract_path, report)
    if errors:
        raise StageBlocked(
            f"阶段 {stage_id} 镜头/提示词合同校验失败：" + "; ".join(errors[:8]),
            f"修复 {contract_path.relative_to(project).as_posix()} 中的缺字段、台词、数量或引用错误后重跑。",
            errors,
        )


def stage_llm(project: Path, stage_id: int) -> List[str]:
    if stage_id in (4, 5, 6):
        return run_screenplay_stage(project, stage_id)
    context = stage_content(project, stage_id)
    instructions = {
        7: (
            "依据制作圣经、各集定稿剧本和连续性账本输出 "
            "{canon:{characters,scenes,props,voices,continuity_locks}, style_lock:{medium,aspect_ratio,color_palette,contrast_ratio,key_light_temp,lens_language,frozen_style_prompt}, catalog:[asset records]}。"
            "每个资产有稳定 asset_id、normalized_name 和描述，保持人物、造型、道具流转和声线一致。"
            "【资产治理硬约束】："
            "1) 角色必含 base_styling，明显换装才写入 stylings[]，轻微状态变化不新建造型卡；"
            "2) 场景按 location+time（scene_time_key）去重复用；"
            "3) 道具经济学（宁少勿多）：每集关键道具严格 <=3 个，只保留直接推动剧情的核心道具（日常随手物或场景陈设不单独建道具卡），每个道具必含 keep_reason（只能是 plot_critical 或 recurring_closeup）与 episodes 数组；确需超过 3 个必须在超额道具写明 override_reason；"
            "4) continuity_locks 每条必须含 lock_id（必须以 'LOCK-' 开头，如 LOCK-001）与不可改写的 locked_phrase；"
            "5) 只盘点剧情资产，不创建标题封面或片尾图片资产，asset_id 不得为 title 或 end。"
        ),
        8: (
            "根据资产清单输出 {prompts:[{asset_id,image_id,kind,reference_role,prompt,negative,model,reference_requirements}]}。"
            "角色脸部与身体参考拆成独立记录（face_ref / body_ref），共用 asset_id 但 image_id 唯一，一图只一个主体一个用途，不用多视图拼版混绑脸和身体；"
            "【同角脸/身造型强制一致】：同一角色的 face_ref（胸上近景）与 body_ref（全身）必须逐字共用 canon.characters[].base_styling 的同一套服装、领口、配饰与唇色妆容，严禁 face_ref 穿大衣无领带而 body_ref 穿西装打领带；"
            "【角色视觉差异排异（防网红脸）】：严禁单独使用瓜子脸/剑眉星目/黑色短发/黑色西装等均值套话，每个主要角色必须写清骨相脸型、眉眼鼻唇结构、年龄肤质/胡须痕迹与全剧互斥的唯一面部记忆点（如泪痣/疤痕/眼镜/胡茬/法令纹），并在同剧角色间拉开主色相；"
            "【角色多造型变体卡】：若 canon.characters[] 声明了 stylings[]（如战损/换装/晚礼服），为每个造型输出独立记录（reference_role='styling_variant'，face_anchor_image_id 指向主脸图，阶段 9 将自动用主脸图垫图锁脸）；"
            "【场景双图规范】：每个核心场景除无人广角母版外，另输出一张 16:9 五宫格场景拼接图（reference_role='scene_five_grid'，左 2/3 高角鸟瞰全景 + 右 1/3 纵向正/背/左/右四向立面，纯空镜无人）；"
            "道具白底产品图并写清具体形状（如银锭为传统舟形、中央椭圆凸起，不是现代银条）。写清可见手数量、归属与动作，negative 排除多余手、文字和水印。不要创建 title.png 或 end.png 的提示词。"
        ),
        11: (
            "根据剧本和 canon 输出 {episodes:[{episode_id,coverage_plan:{scenes:[{scene_id,axis_id,master_shot,shots,cuts}]},shots:[shot cards]}]}。"
            "每镜必须有 shot_id,scene_id,duration,shot_size,camera_angle_deg,camera_move,primary_action,"
            "characters,props,dialogue,sound,route,acceptance,edit。"
            "route 严格只能是 ref2va 或 t2va（引用人物/场景/道具参考图时一律用 ref2va，禁止写 fl2va/i2va 或其它名称）。"
            "acceptance 必须是非空字符串数组（例如 [\"single_speaker_clear_lips\",\"identity_consistent\"]），至少一镜含 \"smoke_candidate\"。"
            "coverage_plan 必须是对象且含 scenes 数组，每个 scene 含 scene_id、axis_id、master_shot、按顺序的 shots（[{shot_id,role}]，role=master/single/ots/insert/reaction）和 cuts（[{from,to,type,match_on,handle_frames}]，注意键名必须是 from 和 to，值为本场 shot_id）。"
            "edit 必须包含 role,sequence,cut_in,cut_out,screen_direction,axis_id,audio_bridge,ambience；"
            "cut_in/cut_out 含 type（严格只能是 hard_cut/action_cut/match_cut/j_cut/l_cut）、"
            "match_on（严格只能是 action/gesture/eyeline/prop/light/sound）、"
            "action_phase（严格只能是 start/mid/late）、handle_frames（>=6）。"
            "edit.screen_direction 严格只能是 left_to_right/right_to_left/toward_camera/away_from_camera/neutral；"
            "同场相邻两镜只要 edit.screen_direction 与前一镜不同（包括从 neutral 切向任意方向或左右翻转），必须在后一镜的 edit 中显式加 reverse_angle:true；"
            "同场相邻两镜若 shot_size 相同，camera_angle_deg 差值必须 >=30° 或更换 shot_size。"
            "一个 H3 片段只允许一个机位、一个主动作、一个主运镜，不写片段内部切机位。"
            "有对白的镜头必须恰好 1 条台词、face_count=1、characters 只有说话人、speaker_visibility=in_frame、"
            "lip_sync_method=wav2lip_full_frame；多人画面 dialogue 必须为空。"
            "每句台词有唯一 line_id 和 tts.duration；duration=max(3.0, tts.duration+0.5)，3-15 秒；"
            "超过 15 秒按标点拆成 Lxxa/Lxxb 两镜，禁止 atempo>1.02。"
            "同时输出 voice_library:{voices:[{voice_id,character_id,engine,description,path,reference_text}]}，"
            "建 10-20 条强对比基准干声，engine 只能是 VoxCPM2 或 Qwen3-TTS，只用于建库不直接配台词；"
            "输出 emotion_library:{emotions:[{emotion_id,label,description,path,intensity}]}，约 10 条强情绪真人参考；"
            "输出 sfx_plan:{items:[{sfx_id,episode_id,scene_id,kind,prompt,start_seconds,duration,sample_rate,path}]}，"
            "kind=foley/ambience/effect，中文拟音提示词，sample_rate=48000，单条<=30 秒，start_seconds 为整集累计时间轴起始秒数（按场次递增，非每场归零）。"
            "每句 tts.engine 只能是 IndexTTS-2.5 或 FishAudio S2-Pro：普通句、字幕计时和生僻字走 IndexTTS-2.5，"
            "只有含 [laugh]/[whisper]/[sigh] 的句内爆发走 FishAudio S2-Pro；tts.voice_id 和 tts.emotion_ref 必须引用上述音色库和情绪库。"
            "characters/props 只用 canon 已有 ID（未在 canon.props 建档的场景陈设如普通茶具/钢笔/灯光只写在画面描述里，严禁填入 shot.props），dialogue[].speaker 必须填写剧本与 canon.characters[].name 中的中文角色名（严禁填 asset_id），dialogue.text 逐字来自剧本，不得截断。"
            "每镜均须写 hand_constraints，且必须为非空字符串（不要写对象，写清可见手数量、归属和动作，例如：'可见手数量2，归属马二先生，双手攥摇竹签筒'，无可见手写'可见手数量0，画面无手部入镜'）。"
            "【情境选镜与情绪锚点】：为每镜标注 context_id（E01-E15 情境映射，如 E01主角觉醒/E04审讯对峙/E07暧昧试探/E11干脆决断），核心组合 80% 锁死；"
            "【打戏负载与微表情规则】：动作打戏镜遵循 IAU 负载上限（≤3s 最多 2 个独立动作单元，4-5s 最多 3 个，一镜一主任务，含蓄势/爆发/命中反馈速度层次），人物微表情写 FACS AU 肉眼可见肌肉形态（如眉头下压、双唇抿紧成线、眼尾眯起），禁空泛词如'表情复杂/一脸愤怒'；"
            "【空间建立与动作台词强对齐】：每个新场次（scene_id）或切入配角反应前，必须先安排建立镜/全景（role=master）交代人物共处空间与相对站位，严禁缺乏空间因果的孤立跳切；每镜 primary_action 必须写清与本镜台词逻辑严格吻合的具体物理动作（≥15字，严禁用“泼酒/争论/甩协议”等两字空泛标签）；"
            "【多镜合生与画面叠层】：支持可选 shot_groups（GROUP-EPxxx-01 连续成员多镜合生，总帧数≤362）；网文短剧的系统面板/任务弹窗/手机消息/角标统一写入镜头 screen_texts:[{style:'system|task|phone_msg|card|corner|caption',start,end,title,sender,items:[{text,rarity}]}]，交由后期叠层渲染，严禁让 H3 在画面里硬画乱码文字；"
            "若上下文提供了 00-benchmark/benchmark-card.json，按 pacing_anchors 锚定平均镜长与前 3s/15s 切镜密度。"
            "至少安排一个 3–5 秒、单人单脸、单说话人、对白约 18 字以内的镜头，并在 acceptance 数组中包含 \"smoke_candidate\"。"
        ),
        12: (
            "根据 shot cards 输出 {prompts:[{episode_id,shot_id,prompt,route,expected_duration,refs}]}，"
            "prompts 数组长度必须严格等于 show.json 中当前集 shots 的数量；shot_id 必须逐字来自 show.json，"
            "不得新增、拆分、合并或改写 shot_id，不得输出 show.json 之外的镜头。"
            "每个镜头恰好一条，数量不得缺漏。注意每条记录的 prompt 必须是单段多行纯文本字符串（绝对不要写成嵌套 JSON 对象），"
            "在字符串中依次用三行前缀写出 integrated_multimodal_description: ...、overall_soundscape: ...、non_diegetic_music: ...。"
            "写 H3 时间线提示词，保持引用名精确。"
            "对白镜头必须写明：画面中只有@说话人一人、近景/中近景、正面或 3/4 侧脸、嘴部无遮挡、"
            "没有第二个人、没有其他人说话、没有字幕；时间线为 0-0.2 秒静默起幅、0.2 秒到台词结束、结束后 0.3 秒闭口收尾；"
            "台词只通过角色说话的声音表达，绝不能在画面里显示成字幕、台词条、文字或水印；"
            "每条对白提示词开头写一次 No subtitles, no captions, no on-screen text, no watermark，结尾再写一次"
            "“画面中不得出现任何字幕、文字、招牌字或水印”；"
            "一个片段只用一个机位，禁止写“切到/切回”。"
            "多人 master/OTS/反应镜头必须 dialogue=[]，只写环境声和动作。"
            "dialogue.text 是唯一台词来源，必须逐字完整保留，不能新增、截断或润色。"
            "ref2va 镜头必须在 prompt 文本里用 <Picture 1> 指向唯一主体人物与锁定服装，用 <Picture 2> 指向本场实景母版环境与光影（明确写明“背景环境严格采用 <Picture 2> 实景空间，严禁纯灰棚拍纯色背景，背景墙面与柱子不得出现任何牌匾或扭曲文字”），禁止写 <Audio 1>/<Audio N>（因本镜未传参考音频）。"
            "【防 AI 内生乱码字幕铁律】：对白台词原文只能写在 overall_soundscape 声音段落中，integrated_multimodal_description 画面段严禁直接抄写台词原文引号，只描写角色嘴唇开合与 FACS 微表情，从源头杜绝 H3 把台词渲染成画面乱码字幕。"
            "禁止在任何 prompt 中出现“切到”“切回”“切机位”“镜头切换”“转换镜头”等片段内切换机位的表述。"
            "【出稿前静态机检纪律】：正向画面描写严禁使用易失效否定词（如不要笑/没有路人/不要动，改写为正向状态如神情冷峻/空旷无人街道/稳固站姿）；严禁残留工程术语（如J-cut/L-cut/Match Cut/末态继承/三级冲击帧）或AI交接话术；情绪用 FACS AU 具体面部动作写出，动作镜严守 IAU 负载上限。"
        ),
    }
    instruction = instructions[stage_id]
    active_eps = production_episodes(project)
    if active_eps and stage_id in (7, 11, 12):
        instruction += (
            "\n当前生产范围仅限集号：" + ", ".join(active_eps)
            + "。请严格只针对这些集号实际出镜的角色、场景、道具、音色、镜头和提示词输出，不要混入其他未排产集数的资产或镜头，同时保持人物/道具 ID 与全剧制作圣经一致。"
        )
    if stage_id == 11 and len(glob_scripts(project, production=True)) > 1:
        # Per-episode batching prevents output-token truncation on multi-episode seasons
        import director_rules
        meta_doc = read_json(project / "project.json", {})
        preset = director_rules.get_director_style(
            style_id=meta_doc.get("director_style"),
            genre=str(meta_doc.get("genre_track") or "drama"),
        )
        shared_parts = []
        for p in (
            project / "project.json",
            project / "00-benchmark" / "benchmark-card.json",
            artifact_path(project, "canon"),
            artifact_path(project, "asset_catalog"),
        ):
            if p.is_file():
                shared_parts.append(p.relative_to(project).as_posix() + "\n" + p.read_text(encoding="utf-8", errors="replace")[:20000])
        shared_parts.append("director_style_preset.json\n" + json.dumps(preset, ensure_ascii=False))
        shared_ctx = "\n".join(shared_parts)
        cache_dir = artifact_path(project, "storyboard_ep_dir", ep="cache")
        cache_dir.mkdir(parents=True, exist_ok=True)
        merged_episodes: List[Dict[str, Any]] = []
        merged_sfx: List[Dict[str, Any]] = []
        voice_lib: Optional[Dict[str, Any]] = None
        emotion_lib: Optional[Dict[str, Any]] = None
        for idx_ep, sp in enumerate(glob_scripts(project, production=True)):
            ep_doc = read_json(sp, {})
            ep_id = str(ep_doc.get("episode_id") or sp.parent.name)
            cfile = cache_dir / f"{ep_id}-stage11.json"
            if cfile.is_file():
                ep_res = read_json(cfile, {})
            else:
                ep_ctx = shared_ctx + "\n" + sp.relative_to(project).as_posix() + "\n" + sp.read_text(encoding="utf-8", errors="replace")
                ep_inst = instruction + f"\n\n【当前批次】本次只需严格输出单集 {ep_id} 的 episodes[0] 分镜与 sfx_plan。"
                if idx_ep > 0 and voice_lib and emotion_lib:
                    ep_ctx += "\nexisting_voice_library.json\n" + json.dumps(voice_lib, ensure_ascii=False)
                    ep_ctx += "\nexisting_emotion_library.json\n" + json.dumps(emotion_lib, ensure_ascii=False)
                    ep_inst += " voice_library 与 emotion_library 沿用上方已有 ID，可直接原样复用或省略，tts.voice_id 与 tts.emotion_ref 必须严格引用上方已有 ID。"
                ep_res = llm_json(project, ep_inst, ep_ctx)
                write_json(cfile, ep_res)
            if voice_lib is None and (isinstance(ep_res.get("voice_library"), dict) or isinstance(ep_res.get("voices"), list)):
                voice_lib = ep_res.get("voice_library") if isinstance(ep_res.get("voice_library"), dict) else {"voices": ep_res.get("voices") or []}
            if emotion_lib is None and (isinstance(ep_res.get("emotion_library"), dict) or isinstance(ep_res.get("emotions"), list)):
                emotion_lib = ep_res.get("emotion_library") if isinstance(ep_res.get("emotion_library"), dict) else {"emotions": ep_res.get("emotions") or []}
            for ep_item in ep_res.get("episodes") or []:
                if isinstance(ep_item, dict):
                    ep_item.setdefault("episode_id", ep_id)
                    merged_episodes.append(ep_item)
            sfx_items = (ep_res.get("sfx_plan") or {}).get("items") if isinstance(ep_res.get("sfx_plan"), dict) else []
            for si in sfx_items or []:
                if isinstance(si, dict):
                    si.setdefault("episode_id", ep_id)
                    merged_sfx.append(si)
        result = {
            "episodes": merged_episodes,
            "voice_library": voice_lib or {"voices": []},
            "emotion_library": emotion_lib or {"emotions": []},
            "sfx_plan": {"items": merged_sfx},
        }
    elif stage_id == 12 and len(glob_shows(project, production=True)) > 1:
        import director_rules
        meta_doc = read_json(project / "project.json", {})
        preset = director_rules.get_director_style(
            style_id=meta_doc.get("director_style"),
            genre=str(meta_doc.get("genre_track") or "drama"),
        )
        shared_parts = []
        for p in (project / "project.json", artifact_path(project, "canon")):
            if p.is_file():
                shared_parts.append(p.relative_to(project).as_posix() + "\n" + p.read_text(encoding="utf-8", errors="replace")[:20000])
        shared_parts.append("director_style_preset.json\n" + json.dumps(preset, ensure_ascii=False))
        shared_ctx = "\n".join(shared_parts)
        cache_dir = artifact_path(project, "prompts_dir") / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        merged_prompts: List[Dict[str, Any]] = []
        for sp in glob_shows(project, production=True):
            sh_doc = read_json(sp, {})
            ep_id = str(sh_doc.get("episode_id") or sp.parent.name)
            cfile = cache_dir / f"{ep_id}-stage12.json"
            if cfile.is_file():
                ep_res = read_json(cfile, {})
            else:
                ep_ctx = shared_ctx + "\n" + sp.relative_to(project).as_posix() + "\n" + sp.read_text(encoding="utf-8", errors="replace")
                ep_inst = instruction + f"\n\n【当前批次】本次严格只输出单集 {ep_id} 的全部镜头提示词（与该集 show.json shots 数量一致）。"
                ep_res = llm_json(project, ep_inst, ep_ctx)
                write_json(cfile, ep_res)
            for pr in ep_res.get("prompts") or []:
                if isinstance(pr, dict):
                    pr.setdefault("episode_id", ep_id)
                    merged_prompts.append(pr)
        result = {"prompts": merged_prompts}
    else:
        result = llm_json(project, instruction, context)
    if stage_id == 7 and isinstance(result.get("style_lock"), dict):
        write_json(artifact_path(project, "style_lock"), result["style_lock"])
    if stage_id == 8 and isinstance(result.get("prompts"), list):
        style_lock_doc = read_json(artifact_path(project, "style_lock"), {})
        canon_doc = read_json(artifact_path(project, "canon"), {})
        style_prefix = str(style_lock_doc.get("frozen_style_prompt") or style_lock_doc.get("style_prefix") or "") if isinstance(style_lock_doc, dict) else ""
        if isinstance(style_lock_doc, dict) and style_prefix:
            import asset_governance
            for item in result["prompts"]:
                if isinstance(item, dict) and item.get("prompt"):
                    item["prompt"] = asset_governance.apply_style_lock_prefix(
                        str(item["prompt"]), style_lock_doc, is_video=False
                    )
        # Auto-expand character multi-styling cards (anchored to master face portrait)
        import character_stylings
        result["prompts"] = character_stylings.expand_styling_prompts(
            canon_doc, result["prompts"], style_prefix=style_prefix
        )
        # Ensure each canon scene also has a 5-panel spatial grid prompt if not already emitted
        import director_rules
        existing_five = {
            str(p.get("asset_id"))
            for p in result["prompts"]
            if isinstance(p, dict) and str(p.get("reference_role") or "") == "scene_five_grid"
        }
        raw_scenes = canon_doc.get("scenes") or canon_doc.get("locations") or []
        scene_list = list(raw_scenes.values()) if isinstance(raw_scenes, dict) else (raw_scenes if isinstance(raw_scenes, list) else [])
        for sc in scene_list:
            if isinstance(sc, dict):
                sid = str(sc.get("asset_id") or sc.get("id") or sc.get("scene_id") or "")
                if sid and sid not in existing_five:
                    result["prompts"].append(director_rules.build_scene_five_grid_prompt(sc, style_prefix=style_prefix))
                    existing_five.add(sid)
        # Run character visual diversity anti-cloning matrix audit
        raw_chars = canon_doc.get("characters") or []
        char_list = list(raw_chars.values()) if isinstance(raw_chars, dict) else (raw_chars if isinstance(raw_chars, list) else [])
        div_report = director_rules.audit_character_diversity(char_list, result["prompts"])
        write_json(artifact_path(project, "diversity_matrix"), div_report)
    if stage_id == 11:
        canon_data = read_json(artifact_path(project, "canon"), {})
        char_id_to_name = {}
        raw_chars = canon_data.get("characters") if isinstance(canon_data, dict) else None
        if isinstance(raw_chars, list):
            for ch in raw_chars:
                if isinstance(ch, dict) and ch.get("asset_id") and ch.get("name"):
                    char_id_to_name[str(ch["asset_id"])] = str(ch["name"])
        elif isinstance(raw_chars, dict):
            for cid, ch in raw_chars.items():
                if isinstance(ch, dict) and ch.get("name"):
                    char_id_to_name[str(cid)] = str(ch["name"])
        valid_prop_ids = set()
        raw_props = canon_data.get("props") if isinstance(canon_data, dict) else None
        if isinstance(raw_props, list):
            for pr in raw_props:
                if isinstance(pr, dict):
                    pid = pr.get("asset_id") or pr.get("prop_id") or pr.get("id")
                    if pid:
                        valid_prop_ids.add(str(pid))
        elif isinstance(raw_props, dict):
            valid_prop_ids.update(str(k) for k in raw_props.keys())
        for ep in result.get("episodes") or []:
            if not isinstance(ep, dict):
                continue
            for shot in ep.get("shots") or []:
                if not isinstance(shot, dict):
                    continue
                if valid_prop_ids and isinstance(shot.get("props"), list):
                    kept_props, dressing = [], []
                    for pid in shot["props"]:
                        spid = str(pid)
                        if spid in valid_prop_ids:
                            if spid not in kept_props:
                                kept_props.append(spid)
                        else:
                            dressing.append(spid)
                    shot["props"] = kept_props
                    if dressing:
                        shot["scene_dressing_props"] = dressing
                for line in shot.get("dialogue") or []:
                    if isinstance(line, dict) and str(line.get("speaker") or "") in char_id_to_name:
                        line["speaker"] = char_id_to_name[str(line["speaker"])]
        if isinstance(result.get("voice_library"), dict) or isinstance(result.get("voices"), list):
            plan = result.get("voice_library") if isinstance(result.get("voice_library"), dict) \
                else {"voices": result.get("voices") or []}
            write_json(artifact_path(project, "voices_plan"), plan)
        if isinstance(result.get("emotion_library"), dict) or isinstance(result.get("emotions"), list):
            plan = result.get("emotion_library") if isinstance(result.get("emotion_library"), dict) \
                else {"emotions": result.get("emotions") or []}
            write_json(artifact_path(project, "emotion_manifest"), plan)
        if isinstance(result.get("sfx_plan"), dict):
            sfx_plan = dict(result["sfx_plan"])
            if is_staged_layout(project) and isinstance(sfx_plan.get("items"), list):
                normalized_items = []
                for sfx_item in sfx_plan["items"]:
                    if not isinstance(sfx_item, dict):
                        continue
                    item_copy = dict(sfx_item)
                    ep = str(item_copy.get("episode_id") or "EP001")
                    sfx_id = str(item_copy.get("sfx_id") or "SFX001")
                    raw_sfx_path = str(item_copy.get("path") or "").replace("\\", "/").strip()
                    if not raw_sfx_path.startswith("16-postprocess/"):
                        item_copy["path"] = artifact_rel(project, "sfx_wav", ep=ep, sfx_id=sfx_id)
                    normalized_items.append(item_copy)
                sfx_plan["items"] = normalized_items
            write_json(artifact_path(project, "sfx_plan"), sfx_plan)
        ensure_voice_assets(project)
        ensure_emotion_assets(project)
        ensure_tts_assets(project, result.get("episodes", []))
    if stage_id == 12 and isinstance(result.get("prompts"), list):
        for item in result["prompts"]:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("prompt"), dict):
                item["prompt"] = "\n".join(f"{k}: {v}" for k, v in item["prompt"].items())
            if str(item.get("route") or "ref2va").lower() == "ref2va" and isinstance(item.get("prompt"), str):
                text = item["prompt"]
                if "<Picture 1>" not in text:
                    if "integrated_multimodal_description:" in text:
                        item["prompt"] = text.replace(
                            "integrated_multimodal_description:",
                            "integrated_multimodal_description: <Picture 1>",
                            1,
                        )
                    else:
                        item["prompt"] = "<Picture 1> " + text
    if stage_id == 12:
        # Run pre-delivery C-series prompt static machine check & safe autofix
        import director_rules
        import prompt_static_check
        meta_doc = read_json(project / "project.json", {})
        fmt_doc = meta_doc.get("format") if isinstance(meta_doc.get("format"), dict) else {}
        shots_lookup = {}
        for sp in glob_shows(project, production=True):
            sh_doc = read_json(sp, {})
            ep_id = str(sh_doc.get("episode_id") or sp.parent.name)
            for s in sh_doc.get("shots") or []:
                if isinstance(s, dict) and s.get("shot_id"):
                    shots_lookup[(ep_id, str(s["shot_id"]))] = s
        preset = director_rules.get_director_style(
            style_id=meta_doc.get("director_style"),
            genre=str(meta_doc.get("genre_track") or "drama"),
        )
        sc_report = prompt_static_check.check_prompts_batch(
            result.get("prompts") or [],
            shots_lookup,
            aspect_ratio=str(fmt_doc.get("aspect_ratio") or "9:16"),
            fps=float(fmt_doc.get("fps") or 24.0),
            director_style=preset,
            autofix=True,
        )
        write_json(artifact_path(project, "prompt_static_check"), sc_report)
        try:
            validate_stage_media_contract(project, stage_id, result)
        except StageBlocked:
            from prompt_fallback import repair_invalid_prompts
            result["prompts"] = repair_invalid_prompts(project, result.get("prompts") or [])
            validate_stage_media_contract(project, stage_id, result)
    elif stage_id == 11:
        validate_stage_media_contract(project, stage_id, result)
    outputs: List[str] = []
    if stage_id == 7:
        canon_rel = artifact_rel(project, "canon")
        catalog_rel = artifact_rel(project, "asset_catalog")
        write_json(project / canon_rel, result.get("canon", {}))
        write_json(project / catalog_rel, result.get("catalog", []))
        outputs += [canon_rel, catalog_rel]
        for script_path in glob_scripts(project, production=True):
            episode_id = script_path.parent.name
            visual_rel = artifact_rel(project, "visual_bible", ep=episode_id)
            write_json(project / visual_rel, {"episode_id": episode_id, "canon": result.get("canon", {}), "assets": result.get("catalog", [])})
            outputs.append(visual_rel)
    elif stage_id == 8:
        prompts_rel = artifact_rel(project, "asset_prompts")
        atomic_write_text(project / prompts_rel, "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in result.get("prompts", [])))
        outputs.append(prompts_rel)
        div_rel = artifact_rel(project, "diversity_matrix")
        if (project / div_rel).is_file():
            outputs.append(div_rel)
    elif stage_id == 11:
        quantize_shot_durations(result.get("episodes"),
                                float(read_json(project / "project.json", {}).get("format", {}).get("fps", 24) or 24))
        for episode in result.get("episodes", []):
            episode_id = episode.get("episode_id", "EP001")
            ensure_episode_dirs(project, [episode_id])
            shots = episode.get("shots", [])
            shot_list_rel = artifact_rel(project, "shot_list", ep=episode_id)
            coverage_rel = artifact_rel(project, "coverage_plan", ep=episode_id)
            show_rel = artifact_rel(project, "show_json", ep=episode_id)
            write_json(project / shot_list_rel, shots)
            write_json(project / coverage_rel, episode.get("coverage_plan") or {})
            show = {"schema_version": "1.0", "episode_id": episode_id, "shots": shots}
            write_json(project / show_rel, show)
            outputs += [shot_list_rel, coverage_rel, show_rel]
        for key in ("tts_manifest", "voices_manifest", "emotion_manifest", "sfx_plan"):
            relative = artifact_rel(project, key)
            if (project / relative).is_file():
                outputs.append(relative)
    elif stage_id == 12:
        for item in result.get("prompts", []):
            prompt_rel = artifact_rel(project, "prompt_txt",
                                      ep=item.get("episode_id", "EP001"), shot_id=item.get("shot_id", "S001"))
            atomic_write_text(project / prompt_rel, item.get("prompt", ""))
            outputs.append(prompt_rel)
        index_rel = artifact_rel(project, "prompts_index")
        write_json(project / index_rel, result.get("prompts", []))
        outputs.append(index_rel)
        sc_rel = artifact_rel(project, "prompt_static_check")
        if (project / sc_rel).is_file():
            outputs.append(sc_rel)
        outputs.extend(compile_h3_specs(project))
    if not outputs:
        raise StageBlocked("模型没有生成阶段 %d 的正式产物" % stage_id, "检查模型返回 JSON 是否符合当前阶段 schema，然后重试当前阶段。")
    return outputs


def asset_content_qa_gate(project: Path, manifest: Dict[str, Any]) -> List[str]:
    qa_rel = artifact_rel(project, "asset_content_qa")
    qa_path = project / qa_rel
    qa = read_json(qa_path, {"schema_version": "1.0", "assets": []})
    records = qa.setdefault("assets", [])
    by_id = {str(item.get("image_id") or item.get("asset_id")): item
             for item in records if isinstance(item, dict)}
    for asset in manifest.get("assets", []):
        image_id = str(asset.get("image_id") or asset.get("asset_id"))
        if image_id in by_id:
            continue
        scene = str(asset.get("kind", "")).lower() in {"scene", "location", "scenery"}
        record = {
            "asset_id": asset.get("asset_id"), "image_id": image_id, "single_subject": None,
            "checks": {"identity": "PENDING", "shape": "PENDING", "no_text_watermark": "PENDING",
                       "hands": "PENDING", "scene_no_people": "PENDING" if scene else "NOT_APPLICABLE"},
            "approved_deviations": [], "status": "PENDING_CONTENT_REVIEW",
        }
        records.append(record)
        by_id[image_id] = record
    write_json(qa_path, qa)
    errors = asset_qa_errors(manifest, qa)
    review_rel = artifact_rel(project, "asset_content_review")
    review = {"status": "FAIL" if errors else "PASS", "errors": errors,
              "evidence": qa_rel, "checked_at": utc_now()}
    write_json(project / review_rel, review)
    if errors:
        raise StageBlocked(
            "资产图内容级 QA 未通过：" + "; ".join(errors[:8]),
            "逐图检查脸/体型/年龄、道具形状、场景人物、文字水印和手部；裁除文字水印后重新审查。偏差必须在 %s 中显式批准。" % qa_rel,
            errors,
        )
    for asset in manifest.get("assets", []):
        asset["status"] = "accepted"
        asset["qa_status"] = "PASS"
    manifest["content_qa"] = "PASS"
    manifest["accepted_at"] = utc_now()
    manifest_rel = artifact_rel(project, "asset_manifest")
    write_json(project / manifest_rel, manifest)
    return [manifest_rel, qa_rel, review_rel]


def stage_images(project: Path) -> List[str]:
    prompt_file = artifact_path(project, "asset_prompts")
    if not prompt_file.exists():
        raise StageBlocked("资产提示词不存在", "先完成阶段 8。")
    config = provider_config()
    records = []
    for line in prompt_file.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(json.loads(line))
    # Title/end cards are not production assets, including in legacy projects.
    records = [item for item in records
               if not is_excluded_image_name(str(item.get("image_id") or item.get("asset_id", "")))]
    # Generate master face portraits BEFORE character styling variant cards (huobao-drama face-lock)
    import character_stylings
    import cost_preview
    records = character_stylings.order_prompts_master_face_first(records)
    cost_preview.build_cost_preview(project, 9)

    def write_remote_queue(reason: str, items: List[Dict[str, Any]]) -> List[str]:
        queue_rel = artifact_rel(project, "fallback_queue")
        dispatch_rel = artifact_rel(project, "remote_image_dispatch")
        atomic_write_text(project / queue_rel, "".join(json.dumps({
            "asset_id": item.get("asset_id"),
            "image_id": item.get("image_id") or item.get("asset_id"),
            "kind": item.get("kind"),
            "reference_role": item.get("reference_role"),
            "styling_id": item.get("styling_id"),
            "face_anchor_image_id": item.get("face_anchor_image_id"),
            "face_reference_path": (
                character_stylings.resolve_face_anchor_path(item, {}, project).relative_to(project).as_posix()
                if character_stylings.resolve_face_anchor_path(item, {}, project) else None
            ),
            "prompt": item.get("prompt"),
            "model": config["remote_image_model"],
            "reason": reason,
            "remote_host": config["remote_host"],
            "remote_user": config["remote_user"],
            "created_at": utc_now(),
        }, ensure_ascii=False) + "\n" for item in items))
        dispatch = {
            "status": "pending",
            "provider": "ssh",
            "host": config["remote_host"],
            "user": config["remote_user"],
            "model_priority": list(config.get("image_fallback_models") or ["Qwen-Image 2.1", "Z-Image Turbo", "FLUX.1-dev"]),
            "selected_model": config["remote_image_model"],
            "queue": queue_rel,
            "remote_command_configured": bool(config["remote_image_command"]),
            "updated_at": utc_now(),
        }
        write_json(project / dispatch_rel, dispatch)
        return [queue_rel, dispatch_rel]

    remote_label = config.get("remote_host") or "ssh_233"
    if not any(route["generation_url"] and (route["bearer"] or route["api_key"]) and route["models"]
               for route in config["image_routes"]):
        write_remote_queue("all cloud image providers unavailable", records)
        raise StageBlocked("所有云端图片服务均不可用", "按远程图片调度清单通过 SSH %s 处理回退队列。已有远程 worker 时设置 STORY2DRAMA_REMOTE_IMAGE_COMMAND，然后恢复阶段 9。" % remote_label)

    generated = []
    generated_by_id: Dict[str, Path] = {}
    for item in records:
        asset_id = item["asset_id"]
        image_id = str(item.get("image_id") or asset_id)
        if image_id.lower().endswith(".png"):
            image_id = image_id[:-4]
        target = artifact_path(project, "asset_image", image_id=image_id)
        face_anchor_path = character_stylings.resolve_face_anchor_path(item, generated_by_id, project)
        face_anchor_sha = sha256_file(face_anchor_path) if face_anchor_path and face_anchor_path.is_file() else None
        if target.exists():
            generated_by_id[image_id] = target
            rec_existing = {
                "asset_id": asset_id, "image_id": image_id, "kind": item.get("kind"),
                "reference_role": item.get("reference_role"), "path": target.relative_to(project).as_posix(),
                "sha256": sha256_file(target), "status": "accepted",
            }
            if item.get("styling_id"):
                rec_existing["styling_id"] = item.get("styling_id")
                rec_existing["styling_name"] = item.get("styling_name")
            if face_anchor_path:
                rec_existing["face_anchor_image_id"] = item.get("face_anchor_image_id")
                rec_existing["face_anchor_sha256"] = face_anchor_sha
            generated.append(rec_existing)
            continue
        effective_prompt = str(item.get("prompt") or "")
        if face_anchor_path and (
            str(item.get("reference_role") or "").lower() == "styling_variant"
            or bool(item.get("inherit_master_face"))
        ):
            effective_prompt = character_stylings.build_anchored_styling_image_prompt(
                effective_prompt, has_reference_portrait=True, zh=True
            )
        errors: List[str] = []
        generated_asset: Optional[Dict[str, Any]] = None
        for route in config["image_routes"]:
            if not route["generation_url"] or not (route["bearer"] or route["api_key"]) or not route["models"]:
                errors.append(route["provider"] + ": provider is not configured")
                continue
            headers = provider_headers(route["bearer"], route["api_key"])
            headers["User-Agent"] = "short-drama-forge/" + SKILL_VERSION
            for model in route["models"]:
                label = route["provider"] + "/" + model["id"]
                payload: Dict[str, Any] = {"model": model["id"], "prompt": effective_prompt, "size": "1024x1024", "n": 1}
                if model["quality"]:
                    payload["quality"] = model["quality"]
                if face_anchor_path and face_anchor_path.is_file():
                    payload["reference_image_b64"] = base64.b64encode(face_anchor_path.read_bytes()).decode("ascii")
                try:
                    response = None
                    for image_attempt in range(1, 4):
                        try:
                            response = http_json(
                                route["generation_url"],
                                payload,
                                headers=headers,
                                timeout=600,
                            )
                            break
                        except urllib.error.HTTPError as http_err:
                            if http_err.code in (400, 413, 422) and "reference_image_b64" in payload:
                                payload.pop("reference_image_b64", None)
                                errors.append(label + " stripped reference_image_b64 after HTTP %d" % http_err.code)
                                continue
                            raise
                        except (OSError, urllib.error.URLError, TimeoutError) as transient:
                            if image_attempt == 3:
                                raise
                            time.sleep(4 * image_attempt)
                            errors.append(label + " retry %d: %s" % (image_attempt, str(transient)[:120]))
                    data = response["data"][0]
                    if data.get("b64_json"):
                        image_bytes = base64.b64decode(data["b64_json"])
                    elif data.get("url"):
                        with urllib.request.urlopen(data["url"], timeout=180) as remote:
                            image_bytes = remote.read()
                    else:
                        raise ValueError("image response has no b64_json or url")
                    if not image_bytes:
                        raise ValueError("image response is empty")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    staged = target.with_name("." + target.name + "." + version_id() + ".staged")
                    try:
                        staged.write_bytes(image_bytes)
                        publish_file(project, staged, target)
                    finally:
                        if staged.exists():
                            staged.unlink()
                    generated_asset = {
                        "asset_id": asset_id,
                        "image_id": image_id,
                        "kind": item.get("kind"),
                        "reference_role": item.get("reference_role"),
                        "path": target.relative_to(project).as_posix(),
                        "sha256": sha256_file(target),
                        "provider": route["provider"],
                        "model": model["id"],
                        "quality": model["quality"] or None,
                        "status": "candidate",
                    }
                    if item.get("styling_id"):
                        generated_asset["styling_id"] = item.get("styling_id")
                        generated_asset["styling_name"] = item.get("styling_name")
                    if face_anchor_path:
                        generated_asset["face_anchor_image_id"] = item.get("face_anchor_image_id")
                        generated_asset["face_anchor_sha256"] = face_anchor_sha
                    generated_by_id[image_id] = target
                    break
                except (KeyError, IndexError, TypeError, AttributeError, ValueError, OSError,
                        urllib.error.URLError, json.JSONDecodeError) as exc:
                    errors.append(label + ": " + str(exc))
            if generated_asset is not None:
                break
        if generated_asset is None:
            pending = [item] + [
                record for record in records
                if record.get("asset_id") != asset_id
                and not artifact_path(project, "asset_image", image_id=str(record.get("image_id") or record.get("asset_id"))).exists()
            ]
            reason = "; ".join(errors)
            write_remote_queue("all cloud image routes failed: " + reason, pending)
            raise StageBlocked("图片资产 %s 的所有云端模型均生成失败：%s" % (asset_id, reason), "按远程图片调度清单通过 SSH %s 处理回退队列。已有远程 worker 时设置 STORY2DRAMA_REMOTE_IMAGE_COMMAND，然后恢复阶段 9。" % remote_label)
        generated.append(generated_asset)
    manifest = {
        "routes": public_image_routes(config),
        "assets": generated,
        "updated_at": utc_now(),
    }
    write_json(artifact_path(project, "asset_manifest"), manifest)
    return asset_content_qa_gate(project, manifest)


def stage_previs(project: Path) -> List[str]:
    import whitemodel_runner
    skip = os.environ.get("STORY2DRAMA_SKIP_PREVIZ") == "1"
    if not skip:
        meta = read_json(project / "project.json", {})
        skip = bool(meta.get("skip_previz", False))
    res = whitemodel_runner.build_spatial_layouts(project, skip_previz=skip)
    return list(res.get("outputs") or [])


def validate_project(project: Path, strict: bool = False) -> Dict[str, Any]:
    """Validate a project, turning unreadable/corrupt artifacts into a clean FAIL."""
    try:
        return _validate_project(project, strict)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return {"status": "FAIL", "errors": ["项目文件无法读取或解析: " + str(exc)],
                "warnings": [], "checked_at": utc_now()}


def _validate_project(project: Path, strict: bool) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []
    required_files = [
        "project.json",
        "pipeline_state.json",
        artifact_rel(project, "source_novel"),
        artifact_rel(project, "source_index"),
    ]
    for relative in required_files:
        if not (project / relative).is_file():
            errors.append("缺少 " + relative)
    project_data = read_json(project / "project.json", {})
    episode_count = project_data.get("episodes", {}).get("count")
    outline_path = artifact_path(project, "episode_map")
    if isinstance(episode_count, int) and not isinstance(episode_count, bool) and episode_count > 0:
        if outline_path.is_file():
            rows = [json.loads(line) for line in outline_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            ids = [row.get("episode_id") for row in rows if isinstance(row, dict)]
            if len(rows) != episode_count or len(set(ids)) != len(rows):
                errors.append("分集集纲数量或唯一集号与 project.episodes.count 不一致")
        budget = read_json(artifact_path(project, "episode_budget"), {})
        if budget and budget.get("total_episodes") != episode_count:
            errors.append("分集预算与 project.episodes.count 不一致")
    show_data = []
    canon = read_json(artifact_path(project, "canon"), {})
    for show in glob_shows(project, production=True):
        data = read_json(show, {})
        show_data.append(data)
        episode_id = str(data.get("episode_id") or show.parent.name)
        script = read_json(artifact_path(project, "script_json", ep=episode_id), {})
        contract_items = validate_shot_contract(data, script, canon, strict=strict)
        errors.extend(item for item in contract_items if not item.startswith("WARNING: "))
        warnings.extend(item[len("WARNING: "):] for item in contract_items
                        if item.startswith("WARNING: "))
        total = sum(float(shot.get("duration", 0)) for shot in data.get("shots", [])
                    if isinstance(shot.get("duration"), (int, float)) and not isinstance(shot.get("duration"), bool))
        if total > 900:
            warnings.append("单集镜头总时长超过 15 分钟: %s" % episode_id)
    prompt_index = artifact_path(project, "prompts_index")
    if prompt_index.exists():
        errors.extend(validate_prompt_contract(show_data, read_json(prompt_index, [])))
    manifest = artifact_path(project, "asset_manifest")
    if manifest.exists():
        manifest_data = read_json(manifest, {})
        for asset in manifest_data.get("assets", []):
            path = project / asset.get("path", "")
            if not path.is_file():
                errors.append("资产文件不存在: %s" % asset.get("asset_id"))
            elif asset.get("sha256") and asset["sha256"] != sha256_file(path):
                errors.append("资产哈希不匹配: %s" % asset.get("asset_id"))
        errors.extend(asset_qa_errors(manifest_data, read_json(artifact_path(project, "asset_content_qa"), {})))
    for key, validator in (
        ("voices_manifest", voice_library_errors),
        ("emotion_manifest", emotion_library_errors),
        ("sfx_plan", sfx_plan_errors),
    ):
        relative = artifact_rel(project, key)
        path = project / relative
        if path.is_file():
            errors.extend(relative + ": " + item for item in validator(read_json(path, {})))
    if strict and warnings:
        errors.extend("严格模式警告: " + item for item in warnings)
    return {"status": "PASS" if not errors else "FAIL", "errors": errors, "warnings": warnings, "checked_at": utc_now()}


def final_media_evidence(project: Path) -> Dict[str, Any]:
    direct = read_json(artifact_path(project, "final_evidence"), {})
    if direct:
        return direct
    # Legacy projects may already contain real agent/Whisper/ffprobe evidence.
    review_rel = artifact_rel(project, "content_review")
    review = read_json(project / review_rel, {})
    if not review:
        return {}
    audio = review.get("audio_finding", {})
    video = review.get("video_finding", {})
    similarity = None
    match = re.search(r"(?:相似度|similarity)\s*[:：]?\s*(0(?:\.\d+)?|1(?:\.0+)?)", str(audio.get("asr", "")), re.IGNORECASE)
    if match:
        similarity = float(match.group(1))
    return {
        "source": review_rel,
        "media_probe": {"status": "PASS" if review.get("technical") else "PENDING"},
        "frame_review": {"status": video.get("status", "PENDING")},
        "asr_review": {"status": audio.get("status", "PENDING"), "similarity": similarity},
    }


def h3_tool(name: str) -> Optional[Path]:
    import h3_locator
    return h3_locator.find_h3_script(name)


def local_h3_ready() -> bool:
    """Return True only when a local ComfyUI server is reachable on 127.0.0.1:8188."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:8188/system_stats", timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def h3_output_dir() -> Optional[Path]:
    configured = (
        os.environ.get("H3LITE_OUTPUT_DIR")
        or os.environ.get("STORY2DRAMA_H3_OUTPUT_DIR")
        or tool_path("H3_OUTPUT_DIR")
    )
    if configured:
        path = Path(configured)
        return path if path.is_dir() else None
    comfyui = os.environ.get("H3LITE_COMFYUI")
    if comfyui:
        candidate = Path(comfyui) / "output"
        if candidate.is_dir():
            return candidate
    return None


def shot_map(project: Path) -> Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]]:
    mapping: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]] = {}
    for show_path in glob_shows(project):
        show = read_json(show_path, {})
        episode_id = str(show.get("episode_id") or show_path.parent.name)
        for shot in show.get("shots", []):
            if not isinstance(shot, dict):
                continue
            shot_id = str(shot.get("shot_id", ""))
            for key in (shot_id, shot_id.lower(), episode_id + "-" + shot_id,
                        episode_id + "-" + shot_id.lower()):
                mapping[key] = (shot, show)
    return mapping


def dialogue_text(shot: Dict[str, Any]) -> str:
    return "".join(str(line.get("text", "")) for line in shot.get("dialogue", [])
                   if isinstance(line, dict))


def _output_paths(value: Any) -> List[str]:
    paths: List[str] = []
    if isinstance(value, list):
        for item in value:
            paths.extend(_output_paths(item))
    elif isinstance(value, dict):
        for key in ("local_path", "file", "filename", "path"):
            if isinstance(value.get(key), str) and value[key].lower().endswith((".mp4", ".webm", ".mov")):
                paths.append(value[key])
        for item in value.values():
            if isinstance(item, (list, dict)):
                paths.extend(_output_paths(item))
    elif isinstance(value, str) and value.lower().endswith((".mp4", ".webm", ".mov")):
        paths.append(value)
    return list(dict.fromkeys(paths))


def locate_video(project: Path, manifest: Dict[str, Any], output_dir: Optional[Path]) -> Optional[Path]:
    candidates = _output_paths(manifest.get("shots", {}))
    for value in candidates:
        path = Path(value)
        options = [path]
        if not path.is_absolute():
            options.append(project / path)
            if output_dir:
                options.append(output_dir / path)
                options.append(output_dir / path.name)
        for option in options:
            if option.is_file():
                return option
        if output_dir:
            matches = list(output_dir.rglob(path.name))
            if matches:
                return matches[0]
    return None


def _video_entries(value: Any) -> List[Dict[str, str]]:
    entries: List[Dict[str, str]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            filename = node.get("local_path") or node.get("filename") or node.get("file") or node.get("path")
            if isinstance(filename, str) and filename.lower().endswith((".mp4", ".webm", ".mov")):
                entries.append({"filename": filename, "subfolder": str(node.get("subfolder", "")),
                                "type": str(node.get("type", ""))})
            for item in node.values():
                walk(item)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(value)
    return entries


def _resolve_generated_file(project: Path, entry: Dict[str, str],
                            output_dir: Optional[Path]) -> Optional[Path]:
    relative = Path(entry["subfolder"]) / entry["filename"] if entry.get("subfolder") else Path(entry["filename"])
    options = [project / relative]
    if output_dir:
        options.extend([output_dir / relative, output_dir / entry["filename"]])
    for option in options:
        if option.is_file():
            return option.resolve()
    if output_dir:
        matches = sorted(output_dir.rglob(entry["filename"]))
        if matches:
            return matches[0].resolve()
    return None


def _episode_from_spec(spec_path: Path) -> str:
    name = spec_path.name
    if name.startswith("h3-"):
        name = name[3:]
    if name.endswith(".show.json"):
        name = name[: -len(".show.json")]
    return name


def materialize_batch_videos(project: Path, output_dir: Optional[Path]) -> List[Dict[str, Any]]:
    """Map real H3 outputs into the project's per-episode video directory."""
    records: List[Dict[str, Any]] = []
    seen: set = set()
    source_seen: set = set()
    manifest_dir = artifact_path(project, "show_manifest_dir")
    for manifest_path in (sorted(manifest_dir.glob("show_manifest*.json")) if manifest_dir.is_dir() else []):
        manifest = read_json(manifest_path, {})
        shots = manifest.get("shots")
        if isinstance(shots, dict):
            entries = shots.items()
        elif isinstance(shots, list):
            entries = ((str(item.get("shot_id") or item.get("id") or index), item)
                       for index, item in enumerate(shots, 1) if isinstance(item, dict))
        else:
            continue
        episode = ""
        if manifest_path.name.startswith("show_manifest-"):
            episode = _episode_from_spec(Path(manifest_path.name[len("show_manifest-"):]))
        if not episode:
            # Flat aggregate show_manifest.json has no episode scope.
            continue
        for shot_id, entry in entries:
            if not isinstance(entry, dict):
                continue
            video = None
            for candidate in _video_entries(entry.get("outputs") or entry):
                video = _resolve_generated_file(project, candidate, output_dir)
                if video:
                    break
            if video is None:
                continue
            if video in source_seen:
                continue
            key = (episode, str(shot_id))
            if key in seen:
                continue
            seen.add(key)
            source_seen.add(video)
            target = artifact_path(project, "video_shot", ep=episode, shot_id=str(shot_id))
            target.parent.mkdir(parents=True, exist_ok=True)
            if video != target.resolve():
                from artifact_versions import publish_file, version_id
                staged = target.with_name("." + target.name + "." + version_id() + ".staged")
                try:
                    shutil.copy2(video, staged)
                    publish_file(project, staged, target)
                finally:
                    if staged.exists():
                        staged.unlink()
            records.append({"path": target, "episode_id": episode,
                            "shot_id": str(shot_id), "source": str(video)})
    return records


def write_smoke_blocked(project: Path, reason: str, candidate: Dict[str, Any],
                        source_show: Path, prompt: Path) -> None:
    write_json(artifact_path(project, "smoke_receipt"), {
        "status": "BLOCKED", "reason": reason, "candidate": candidate,
        "source_show": source_show.relative_to(project).as_posix(),
        "source_show_sha256": sha256_file(source_show) if source_show.is_file() else None,
        "prompt_sha256": sha256_file(prompt) if prompt.is_file() else None,
        "created_at": utc_now(),
    })


def smoke_receipt(project: Path, candidate: Dict[str, Any], source_show: Path,
                  prompt: Path) -> Dict[str, Any]:
    path = artifact_path(project, "smoke_receipt")
    receipt = read_json(path, {})
    if receipt.get("status") in ("PASS", "POST_DUB_REQUIRED") \
            and receipt.get("source_show_sha256") == sha256_file(source_show) \
            and receipt.get("prompt_sha256") == sha256_file(prompt) \
            and receipt.get("candidate") == candidate:
        return receipt
    return {}


def run_smoke_gate(project: Path, shows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    candidate = smoke_candidate(shows)
    if not candidate:
        raise StageBlocked(
            "没有可用于首轮样片的 3–5 秒单人单脸单说话人对白镜头。",
            "在阶段 11 增加 smoke_candidate 镜头（3–5 秒、一个角色、一个说话人、短对白），再重跑阶段 11–14。",
        )
    episode_id, shot_id = candidate["episode_id"], candidate["shot_id"]
    source_show = artifact_path(project, "show_json", ep=episode_id)
    prompt = artifact_path(project, "prompt_txt", ep=episode_id, shot_id=shot_id)
    cached = smoke_receipt(project, candidate, source_show, prompt)
    if cached:
        return cached
    if not prompt.is_file():
        raise StageBlocked("样片提示词不存在", "先完成阶段 12 并确认 %s。" % prompt.relative_to(project).as_posix())
    compiled = artifact_path(project, "h3_show", ep=episode_id)
    if not compiled.is_file():
        compile_h3_specs(project)
    smoke_name = compile_h3_smoke(project, episode_id, shot_id, float(candidate["duration"]))
    showrunner = h3_tool("h3_showrunner.py")
    output_dir = h3_output_dir()
    smoke_manifest_path = artifact_path(project, "smoke_manifest")
    smoke_runs_path = artifact_path(project, "smoke_runs")
    smoke_dir_path = artifact_path(project, "smoke_dir")
    ffprobe = command_path("ffprobe", tool_path("FFPROBE_BIN"))
    from remote_h3 import remote_h3_configured, run_remote_showrunner
    use_local = bool(showrunner) and (local_h3_ready() or not remote_h3_configured())
    if use_local:
        smoke_spec = project / smoke_name
        command = [
            sys.executable, str(showrunner), "--spec", str(smoke_spec),
            "--project-root", str(smoke_spec.parent), "--manifest", str(smoke_manifest_path),
            "--run-root", str(smoke_runs_path), "--strict", "--check-sha", "--json",
            "--timeout", "900",
        ]
        if ffprobe:
            command += ["--ffprobe", ffprobe]
        if output_dir:
            command += ["--output-dir", str(output_dir)]
        code, stdout, stderr = run_command(command, timeout=1800)
    else:
        if not remote_h3_configured():
            raise StageBlocked("本地 ComfyUI 不可用且未配置远程 233 H3", "启动本地 ComfyUI 或在 config.local.jsonc 配置 ssh_233。")
        code, stdout, stderr = run_remote_showrunner(
            project, project / smoke_name, smoke_manifest_path, smoke_runs_path,
            smoke=True, episode_id=episode_id, resume=True, timeout=1200,
        )
    if code != 0:
        write_smoke_blocked(project, "H3 smoke generation failed: " + (stderr or stdout)[-1500:],
                            candidate, source_show, prompt)
        raise StageBlocked("H3 样片生成失败，禁止批量提交。",
                           "只改一个变量（提示词→参考图→路线→参数）后重跑阶段 14；详见 %s。" % artifact_rel(project, "smoke_receipt"))
    manifest = read_json(smoke_manifest_path, {})
    video = locate_video(project, manifest, output_dir)
    if video is None and smoke_dir_path.is_dir():
        video = next((path for path in sorted(smoke_dir_path.rglob("*.mp4"))), None)
    if video is None:
        write_smoke_blocked(project, "smoke output not found", candidate, source_show, prompt)
        raise StageBlocked("样片已提交但找不到输出视频。",
                           "设置 H3LITE_OUTPUT_DIR 指向 ComfyUI output，或把样片映射到 %s 后重试。" % artifact_rel(project, "smoke_dir"))
    probe = media_evidence.probe_video(video, ffprobe)
    frames = media_evidence.extract_three_frames(video, artifact_path(project, "smoke_frames"),
                                                 probe.get("duration", 0.0), tool_path("FFMPEG_BIN"))
    try:
        asr = media_evidence.asr_transcript(video, artifact_path(project, "smoke_asr"), candidate["dialogue"])
    except RuntimeError as exc:
        write_smoke_blocked(project, "ASR unavailable: " + str(exc), candidate, source_show, prompt)
        raise StageBlocked("样片无法做对白复核：" + str(exc),
                           "配置 STORY2DRAMA_ASR_COMMAND 或 WHISPER_BIN；未验证中文对白前禁止批量。") from exc
    fps = float(read_json(project / "project.json", {}).get("format", {}).get("fps", 24) or 24)
    expected_frames = int(round(float(candidate["duration"]) * fps))
    receipt = None
    if isinstance(probe.get("actual_frames"), int) and probe["actual_frames"] > expected_frames \
            and frames.get("status") == "EXTRACTED":
        receipt = {"status": "PASS", "expected_frames": expected_frames,
                   "actual_frames": probe["actual_frames"], "source": "ffprobe+frame_review"}
    timing = evaluate_timing(float(candidate["duration"]), fps, probe.get("duration", 0.0),
                             probe.get("actual_frames"), bool(probe.get("has_audio")),
                             visual_errors=probe.get("errors", []), padding_receipt=receipt)
    verdict = smoke_verdict(bool(probe.get("media_ok")), frames.get("status") == "EXTRACTED",
                            asr.get("similarity"))
    errors = list(timing.get("errors", []))
    warnings: List[str] = []
    if asr.get("status") != "PASS":
        if verdict["status"] == "POST_DUB_REQUIRED":
            warnings.append("asr_similarity_below_0.80: switched to post_dub")
        else:
            errors.append("asr_similarity_below_0.80")
    status = verdict["status"] if not errors else "BLOCKED"
    result = {
        "status": status, "candidate": candidate, "video": str(video), "probe": probe,
        "frames": frames, "asr": asr, "timing": timing, "verdict": verdict, "errors": errors,
        "warnings": warnings,
        "audio_policy": verdict["audio_policy"], "batch_allowed": status in ("PASS", "POST_DUB_REQUIRED"),
        "source_show": source_show.relative_to(project).as_posix(),
        "source_show_sha256": sha256_file(source_show), "prompt_sha256": sha256_file(prompt),
        "created_at": utc_now(),
    }
    write_json(artifact_path(project, "smoke_receipt"), result)
    if status == "BLOCKED":
        media_evidence.append_recovery(project, {"stage": 14, "kind": "smoke_failed",
                                                 "errors": errors, "candidate": candidate,
                                                 "next_variable": "只改提示词、参考图、路线或参数中的一项"},
                                       target=artifact_path(project, "smoke_recovery_log"))
        raise StageBlocked("首轮样片未通过，禁止批量：" + "; ".join(errors[:6]),
                           "按 recovery-log 只改一个变量后重跑；ASR<0.80 时改走 post_dub，不叠加原生对白。")
    return result


def _apply_face_review(project: Path, shot_id: str, video: Path,
                       evidence: Dict[str, Any]) -> List[str]:
    """Run the configured face/mouth reviewer and merge its measured fields.

    The reviewer must never invent a pass: it only fills ``face_count_min/max``,
    ``mouth_visibility``, ``identity`` and ``artifacts`` from its JSON output.
    """
    required = ("face_count_min", "face_count_max", "mouth_visibility", "identity")
    if all(evidence.get(key) is not None for key in required):
        return []
    command = command_template("STORY2DRAMA_FACE_REVIEW_COMMAND").strip()
    if not command:
        return ["未配置 STORY2DRAMA_FACE_REVIEW_COMMAND，需人工复核 %s" % artifact_rel(project, "qa_lipsync", key=shot_id)]
    review_json = artifact_path(project, "qa_lipsync_review", key=shot_id)
    review_json.parent.mkdir(parents=True, exist_ok=True)
    argv = [part.replace("{video}", str(video)).replace("{output}", str(review_json))
            .replace("{shot}", shot_id) for part in shlex.split(command)]
    code, stdout, stderr = run_command(argv, timeout=900)
    review = read_json(review_json, {})
    if not isinstance(review, dict) or not review:
        try:
            review = json.loads(stdout)
        except json.JSONDecodeError:
            review = {}
    if code != 0 or not isinstance(review, dict) or not review:
        return ["人脸/嘴部复核失败 " + (stderr or stdout)[-400:]]
    for key in ("face_count_min", "face_count_max", "mouth_visibility", "identity", "artifacts"):
        if key in review:
            evidence[key] = review[key]
    missing = [key for key in required if evidence.get(key) is None]
    if missing:
        return ["人脸/嘴部复核结果缺少 " + ", ".join(missing)]
    return []


def media_shot_review(project: Path, video: Path, shot: Dict[str, Any], policy: str) -> Dict[str, Any]:
    label = ("%s-%s" % (video.parent.name, video.stem)) if video.parent.name.startswith("EP") else video.stem
    ffprobe = command_path("ffprobe", tool_path("FFPROBE_BIN"))
    probe = media_evidence.probe_video(video, ffprobe)
    frames = media_evidence.extract_three_frames(video, artifact_path(project, "qa_frames_dir", label=label),
                                                 probe.get("duration", 0.0), tool_path("FFMPEG_BIN"))
    expected_duration = float(shot.get("duration", 0) or 0)
    fps = float(shot.get("fps", 24) or 24)
    expected_frames = int(round(expected_duration * fps))
    receipt = None
    if isinstance(probe.get("actual_frames"), int) and probe["actual_frames"] > expected_frames \
            and frames.get("status") == "EXTRACTED":
        receipt = {"status": "PASS", "expected_frames": expected_frames,
                   "actual_frames": probe["actual_frames"], "source": "ffprobe+frame_review",
                   "approved_by": "deterministic_ffprobe_and_three_frame_extraction",
                   "checked_at": utc_now()}
        write_json(artifact_path(project, "qa_padding", label=label), receipt)
    timing = evaluate_timing(expected_duration, fps, probe.get("duration", 0.0),
                             probe.get("actual_frames"), bool(probe.get("has_audio")),
                             visual_errors=probe.get("errors", []), padding_receipt=receipt)
    errors = list(timing.get("errors", []))
    if frames.get("status") != "EXTRACTED":
        errors.append("first_middle_last_frame_review_missing")
    text = dialogue_text(shot)
    characters = shot.get("characters") or []
    dialogue_lines = [line for line in shot.get("dialogue", []) if isinstance(line, dict)]
    speakers = {str(line.get("speaker", "")) for line in dialogue_lines}
    if len(dialogue_lines) > 1:
        errors.append("对白镜头必须恰好 1 条台词，多句需拆成多条单人镜")
    try:
        face_count = int(shot.get("face_count", len(characters)) or 0)
    except (TypeError, ValueError):
        face_count = len(characters)
    lip_policy = read_json(artifact_path(project, "lip_sync_policy"), {})
    method = str(shot.get("lip_sync_method")
                 or (lip_policy.get("method", "") if isinstance(lip_policy, dict) else ""))
    deferred_lipsync = bool(text) and method.strip().lower() in ALLOWED_LIPSYNC_METHODS
    asr: Dict[str, Any] = {}
    if text and policy == "native" and not deferred_lipsync:
        try:
            asr = media_evidence.asr_transcript(video, artifact_path(project, "qa_asr_dir", label=label), text)
        except RuntimeError as exc:
            errors.append("asr_unavailable: " + str(exc))
        else:
            if asr.get("status") != "PASS":
                errors.append("asr_similarity_below_0.80")
    elif text and (policy == "post_dub" or deferred_lipsync):
        asr = {"status": "DEFERRED_TO_STAGE16_WAV2LIP", "threshold": 0.90,
               "note": "H3 只出画面；阶段 16 用 IndexTTS 单句音频跑 Wav2Lip 后逐句 ASR"}
    lip_errors = lip_sync_errors(face_count, len(speakers), method)
    errors.extend(lip_errors)
    warnings: List[str] = []
    if len(speakers) > 1 or face_count > 1:
        if shot.get("speaker_visibility") not in ("in_frame", "off_screen_voice"):
            warnings.append("speaker_visibility_unverified")
    action = str(shot.get("primary_action", ""))
    hand_focus = shot.get("hand_constraints") or shot.get("hands") \
        or any(token in action for token in ("手", "递", "接", "握", "拿", "放"))
    hand_reviews = read_json(artifact_path(project, "hand_review"), {})
    if not isinstance(hand_reviews, dict):
        hand_reviews = {}
    ep_key = _ep_shot_key(shot, video)
    hand_review = (
        hand_reviews.get(ep_key)
        or hand_reviews.get(label)
        or hand_reviews.get(str(shot.get("shot_id")))
    )
    if hand_focus and not isinstance(hand_review, dict):
        warnings.append("hand_review_missing")
    elif isinstance(hand_review, dict):
        if hand_review.get("hand_error"):
            errors.append("hand_error: " + str(hand_review.get("hand_error")))
        elif hand_review.get("status") not in ("PASS", "PASS_WITH_NOTES"):
            warnings.append("hand_review_not_passed")
    lipsync_evidence: Dict[str, Any] = {}
    if speakers and isinstance(shot.get("edit"), dict):
        shot_key = _ep_shot_key(shot, video)
        evidence_path = artifact_path(project, "qa_lipsync", key=shot_key)
        lipsync_evidence = read_json(evidence_path, {})
        if not isinstance(lipsync_evidence, dict) or not lipsync_evidence:
            line = next((item for item in shot.get("dialogue", []) if isinstance(item, dict)), {})
            lipsync_evidence = {
                "shot_id": shot_key, "line_id": line.get("line_id"),
                "method": "wav2lip_full_frame", "face_count_min": None,
                "face_count_max": None, "mouth_visibility": None,
                "tempo": (line.get("tts") or {}).get("tempo", 1.0),
                "asr_similarity": None, "identity": "PENDING", "artifacts": [],
                "status": "PENDING_REVIEW",
                "note": "阶段 15 复核人脸数量/嘴部可见度；阶段 16 Wav2Lip 后补逐句 ASR",
            }
        if lipsync_evidence.get("status") == "PENDING_REVIEW":
            warnings.extend(shot_key + ": " + item
                            for item in _apply_face_review(project, shot_key, video, lipsync_evidence))
            probe_evidence = dict(lipsync_evidence, status="PASS")
            problems = lipsync_evidence_errors(probe_evidence, require_asr=False)
            if problems:
                lipsync_evidence["status"] = "PENDING_REVIEW"
                lipsync_evidence["problems"] = problems
                warnings.append(shot_key + ": qa/lipsync 待阶段 16 Wav2Lip 后复核")
            else:
                lipsync_evidence["status"] = "PASS"
                lipsync_evidence.pop("problems", None)
        else:
            errors.extend(lipsync_evidence_errors(lipsync_evidence, require_asr=False))
        write_json(evidence_path, lipsync_evidence)
    status = "FAIL" if errors else ("PASS_WITH_NOTES" if warnings or timing.get("warnings") else "PASS")
    return {"path": video.relative_to(project).as_posix(), "status": status, "probe": probe, "frames": frames,
            "timing": timing, "asr": asr, "lip_sync": {"face_count": face_count,
            "speaker_count": len(speakers), "method": method, "errors": lip_errors,
            "evidence": lipsync_evidence},
            "padding_receipt": receipt, "warnings": warnings, "errors": errors, "audio_policy": policy,
            "checked_at": utc_now()}


def final_video_evidence(project: Path, video: Path, expected_text: str, policy: str,
                         evidence_root: Optional[Path] = None) -> Dict[str, Any]:
    ffprobe = command_path("ffprobe", tool_path("FFPROBE_BIN"))
    probe = media_evidence.probe_video(video, ffprobe)
    evidence_root = evidence_root or (artifact_path(project, "post_evidence_dir") / "final")
    frames = media_evidence.extract_three_frames(video, evidence_root / "frames",
                                                 probe.get("duration", 0.0), tool_path("FFMPEG_BIN"))
    if expected_text.strip():
        try:
            asr = media_evidence.asr_transcript(video, evidence_root / "asr", expected_text)
        except RuntimeError as exc:
            asr = {"status": "BLOCKED", "similarity": None, "error": str(exc), "threshold": 0.88}
        asr["threshold"] = 0.88
        if asr.get("status") == "PASS" and (
                not isinstance(asr.get("similarity"), (int, float)) or asr["similarity"] < 0.88):
            asr["status"] = "FAIL"
            asr["errors"] = ["final_asr_similarity_below_0.88"]
    else:
        asr = {"status": "PASS", "similarity": 1.0, "expected_text": "", "transcript": "",
               "threshold": 0.88, "note": "silent episode; no dialogue to verify"}
    media_status = "PASS" if probe.get("media_ok") and frames.get("status") == "EXTRACTED" else "FAIL"
    return {
        "status": "PASS" if media_status == "PASS" and asr.get("status") == "PASS" else "FAIL",
        "media_probe": {"status": "PASS" if probe.get("media_ok") else "FAIL", "probe": probe},
        "frame_review": {"status": "PASS" if frames.get("status") == "EXTRACTED" else "FAIL",
                         "frames": frames},
        "asr_review": asr, "audio_policy": policy, "checked_at": utc_now(),
    }


def _shot_episode(shot: Dict[str, Any], video: Optional[Path] = None) -> str:
    if shot.get("episode_id"):
        return str(shot["episode_id"])
    scene = str(shot.get("scene_id") or "")
    if scene.startswith("EP") and "-" in scene:
        return scene.split("-", 1)[0]
    if video is not None and video.parent.name.startswith("EP"):
        return video.parent.name
    return ""


def _ep_shot_key(shot: Dict[str, Any], video: Optional[Path] = None) -> str:
    """Episode-scoped shot key: shot ids repeat across episodes."""
    shot_id = str(shot.get("shot_id") or (video.stem if video is not None else ""))
    return "%s/%s" % (_shot_episode(shot, video) or "EP000", shot_id)


def _shot_order(shot: Dict[str, Any]) -> int:
    """Program order from the numeric shot id (edit.sequence restarts per scene)."""
    match = re.search(r"(\d+)$", str(shot.get("shot_id") or ""))
    return int(match.group(1)) if match else 10 ** 6


def _natural_key(text: str) -> Tuple[Any, ...]:
    return tuple((0, int(part)) if part.isdigit() else (1, part)
                 for part in re.split(r"(\d+)", str(text or "")))


def _edit_sort_key(shot: Dict[str, Any]) -> Tuple[Any, ...]:
    edit = shot.get("edit") if isinstance(shot.get("edit"), dict) else {}
    sequence = edit.get("sequence")
    sequence = sequence if isinstance(sequence, int) and not isinstance(sequence, bool) else 10 ** 6
    return (_natural_key(_shot_episode(shot)), _natural_key(str(shot.get("scene_id") or "")),
            sequence, _shot_order(shot), str(shot.get("shot_id") or ""))


def _shot_trim(project: Path, shot: Dict[str, Any], source: Path, fps: float) -> Dict[str, Any]:
    """Derive an in/out frame from the edit contract; default to the whole clip."""
    probe = media_evidence.probe_video(source, command_path("ffprobe", tool_path("FFPROBE_BIN")))
    total = probe.get("actual_frames")
    if not isinstance(total, int) or total <= 0:
        return {"ok": False, "errors": ["source_frames_unverified"]}
    edit = shot.get("edit") if isinstance(shot.get("edit"), dict) else {}
    cut_in = edit.get("cut_in") if isinstance(edit.get("cut_in"), dict) else {}
    cut_out = edit.get("cut_out") if isinstance(edit.get("cut_out"), dict) else {}
    head_raw = cut_in.get("cut_frame", cut_in.get("in_frame"))
    tail_raw = cut_out.get("cut_frame", cut_out.get("out_frame"))
    if head_raw is None and tail_raw is None:
        # Handles describe available margin; without explicit in/out frames the
        # whole generated clip is the edit decision (no destructive guess).
        return {"ok": True, "mode": "full_clip", "in_frame": 0, "out_frame": total,
                "total_frames": total, "in_seconds": 0.0,
                "out_seconds": total / fps if fps > 0 else 0.0,
                "duration": total / fps if fps > 0 else 0.0}
    try:
        head = max(0, int(head_raw or 0))
        tail = int(tail_raw) if tail_raw is not None else total
    except (TypeError, ValueError):
        return {"ok": False, "errors": ["edit_cut_frames_invalid"]}
    if tail <= head or tail > total:
        return {"ok": False, "errors": ["edit_cut_frames_out_of_range"]}
    return {"ok": True, "mode": "explicit_frames", "in_frame": head, "out_frame": tail,
            "total_frames": total, "in_seconds": head / fps if fps > 0 else 0.0,
            "out_seconds": tail / fps if fps > 0 else 0.0,
            "duration": (tail - head) / fps if fps > 0 else 0.0}


def _trim_video(ffmpeg: str, source: Path, target: Path, trim: Dict[str, Any]) -> Tuple[bool, str]:
    target.parent.mkdir(parents=True, exist_ok=True)
    command = [ffmpeg, "-y", "-ss", "%.6f" % trim["in_seconds"], "-i", str(source),
               "-t", "%.6f" % trim["duration"], "-c:v", "libx264", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-movflags", "+faststart", str(target)]
    code, stdout, stderr = run_command(command, timeout=1800)
    return code == 0 and target.is_file(), (stderr or stdout)[-800:]


def _stage16_lipsync(project: Path, accepted: Sequence[Tuple[Dict[str, Any], Path]],
                     fps: float) -> Tuple[Dict[str, Path], List[str]]:
    from lipsync_processing import prepare_lipsync
    return prepare_lipsync(sys.modules[__name__], project, accepted, fps)


def _refresh_lipsync_evidence(project: Path, accepted: Sequence[Tuple[Dict[str, Any], Path]],
                              lipsync_map: Dict[str, Path]) -> List[str]:
    """Attach measured ASR to each line's evidence, then recompute PASS/FAIL.

    Face count, mouth visibility and identity still come from the review record;
    this function never invents them and never upgrades a PENDING record to PASS
    just because Wav2Lip produced a file.
    """
    errors: List[str] = []
    for shot, video in accepted:
        text = dialogue_text(shot)
        if not text:
            continue
        shot_id = str(shot.get("shot_id") or video.stem)
        key = _ep_shot_key(shot, video)
        output = lipsync_map.get(key)
        if not output:
            continue
        path = artifact_path(project, "post_lipsync_qa", key=key)
        evidence = read_json(path, {})
        if (not isinstance(evidence, dict) or not evidence) and path != artifact_path(project, "qa_lipsync", key=key):
            evidence = read_json(artifact_path(project, "qa_lipsync", key=key), {})
        if not isinstance(evidence, dict) or not evidence:
            evidence = {"shot_id": shot_id, "method": "wav2lip_full_frame",
                        "face_count_min": None, "face_count_max": None,
                        "mouth_visibility": None, "tempo": 1.0,
                        "identity": "PENDING", "artifacts": [], "status": "PENDING_REVIEW"}
        generation = read_json(output.with_suffix(".json"), {})
        source_hash = generation.get("source_sha256")
        measured_review = generation.get("face_review", {})
        if isinstance(measured_review, dict) and measured_review:
            evidence.update(measured_review)
        elif evidence.get("video_sha256") != sha256_file(output):
            for name in ("face_count_min", "face_count_max", "mouth_visibility", "identity"):
                evidence[name] = None
        if generation.get("mouth_quality"):
            evidence["mouth_quality"] = generation["mouth_quality"]
        if generation.get("source_intro_repair"):
            evidence["source_intro_repair"] = generation["source_intro_repair"]
        evidence["generation_receipt"] = output.with_suffix(".json").relative_to(project).as_posix()
        evidence.update(episode_id=_shot_episode(shot, video), video_sha256=sha256_file(output),
                        source_sha256=source_hash,
                        audio_sha256=generation.get("audio_sha256"))
        errors.extend(shot_id + ": " + item
                      for item in _apply_face_review(project, key, output, evidence))
        try:
            asr = media_evidence.asr_transcript(
                output, artifact_path(project, "lipsync_asr", key=key), text)
        except RuntimeError as exc:
            errors.append(shot_id + ": 逐句 ASR 不可用 " + str(exc))
        else:
            evidence["asr_similarity"] = asr.get("similarity")
            evidence["asr_transcript"] = asr.get("transcript")
            evidence["asr_threshold"] = 0.90
        measured = all(evidence.get(key) is not None for key in
                       ("face_count_min", "face_count_max", "mouth_visibility", "identity"))
        # lipsync_evidence_errors also checks status, so a stage-15 PENDING
        # record could never recover even after stage 16 measured every field.
        # Judge the measurements, not the earlier hand-off label.
        probe = dict(evidence, status="PASS") if measured else evidence
        problems = lipsync_evidence_errors(probe, require_asr=True)
        if measured and not problems:
            evidence["status"] = "PASS"
            evidence.pop("problems", None)
        elif measured:
            evidence["status"] = "FAIL"
            evidence["problems"] = problems
        else:
            evidence["status"] = "PENDING_REVIEW"
            evidence["problems"] = problems
        write_json(path, evidence)
    return errors


def _cut_evidence_review(project: Path, accepted: Sequence[Tuple[Dict[str, Any], Path]],
                         block: bool) -> List[str]:
    """Generate missing cut templates and return problems (hard only when ``block``)."""
    errors: List[str] = []
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for shot, video in accepted:
        groups.setdefault(_shot_episode(shot, video) or "EP000", []).append(shot)
    cuts_dir = artifact_path(project, "qa_cuts_dir")
    for episode_id, shots in groups.items():
        for previous, current in zip(shots, shots[1:]):
            from_id, to_id = str(previous.get("shot_id") or ""), str(current.get("shot_id") or "")
            record = {}
            for path in (sorted(cuts_dir.rglob("*.json")) if cuts_dir.is_dir() else []):
                candidate = read_json(path, {})
                if str(candidate.get("from_shot")) == from_id and str(candidate.get("to_shot")) == to_id \
                        and str(candidate.get("episode_id") or "") == episode_id:
                    record = candidate
                    break
            if not record:
                write_json(artifact_path(project, "qa_cut", ep=episode_id, from_id=from_id, to_id=to_id), {
                    "cut_id": "%s-to-%s" % (from_id, to_id), "from_shot": from_id, "to_shot": to_id,
                    "episode_id": episode_id,
                    "cut_frame": None, "type": "action_cut", "match_on": "action",
                    "handle_in_frames": ((previous.get("edit") or {}).get("cut_out") or {}).get("handle_frames"),
                    "handle_out_frames": ((current.get("edit") or {}).get("cut_in") or {}).get("handle_frames"),
                    "screen_direction": {"ok": None}, "eyeline": {"ok": None},
                    "light": {"ok": None}, "prop_state": {"ok": None},
                    "audio": {"room_tone_continuous": None, "click": None, "gap_frames": None},
                    "status": "PENDING_REVIEW",
                })
                if block:
                    errors.append("%s→%s: 缺少 qa/cuts 证据，已生成待复核模板" % (from_id, to_id))
                continue
            issues = cut_evidence_errors(record)
            if issues:
                errors.extend("%s→%s: %s" % (from_id, to_id, item) for item in issues)
    return errors


def _stage16_evidence(project: Path, accepted: Sequence[Tuple[Dict[str, Any], Path]],
                      require_cuts: bool = True) -> List[str]:
    errors: List[str] = []
    for shot, video in accepted:
        if dialogue_text(shot):
            shot_id = str(shot.get("shot_id") or "")
            key = _ep_shot_key(shot, video)
            post_path = artifact_path(project, "post_lipsync_qa", key=key)
            evidence = read_json(post_path, {})
            if not evidence and post_path != artifact_path(project, "qa_lipsync", key=key):
                evidence = read_json(artifact_path(project, "qa_lipsync", key=key), {})
            errors.extend("%s: %s" % (shot_id, item)
                          for item in lipsync_evidence_errors(evidence, require_asr=True))
    if require_cuts:
        errors.extend(_cut_evidence_review(project, accepted, block=True))
    return errors


def stage_run(project: Path, stage_id: int) -> List[str]:
    """Dispatch one stage to its own module.

    The module receives this module object as ``app`` so helper lookups and
    monkeypatches stay on the live module, even when the CLI runs as __main__.
    """
    from stages import module_for

    return module_for(stage_id).run(sys.modules[__name__], project)


def load_state(project: Path) -> Dict[str, Any]:
    state = read_json(project / "pipeline_state.json")
    if not state:
        raise SystemExit("找不到 pipeline_state.json，请先 init")
    return state


def update_stage_state(project: Path, state: Dict[str, Any], stage_id: int, status: str, outputs: List[str], reason: str = "", next_action: str = "", warnings: Optional[List[str]] = None) -> None:
    stage = next(item for item in state["stages"] if item["id"] == stage_id)
    stage["status"] = status
    if status != "running":
        stage["attempts"] = int(stage.get("attempts", 0)) + 1
    stage["last_attempt_at"] = utc_now()
    stage["input_sha256"] = project_snapshot_hash(project)
    stage["reason"] = reason
    stage["next_action"] = next_action
    stage["outputs"] = outputs
    stage["warnings"] = warnings or []
    stage["output_sha256"] = sha256_paths(project, [project_path(project, item) for item in outputs if (project / item).exists()])
    state["current_stage"] = stage_id
    state["updated_at"] = utc_now()
    write_json(project / "pipeline_state.json", state)


def screenplay_inputs(project: Path, stage_id: int) -> str:
    paths = [project / "project.json"]
    if stage_id == 4:
        paths.append(artifact_path(project, "source_novel"))
    elif stage_id == 5:
        paths.append(artifact_path(project, "novel_analysis"))
        analysis_dir = artifact_path(project, "chapter_analysis_dir")
        if analysis_dir.is_dir():
            paths.extend(analysis_dir.glob("ch-*-analysis.json"))
    else:
        paths.extend(artifact_path(project, key) for key in ("story_bible", "production_bible", "episode_map"))
    return sha256_paths(project, paths)


def prepare_screenplay_run(project: Path, state: Dict[str, Any], start: int, end: int, force: bool) -> int:
    if end < 4:
        return start
    creative = [item for item in state["stages"] if 4 <= item["id"] <= 6]
    legacy = state.get("screenplay_workflow") != SCREENPLAY_WORKFLOW
    rebuild = state.get("screenplay_rebuild")
    if rebuild is None:
        if legacy:
            # Downstream-only resumes can finish producing an approved legacy script.
            if start > 6 and all(item["status"] == "passed" for item in creative):
                return start
            first = 4
        else:
            changed = [item["id"] for item in creative if item["id"] <= end and item.get("screenplay_inputs")
                       and item["screenplay_inputs"] != screenplay_inputs(project, item["id"])]
            if force and start <= 6:
                changed.append(max(start, 4))
            if not changed:
                return start
            first = min(changed)
        archive = "archive/%s-%d" % ("before-write-screenplay" if legacy else "screenplay", time.time_ns())
        rebuild = {"first": first, "archive": archive}
        state["screenplay_rebuild"] = rebuild
        if force:
            attempts = state.setdefault("screenplay_attempts", {})
            for stage_id in range(max(start, 4), min(end, 6) + 1):
                attempts[str(stage_id)] = str(time.time_ns())
        write_json(project / "pipeline_state.json", state)
    first, archive = rebuild["first"], rebuild["archive"]
    stages = [item for item in state["stages"] if item["id"] >= first]
    if any(item["status"] != "pending" for item in stages):
        destination = project_path(project, archive)
        if (project / "archive").resolve() not in destination.parents:
            raise ValueError("编剧流程的旧版归档路径无效")
        staged = is_staged_layout(project)
        names = archive_targets_from_stage(project, first)
        for name in names:
            source = project_path(project, name)
            target = project_path(project, archive + "/" + name)
            if source.exists() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                source.replace(target)
        ensure_initial_dirs(project, staged=staged)
        if first == 4 and not staged:
            index_source(project)
        for item in stages:
            item.pop("screenplay_inputs", None)
            item.update(status="pending", attempts=0, outputs=[], input_sha256="", output_sha256="",
                        reason="", next_action="", warnings=[])
        print("原有产物已归档至 %s，从阶段 %d 重新衔接。" % (archive, first))
        state["previous_screenplay_archive"] = archive
    state.pop("screenplay_rebuild", None)
    state["screenplay_workflow"] = SCREENPLAY_WORKFLOW
    write_json(project / "pipeline_state.json", state)
    return min(start, first)


def run_pipeline(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    state = load_state(project)
    if getattr(args, "episodes", None):
        ep_list = [part.strip() for part in str(args.episodes).split(",") if part.strip()]
        if ep_list:
            state["production_episodes"] = ep_list
            write_json(project / "pipeline_state.json", state)
            os.environ["STORY2DRAMA_EPISODES"] = ",".join(ep_list)
    start = args.from_stage or next((item["id"] for item in state["stages"] if item["status"] != "passed"), 18)
    end = args.to_stage or 18
    review_gates = bool(getattr(args, "review_gates", False))
    if getattr(args, "skip_previz", False):
        os.environ["STORY2DRAMA_SKIP_PREVIZ"] = "1"
    start = prepare_screenplay_run(project, state, start, end, args.force)
    import approval_gates
    for stage_id in range(start, end + 1):
        stage = next(item for item in state["stages"] if item["id"] == stage_id)
        if stage["status"] == "passed" and not args.force:
            continue
        print("[stage %02d] %s" % (stage_id, dict(STAGES)[stage_id]))
        update_stage_state(project, state, stage_id, "running", [])
        try:
            outputs = stage_run(project, stage_id)
            if stage_id in (4, 5, 6):
                stage["screenplay_inputs"] = screenplay_inputs(project, stage_id)
            if stage_id == 6:
                import studio_dashboard
                dash = studio_dashboard.build_studio_dashboard(project, stage_id=6)
                outputs = list(dict.fromkeys(list(outputs) + [dash["relative_path"]]))
            if stage_id == 7:
                import asset_governance
                canon_doc = read_json(artifact_path(project, "canon"), {})
                ep_cnt = int((read_json(project / "project.json", {}).get("episodes") or {}).get("count") or 1)
                gov = asset_governance.validate_asset_governance(canon_doc, episode_count=ep_cnt)
                gov_rel = artifact_rel(project, "asset_governance_report")
                write_json(project / gov_rel, gov)
                outputs = list(dict.fromkeys(list(outputs) + [gov_rel]))
                if gov.get("status") == "FAIL":
                    raise StageBlocked("资产治理硬校验未通过：" + "; ".join(gov["errors"][:5]),
                                       "合并重复角色/场景或补充超额道具的 override_reason 后重跑阶段 7。")
            elif stage_id == 11:
                import screen_overlays
                import script_lint
                import studio_dashboard
                import voice_f0_audit
                import whitemodel_runner
                from configuration import voice_f0_settings
                shows_loaded = [read_json(p, {}) for p in glob_shows(project, production=True)]
                benchmark_doc = read_json(project / "00-benchmark" / "benchmark-card.json", None)
                ffmpeg = command_path("ffmpeg", tool_path("FFMPEG_BIN"))
                skip_wm = os.environ.get("STORY2DRAMA_SKIP_PREVIZ") == "1"
                wm_res = whitemodel_runner.render_action_proxies_for_shows(project, shows_loaded, ffmpeg, skip_previz=skip_wm)
                if wm_res.get("rendered"):
                    for p, doc in zip(glob_shows(project, production=True), shows_loaded):
                        write_json(p, doc)
                fps_val = float((read_json(project / "project.json", {}).get("format") or {}).get("fps") or 24.0)
                for p, doc in zip(glob_shows(project, production=True), shows_loaded):
                    ep = str(doc.get("episode_id") or p.parent.name)
                    scr = read_json(artifact_path(project, "script_json", ep=ep), {})
                    dec = read_json(artifact_path(project, "director_decision", ep=ep), {})
                    lint_res = script_lint.lint_storyboard(doc, script=scr, director_decision=dec, benchmark_card=benchmark_doc)
                    grp_res = screen_overlays.validate_shot_groups(doc, fps=fps_val)
                    lint_res["shot_groups"] = grp_res
                    lint_rel = artifact_rel(project, "script_lint", ep=ep)
                    write_json(project / lint_rel, lint_res)
                    outputs = list(dict.fromkeys(list(outputs) + [lint_rel]))
                # Voice F0 + spectral centroid audit via h3_voice_audit.py if TTS exists
                tts_manifest_p = artifact_path(project, "tts_manifest")
                if tts_manifest_p.is_file():
                    t_data = read_json(tts_manifest_p, {})
                    v_entries = [
                        {
                            "character": item.get("speaker") or item.get("character") or "",
                            "wav_path": str(project / item["path"]),
                            "scene_id": item.get("scene_id") or "GLOBAL",
                            "line_id": item.get("line_id") or "",
                        }
                        for item in (t_data.get("items") or [])
                        if isinstance(item, dict) and item.get("path")
                    ]
                    if v_entries:
                        f0_cfg = voice_f0_settings()
                        f0_res = voice_f0_audit.audit_voice_consistency(
                            v_entries,
                            max_same_char_semitones=float(f0_cfg.get("max_same_char_semitones", 2.0)),
                            min_distinct_char_semitones=float(f0_cfg.get("min_distinct_char_semitones", 3.0)),
                            min_distinct_hz=float(f0_cfg.get("min_distinct_hz", 25.0)),
                            ffmpeg_bin=ffmpeg,
                        )
                        f0_rel = artifact_rel(project, "voice_f0_audit")
                        write_json(project / f0_rel, f0_res)
                        outputs = list(dict.fromkeys(list(outputs) + [f0_rel]))
                dash11 = studio_dashboard.build_studio_dashboard(project, stage_id=11)
                outputs = list(dict.fromkeys(list(outputs) + [dash11["relative_path"]]))
            elif stage_id == 13:
                import cost_preview
                import generation_budget
                from configuration import budget_settings
                shows_loaded = [read_json(p, {}) for p in glob_shows(project, production=True)]
                budget = generation_budget.build_generation_budget(shows_loaded, budget_settings())
                budget_rel = artifact_rel(project, "generation_budget")
                write_json(project / budget_rel, budget)
                cp13 = cost_preview.build_cost_preview(project, 13)
                outputs = list(dict.fromkeys(list(outputs) + [budget_rel, cp13["artifact_rel"]]))
            elif stage_id == 16:
                import studio_dashboard
                dash16 = studio_dashboard.build_studio_dashboard(project, stage_id=16)
                outputs = list(dict.fromkeys(list(outputs) + [dash16["relative_path"]]))
            approval_gates.check_approval_gate(project, stage_id, review_gates=review_gates, explicit_outputs=outputs)
            write_stage_result(project, stage_id, "passed", outputs, [])
            update_stage_state(project, state, stage_id, "passed", outputs)
        except StageBlocked as exc:
            write_stage_result(project, stage_id, "blocked", [], exc.warnings, exc.reason, exc.next_action)
            update_stage_state(project, state, stage_id, "blocked", [], exc.reason, exc.next_action, exc.warnings)
            print(json.dumps({"stage": stage_id, "status": "blocked", "reason": exc.reason, "next_action": exc.next_action}, ensure_ascii=False, indent=2))
            return 2
        except Exception as exc:
            reason = "%s: %s" % (type(exc).__name__, exc)
            write_stage_result(project, stage_id, "failed", [], [], reason, "检查阶段日志和输入后重试当前阶段。")
            update_stage_state(project, state, stage_id, "failed", [], reason, "检查阶段日志和输入后重试当前阶段。")
            print(json.dumps({"stage": stage_id, "status": "failed", "reason": reason}, ensure_ascii=False, indent=2))
            return 1
    print(json.dumps({"project": str(project), "status": "passed", "through_stage": end}, ensure_ascii=False, indent=2))
    return 0


def status_project(project: Path) -> int:
    state = load_state(project)
    print(json.dumps(state, ensure_ascii=False, indent=2))
    return 0


def export_project(project: Path, output: Path) -> int:
    result = validate_project(project)
    if result["status"] != "PASS":
        raise SystemExit("项目结构未通过校验，不能导出: " + "; ".join(result["errors"]))
    consistency_errors = delivery_errors(project, require_complete_state=True)
    if consistency_errors:
        raise SystemExit("交付一致性未通过，不能导出: " + "; ".join(consistency_errors))
    output = output.resolve()
    if output.exists() and any(output.iterdir()):
        raise SystemExit("交付目录非空: %s" % output)
    output.mkdir(parents=True, exist_ok=True)
    export_items = [
        artifact_rel(project, "delivery_media_dir"),
        artifact_rel(project, "final_review"),
        "project.json",
        "pipeline_state.json",
        artifact_rel(project, "canon"),
    ]
    package_rel = artifact_rel(project, "delivery_package_dir")
    if package_rel != artifact_rel(project, "delivery_media_dir"):
        export_items.append(package_rel)
    for relative in dict.fromkeys(export_items):
        source = project / relative
        if source.is_dir():
            shutil.copytree(
                source,
                output / relative,
                ignore=lambda _directory, names: [name for name in names if is_excluded_image_name(name)],
            )
        elif source.is_file():
            target = output / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    files = [path for path in output.rglob("*") if path.is_file()]
    manifest = {"export_root": str(output), "files": [{"path": str(path.relative_to(output)), "sha256": sha256_file(path)} for path in files], "exported_at": utc_now()}
    write_json(output / "export-manifest.json", manifest)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="小说到短剧 18 阶段流水线")
    parser.add_argument("--config", help="Path to the commented JSONC configuration")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--novel", required=True)
    init.add_argument("--project", required=True)
    init.add_argument("--title", required=True)
    init.add_argument("--episode-count", type=int, help="目标集数，默认 1；逐章转译默认每章一集")
    init.add_argument("--adaptation-mode", choices=("compress", "one-to-one"), default="compress")
    init.add_argument("--layout", choices=("staged", "legacy"), default="staged",
                      help="目录布局：staged（默认，每阶段独立编号文件夹 01..18）或 legacy（旧版扁平布局）")
    init.add_argument("--target-seconds", type=int, default=90)
    init.add_argument("--aspect-ratio", default="9:16")
    init.add_argument("--width", type=int, default=768)
    init.add_argument("--height", type=int, default=1344)
    init.add_argument("--fps", type=int, default=24)
    init.add_argument("--language", default="zh-CN")
    init.add_argument("--overwrite", action="store_true")
    run = sub.add_parser("run")
    run.add_argument("--project", required=True)
    run.add_argument("--auto", action="store_true")
    run.add_argument("--from-stage", type=int)
    run.add_argument("--to-stage", type=int)
    run.add_argument("--episodes", help="阶段 7-18 仅制作的集号列表（逗号分隔，如 EP001）")
    run.add_argument("--force", action="store_true")
    status = sub.add_parser("status")
    status.add_argument("--project", required=True)
    validate = sub.add_parser("validate")
    validate.add_argument("--project", required=True)
    validate.add_argument("--strict", action="store_true")
    export = sub.add_parser("export")
    export.add_argument("--project", required=True)
    export.add_argument("--out", required=True)
    clean = sub.add_parser("clean-legacy", help="扫描并删除与当前合同不兼容的旧产物")
    clean.add_argument("--project", required=True)
    clean.add_argument("--apply", action="store_true", help="执行删除；未传时仅报告")
    audit = sub.add_parser("models-audit", help="扫描 233 模型仓（/home/models）并输出已有与缺失模型清单")
    audit.add_argument("--json", action="store_true", dest="as_json")
    audit.add_argument("--output", help="可选输出 JSON 报告路径")
    migrate = sub.add_parser("models-migrate", help="将 233 散落在 /home/models 之外的模型迁移归口并保留软链")
    migrate.add_argument("--apply", action="store_true", help="执行迁移；未传时仅预览计划")
    return parser


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if sys.version_info < MINIMUM_PYTHON:
        raise SystemExit("需要 Python %d.%d+" % MINIMUM_PYTHON)
    args = build_parser().parse_args()
    if args.config:
        os.environ["STORY2DRAMA_CONFIG"] = str(Path(args.config).resolve())
    if args.command == "init":
        return init_project(args)
    if args.command == "models-audit":
        import remote_models
        report = remote_models.audit_remote()
        if args.output:
            write_json(Path(args.output), report)
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.as_json else remote_models.format_audit_markdown(report))
        return 0
    if args.command == "models-migrate":
        import remote_models
        result = remote_models.migrate_remote(apply=bool(args.apply))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    project = Path(args.project).resolve()
    if args.command == "run":
        return run_pipeline(args)
    if args.command == "status":
        return status_project(project)
    if args.command == "validate":
        result = validate_project(project, args.strict)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] == "PASS" else 1
    if args.command == "export":
        return export_project(project, Path(args.out))
    if args.command == "clean-legacy":
        report = clean_legacy_artifacts(project, apply=bool(args.apply))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    raise SystemExit("未知命令")


if __name__ == "__main__":
    raise SystemExit(main())
