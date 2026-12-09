"""Credential-free GPU audio worker for 233 (/home/models/voice engines).

Executed inside each engine's dedicated Python environment on 233:
- voice_design: VoxCPM2 (/home/models/voice/VoxCPM2) or Qwen3-TTS VoiceDesign
- indextts:     IndexTTS-2.5 (/home/models/voice/IndexTTS-2.5)
- fish:         FishAudio S2-Pro (local 127.0.0.1:8080 server or configured API)
- sfx:          MOSS-SoundEffect v2.0 (/home/models/voice/MOSS-SoundEffect-v2)
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path


DEFAULT_VOICE_SAMPLE_TEXT = "今天天气晴朗，微风拂过屋檐，我正准备把这件事从头到尾说清楚。"


def digest(path) -> str:
    value = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def save_json(path, value) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def resolve_voice_model_dir(profile: dict, subdir: str) -> str:
    """Resolve a voice/SFX model directory under /home/models/voice with legacy fallback."""
    candidates = []
    voice_root = str(profile.get("voice_models_root") or "").strip().rstrip("/")
    models_root = str(profile.get("models_root") or "/home/models").strip().rstrip("/")
    if voice_root:
        candidates.append(Path(voice_root) / subdir)
    candidates.append(Path(models_root) / "voice" / subdir)
    candidates.append(Path("/home/ai_studio/voice/models") / subdir)
    for candidate in candidates:
        if candidate.is_dir():
            return str(candidate)
    raise FileNotFoundError("model directory not found for %s (checked: %s)" % (
        subdir, ", ".join(str(item) for item in candidates)
    ))


def _normalize_voice_engine(engine: str) -> str:
    key = re.sub(r"[^a-z0-9]+", "", str(engine or "").lower())
    if key in {"qwen3tts", "qwen3ttsvoicedesign", "qwen3ttsvoice"}:
        return "Qwen3-TTS"
    return "VoxCPM2"


def run_voice_design(job: dict) -> int:
    import soundfile as sf
    import torch

    profile = job["profile"]
    engine = _normalize_voice_engine(job.get("engine") or "VoxCPM2")
    description = str(job.get("description") or "").strip()
    if not description:
        raise ValueError("voice_design requires a non-empty voice description")
    sample_text = str(job.get("text") or "").strip() or DEFAULT_VOICE_SAMPLE_TEXT
    output = Path(job["output"])
    output.parent.mkdir(parents=True, exist_ok=True)
    staged = output.with_name(output.name + ".tmp.wav")

    if engine == "Qwen3-TTS":
        from qwen_tts import Qwen3TTSModel
        model_dir = resolve_voice_model_dir(profile, "Qwen3TTS-VoiceDesign")
        model = Qwen3TTSModel.from_pretrained(
            model_dir, device_map="cuda:0", dtype=torch.bfloat16, attn_implementation="sdpa"
        )
        wavs, sr = model.generate_voice_design(text=sample_text, language="Chinese", instruct=description)
        sf.write(str(staged), wavs[0], sr)
    else:
        from voxcpm import VoxCPM
        model_dir = resolve_voice_model_dir(profile, "VoxCPM2")
        seed = int(job.get("seed", 42) or 42)
        torch.manual_seed(seed)
        model = VoxCPM.from_pretrained(model_dir, load_denoiser=False)
        wav = model.generate(text=f"({description}){sample_text}", cfg_value=2.0, inference_timesteps=10)
        sr = int(model.tts_model.sample_rate)
        sf.write(str(staged), wav, sr)

    staged.replace(output)
    save_json(output.with_suffix(".json"), {
        "status": "PASS",
        "action": "voice_design",
        "engine": engine,
        "model_dir": model_dir,
        "sample_rate": int(sr),
        "audio_sha256": digest(output),
        "worker_sha256": digest(__file__),
    })
    return 0


def run_indextts(job: dict) -> int:
    profile = job["profile"]
    model_dir = resolve_voice_model_dir(profile, "IndexTTS-2.5")
    repo_root = str(profile.get("voice_repo_root") or "/home/ai_studio/voice/repo").rstrip("/")
    index_repo = repo_root + "/index-tts"
    if index_repo not in sys.path:
        sys.path.insert(0, index_repo)

    ref_path = str(job.get("ref") or "").strip()
    if not ref_path or not Path(ref_path).is_file():
        raise ValueError("indextts requires a valid speaker reference wav (--ref)")
    text = str(job.get("text") or "").strip()
    if not text:
        raise ValueError("indextts requires non-empty dialogue text")

    kwargs = {}
    emotion_path = str(job.get("emotion") or "").strip()
    if emotion_path and Path(emotion_path).is_file():
        kwargs["emo_audio_prompt"] = emotion_path
        kwargs["emo_alpha"] = float(job.get("alpha", 0.9) or 0.9)

    output = Path(job["output"])
    output.parent.mkdir(parents=True, exist_ok=True)
    staged = output.with_name(output.name + ".tmp.wav")

    from indextts.infer_v2_5 import IndexTTS2
    tts = IndexTTS2(cfg_path=os.path.join(model_dir, "config.yaml"), model_dir=model_dir, use_bf16=True)
    speed = float(job.get("speed", 1.0) or 1.0)
    tts.infer(
        spk_audio_prompt=ref_path,
        text=text,
        lang=str(job.get("lang") or "ZH"),
        output_path=str(staged),
        duration_factor=1.0 / max(speed, 0.5),
        verbose=False,
        **kwargs,
    )
    if not staged.is_file() or staged.stat().st_size == 0:
        raise RuntimeError("IndexTTS-2.5 produced an empty wav")
    staged.replace(output)
    save_json(output.with_suffix(".json"), {
        "status": "PASS",
        "action": "indextts",
        "engine": "IndexTTS-2.5",
        "model_dir": model_dir,
        "ref_sha256": digest(ref_path),
        "emotion_sha256": digest(emotion_path) if emotion_path and Path(emotion_path).is_file() else None,
        "audio_sha256": digest(output),
        "worker_sha256": digest(__file__),
    })
    return 0


def _ensure_local_fish_server(profile: dict, url: str) -> None:
    health_url = url.rsplit("/v1/", 1)[0] + "/v1/health" if "/v1/" in url else "http://127.0.0.1:8080/v1/health"
    try:
        with urllib.request.urlopen(health_url, timeout=3) as response:
            if response.status == 200:
                return
    except OSError:
        pass
    start_script = str(profile.get("fish_start_script") or "/home/ai_studio/voice/bin/start_fish_server.sh")
    if not Path(start_script).is_file():
        raise RuntimeError("Fish S2-Pro server is not running and start script is missing: " + start_script)
    completed = subprocess.run(["bash", start_script], capture_output=True, text=True, timeout=360)
    if completed.returncode != 0:
        raise RuntimeError("failed to start Fish S2-Pro server: " + (completed.stderr or completed.stdout)[-800:])


def run_fish(job: dict) -> int:
    import ormsgpack
    import requests

    profile = job["profile"]
    text = str(job.get("text") or "").strip()
    if not text:
        raise ValueError("fish requires non-empty dialogue text")
    api_base = os.environ.get("STORY2DRAMA_FISH_API_BASE", "").strip().rstrip("/")
    api_key = os.environ.get("STORY2DRAMA_FISH_API_KEY", "").strip()
    if api_base:
        url = api_base if api_base.endswith("/tts") else (api_base + "/v1/tts")
    else:
        url = str(profile.get("fish_url") or "http://127.0.0.1:8080/v1/tts")
        _ensure_local_fish_server(profile, url)

    references = []
    ref_path = str(job.get("ref") or "").strip()
    if ref_path and Path(ref_path).is_file():
        references.append({
            "audio": Path(ref_path).read_bytes(),
            "text": str(job.get("ref_text") or "").strip(),
        })
    payload = {"text": text, "references": references, "format": "wav"}
    headers = {"Content-Type": "application/msgpack"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    response = requests.post(url, data=ormsgpack.packb(payload), headers=headers, timeout=600)
    if response.status_code != 200 or not response.content:
        raise RuntimeError("Fish S2-Pro HTTP %d: %s" % (response.status_code, response.text[:400]))

    output = Path(job["output"])
    output.parent.mkdir(parents=True, exist_ok=True)
    staged = output.with_name(output.name + ".tmp.wav")
    staged.write_bytes(response.content)
    staged.replace(output)
    save_json(output.with_suffix(".json"), {
        "status": "PASS",
        "action": "fish",
        "engine": "FishAudio S2-Pro",
        "ref_sha256": digest(ref_path) if ref_path and Path(ref_path).is_file() else None,
        "audio_sha256": digest(output),
        "worker_sha256": digest(__file__),
    })
    return 0


def run_sfx(job: dict) -> int:
    import soundfile as sf
    import torch
    from moss_soundeffect_v2 import MossSoundEffectPipeline

    profile = job["profile"]
    model_dir = resolve_voice_model_dir(profile, "MOSS-SoundEffect-v2")
    prompt = str(job.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("sfx requires a non-empty Chinese prompt")
    seconds = min(30.0, max(0.5, float(job.get("duration") or 10.0)))

    pipe = MossSoundEffectPipeline.from_pretrained(model_dir, torch_dtype=torch.bfloat16, device="cuda")
    audio = pipe(
        prompt=prompt,
        seconds=seconds,
        num_inference_steps=int(job.get("steps", 100) or 100),
        cfg_scale=float(job.get("cfg", 4.0) or 4.0),
    )
    arr = audio[0].detach().float().cpu().numpy()
    if arr.ndim == 2 and arr.shape[0] in (1, 2):
        arr = arr.T

    output = Path(job["output"])
    output.parent.mkdir(parents=True, exist_ok=True)
    staged = output.with_name(output.name + ".tmp.wav")
    sf.write(str(staged), arr, int(pipe.sample_rate))
    staged.replace(output)
    save_json(output.with_suffix(".json"), {
        "status": "PASS",
        "action": "sfx",
        "engine": "MOSS-SoundEffect v2.0",
        "model_dir": model_dir,
        "sample_rate": int(pipe.sample_rate),
        "duration": seconds,
        "audio_sha256": digest(output),
        "worker_sha256": digest(__file__),
    })
    return 0


def process_job(job: dict) -> int:
    for field, expected in job.get("inputs_sha256", {}).items():
        if digest(job[field]) != expected:
            raise ValueError("uploaded input changed: " + field)
    output = Path(job["output"])
    if output.is_file() and output.stat().st_size:
        sidecar = output.with_suffix(".json")
        cached = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.is_file() else {}
        if cached.get("status") == "PASS" \
                and cached.get("worker_sha256") == digest(__file__) \
                and cached.get("audio_sha256") == digest(output):
            print("reused verified audio job")
            return 0
    action = job["action"]
    if action == "voice_design":
        return run_voice_design(job)
    if action == "indextts":
        return run_indextts(job)
    if action == "fish":
        return run_fish(job)
    if action == "sfx":
        return run_sfx(job)
    raise ValueError("unsupported remote audio action: " + str(action))


def main() -> int:
    import fcntl
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    output = Path(job["output"])
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.with_name(".job.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return process_job(job)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(type(exc).__name__ + ": " + str(exc), file=sys.stderr)
        raise SystemExit(2)
