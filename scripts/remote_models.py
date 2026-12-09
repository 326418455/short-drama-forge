"""Inventory, gap analysis and /home/models management for the 233 GPU host."""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from configuration import load_configuration, remote_models_config, remote_passwords, ssh_options
from pipeline_io import write_json


@dataclass(frozen=True)
class ModelSpec:
    model_id: str
    name: str
    category: str
    tier: str  # "skill_required" | "skill_fallback" | "recommended_upgrade"
    stages: str
    target_subdir: str
    patterns: Tuple[str, ...] = ()
    ollama_tags: Tuple[str, ...] = ()
    min_bytes: int = 0
    license_note: str = "开源"
    notes: str = ""


# Complete registry of 233 models referenced by short-drama-forge plus
# high-value upgrades for RTX 5090 D (32GB VRAM).
SKILL_MODEL_REGISTRY: Tuple[ModelSpec, ...] = (
    # --- 1. LLM & VLM ---
    ModelSpec(
        "ollama_qwen3_32b", "Ollama qwen3:32b", "llm", "skill_fallback", "4–8, 11–12, 17",
        "ollama", patterns=(r"qwen3[-_]?32b.*\.gguf$",), ollama_tags=("qwen3:32b",),
        license_note="Apache 2.0", notes="233 文本最后回退模型（所有云端文本失败后启用）",
    ),
    ModelSpec(
        "qwen3_vl", "Qwen3-VL (4B/8B/32B)", "vlm", "skill_required", "1, 7, 11, 14–15, 17",
        "comfyui/text_encoders", patterns=(r"qwen3vl.*(4b|8b|32b).*\.safetensors$",),
        license_note="Apache 2.0", notes="H3 文本编码器及视觉质检底座",
    ),
    # --- 2. Image generation & consistency ---
    ModelSpec(
        "qwen_image_2_1", "Qwen-Image 2.1", "image", "skill_fallback", "9",
        "comfyui/diffusion_models", patterns=(r"qwen_image_2\.1.*\.safetensors$",),
        license_note="Apache 2.0", notes="233 图片回退第 1 优先（含 Turbo LoRA + VAE）",
    ),
    ModelSpec(
        "z_image_turbo", "Z-Image Turbo", "image", "skill_fallback", "9",
        "comfyui/diffusion_models", patterns=(r"z_image_turbo.*\.safetensors$",),
        license_note="Apache 2.0", notes="233 图片回退第 2 优先（极速抽卡）",
    ),
    ModelSpec(
        "flux_1_dev", "FLUX.1-dev", "image", "skill_fallback", "9",
        "comfyui/unet", patterns=(r"flux1[-_]?dev.*\.safetensors$",),
        license_note="非商用 / 需授权", notes="233 图片回退第 3 优先（需搭配 clip_l + t5xxl + ae）",
    ),
    ModelSpec(
        "flux_1_krea_dev", "FLUX.1-Krea-dev", "image", "recommended_upgrade", "9",
        "comfyui/unet", patterns=(r"flux1[-_]?krea.*\.safetensors$",),
        license_note="非商用 / 需授权", notes="去塑料脸电影级真人摄影质感补强",
    ),
    ModelSpec(
        "flux_1_kontext_dev", "FLUX.1 Kontext [dev]", "image", "recommended_upgrade", "9",
        "comfyui/diffusion_models", patterns=(r"flux1[-_]?(?:dev[-_]?)?kontext.*\.safetensors$",),
        license_note="非商用 / 需授权", notes="跨镜头角色服装与场景光线一致性编辑",
    ),
    ModelSpec(
        "qwen_image_edit", "Qwen-Image-Edit", "image", "recommended_upgrade", "9",
        "comfyui/diffusion_models", patterns=(r"qwen[-_]?image[-_]?edit.*\.safetensors$",),
        license_note="Apache 2.0", notes="中文指令多视角/换装/双人同框编辑",
    ),
    ModelSpec(
        "pulid_or_uno", "PuLID-FLUX / UNO", "image", "recommended_upgrade", "9",
        "comfyui/model_patches", patterns=(r"(pulid|uno)[-_]?flux.*\.(safetensors|bin|pt)$",),
        license_note="依赖 FLUX.1-dev 授权", notes="单人锁脸 ID 与多人同框不串脸",
    ),
    # --- 3. Video generation ---
    ModelSpec(
        "minimax_h3_fl2va", "MiniMax H3 FL2VA", "video", "skill_required", "14",
        "comfyui/diffusion_models", patterns=(r"minimax_h3_fl2va.*\.safetensors$",),
        license_note="需授权", notes="H3 首尾帧 / 单首帧主力视频模型",
    ),
    ModelSpec(
        "minimax_h3_ref2va", "MiniMax H3 Ref2VA", "video", "skill_required", "14",
        "comfyui/diffusion_models", patterns=(r"minimax_h3_ref2va.*\.safetensors$",),
        license_note="需授权", notes="H3 多参考图角色一致性主力视频模型",
    ),
    ModelSpec(
        "minimax_h3_components", "H3 VAE & Turbo LoRA", "video", "skill_required", "14",
        "comfyui/vae", patterns=(r"minimax_h3_(video|audio|sol)_vae.*\.safetensors$",),
        license_note="需授权", notes="H3 视频/音频 VAE、Turbo LoRA 与 ClipProj",
    ),
    ModelSpec(
        "wan22_i2v_14b", "Wan 2.2 I2V 14B", "video", "skill_fallback", "14",
        "comfyui/diffusion_models", patterns=(r"wan2\.2_i2v.*14b.*\.safetensors$",),
        license_note="Apache 2.0", notes="视频回退主力（含 high/low noise 与 LightX2V 4 步 LoRA）",
    ),
    ModelSpec(
        "wan22_s2v_14b", "Wan 2.2 S2V 14B", "video", "skill_fallback", "14, 16",
        "comfyui/diffusion_models", patterns=(r"wan2\.2_s2v.*14b.*\.safetensors$",),
        license_note="Apache 2.0", notes="音频驱动半身/近景电影表演模型",
    ),
    ModelSpec(
        "wan21_vace_14b", "Wan 2.1 VACE / FLF2V 14B", "video", "recommended_upgrade", "14",
        "comfyui/diffusion_models", patterns=(r"wan2\.1.*(vace|flf2v).*\.safetensors$",),
        license_note="Apache 2.0", notes="多参考局部重绘与精准首尾帧控制",
    ),
    ModelSpec(
        "ltx_2", "LTX-2 (FP8/NVFP4)", "video", "recommended_upgrade", "10, 14",
        "comfyui/diffusion_models", patterns=(r"ltx[-_]?2.*\.(safetensors|gguf)$",),
        license_note="社区商业阈值授权", notes="5090 D 极速音画一体动态分镜预演",
    ),
    # --- 4. Audio: Voice Design / TTS / SFX / Music ---
    ModelSpec(
        "voxcpm2", "VoxCPM2", "voice_design", "skill_required", "11",
        "voice/VoxCPM2", patterns=(r"voxcpm2/.*\.(safetensors|pth)$",),
        license_note="Apache 2.0", notes="角色基准干声建库主引擎（48kHz）",
    ),
    ModelSpec(
        "qwen3_tts_voicedesign", "Qwen3-TTS VoiceDesign", "voice_design", "skill_fallback", "11",
        "voice/Qwen3TTS-VoiceDesign", patterns=(r"qwen3tts[-_]?voicedesign/.*\.safetensors$",),
        license_note="Apache 2.0", notes="角色基准干声建库回退引擎",
    ),
    ModelSpec(
        "indextts_2_5", "IndexTTS-2.5", "tts", "skill_required", "11, 16",
        "voice/IndexTTS-2.5", patterns=(r"indextts[-_]?2\.5/(gpt|codec|s2mel)\.pth$",),
        license_note="Bilibili 模型许可 / 商用需确认", notes="逐句常规对白与情绪参考主配音",
    ),
    ModelSpec(
        "fishaudio_s2_pro", "FishAudio S2-Pro", "tts", "skill_required", "11, 16",
        "voice/Fish-S2-Pro", patterns=(r"(fish[-_]?s2[-_]?pro|fishaudios2/s2-pro)/codec\.pth$",),
        license_note="Research License（非商用 / 商用需授权）", notes="含 [laugh]/[whisper]/[sigh] 的句内表演爆发",
    ),
    ModelSpec(
        "moss_soundeffect_v2", "MOSS-SoundEffect v2.0", "sfx", "skill_required", "16",
        "voice/MOSS-SoundEffect-v2", patterns=(r"moss[-_]?soundeffect[-_]?v2/.*\.(safetensors|pth)$",),
        license_note="Apache 2.0", notes="中文提示词 48kHz 拟音/环境声主引擎（≤30s）",
    ),
    ModelSpec(
        "mmaudio_v2", "MMAudio v2", "sfx", "skill_fallback", "16",
        "comfyui/mmaudio", patterns=(r"mmaudio_large_44k_v2.*\.safetensors$",),
        license_note="MIT", notes="视频画面直出拟音回退 1",
    ),
    ModelSpec(
        "hunyuanvideo_foley", "HunyuanVideo-Foley", "sfx", "skill_fallback", "16",
        "comfyui/foley", patterns=(r"hunyuanvideo_foley\.safetensors$",),
        license_note="腾讯混元社区协议", notes="视频画面直出拟音回退 2",
    ),
    ModelSpec(
        "ace_step_1_5", "ACE-Step 1.5", "music", "skill_required", "16",
        "comfyui/checkpoints", patterns=(r"ace_?step_?v?1\.5.*\.safetensors$",),
        license_note="Apache 2.0", notes="整集情绪配乐（BGM）主力模型",
    ),
    # --- 5. ASR, Lip-Sync, Face, Upscale, Frame Interpolation ---
    ModelSpec(
        "whisper_large_v3", "Whisper large-v3 (+ small)", "asr", "skill_required", "14–17",
        "whisper", patterns=(r"whisper/large-v3\.pt$",),
        license_note="MIT", notes="样片、逐句口型与成片中文 ASR 验收",
    ),
    ModelSpec(
        "wav2lip_gan", "Wav2Lip (wav2lip_gan.pth)", "lipsync", "skill_required", "16",
        "lipsync/wav2lip", patterns=(r"wav2lip_gan\.pth$",),
        license_note="研究/开源协议", notes="整帧单脸口型回贴主模型",
    ),
    ModelSpec(
        "face_landmarker", "MediaPipe face_landmarker.task", "face", "skill_required", "15–16",
        "face", patterns=(r"face_landmarker\.task$",),
        license_note="Apache 2.0", notes="逐帧人脸数量、嘴部可见度与唇缘轮廓测量",
    ),
    ModelSpec(
        "gfpgan_v1_4", "GFPGANv1.4.pth", "face", "skill_required", "16",
        "face", patterns=(r"gfpganv1\.4\.pth$",),
        license_note="Apache 2.0", notes="Wav2Lip 口型局部细节恢复",
    ),
    ModelSpec(
        "upscale_4x_ultrasharp", "4x-UltraSharp.pth", "upscale", "skill_fallback", "9, 16",
        "comfyui/upscale_models", patterns=(r"4x-ultrasharp\.pth$",),
        license_note="社区开源", notes="资产图与画面 4 倍超分",
    ),
    ModelSpec(
        "vfi_rife", "RIFE / FILM / GMFSS 补帧权重", "upscale", "skill_fallback", "16",
        "comfyui/frame_interpolation",
        patterns=(r"(rife|film|gmfss|ifrnet).*\.(pth|pt|pkl|onnx|safetensors)$",),
        license_note="MIT / Apache 2.0", notes="ComfyUI-Frame-Interpolation 插件已有，但缺实际权重文件",
    ),
    ModelSpec(
        "latentsync_or_musetalk", "LatentSync 1.6 / MuseTalk 1.5", "lipsync", "recommended_upgrade", "16",
        "lipsync/latentsync",
        patterns=(r"(latentsync|musetalk).*(unet|diffusion_pytorch_model|pytorch_model).*\.(pt|pth|bin|safetensors)$",),
        license_note="Apache 2.0 / MIT", notes="高清口型替换 96×96 Wav2Lip（仓库目录已建但缺权重）",
    ),
    ModelSpec(
        "multitalk", "MultiTalk / InfiniteTalk", "lipsync", "recommended_upgrade", "14, 16",
        "comfyui/diffusion_models",
        patterns=(r"(multitalk|infinitetalk).*\.(safetensors|pt|pth)$",),
        min_bytes=100 * 1024 * 1024,
        license_note="Apache 2.0", notes="双人/多人交替长对话口型（目前仅含 2MB encoded_silence 占位）",
    ),
    ModelSpec(
        "seedvr2_7b", "SeedVR2-7B 视频超分", "upscale", "recommended_upgrade", "16",
        "upscale/seedvr2", patterns=(r"seedvr2.*\.(safetensors|pt|pth)$",),
        license_note="Apache 2.0", notes="一步扩散视频超分，720P 升 1080P/4K 还原纹理",
    ),
    ModelSpec(
        "codeformer", "CodeFormer 人脸修复", "face", "recommended_upgrade", "16",
        "face", patterns=(r"codeformer.*\.pth$",),
        license_note="S-Lab License（非商用 / 商用需授权）", notes="比 GFPGAN 更保真的人脸修复",
    ),
)


