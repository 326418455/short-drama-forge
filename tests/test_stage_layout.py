"""Verify each pipeline stage isolates its outputs in its own numbered directory."""

import base64
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import novel_to_drama as pipeline
from audio_timeline import aligned_voice
from configuration import load_configuration
from h3_contract import compile_h3_smoke, compile_h3_specs
from lipsync_processing import input_fingerprint
from pipeline_io import read_json, write_json
from stage_layout import (ARTIFACT_MAP, STAGE_DIRS, artifact_path, artifact_rel,
                          is_staged_layout, stage_result_path)


class StageLayoutTests(unittest.TestCase):
    def test_every_artifact_key_lives_under_its_numbered_stage_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            write_json(project / "project.json", {"layout_version": "2.0"})
            self.assertTrue(is_staged_layout(project))
            for key, (stage_id, staged_tpl, _) in ARTIFACT_MAP.items():
                expected_prefix = STAGE_DIRS[stage_id]
                self.assertTrue(
                    staged_tpl == expected_prefix or staged_tpl.startswith(expected_prefix + "/"),
                    f"{key} staged path {staged_tpl!r} must live inside {expected_prefix}/",
                )
            for stage_id in range(1, 19):
                self.assertEqual(
                    stage_result_path(project, stage_id).relative_to(project).as_posix(),
                    f"{STAGE_DIRS[stage_id]}/stage-result.json",
                )

    def test_init_creates_all_18_numbered_stage_folders_and_runs_stages_1_to_3(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            root = Path(folder)
            novel = root / "novel.txt"
            novel.write_text("第一回 开篇\n书生入城。\n第二回 转折\n夜半敲门。", encoding="utf-8")
            project = root / "drama"
            args = pipeline.build_parser().parse_args([
                "init", "--novel", str(novel), "--project", str(project), "--title", "测试剧",
            ])
            pipeline.init_project(args)

            for stage_id, folder_name in STAGE_DIRS.items():
                self.assertTrue((project / folder_name).is_dir(), f"missing stage {stage_id} dir {folder_name}")
            self.assertFalse((project / "runtime").exists())
            self.assertFalse((project / "episodes").exists())
            self.assertFalse((project / "delivery").exists())
            self.assertTrue((project / "03-init/source/novel.txt").is_file())
            self.assertTrue((project / "03-init/source-index.json").is_file())
            self.assertTrue((project / "03-init/chapters/ch-001.json").is_file())

            with mock.patch.object(pipeline, "discover_runtime", return_value={"ok": True}):
                out1 = pipeline.stage_run(project, 1)
            self.assertEqual(out1, ["01-environment/environment.json"])
            self.assertTrue((project / "01-environment/environment.json").is_file())

            out2 = pipeline.stage_run(project, 2)
            self.assertEqual(out2, ["02-toolchain/toolchain.json"])
            self.assertTrue((project / "02-toolchain/toolchain.json").is_file())

            out3 = pipeline.stage_run(project, 3)
            self.assertIn("03-init/source-index.json", out3)

            pipeline.write_stage_result(project, 1, "passed", out1, [])
            self.assertTrue((project / "01-environment/stage-result.json").is_file())
            self.assertFalse((project / "stage-01-result.json").exists())

    def test_staged_image_h3_compile_qa_and_delivery_keep_stages_isolated(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            root = Path(folder)
            novel = root / "novel.txt"
            novel.write_text("第一回\n甲对乙说：你终于来了。", encoding="utf-8")
            project = root / "drama"
            args = pipeline.build_parser().parse_args([
                "init", "--novel", str(novel), "--project", str(project), "--title", "分阶段测试",
            ])
            pipeline.init_project(args)

            # Stage 07 & 08 inputs
            write_json(project / "07-visual-setup/canon.json", {
                "look": "Naturalistic period drama.",
                "characters": {"CHR-001": {"name": "甲", "identity": "中年书生", "voice": "男中音"}},
                "props": {},
            })
            (project / "08-asset-prompts/assets.jsonl").write_text(
                json.dumps({"asset_id": "CHR-001", "image_id": "CHR-001-face",
                            "kind": "character", "prompt": "portrait"}) + "\n",
                encoding="utf-8",
            )
            # Stage 09 image generation -> 09-asset-images/
            fake_cfg = {
                "image_routes": [{
                    "provider": "chatgpt-primary",
                    "generation_url": "https://img.test/v1/images/generations",
                    "bearer": "key", "api_key": "",
                    "models": [{"id": "gpt-image-2.6-sunburst", "quality": "max"}],
                }],
                "remote_image_model": "Qwen-Image 2.1", "remote_host": "host",
                "remote_user": "root", "remote_image_command": "",
            }
            with mock.patch.object(pipeline, "provider_config", return_value=fake_cfg), \
                    mock.patch.object(pipeline, "asset_qa_errors", return_value=[]), \
                    mock.patch.object(pipeline, "http_json",
                                      return_value={"data": [{"b64_json": base64.b64encode(b"png").decode()}]}):
                outputs9 = pipeline.stage_images(project)
            self.assertTrue(all(item.startswith("09-asset-images/") for item in outputs9))
            self.assertTrue((project / "09-asset-images/images/CHR-001-face.png").is_file())

            # Stage 11 & 12 -> H3 compile inside 12-video-prompts/ and smoke inside 14-generation/smoke/
            write_json(project / "11-storyboard/EP001/show.json", {
                "episode_id": "EP001",
                "shots": [{
                    "shot_id": "s01", "scene_id": "EP001-SC001", "duration": 4,
                    "shot_size": "近景", "camera_move": "固定", "primary_action": "甲开口",
                    "characters": ["CHR-001"], "props": [],
                    "dialogue": [{"speaker": "甲", "text": "你终于来了。"}],
                    "sound": {"environment": ["室内"]}, "route": "ref2va",
                    "acceptance": ["smoke_candidate"], "ref_images": ["CHR-001-face"],
                }],
            })
            (project / "12-video-prompts/EP001").mkdir(parents=True, exist_ok=True)
            (project / "12-video-prompts/EP001/s01.txt").write_text("甲说：「你终于来了。」", encoding="utf-8")
            write_json(project / "12-video-prompts/index.json", [
                {"episode_id": "EP001", "shot_id": "s01", "route": "ref2va", "prompt": "甲说：「你终于来了。」"}
            ])
            compiled = compile_h3_specs(project)
            self.assertTrue(all(item.startswith("12-video-prompts/") for item in compiled))
            spec = read_json(project / "12-video-prompts/h3-EP001.show.json")
            self.assertEqual(spec["canon"], "h3-EP001.canon.json")
            self.assertEqual(spec["shots"][0]["prompt"], "EP001/s01.txt")
            self.assertEqual(spec["shots"][0]["ref_images"], ["../09-asset-images/images/CHR-001-face.png"])
            self.assertEqual(spec["deliverable"]["delivery_dir"], "../14-generation/h3-preview/EP001")

            smoke_rel = compile_h3_smoke(project, "EP001", "s01", 4.0)
            self.assertEqual(smoke_rel, "14-generation/smoke/h3-smoke.show.json")
            smoke_spec = read_json(project / smoke_rel)
            self.assertEqual(smoke_spec["canon"], "h3-smoke.canon.json")
            self.assertEqual(smoke_spec["shots"][0]["prompt"], "../../12-video-prompts/EP001/s01.txt")
            self.assertEqual(smoke_spec["shots"][0]["ref_images"], ["../../09-asset-images/images/CHR-001-face.png"])
            smoke_canon = read_json(project / "14-generation/smoke/h3-smoke.canon.json")
            self.assertEqual(smoke_canon["characters"]["CHR-001"]["ref_images"],
                             ["../../09-asset-images/images/CHR-001-face.png"])
            self.assertTrue((project / "14-generation/smoke/refs.sha256").is_file())

            # Stage 16 output + Stage 17 review + Stage 18 delivery & export
            final_video = project / "16-postprocess/delivery/final.mp4"
            final_video.parent.mkdir(parents=True, exist_ok=True)
            final_video.write_bytes(b"final-video")
            (project / "16-postprocess/delivery/title.png").write_bytes(b"excluded")
            write_json(project / "17-review/final-review.json", {
                "status": "PASS", "video_sha256": pipeline.sha256_file(final_video),
            })
            state = read_json(project / "pipeline_state.json")
            state["current_stage"] = 18
            for item in state["stages"]:
                item["status"] = "passed"
            write_json(project / "pipeline_state.json", state)

            outputs18 = pipeline.stage_run(project, 18)
            self.assertEqual(outputs18, ["18-delivery/manifest.json", "18-delivery/checksums.sha256"])
            self.assertTrue((project / "18-delivery/manifest.json").is_file())
            self.assertFalse((project / "16-postprocess/delivery/manifest.json").exists())

            export_dir = root / "exported"
            with mock.patch.object(pipeline, "validate_project", return_value={"status": "PASS", "errors": []}):
                pipeline.export_project(project, export_dir)
            self.assertTrue((export_dir / "16-postprocess/delivery/final.mp4").is_file())
            self.assertFalse((export_dir / "16-postprocess/delivery/title.png").exists())
            self.assertTrue((export_dir / "18-delivery/manifest.json").is_file())
            self.assertTrue((export_dir / "17-review/final-review.json").is_file())

    def test_staged_h3_specs_and_smoke_pass_native_h3_validator(self):
        root = Path(__file__).resolve().parents[2]
        from h3_locator import find_h3_script
        validator = find_h3_script("h3_show_validate.py")
        if not validator or not validator.is_file():
            self.skipTest("h3lite validator is not installed beside the skill")
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            project = Path(folder) / "drama"
            novel = Path(folder) / "novel.txt"
            novel.write_text("第一回\n甲对乙说：你终于来了。", encoding="utf-8")
            args = pipeline.build_parser().parse_args([
                "init", "--novel", str(novel), "--project", str(project), "--title", "校验剧",
            ])
            pipeline.init_project(args)
            write_json(project / "07-visual-setup/canon.json", {
                "look": "Naturalistic period drama.",
                "characters": {"CHR-001": {"name": "甲", "identity": "中年书生", "voice": "自然普通话"}},
                "props": {},
            })
            img = project / "09-asset-images/images/CHR-001-face.png"
            img.parent.mkdir(parents=True, exist_ok=True)
            img.write_bytes(b"fake-png")
            write_json(project / "09-asset-images/manifest.json", {
                "assets": [{"asset_id": "CHR-001", "image_id": "CHR-001-face", "kind": "character",
                            "path": "09-asset-images/images/CHR-001-face.png",
                            "sha256": pipeline.sha256_file(img)}],
            })
            prompt_file = project / "12-video-prompts/EP001/s01.txt"
            prompt_file.parent.mkdir(parents=True, exist_ok=True)
            prompt_text = (
                "integrated_multimodal_description: <Picture 1> 是中年书生。\n"
                "overall_soundscape: 室内安静。\n"
                "non_diegetic_music: none.\n"
                "甲说：「你终于来了。」\n"
            )
            prompt_file.write_text(prompt_text, encoding="utf-8")
            write_json(project / "12-video-prompts/index.json", [
                {"episode_id": "EP001", "shot_id": "s01", "route": "ref2va", "prompt": prompt_text}
            ])
            write_json(project / "11-storyboard/EP001/show.json", {
                "episode_id": "EP001",
                "shots": [{
                    "shot_id": "s01", "scene_id": "EP001-SC001", "duration": 4,
                    "shot_size": "近景", "camera_move": "固定", "primary_action": "甲开口",
                    "characters": ["CHR-001"], "props": [],
                    "dialogue": [{"speaker": "甲", "text": "你终于来了。"}],
                    "sound": {"environment": ["室内"]}, "route": "ref2va",
                    "acceptance": ["smoke_candidate"], "ref_images": ["CHR-001-face"],
                }],
            })
            compile_h3_specs(project)
            smoke_rel = compile_h3_smoke(project, "EP001", "s01", 4.0)
            for spec_path in (project / "12-video-prompts/h3-EP001.show.json", project / smoke_rel):
                completed = subprocess.run(
                    [sys.executable, str(validator), "--spec", str(spec_path),
                     "--strict", "--check-sha", "--json"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                )
                self.assertEqual(completed.returncode, 0, f"{spec_path}: {completed.stdout}\n{completed.stderr}")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
    def test_staged_stage16_writes_all_postprocess_outputs_only_inside_16_postprocess(self):
        ffmpeg = shutil.which("ffmpeg")
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            root = Path(folder)
            novel = root / "novel.txt"
            novel.write_text("第一回\n甲说：你好，世界。", encoding="utf-8")
            project = root / "drama"
            args = pipeline.build_parser().parse_args([
                "init", "--novel", str(novel), "--project", str(project), "--title", "后期隔离测试",
            ])
            pipeline.init_project(args)
            video = project / "14-generation/videos/EP001/s01.mp4"
            video.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run([
                ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=24:d=2.000",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=2.000",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(video),
            ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            tts = project / "11-storyboard/tts/EP001/L01.wav"
            tts.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run([
                ffmpeg, "-y", "-f", "lavfi", "-i", "sine=frequency=880:duration=1.000",
                "-ar", "48000", "-ac", "2", str(tts),
            ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            shot = {
                "shot_id": "s01", "scene_id": "EP001-SC001", "duration": 2.0,
                "characters": ["CHR-001"], "props": [],
                "dialogue": [{"line_id": "L01", "speaker": "甲", "text": "你好，世界。",
                              "tts": {"engine": "IndexTTS-2.5", "duration": 1.0,
                                      "path": "11-storyboard/tts/EP001/L01.wav"}}],
            }
            write_json(project / "11-storyboard/EP001/show.json", {"episode_id": "EP001", "shots": [shot]})
            write_json(project / "14-generation/smoke/receipt.json", {"audio_policy": "native"})
            write_json(project / "15-qa/shots/EP001-s01.json", {
                "episode_id": "EP001", "shot_id": "s01", "status": "PASS",
                "path": "14-generation/videos/EP001/s01.mp4",
            })
            stub = root / "stub_asr.py"
            stub.write_text(
                "import json, pathlib, sys\n"
                "out = pathlib.Path(sys.argv[2])\n"
                "out.parent.mkdir(parents=True, exist_ok=True)\n"
                "out.write_text(json.dumps({'text': '你好，世界。'}, ensure_ascii=False), encoding='utf-8')\n",
                encoding="utf-8",
            )
            cfg = root / "cfg.jsonc"
            write_json(cfg, {"postprocess": {"mouth_only_blend": False}, "remote_media": {"model_revision": ""}})
            env = {
                "STORY2DRAMA_CONFIG": str(cfg),
                "STORY2DRAMA_ASR_COMMAND": '"%s" "%s" "{video}" "{output}"' % (sys.executable, stub.as_posix()),
                "STORY2DRAMA_WAV2LIP_COMMAND": "",
                "STORY2DRAMA_FACE_REVIEW_COMMAND": "",
            }
            lip = project / "16-postprocess/lipsync/EP001/s01.mp4"
            lip.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(video, lip)
            with mock.patch.dict(os.environ, env, clear=False):
                settings = load_configuration()["postprocess"]
                audio = aligned_voice(pipeline, project, shot, video, 2.0, 0.2)
                write_json(lip.with_suffix(".json"), {
                    "fingerprint": input_fingerprint(pipeline, video, audio, 24, settings, ""),
                    "source_sha256": pipeline.sha256_file(video),
                    "audio_sha256": pipeline.sha256_file(audio),
                    "video_sha256": pipeline.sha256_file(lip),
                    "face_review": {"shot_id": "s01", "method": "wav2lip_full_frame",
                                    "face_count_min": 1, "face_count_max": 1,
                                    "mouth_visibility": 0.99, "tempo": 1.0,
                                    "identity": "PASS", "artifacts": [], "status": "PASS"},
                })
                outputs = pipeline.stage_run(project, 16)
            self.assertTrue(all(item.startswith("16-postprocess/") for item in outputs))
            self.assertTrue((project / "16-postprocess/delivery/final.mp4").is_file())
            self.assertTrue((project / "16-postprocess/delivery/final.srt").is_file())
            self.assertTrue((project / "16-postprocess/delivery/episodes/EP001.mp4").is_file())
            self.assertTrue((project / "16-postprocess/delivery/subtitles/EP001.srt").is_file())
            self.assertTrue((project / "16-postprocess/evidence/final-evidence.json").is_file())
            self.assertTrue((project / "16-postprocess/lipsync-qa/EP001/s01.json").is_file())
            self.assertFalse((project / "delivery").exists())
            self.assertFalse((project / "qa").exists())
            self.assertFalse((project / "production").exists())


if __name__ == "__main__":
    unittest.main()
