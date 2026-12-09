"""Remote SSH adapter that runs /opt/h3lite/h3_showrunner.py on the 233 GPU host."""

from __future__ import annotations

import json
import shlex
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

from configuration import load_configuration, remote_passwords, ssh_options
from pipeline_io import read_json, write_json
from stage_layout import artifact_path, is_staged_layout

DEFAULT_REMOTE_H3LITE = "/opt/h3lite"
DEFAULT_REMOTE_COMFYUI = "/home/shortdrama_studio/ComfyUI"


def _mkdirs(sftp, path: str) -> None:
    current = ""
    for part in PurePosixPath(path).parts[1:]:
        current += "/" + part
        try:
            sftp.stat(current)
        except OSError:
            sftp.mkdir(current)


def _upload_file(sftp, local_path: Path, remote_path: str) -> None:
    _mkdirs(sftp, str(PurePosixPath(remote_path).parent))
    local_stat = local_path.stat()
    if local_stat.st_size > 262144:
        try:
            remote_stat = sftp.stat(remote_path)
            if remote_stat.st_size == local_stat.st_size and int(remote_stat.st_mtime) >= int(local_stat.st_mtime):
                return
        except OSError:
            pass
    staged = remote_path + ".upload-" + uuid.uuid4().hex[:8]
    sftp.put(str(local_path), staged)
    sftp.posix_rename(staged, remote_path)