def _human_size(num_bytes: int) -> str:
    value = float(max(0, int(num_bytes)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.2f} {unit}" if unit in ("GB", "TB") else f"{value:.0f} {unit}"
        value /= 1024.0
    return f"{num_bytes} B"


def _match_spec(spec: ModelSpec, files: Sequence[Dict[str, Any]], ollama_models: Sequence[str]) -> List[Dict[str, Any]]:
    hits: List[Dict[str, Any]] = []
    if spec.ollama_tags:
        lower_tags = {item.lower() for item in ollama_models}
        for tag in spec.ollama_tags:
            if tag.lower() in lower_tags:
                hits.append({"path": "ollama://" + tag, "size": 0, "in_models_root": True, "on_root_fs": False})
    compiled = [re.compile(pat, re.IGNORECASE) for pat in spec.patterns]
    for entry in files:
        path = str(entry.get("path") or "")
        size = int(entry.get("size") or 0)
        if spec.min_bytes and size < spec.min_bytes:
            continue
        normalized = path.replace("\\", "/")
        if any(regex.search(normalized) for regex in compiled):
            hits.append(entry)
    return hits


def detect_duplicate_files(files: Sequence[Dict[str, Any]], min_bytes: int = 100 * 1024 * 1024) -> List[Dict[str, Any]]:
    """Group large identical-name & identical-size model files across different paths."""
    by_key: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
    for entry in files:
        size = int(entry.get("size") or 0)
        if size < min_bytes:
            continue
        name = Path(str(entry.get("path") or "")).name.lower()
        if not name:
            continue
        by_key.setdefault((name, size), []).append(entry)
    groups = []
    for (name, size), items in sorted(by_key.items(), key=lambda pair: -pair[0][1]):
        unique_paths = sorted({str(item.get("path")) for item in items})
        if len(unique_paths) >= 2:
            groups.append({
                "filename": name,
                "size_bytes": size,
                "size_human": _human_size(size),
                "reclaimable_bytes": size * (len(unique_paths) - 1),
                "reclaimable_human": _human_size(size * (len(unique_paths) - 1)),
                "paths": unique_paths,
            })
    return groups


def evaluate_inventory(scan_data: Dict[str, Any], models_root: str = "/home/models") -> Dict[str, Any]:
    """Compare a 233 scan against SKILL_MODEL_REGISTRY and compute gaps & migration status."""
    root_prefix = models_root.rstrip("/") + "/"
    raw_files = scan_data.get("files") or []
    files: List[Dict[str, Any]] = []
    for item in raw_files:
        path = str(item.get("path") or "")
        if not path:
            continue
        size = int(item.get("size") or 0)
        in_root = path.startswith(root_prefix)
        on_root_fs = not path.startswith("/home/")
        files.append({"path": path, "size": size, "in_models_root": in_root, "on_root_fs": on_root_fs})

    ollama_models = [str(item) for item in (scan_data.get("ollama_models") or [])]

    installed: List[Dict[str, Any]] = []
    missing_skill: List[Dict[str, Any]] = []
    missing_upgrades: List[Dict[str, Any]] = []
    outside_models_root: List[Dict[str, Any]] = []

    for spec in SKILL_MODEL_REGISTRY:
        hits = _match_spec(spec, files, ollama_models)
        record = {
            "id": spec.model_id,
            "name": spec.name,
            "category": spec.category,
            "tier": spec.tier,
            "stages": spec.stages,
            "target_dir": root_prefix + spec.target_subdir,
            "license": spec.license_note,
            "notes": spec.notes,
        }
        if hits:
            total_bytes = sum(int(hit.get("size") or 0) for hit in hits)
            all_in_root = all(bool(hit.get("in_models_root")) for hit in hits)
            record.update({
                "status": "INSTALLED",
                "matched_count": len(hits),
                "total_bytes": total_bytes,
                "total_human": _human_size(total_bytes) if total_bytes else "ollama",
                "in_models_root": all_in_root,
                "paths": [hit["path"] for hit in hits],
            })
            installed.append(record)
            for hit in hits:
                if not hit.get("in_models_root"):
                    outside_models_root.append({
                        "model_id": spec.model_id,
                        "name": spec.name,
                        "path": hit["path"],
                        "size_bytes": hit["size"],
                        "size_human": _human_size(hit["size"]),
                        "suggested_target": root_prefix + spec.target_subdir,
                        "on_root_fs": bool(hit.get("on_root_fs")),
                    })
        else:
            record["status"] = "MISSING"
            if spec.tier in ("skill_required", "skill_fallback"):
                missing_skill.append(record)
            else:
                missing_upgrades.append(record)

    duplicates = detect_duplicate_files(files)
    reclaimable = sum(group["reclaimable_bytes"] for group in duplicates)

    return {
        "models_root": models_root.rstrip("/"),
        "host": scan_data.get("host", ""),
        "gpu": scan_data.get("gpu", ""),
        "disk": scan_data.get("disk", {}),
        "services": scan_data.get("services", {}),
        "ollama_models": ollama_models,
        "summary": {
            "installed_count": len(installed),
            "missing_skill_count": len(missing_skill),
            "missing_upgrade_count": len(missing_upgrades),
            "outside_models_root_count": len(outside_models_root),
            "duplicate_groups": len(duplicates),
            "duplicate_reclaimable_human": _human_size(reclaimable),
        },
        "installed": installed,
        "missing_for_skill": missing_skill,
        "missing_recommended_upgrades": missing_upgrades,
        "outside_models_root": outside_models_root,
        "duplicates": duplicates,
    }


def _ssh_connect(configuration: Optional[Dict[str, Any]] = None):
    import paramiko
    config = configuration if configuration is not None else load_configuration()
    options = ssh_options(timeout=20, auth_timeout=20, banner_timeout=20)
    if not options.get("hostname") or not options.get("username"):
        raise RuntimeError("remote host/username missing; configure ssh_233 in config.local.jsonc")
    passwords = remote_passwords(config)
    if not passwords:
        raise RuntimeError("remote password missing; configure ssh_233.password or STORY2DRAMA_REMOTE_PASSWORD")
    for password in passwords:
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(**dict(options, password=password))
            return client, options["hostname"]
        except paramiko.AuthenticationException:
            client.close()
    raise RuntimeError("remote SSH authentication failed; check ssh_233 configuration")


_REMOTE_SCAN_SCRIPT = r"""
import json, os, subprocess, sys
from pathlib import Path

roots = json.loads(sys.argv[1])
exts = {".safetensors", ".gguf", ".pth", ".pt", ".onnx", ".task", ".bin", ".ckpt"}
seen = set()
files = []

for root_str in roots:
    root = Path(root_str)
    if not root.exists():
        continue
    # Do not recurse into symlinked legacy directories that point inside /home/models
    if root.is_symlink():
        continue
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        # Prune virtualenv / conda / git / node_modules / cache internals
        dirnames[:] = [
            d for d in dirnames
            if d not in {".git", "node_modules", "__pycache__", "pkgs", "miniforge3", "miniconda3", "envs", ".venv", "site-packages"}
            and not os.path.islink(os.path.join(dirpath, d))
        ]
        for fname in filenames:
            full = os.path.join(dirpath, fname)
            if os.path.islink(full):
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext not in exts:
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            if st.st_size < 1024 * 1024 and ext != ".task":
                continue
            key = (st.st_dev, st.st_ino, full)
            if key in seen:
                continue
            seen.add(key)
            files.append({"path": full, "size": st.st_size})

def run_out(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        return r.stdout.strip()
    except Exception:
        return ""

ollama_raw = run_out(["ollama", "list"])
ollama_models = []
for line in ollama_raw.splitlines()[1:]:
    parts = line.split()
    if parts:
        ollama_models.append(parts[0])

gpu = run_out(["nvidia-smi", "--query-gpu=name,memory.used,memory.total", "--format=csv,noheader"])
df_out = run_out(["df", "-B1", "/", "/home"])
disk = {}
for line in df_out.splitlines()[1:]:
    parts = line.split()
    if len(parts) >= 6:
        disk[parts[5]] = {"total_bytes": int(parts[1]), "used_bytes": int(parts[2]), "avail_bytes": int(parts[3])}

services = {}
for svc in ("comfyui", "ollama"):
    services[svc] = run_out(["systemctl", "is-active", svc]) or "unknown"

print(json.dumps({
    "files": sorted(files, key=lambda item: item["path"]),
    "ollama_models": ollama_models,
    "gpu": gpu,
    "disk": disk,
    "services": services,
}, ensure_ascii=False))
"""


def scan_remote(configuration: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Run a read-only model & service inventory scan on 233 over SSH."""
    config = configuration if configuration is not None else load_configuration()
    rm_cfg = remote_models_config(config)
    roots = list(dict.fromkeys([rm_cfg["root"]] + rm_cfg["scan_roots"]))
    client, host = _ssh_connect(config)
    try:
        encoded = base64.b64encode(_REMOTE_SCAN_SCRIPT.encode("utf-8")).decode("ascii")
        roots_b64 = base64.b64encode(json.dumps(roots, ensure_ascii=False).encode("utf-8")).decode("ascii")
        cmd = (
            "python3 -c \"import base64,sys; "
            "code=base64.b64decode('%s').decode('utf-8'); "
            "sys.argv=['scan', base64.b64decode('%s').decode('utf-8')]; "
            "exec(compile(code, '<scan>', 'exec'))\"" % (encoded, roots_b64)
        )
        _, stdout, stderr = client.exec_command(cmd, timeout=90)
        out = stdout.read().decode("utf-8", "replace").strip()
        err = stderr.read().decode("utf-8", "replace").strip()
        code = stdout.channel.recv_exit_status()
        if code != 0 or not out:
            raise RuntimeError("remote model scan failed: " + (err or out)[-800:])
        data = json.loads(out)
        data["host"] = host
        return data
    finally:
        client.close()


def audit_remote(configuration: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    config = configuration if configuration is not None else load_configuration()
    rm_cfg = remote_models_config(config)
    scan_data = scan_remote(config)
    return evaluate_inventory(scan_data, models_root=rm_cfg["root"])


def format_audit_markdown(report: Dict[str, Any]) -> str:
    """Format an audit report into a concise Chinese Markdown summary."""
    summary = report.get("summary", {})
    lines = [
        f"# 233 模型仓审计报告（`{report.get('models_root')}`）",
        "",
        f"- 主机：`{report.get('host', '')}` | GPU：`{report.get('gpu', 'unknown')}`",
        f"- 服务：`{json.dumps(report.get('services', {}), ensure_ascii=False)}` | Ollama：`{', '.join(report.get('ollama_models') or []) or '无'}`",
        f"- 统计：已安装 **{summary.get('installed_count', 0)}** 项｜Skill 缺失 **{summary.get('missing_skill_count', 0)}** 项｜推荐补强缺失 **{summary.get('missing_upgrade_count', 0)}** 项｜重复可回收 **{summary.get('duplicate_reclaimable_human', '0 B')}**",
        "",
        "## 1. 已有模型",
        "| 模型 | 类别 | 级别 | 体积 | 已在 `/home/models` |",
        "|---|---|---|---|---|",
    ]
    for item in report.get("installed", []):
        flag = "是" if item.get("in_models_root") else "否（需迁移）"
        lines.append(f"| {item['name']} | {item['category']} | {item['tier']} | {item.get('total_human', '-')} | {flag} |")
    lines += [
        "",
        "## 2. Skill 声明但 233 缺失的模型",
    ]
    if not report.get("missing_for_skill"):
        lines.append("- 无（Skill 必需与回退模型已全部就位）")
    else:
        for item in report["missing_for_skill"]:
            lines.append(f"- **{item['name']}**（`{item['tier']}`，阶段 {item['stages']}，目标 `{item['target_dir']}`）：{item['notes']}")
    lines += [
        "",
        "## 3. 综合最优推荐补强（尚未安装）",
    ]
    for item in report.get("missing_recommended_upgrades", []):
        lines.append(f"- **{item['name']}**（`{item['license']}`，目标 `{item['target_dir']}`）：{item['notes']}")
    if report.get("outside_models_root"):
        lines += ["", "## 4. 仍在 `/home/models` 之外的模型文件"]
        for item in report["outside_models_root"]:
            lines.append(f"- `{item['path']}` ({item['size_human']}) -> `{item['suggested_target']}`")
    if report.get("duplicates"):
        lines += ["", "## 5. 检测到的大体积重复副本（未自动删除）"]
        for group in report["duplicates"][:10]:
            joined = " / ".join(f"`{p}`" for p in group["paths"])
            lines.append(f"- 单份 {group['size_human']}（可省 {group['reclaimable_human']}）：{joined}")
    return "\n".join(lines) + "\n"


def plan_migrations(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Build deterministic file-move suggestions for any models still outside models_root."""
    actions: List[Dict[str, Any]] = []
    seen = set()
    for item in report.get("outside_models_root", []):
        src = str(item.get("path") or "")
        if not src or src in seen or src.startswith("ollama://"):
            continue
        seen.add(src)
        target_dir = str(item.get("suggested_target") or "").rstrip("/")
        filename = Path(src).name
        actions.append({
            "source": src,
            "target": target_dir + "/" + filename,
            "size_bytes": int(item.get("size_bytes") or 0),
            "size_human": item.get("size_human", ""),
            "on_root_fs": bool(item.get("on_root_fs")),
            "create_symlink": True,
        })
    return actions


def migrate_remote(apply: bool = False, configuration: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Preview (default) or move remaining outside models into /home/models with symlinks."""
    config = configuration if configuration is not None else load_configuration()
    report = audit_remote(config)
    actions = plan_migrations(report)
    if not apply or not actions:
        return {"applied": False, "models_root": report["models_root"], "planned_count": len(actions), "actions": actions}

    client, _ = _ssh_connect(config)
    results = []
    try:
        for action in actions:
            src, dst = action["source"], action["target"]
            script = (
                "set -e; "
                "if [ -L %(src)s ] || [ ! -e %(src)s ]; then echo SKIP; exit 0; fi; "
                "if [ -e %(dst)s ]; then echo EXISTS; exit 0; fi; "
                "mkdir -p $(dirname %(dst)s); mv %(src)s %(dst)s; ln -s %(dst)s %(src)s; echo MOVED"
            ) % {"src": json.dumps(src), "dst": json.dumps(dst)}
            _, stdout, stderr = client.exec_command(script, timeout=600)
            out = stdout.read().decode("utf-8", "replace").strip()
            err = stderr.read().decode("utf-8", "replace").strip()
            code = stdout.channel.recv_exit_status()
            results.append({"source": src, "target": dst, "status": out or ("ERROR:" + err), "returncode": code})
    finally:
        client.close()
    return {"applied": True, "models_root": report["models_root"], "results": results}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_audit = sub.add_parser("audit", help="扫描 233 模型目录并对比 skill 所需模型缺口")
    p_audit.add_argument("--json", action="store_true", dest="as_json")
    p_audit.add_argument("--output", help="可选输出 JSON 文件路径")
    p_mig = sub.add_parser("migrate", help="预览或迁移仍在 /home/models 之外的模型并留软链")
    p_mig.add_argument("--apply", action="store_true", help="真正执行移动；默认仅 dry-run 预览")
    args = parser.parse_args(argv)

    if args.command == "audit":
        report = audit_remote()
        if args.output:
            write_json(Path(args.output), report)
        if args.as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(format_audit_markdown(report))
        return 0
    if args.command == "migrate":
        result = migrate_remote(apply=bool(args.apply))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
