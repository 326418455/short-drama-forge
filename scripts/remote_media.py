"""Configured SSH adapters for 233 GPU media & audio workers; no credential enters remote jobs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import sys
import uuid
from pathlib import Path, PurePosixPath

from configuration import (load_configuration, postprocess_settings,
                           remote_models_config, remote_passwords, ssh_options)
from h3_contract import sha256_file
from pipeline_io import write_json


AUDIO_ACTIONS = {"voice_design", "indextts", "fish", "sfx"}
MEDIA_ACTIONS = {"wav2lip", "latentsync", "upscale", "asr", "face_review"}
ACTION_ALIASES = {
    "face-review": "face_review",
    "face_review": "face_review",
    "voice-design": "voice_design",
    "voice_design": "voice_design",
    "wav2lip": "wav2lip",
    "latentsync": "latentsync",
    "upscale": "upscale",
    "asr": "asr",
    "indextts": "indextts",
    "fish": "fish",
    "sfx": "sfx",
}


def _mkdirs(sftp, path: str):
    current = ""
    for part in PurePosixPath(path).parts[1:]:
        current += "/" + part
        try:
            sftp.stat(current)
        except OSError:
            sftp.mkdir(current)


def _normalize_voice_engine(engine: str) -> str:
    key = re.sub(r"[^a-z0-9]+", "", str(engine or "").lower())
    if key in {"qwen3tts", "qwen3ttsvoicedesign", "qwen3ttsvoice"}:
        return "Qwen3-TTS"
    return "VoxCPM2"


def _remote_python_for_audio(action: str, profile: dict, engine: str = "") -> str:
    if action == "voice_design":
        if _normalize_voice_engine(engine) == "Qwen3-TTS":
            return str(profile.get("qwen3tts_python") or "/home/shortdrama_studio/miniforge3/envs/qwen3tts/bin/python")
        return str(profile.get("voxcpm_python") or "/home/shortdrama_studio/miniforge3/envs/voxcpm/bin/python")
    if action == "indextts":
        return str(profile.get("indextts_python") or "/home/ai_studio/voice/repo/index-tts/.venv/bin/python")
    if action == "fish":
        return str(profile.get("fish_python") or "/home/ai_studio/voice/repo/fish-speech/.venv/bin/python")
    if action == "sfx":
        return str(profile.get("moss_python") or "/home/shortdrama_studio/miniforge3/envs/moss/bin/python")
    raise ValueError("unsupported audio action: " + action)


def _build_remote_command(action: str, profile: dict, remote_worker: str, job_json: str, engine: str = "") -> str:
    if action == "latentsync":
        # LatentSync keeps its own torch 2.9.1+cu128 environment; the worker
        # also measures lip quality there, so mediapipe/cv2 live in that env too.
        python = str(profile.get("latentsync_python")
                     or "/home/ai_studio/envs/latentsync/bin/python")
        exports = ("export HF_ENDPOINT=%s HF_HOME=%s; " % (
            shlex.quote(str(profile.get("hf_endpoint") or "https://hf-mirror.com")),
            shlex.quote(str(profile.get("hf_home") or "/home/models/caches/huggingface")),
        ))
        return exports + "%s %s %s" % (
            shlex.quote(python), shlex.quote(remote_worker), shlex.quote(job_json),
        )
    if action in MEDIA_ACTIONS:
        return "source %s && conda activate %s && python %s %s" % (
            shlex.quote(str(profile["conda_sh"])),
            shlex.quote(str(profile["conda_env"])),
            shlex.quote(remote_worker),
            shlex.quote(job_json),
        )
    py_bin = _remote_python_for_audio(action, profile, engine=engine)
    core = "%s %s %s" % (shlex.quote(py_bin), shlex.quote(remote_worker), shlex.quote(job_json))
    if bool(profile.get("manage_comfyui_vram", False)):
        return (
            "WAS_ACTIVE=0; if systemctl is-active --quiet comfyui 2>/dev/null; then "
            "WAS_ACTIVE=1; systemctl stop comfyui; fi; "
            "trap 'if [ \"$WAS_ACTIVE\" = \"1\" ]; then systemctl start comfyui; fi' EXIT; "
            + core
        )
    return core


def _upload_file(sftp, local_path: Path, remote_path: str) -> None:
    try:
        exists = sftp.stat(remote_path).st_size == local_path.stat().st_size
    except OSError:
        exists = False
    if not exists:
        temporary = remote_path + ".download-" + uuid.uuid4().hex
        sftp.put(str(local_path), temporary)
        sftp.posix_rename(temporary, remote_path)


def _run_external_fish_api(args) -> int:
    """Direct local HTTP call when STORY2DRAMA_FISH_API_BASE targets an external endpoint."""
    import urllib.request
    base = os.environ.get("STORY2DRAMA_FISH_API_BASE", "").strip().rstrip("/")
    api_key = os.environ.get("STORY2DRAMA_FISH_API_KEY", "").strip()
    url = base if base.endswith("/tts") else (base + "/v1/tts")
    payload = {"text": str(args.text or "").strip(), "format": "wav", "references": []}
    if args.ref and Path(args.ref).is_file():
        import base64
        payload["references"].append({
            "audio": base64.b64encode(Path(args.ref).read_bytes()).decode("ascii"),
            "text": str(args.ref_text or "").strip(),
        })
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=600) as resp:
        content = resp.read()
    if not content:
        raise RuntimeError("external Fish API returned empty audio")
    target = Path(args.output).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_name(target.name + ".download")
    staged.write_bytes(content)
    staged.replace(target)
    print("completed fish (external)", target.name)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=tuple(ACTION_ALIASES.keys()))
    parser.add_argument("--face")
    parser.add_argument("--audio")
    parser.add_argument("--video")
    parser.add_argument("--engine", default="")
    parser.add_argument("--description", default="")
    parser.add_argument("--text", default="")
    parser.add_argument("--ref", default="")
    parser.add_argument("--ref-text", dest="ref_text", default="")
    parser.add_argument("--emotion", default="")
    parser.add_argument("--prompt", default="")
    parser.add_argument("--duration", default="")
    parser.add_argument("--alpha", type=float, default=0.9)
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("--scale", type=float, default=0.0)
    parser.add_argument("--upscale-model", dest="upscale_model", default="")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", "--output", dest="output", required=True)
    args = parser.parse_args()
    action = ACTION_ALIASES[args.action]

    if action == "fish":
        external_base = os.environ.get("STORY2DRAMA_FISH_API_BASE", "").strip()
        if external_base and "127.0.0.1" not in external_base and "localhost" not in external_base:
            return _run_external_fish_api(args)

    import paramiko

    configuration = load_configuration()
    profile = dict(configuration.get("remote_media", {}))
    profile.setdefault("models_root", remote_models_config(configuration)["root"])
    base = str(profile.get("work_root") or "")
    if not base.startswith("/") or ".." in PurePosixPath(base).parts:
        raise ValueError("remote_media.work_root must be an absolute remote directory")

    worker_name = "remote_media_worker.py" if action in MEDIA_ACTIONS else "remote_audio_worker.py"
    worker = Path(__file__).with_name(worker_name)
    worker_sha = sha256_file(worker)

    inputs = {}
    if action in ("wav2lip", "latentsync"):
        inputs = {"face": Path(args.face).resolve(), "audio": Path(args.audio).resolve()}
    elif action == "upscale":
        inputs = {"video": Path(args.video).resolve()}
    elif action in ("asr", "face_review"):
        inputs = {"video": Path(args.video).resolve()}
    elif action == "indextts":
        if not args.ref or not Path(args.ref).is_file():
            raise ValueError("indextts requires an existing --ref wav file")
        inputs["ref"] = Path(args.ref).resolve()
        if args.emotion and Path(args.emotion).is_file():
            inputs["emotion"] = Path(args.emotion).resolve()
    elif action == "fish":
        if args.ref and Path(args.ref).is_file():
            inputs["ref"] = Path(args.ref).resolve()

    hashes = {key: sha256_file(path) for key, path in inputs.items()}
    job = {
        "action": action,
        "profile": profile,
        "settings": postprocess_settings() if action in MEDIA_ACTIONS else {},
        "inputs_sha256": hashes,
        "worker_sha256": worker_sha,
    }
    if action == "voice_design":
        job.update({
            "engine": _normalize_voice_engine(args.engine or "VoxCPM2"),
            "description": str(args.description or "").strip(),
            "text": str(args.text or "").strip(),
            "seed": int(args.seed),
        })
    elif action == "indextts":
        job.update({
            "text": str(args.text or "").strip(),
            "alpha": float(args.alpha),
            "speed": float(args.speed),
        })
    elif action == "fish":
        job.update({
            "text": str(args.text or "").strip(),
            "ref_text": str(args.ref_text or "").strip(),
        })
    elif action == "sfx":
        job.update({
            "prompt": str(args.prompt or "").strip(),
            "duration": float(args.duration) if str(args.duration or "").strip() else 10.0,
        })
    elif action == "upscale":
        job.update({
            "scale": float(args.scale or 0.0),
            "upscale_model": str(args.upscale_model or ""),
        })

    fingerprint = hashlib.sha256(json.dumps(job, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    directory = base.rstrip("/") + "/jobs/" + fingerprint
    options = ssh_options(timeout=20, auth_timeout=20, banner_timeout=20)
    if not options.get("hostname") or not options.get("username"):
        raise RuntimeError("remote host/username missing; configure ssh_233 in config.local.jsonc")
    passwords = remote_passwords(configuration)
    if not passwords:
        raise RuntimeError("remote password missing; configure ssh_233.password or STORY2DRAMA_REMOTE_PASSWORD")

    client = None
    for password in passwords:
        candidate = paramiko.SSHClient()
        candidate.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            candidate.connect(**dict(options, password=password))
            client = candidate
            break
        except paramiko.AuthenticationException:
            candidate.close()
    if client is None:
        raise RuntimeError("remote authentication failed; check ssh_233 configuration")

    try:
        sftp = client.open_sftp()
        try:
            _mkdirs(sftp, directory)
            prefix = "worker-" if action in MEDIA_ACTIONS else "audio-worker-"
            remote_worker = base.rstrip("/") + "/" + prefix + worker_sha[:16] + ".py"
            try:
                sftp.stat(remote_worker)
            except OSError:
                worker_staged = remote_worker + ".download-" + uuid.uuid4().hex
                sftp.put(str(worker), worker_staged)
                sftp.posix_rename(worker_staged, remote_worker)
            for key, path in inputs.items():
                remote = directory + "/" + key + (path.suffix.lower() or ".bin")
                _upload_file(sftp, path, remote)
                job[key] = remote
            if action in ("wav2lip", "latentsync", "upscale"):
                result = directory + "/result.mp4"
            elif action in ("asr", "face_review"):
                result = directory + "/result.json"
            else:
                result = directory + "/result.wav"
            job["output"] = result
            with sftp.file(directory + "/job.json", "w") as handle:
                handle.write(json.dumps(job, ensure_ascii=False))
            command = _build_remote_command(
                action, profile, remote_worker, directory + "/job.json",
                engine=str(job.get("engine") or ""),
            )
            _, stdout, stderr = client.exec_command(command, timeout=3600)
            message = stdout.read().decode("utf-8", "replace")
            errors = stderr.read().decode("utf-8", "replace")
            code = stdout.channel.recv_exit_status()
            target = Path(args.output).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            if action in ("wav2lip", "latentsync", "upscale"):
                sidecar = result.rsplit(".", 1)[0] + ".json"
                try:
                    with sftp.file(sidecar, "r") as handle:
                        write_json(target.with_suffix(".json"), json.loads(handle.read().decode("utf-8")))
                except OSError:
                    pass
            if code != 0:
                print((errors or message)[-1600:], file=sys.stderr)
                return code
            temporary = target.with_name(target.name + ".download")
            sftp.get(result, str(temporary))
            temporary.replace(target)
            print("completed", action, target.name)
            return 0
        finally:
            sftp.close()
    finally:
        client.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print("media adapter failed: " + type(exc).__name__ + ": " + str(exc), file=sys.stderr)
        raise SystemExit(2)