def _upload_tree(sftp, project: Path, local_dir: Path, remote_root: str) -> None:
    if not local_dir.is_dir():
        return
    for path in sorted(local_dir.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or ".work" in path.parts:
            continue
        rel = path.relative_to(project).as_posix()
        _upload_file(sftp, path, remote_root.rstrip("/") + "/" + rel)


def _video_entries(value: Any) -> List[Dict[str, str]]:
    entries: List[Dict[str, str]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            raw = node.get("path") or node.get("filename") or node.get("file")
            if isinstance(raw, str) and raw.lower().endswith((".mp4", ".webm", ".mov")):
                entries.append({"path": raw, "filename": raw, "subfolder": str(node.get("subfolder", "")),
                                "type": str(node.get("type", ""))})
            for item in node.values():
                walk(item)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(value)
    return entries


def remote_h3_configured() -> bool:
    options = ssh_options()
    return bool(options.get("hostname") and options.get("username") and remote_passwords())


def _replace_with_retry(source: Path, target: Path, attempts: int = 20, delay: float = 3.0) -> None:
    """Replace a downloaded video even while a scanner briefly holds the target open.

    Antivirus and the Windows indexer sometimes keep a freshly written mp4 open
    for a few seconds; ``Path.replace`` then fails with WinError 5.  Retry, then
    fall back to writing through the existing handle.
    """
    import time

    last_error: Optional[Exception] = None
    for attempt in range(attempts):
        try:
            source.replace(target)
            return
        except PermissionError as exc:
            last_error = exc
            if attempt == attempts - 1:
                break
            time.sleep(delay)
    try:
        with source.open("rb") as reader, target.open("r+b") as writer:
            writer.seek(0)
            while True:
                chunk = reader.read(1024 * 1024)
                if not chunk:
                    break
                writer.write(chunk)
            writer.truncate()
            writer.flush()
        source.unlink()
        return
    except OSError:
        if last_error is not None:
            raise last_error
        raise


def run_remote_showrunner(
    project: Path,
    spec_path: Path,
    manifest_path: Path,
    run_root: Path,
    *,
    smoke: bool = False,
    episode_id: str = "",
    resume: bool = False,
    timeout: int = 3600,
) -> Tuple[int, str, str]:
    """Sync inputs to 233, run /opt/h3lite h3_showrunner.py, and fetch manifest + mp4 outputs."""
    import paramiko

    config = load_configuration()
    profile = config.get("remote_media", {}) if isinstance(config.get("remote_media"), dict) else {}
    work_root = str(profile.get("work_root") or "/root/shortdrama-postprocess").rstrip("/")
    conda_sh = str(profile.get("conda_sh") or "/home/shortdrama_studio/miniforge3/etc/profile.d/conda.sh")
    conda_env = str(profile.get("conda_env") or "comfyui")
    remote_h3lite = str(profile.get("h3lite_root") or DEFAULT_REMOTE_H3LITE).rstrip("/")
    remote_comfyui = str(profile.get("comfyui_root") or DEFAULT_REMOTE_COMFYUI).rstrip("/")
    remote_output = remote_comfyui + "/output"
    comfy_url = str(profile.get("comfyui_url") or "http://127.0.0.1:8188")

    project = project.resolve()
    project_meta = read_json(project / "project.json", {})
    proj_slug = str(project_meta.get("project_id") or project.name)
    remote_project = f"{work_root}/h3-projects/{proj_slug}"

    options = ssh_options(timeout=20, auth_timeout=20, banner_timeout=20)
    passwords = remote_passwords(config)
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
        return 127, "", "remote SSH authentication failed for H3 showrunner"
    transport = client.get_transport()
    if transport is not None:
        transport.set_keepalive(30)

    try:
        sftp = client.open_sftp()
        try:
            _mkdirs(sftp, remote_project)
            if (project / "project.json").is_file():
                _upload_file(sftp, project / "project.json", remote_project + "/project.json")
            if is_staged_layout(project):
                for folder in ("09-asset-images", "10-previs", "11-storyboard/audio", "12-video-prompts", "14-generation/smoke"):
                    _upload_tree(sftp, project, project / folder, remote_project)
            else:
                for folder in ("assets/generated", "prompts", "production/smoke"):
                    _upload_tree(sftp, project, project / folder, remote_project)
                for root_file in list(project.glob("h3-*.json")) + [project / "refs.sha256"]:
                    if root_file.is_file():
                        _upload_file(sftp, root_file, remote_project + "/" + root_file.name)

            spec_rel = spec_path.resolve().relative_to(project).as_posix()
            manifest_rel = manifest_path.resolve().relative_to(project).as_posix()
            run_root_rel = run_root.resolve().relative_to(project).as_posix()
            remote_spec = remote_project + "/" + spec_rel
            remote_manifest = remote_project + "/" + manifest_rel
            remote_run_root = remote_project + "/" + run_root_rel
            _mkdirs(sftp, str(PurePosixPath(remote_manifest).parent))
            _mkdirs(sftp, remote_run_root)

            if manifest_path.is_file() and resume:
                _upload_file(sftp, manifest_path, remote_manifest)

            runner = f"{remote_h3lite}/qoder-plugin/skills/h3-generate/scripts/h3_showrunner.py"
            remote_spec_dir = str(PurePosixPath(remote_spec).parent)
            argv = [
                "python", runner,
                "--spec", remote_spec,
                "--project-root", remote_spec_dir,
                "--manifest", remote_manifest,
                "--run-root", remote_run_root,
                "--comfyui", remote_comfyui,
                "--output-dir", remote_output,
                "--base-url", comfy_url,
                "--strict", "--check-sha", "--json",
                "--timeout", str(int(timeout)),
            ]
            if resume:
                argv.append("--resume")
            cmd = "source %s && conda activate %s && %s" % (
                shlex.quote(conda_sh), shlex.quote(conda_env),
                " ".join(shlex.quote(part) for part in argv),
            )
            _, stdout, stderr = client.exec_command(cmd, timeout=max(timeout + 300, 7200))
            out_text = stdout.read().decode("utf-8", "replace")
            err_text = stderr.read().decode("utf-8", "replace")
            code = stdout.channel.recv_exit_status()

            # Fetch updated show_manifest and any generated mp4 outputs back to local project.
            try:
                with sftp.file(remote_manifest, "r") as handle:
                    manifest = json.loads(handle.read().decode("utf-8"))
            except OSError:
                manifest = {}

            if isinstance(manifest, dict) and isinstance(manifest.get("shots"), dict):
                for shot_id, entry in manifest["shots"].items():
                    if not isinstance(entry, dict):
                        continue
                    for cand in _video_entries(entry.get("outputs") or entry):
                        sub = cand.get("subfolder", "").strip("/")
                        raw_path = cand.get("path") or cand["filename"]
                        if raw_path.startswith("/"):
                            remote_video = raw_path
                        else:
                            remote_video = f"{remote_output}/{sub}/{raw_path}" if sub else f"{remote_output}/{raw_path}"
                        try:
                            sftp.stat(remote_video)
                        except OSError:
                            continue
                        if smoke:
                            local_video = artifact_path(project, "smoke_dir") / (str(shot_id) + ".mp4")
                        else:
                            ep = episode_id or "EP001"
                            local_video = artifact_path(project, "video_shot", ep=ep, shot_id=str(shot_id))
                        local_video.parent.mkdir(parents=True, exist_ok=True)
                        tmp_dl = local_video.with_name(local_video.name + ".download")
                        sftp.get(remote_video, str(tmp_dl))
                        _replace_with_retry(tmp_dl, local_video)
                        local_rel = local_video.relative_to(project).as_posix()
                        entry["local_path"] = local_rel
                        entry["file"] = local_rel
                        break
                manifest_path.parent.mkdir(parents=True, exist_ok=True)
                write_json(manifest_path, manifest)
            return code, out_text, err_text
        finally:
            sftp.close()
    finally:
        client.close()
