"""Offline tests for /home/models registry, gap audit, face review and audio adapter."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import configuration
import novel_to_drama as pipeline
import remote_audio_worker
import remote_media
import remote_media_worker
import remote_models
from stages import stage_02_toolchain


class RemoteModelsRegistryTest(unittest.TestCase):
    def test_registry_ids_are_unique_and_tiers_are_valid(self):
        ids = [spec.model_id for spec in remote_models.SKILL_MODEL_REGISTRY]
        self.assertEqual(len(ids), len(set(ids)))
        allowed = {"skill_required", "skill_fallback", "recommended_upgrade"}
        for spec in remote_models.SKILL_MODEL_REGISTRY:
            self.assertIn(spec.tier, allowed)
            self.assertFalse(spec.target_subdir.startswith("/"))

    def test_evaluate_inventory_classifies_installed_missing_outside_and_duplicates(self):
        scan = {
            "host": "192.0.2.20",
            "gpu": "RTX 5090 D, 1000 MiB, 32607 MiB",
            "services": {"comfyui": "active", "ollama": "active"},
            "ollama_models": ["qwen3:32b"],
            "files": [
                {"path": "/home/models/comfyui/diffusion_models/minimax_h3_fl2va_pruned_fp8_scaled.safetensors", "size": 20_000_000_000},
                {"path": "/home/models/comfyui/diffusion_models/minimax_h3_ref2va_pruned_fp8_scaled.safetensors", "size": 20_000_000_000},
                {"path": "/home/models/comfyui/vae/minimax_h3_video_vae_fp16.safetensors", "size": 5_000_000_000},
                {"path": "/home/models/comfyui/text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", "size": 15_000_000_000},
                {"path": "/home/models/comfyui/unet/flux1-dev.safetensors", "size": 23_800_000_000},
                {"path": "/home/models/comfyui/diffusion_models/z_image_turbo_bf16.safetensors", "size": 12_309_866_400},
                {"path": "/home/node/camoufox/ComfyUI/models/diffusion_models/z_image_turbo_bf16.safetensors", "size": 12_309_866_400},
                {"path": "/home/models/voice/VoxCPM2/model.safetensors", "size": 4_580_000_000},
                {"path": "/home/models/voice/IndexTTS-2.5/gpt.pth", "size": 3_259_000_000},
                {"path": "/home/models/whisper/large-v3.pt", "size": 3_087_000_000},
                {"path": "/root/shortdrama-postprocess/models/face_landmarker.task", "size": 3_758_596},
                {"path": "/home/shortdrama_studio/ComfyUI/custom_nodes/ComfyUI-WanVideoWrapper/multitalk/encoded_silence.safetensors", "size": 2_000_000},
            ],
        }
        report = remote_models.evaluate_inventory(scan, models_root="/home/models")
        installed_ids = {item["id"] for item in report["installed"]}
        missing_skill_ids = {item["id"] for item in report["missing_for_skill"]}
        missing_upgrade_ids = {item["id"] for item in report["missing_recommended_upgrades"]}

        self.assertIn("ollama_qwen3_32b", installed_ids)
        self.assertIn("minimax_h3_fl2va", installed_ids)
        self.assertIn("flux_1_dev", installed_ids)
        self.assertIn("voxcpm2", installed_ids)
        self.assertIn("face_landmarker", installed_ids)
        # 2MB encoded_silence placeholder must not count as MultiTalk weights
        self.assertNotIn("multitalk", installed_ids)
        self.assertIn("multitalk", missing_upgrade_ids)

        # RIFE / wav2lip / MOSS were absent in this synthetic scan
        self.assertIn("vfi_rife", missing_skill_ids)
        self.assertIn("wav2lip_gan", missing_skill_ids)
        self.assertIn("moss_soundeffect_v2", missing_skill_ids)
        self.assertIn("flux_1_krea_dev", missing_upgrade_ids)
        self.assertIn("latentsync_or_musetalk", missing_upgrade_ids)

        # Outside /home/models detection & migration plan
        outside_paths = {item["path"] for item in report["outside_models_root"]}
        self.assertIn("/root/shortdrama-postprocess/models/face_landmarker.task", outside_paths)
        self.assertIn("/home/node/camoufox/ComfyUI/models/diffusion_models/z_image_turbo_bf16.safetensors", outside_paths)
        plan = remote_models.plan_migrations(report)
        self.assertTrue(any(act["target"] == "/home/models/face/face_landmarker.task" for act in plan))

        # Duplicate detection catches same-name copies (z_image_turbo) without flagging distinct H3 fl2va/ref2va
        dup_names = {g["filename"] for g in report["duplicates"]}
        self.assertIn("z_image_turbo_bf16.safetensors", dup_names)
        self.assertNotIn("minimax_h3_fl2va_pruned_fp8_scaled.safetensors", dup_names)
        md = remote_models.format_audit_markdown(report)
        self.assertIn("233 模型仓审计报告", md)
        self.assertIn("RIFE", md)


class RemoteMediaAndConfigTest(unittest.TestCase):
    def test_remote_models_config_defaults_and_env_override(self):
        cfg = configuration.load_configuration(Path(__file__).resolve().parents[1] / "config.example.jsonc")
        info = configuration.remote_models_config(cfg)
        self.assertEqual(info["root"], "/home/models")
        self.assertEqual(info["layout"]["comfyui"], "/home/models/comfyui")
        self.assertEqual(info["layout"]["voice"], "/home/models/voice")
        self.assertEqual(info["layout"]["whisper"], "/home/models/whisper")
        with mock.patch.dict(os.environ, {"STORY2DRAMA_REMOTE_MODELS_ROOT": "/data/models"}):
            overridden = configuration.remote_models_config(cfg)
        self.assertEqual(overridden["root"], "/data/models")
        self.assertEqual(overridden["layout"]["face"], "/data/models/face")

    def test_new_command_keys_resolve_music_and_remote_image(self):
        with mock.patch.dict(os.environ, {
            "STORY2DRAMA_MUSIC_COMMAND": '"{python}" "{skill_root}/scripts/remote_media.py" sfx',
            "STORY2DRAMA_REMOTE_IMAGE_COMMAND": "echo img",
        }):
            self.assertIn("scripts/remote_media.py", configuration.command_template("STORY2DRAMA_MUSIC_COMMAND"))
            self.assertEqual(configuration.command_template("STORY2DRAMA_REMOTE_IMAGE_COMMAND"), "echo img")

    def test_resolve_model_path_falls_back_between_configured_and_models_root(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "face" / "face_landmarker.task"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"task")
            profile = {
                "models_root": str(root),
                "face_landmarker": str(root / "nonexistent/face_landmarker.task"),
            }
            resolved = remote_media_worker.resolve_model_path(
                profile, "face_landmarker", "face/face_landmarker.task"
            )
            self.assertEqual(Path(resolved), target)

    def test_summarize_face_review_enforces_single_face_and_mouth_visibility(self):
        ok = remote_media_worker.summarize_face_review([1] * 20, [True] * 19 + [False])
        self.assertEqual(ok["status"], "PASS")
        self.assertEqual(ok["identity"], "PASS")
        self.assertEqual(ok["face_count_min"], 1)
        self.assertEqual(ok["face_count_max"], 1)
        self.assertEqual(ok["mouth_visibility"], 0.95)
        self.assertEqual(ok["artifacts"], [])

        multi = remote_media_worker.summarize_face_review([1, 2, 1], [True, False, True])
        self.assertEqual(multi["status"], "FAIL")
        self.assertEqual(multi["identity"], "FAIL")
        self.assertEqual(multi["face_count_max"], 2)
        self.assertTrue(any("multi_face" in item for item in multi["artifacts"]))

        missing = remote_media_worker.summarize_face_review([1, 0, 1], [True, False, True])
        self.assertEqual(missing["status"], "FAIL")
        self.assertEqual(missing["face_count_min"], 0)
        self.assertTrue(any("no_face" in item for item in missing["artifacts"]))

        occluded = remote_media_worker.summarize_face_review([1] * 10, [True] * 8 + [False] * 2)
        self.assertEqual(occluded["status"], "FAIL")
        self.assertEqual(occluded["mouth_visibility"], 0.8)
        self.assertTrue(any("mouth_visibility" in item for item in occluded["artifacts"]))

    def test_audio_worker_resolves_models_under_voice_models_root(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            vox = root / "voice" / "VoxCPM2"
            vox.mkdir(parents=True)
            resolved = remote_audio_worker.resolve_voice_model_dir(
                {"models_root": str(root), "voice_models_root": str(root / "voice")},
                "VoxCPM2",
            )
            self.assertEqual(Path(resolved), vox)

    def test_remote_media_command_builder_routes_engines_and_vram_guard(self):
        profile = {
            "conda_sh": "/opt/conda.sh",
            "conda_env": "comfyui",
            "voxcpm_python": "/env/voxcpm/bin/python",
            "qwen3tts_python": "/env/qwen3tts/bin/python",
            "indextts_python": "/env/index/bin/python",
            "fish_python": "/env/fish/bin/python",
            "moss_python": "/env/moss/bin/python",
            "manage_comfyui_vram": False,
        }
        cmd_face = remote_media._build_remote_command("face_review", profile, "/w.py", "/j.json")
        self.assertIn("conda activate comfyui", cmd_face)
        cmd_vox = remote_media._build_remote_command("voice_design", profile, "/a.py", "/j.json", engine="VoxCPM2")
        self.assertIn("/env/voxcpm/bin/python", cmd_vox)
        self.assertNotIn("systemctl stop comfyui", cmd_vox)
        cmd_qwen = remote_media._build_remote_command("voice_design", profile, "/a.py", "/j.json", engine="Qwen3-TTS")
        self.assertIn("/env/qwen3tts/bin/python", cmd_qwen)
        profile_guard = dict(profile, manage_comfyui_vram=True)
        cmd_sfx = remote_media._build_remote_command("sfx", profile_guard, "/a.py", "/j.json")
        self.assertIn("/env/moss/bin/python", cmd_sfx)
        self.assertIn("systemctl stop comfyui", cmd_sfx)
        self.assertIn("systemctl start comfyui", cmd_sfx)

    def test_stage_02_toolchain_publishes_remote_models_and_extended_commands(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            example = Path(__file__).resolve().parents[1] / "config.example.jsonc"
            with mock.patch.dict(os.environ, {"STORY2DRAMA_CONFIG": str(example)}):
                outputs = stage_02_toolchain.run(pipeline, project)
            self.assertEqual(outputs, ["runtime/toolchain.json"])
            data = json.loads((project / outputs[0]).read_text(encoding="utf-8"))
            self.assertEqual(data["remote_models"]["root"], "/home/models")
            self.assertEqual(data["video"]["models_root"], "/home/models")
            self.assertIn("Wan 2.2 I2V 14B", data["video"]["fallback"])
            self.assertIn("music", data["audio"]["commands"])
            self.assertIn("face_review", data["audio"]["commands"])


if __name__ == "__main__":
    unittest.main()
