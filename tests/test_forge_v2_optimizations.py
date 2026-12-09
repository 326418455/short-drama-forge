"""End-to-end tests for Short-Drama Forge V2 optimizations.

Covers every capability absorbed from h3lite-main, manju-laoli, huobao-drama,
drama-skills, and Toonflow using real ffmpeg/h3_runtime tools where present.
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import character_stylings
import cost_preview
import director_rules
import forge_cli
import grid_and_motion_qa
import h3_contract
import jianying_export
import prompt_static_check
import screen_overlays
import script_lint
import studio_dashboard
import video_breakdown
import voice_f0_audit
import whitemodel_runner
from configuration import tool_path
from pipeline_io import read_json, write_json
from stage_layout import artifact_path


def _ffmpeg_bin() -> str | None:
    cfg = tool_path("FFMPEG_BIN")
    if cfg and Path(cfg).is_file():
        return cfg
    return shutil.which("ffmpeg")


def _ffprobe_bin() -> str | None:
    cfg = tool_path("FFPROBE_BIN")
    if cfg and Path(cfg).is_file():
        return cfg
    return shutil.which("ffprobe")


def _make_sine_wav(path: Path, freq_hz: float, duration: float = 1.0, sr: int = 16000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(sr * duration)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        for i in range(n):
            val = int(14000 * math.sin(2.0 * math.pi * freq_hz * i / sr))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return path


def _make_test_mp4(path: Path, ffmpeg: str, duration: float = 2.0, color: str = "blue", size: str = "384x256", fps: int = 24) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            ffmpeg, "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}:r={fps}:d={duration}",
            "-f", "lavfi", "-i", f"sine=frequency=220:duration={duration}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(path),
        ],
        check=True, capture_output=True, text=True, timeout=60,
    )
    return path


class H3LiteNativeWiringTests(unittest.TestCase):
    def test_h3_grid_check_native_runs_on_video(self):
        ffmpeg = _ffmpeg_bin()
        ffprobe = _ffprobe_bin()
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg/ffprobe not installed")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mp4 = _make_test_mp4(root / "shot01.mp4", ffmpeg, duration=1.5, color="0x334455", size="384x256")
            res = grid_and_motion_qa.run_video_grid_and_motion_qa(
                mp4, ffmpeg, root / "work", duration_seconds=1.5, ffprobe_bin=ffprobe, prefer_h3_native=True
            )
            self.assertEqual(res["grid_check"]["engine"], "h3_grid_check.py")
            self.assertIn(res["grid_check"]["status"], ("clean", "residual", "suspected"))

    def test_h3_voice_audit_native_detects_drift_and_collision(self):
        ffmpeg = _ffmpeg_bin()
        if not ffmpeg:
            self.skipTest("ffmpeg not installed")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a1 = _make_sine_wav(root / "a1.wav", 120.0)
            a2 = _make_sine_wav(root / "a2.wav", 170.0)  # > 6 semitones drift
            b1 = _make_sine_wav(root / "b1.wav", 124.0)  # collision with a1
            res = voice_f0_audit.audit_voice_consistency(
                [
                    {"character": "甲", "wav_path": str(a1), "scene_id": "SC001", "line_id": "L1"},
                    {"character": "甲", "wav_path": str(a2), "scene_id": "SC002", "line_id": "L2"},
                    {"character": "乙", "wav_path": str(b1), "scene_id": "SC001", "line_id": "L3"},
                ],
                prefer_h3_native=True,
                ffmpeg_bin=ffmpeg,
            )
            self.assertEqual(res.get("engine"), "h3_voice_audit.py")
            self.assertEqual(res["status"], "WARN")
            codes = {w["code"] for w in res["warnings"]}
            self.assertIn("VOICE_F0_DRIFT", codes)
            self.assertIn("VOICE_CAST_COLLISION", codes)

    def test_h3_make_motion_proxy_produces_verified_12fps_864x480(self):
        ffmpeg = _ffmpeg_bin()
        ffprobe = _ffprobe_bin()
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg/ffprobe not installed")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            master = _make_test_mp4(root / "master.mp4", ffmpeg, duration=2.0, color="gray", size="640x360", fps=24)
            proxy = root / "proxy_12fps.mp4"
            res = whitemodel_runner.convert_to_motion_proxy(
                master, proxy, ffmpeg_bin=ffmpeg, ffprobe_bin=ffprobe, fps=12, width=864, height=480
            )
            self.assertEqual(res["status"], "passed")
            self.assertEqual(res["engine"], "make_motion_proxy.py")
            self.assertTrue(proxy.is_file())
            self.assertEqual(res["output_video"]["width"], 864)
            self.assertEqual(res["output_video"]["height"], 480)


class ManjuLaoliDirectorAndStaticCheckTests(unittest.TestCase):
    def test_director_styles_context_mapping_and_facs(self):
        styles = director_rules.list_director_styles()
        self.assertGreaterEqual(len(styles), 5)
        xk = director_rules.get_director_style("xu_ke")
        self.assertEqual(len(xk["slots"]), 11)

        ctx = director_rules.validate_context_decisions({
            "beats": [
                {"context_id": "E04", "unlocked_zone": "A1"},
                {"context_id": "E01", "unlocked_zone": "A6"},  # illegal unlock
                {"context_id": "E99"},                         # unknown ID
            ]
        })
        self.assertEqual(ctx["status"], "WARN")
        codes = {w["code"] for w in ctx["warnings"]}
        self.assertIn("CTX_ILLEGAL_UNLOCK", codes)
        self.assertIn("CTX_UNKNOWN_ID", codes)

        facs = director_rules.suggest_facs_rewrites("他满脸愤怒，表情复杂地看着对方。")
        self.assertGreaterEqual(len(facs), 2)

    def test_character_diversity_matrix_and_five_grid(self):
        chars = [
            {"asset_id": "CHR-001", "name": "林墨", "identity": "瓜子脸，剑眉星目，黑色短发，黑色西装"},
            {"asset_id": "CHR-002", "name": "陈野", "identity": "方颌骨相，眉尾旧疤，寸头，墨绿工装夹克"},
        ]
        div = director_rules.audit_character_diversity(chars)
        self.assertEqual(div["status"], "WARN")
        codes = {w["code"] for w in div["warnings"]}
        self.assertIn("DIV_CLICHE_MEAN_FACE", codes)
        self.assertIn("DIV_NO_MEMORY_ANCHOR", codes)

        grid = director_rules.build_scene_five_grid_prompt(
            {"asset_id": "SCN-001", "name": "夜雨旧书店", "time_of_day": "夜晚", "space_type": "室内"},
            style_prefix="写实电影冷青暖橙光比",
        )
        self.assertEqual(grid["reference_role"], "scene_five_grid")
        self.assertEqual(grid["image_id"], "SCN-001__five_grid")
        self.assertIn("左", grid["prompt"])
        self.assertIn("五宫格", grid["prompt"])

    def test_c_series_static_check_and_autofix(self):
        bad_prompt = (
            "以下是为您生成的提示词：\n"
            "integrated_multimodal_description: 他不要笑，没有路人，满脸愤怒，一招撩斩劈中踢中抓住格挡撞碎，★三级冲击帧。\n"
            "overall_soundscape: 刀锋破空声。\n"
            "non_diegetic_music: 无。"
        )
        res = prompt_static_check.check_prompt_static(
            bad_prompt,
            shot={"shot_id": "S001", "duration": 3.0, "route": "ref2va", "shot_category": "action_combat"},
            aspect_ratio="9:16",
            fps=24.0,
        )
        self.assertEqual(res["status"], "FAIL")
        err_codes = {e["code"] for e in res["errors"]}
        warn_codes = {w["code"] for w in res["warnings"]}
        self.assertIn("C05_MISSING_PICTURE_ANCHOR", err_codes)
        self.assertIn("C04_AI_HANDOVER_CHATTER", err_codes)
        self.assertIn("C12B_NEGATION_FAILURE_RISK", warn_codes)
        self.assertIn("C22A_COMBAT_IAU_OVERLOAD", warn_codes)
        self.assertIn("C24_VAGUE_EMOTION_USE_FACS", warn_codes)

        fixed, fixes = prompt_static_check.rewrite_negations_and_jargon(bad_prompt)
        self.assertTrue(len(fixes) >= 3)
        self.assertNotIn("以下是为您生成的", fixed)
        self.assertNotIn("不要笑", fixed)
        self.assertIn("神情冷峻", fixed)
        self.assertNotIn("★三级冲击帧", fixed)


class HuobaoStylingsAndJianyingExportTests(unittest.TestCase):
    def test_multi_styling_expansion_ordering_and_h3_contract_resolution(self):
        canon = {
            "characters": [
                {
                    "asset_id": "CHR-001",
                    "name": "陆沉",
                    "base_styling": "深灰风衣",
                    "stylings": [
                        {"styling_id": "battle_damaged", "name": "战损版", "costume": "破损沾血白衬衫与左肩绷带"},
                    ],
                }
            ]
        }
        base_prompts = [
            {"asset_id": "CHR-001", "image_id": "CHR-001__body_ref", "kind": "character", "reference_role": "body", "prompt": "全身"},
            {"asset_id": "CHR-001", "image_id": "CHR-001__face_ref", "kind": "character", "reference_role": "face", "prompt": "主脸"},
        ]
        expanded = character_stylings.expand_styling_prompts(canon, base_prompts, style_prefix="写实电影风")
        self.assertEqual(len(expanded), 3)
        style_card = next(p for p in expanded if p["image_id"] == "CHR-001__style_battle_damaged")
        self.assertEqual(style_card["face_anchor_image_id"], "CHR-001__face_ref")
        self.assertTrue(style_card["inherit_master_face"])
        self.assertIn("严格继承主脸参考图", style_card["prompt"])

        ordered = character_stylings.order_prompts_master_face_first(expanded)
        self.assertEqual(ordered[0]["image_id"], "CHR-001__face_ref")
        self.assertEqual(ordered[-1]["image_id"], "CHR-001__style_battle_damaged")

        # Verify h3_contract._refs resolves shot-level character_stylings cleanly
        assets_map = {
            "CHR-001": [
                {"asset_id": "CHR-001", "image_id": "CHR-001__face_ref", "reference_role": "face", "path": "09-asset-images/images/CHR-001__face_ref.png"},
                {"asset_id": "CHR-001", "image_id": "CHR-001__style_battle_damaged", "reference_role": "styling_variant", "styling_id": "battle_damaged", "path": "09-asset-images/images/CHR-001__style_battle_damaged.png"},
            ]
        }
        default_refs = h3_contract._refs(["CHR-001"], assets_map, skip_body=True)
        self.assertEqual(default_refs, ["09-asset-images/images/CHR-001__face_ref.png"])
        damaged_refs = h3_contract._refs(["CHR-001"], assets_map, skip_body=True, character_stylings={"CHR-001": "battle_damaged"})
        self.assertEqual(damaged_refs[0], "09-asset-images/images/CHR-001__style_battle_damaged.png")
        self.assertIn("09-asset-images/images/CHR-001__face_ref.png", damaged_refs)

    def test_jianying_draft_zip_exporter(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "drama"
            write_json(proj / "project.json", {
                "project_id": "demo", "title": "逆袭测试剧", "layout_version": "2.0",
                "format": {"width": 768, "height": 1344, "fps": 24, "aspect_ratio": "9:16"},
            })
            clip_p = proj / "16-postprocess/intermediates/clips/EP001/S001.mp4"
            clip_p.parent.mkdir(parents=True, exist_ok=True)
            clip_p.write_bytes(b"FAKE_MP4_DATA_123456")
            wav_p = proj / "16-postprocess/tts-aligned/EP001/S001.wav"
            _make_sine_wav(wav_p, 180.0, duration=0.5)
            write_json(artifact_path(proj, "editing_sheet"), {
                "shots": [{
                    "episode_id": "EP001", "shot_id": "S001", "start_seconds": 0.0, "duration": 3.5,
                    "source": "16-postprocess/intermediates/clips/EP001/S001.mp4",
                    "dialogue_audio": "16-postprocess/tts-aligned/EP001/S001.wav",
                    "subtitles": [{"start": 0.2, "end": 2.8, "text": "你以为这就结束了吗？"}],
                }]
            })
            res = jianying_export.export_jianying_draft(proj)
            self.assertEqual(res["status"], "exported")
            self.assertEqual(res["video_clips"], 1)
            self.assertEqual(res["audio_clips"], 1)
            self.assertEqual(res["subtitle_cues"], 1)
            zip_path = Path(res["zip_path"])
            self.assertTrue(zip_path.is_file())
            with zipfile.ZipFile(zip_path, "r") as zf:
                names = zf.namelist()
                self.assertTrue(any(n.endswith("/draft_content.json") for n in names))
                self.assertTrue(any(n.endswith("/draft_meta_info.json") for n in names))
                self.assertTrue(any(n.endswith("/subtitles.srt") for n in names))
                dc_name = next(n for n in names if n.endswith("/draft_content.json"))
                dc = json.loads(zf.read(dc_name).decode("utf-8"))
                self.assertEqual(dc["version"], 360000)
                self.assertEqual(len(dc["tracks"]), 3)  # video + audio + text


class DramaSkillsAndToonflowOptimizationTests(unittest.TestCase):
    def test_video_breakdown_benchmark_and_pacing_drift_lint(self):
        ffmpeg = _ffmpeg_bin()
        ffprobe = _ffprobe_bin()
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg/ffprobe not installed")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Synthesize a 3-shot video (red -> green -> blue, 1.5s each = 4.5s)
            p1 = _make_test_mp4(root / "c1.mp4", ffmpeg, duration=1.5, color="red", size="320x180")
            p2 = _make_test_mp4(root / "c2.mp4", ffmpeg, duration=1.5, color="green", size="320x180")
            p3 = _make_test_mp4(root / "c3.mp4", ffmpeg, duration=1.5, color="blue", size="320x180")
            concat_txt = root / "concat.txt"
            concat_txt.write_text(
                f"file '{p1.as_posix()}'\nfile '{p2.as_posix()}'\nfile '{p3.as_posix()}'\n",
                encoding="utf-8",
            )
            ref_mp4 = root / "ref_ep01.mp4"
            subprocess.run(
                [ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(ref_mp4)],
                check=True, capture_output=True, text=True, timeout=60,
            )
            srt = root / "ref_ep01.srt"
            srt.write_text("1\n00:00:00,200 --> 00:00:02,000\n这就是你要的答案吗？\n\n2\n00:00:02,200 --> 00:00:04,200\n现在轮到我反击了！\n", encoding="utf-8")

            proj = root / "proj"
            proj.mkdir()
            res = video_breakdown.write_benchmark_from_videos(proj, [ref_mp4], title="对标爆款剧", srt_paths=[srt])
            self.assertEqual(res["status"], "passed")
            card = read_json(Path(res["benchmark_card"]))
            self.assertEqual(card["measurement_mode"], "video_breakdown")
            self.assertGreaterEqual(card["episodes"][0]["shot_count"], 3)
            self.assertGreater(card["pacing_anchors"]["target_dialogue_chars_per_sec"], 0.0)
            self.assertTrue((proj / "00-benchmark/contact-sheet-01.png").is_file())

            # Verify script_lint catches L13_BENCHMARK_PACING_DRIFT when shots are way slower than benchmark
            slow_show = {
                "episode_id": "EP001",
                "shots": [
                    {"shot_id": "S001", "duration": 6.0, "camera_move": "缓推", "visual": "室内侧光墙面"},
                    {"shot_id": "S002", "duration": 6.0, "camera_move": "摇镜", "visual": "室外逆光街道"},
                ],
            }
            lint_out = script_lint.lint_storyboard(slow_show, benchmark_card=card)
            codes = {w["code"] for w in lint_out["warnings"]}
            self.assertIn("L13_BENCHMARK_PACING_DRIFT", codes)

    def test_group_delivery_and_screen_overlays_rendering(self):
        ffmpeg = _ffmpeg_bin()
        if not ffmpeg:
            self.skipTest("ffmpeg not installed")
        # 1. GROUP-* validation & coverage expansion
        show = {
            "episode_id": "EP001",
            "shots": [
                {"shot_id": "S001", "duration": 4.0},
                {"shot_id": "S002", "duration": 4.0},
                {"shot_id": "S003", "duration": 3.0},
            ],
            "shot_groups": [
                {"group_id": "GROUP-EP001-01", "members": ["S001", "S002"], "duration": 8.0},
            ],
        }
        gv = screen_overlays.validate_shot_groups(show, fps=24.0)
        self.assertEqual(gv["status"], "PASS")
        covered = screen_overlays.expand_covered_shot_ids(["GROUP-EP001-01", "S003"], show["shot_groups"])
        self.assertEqual(covered, ["S001", "S002", "S003"])

        # Non-contiguous group fails
        bad_show = dict(show, shot_groups=[{"group_id": "GROUP-EP001-BAD", "members": ["S001", "S003"]}])
        self.assertEqual(screen_overlays.validate_shot_groups(bad_show)["status"], "FAIL")

        # 2. Render actual system panel + phone message overlays onto a real MP4
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_mp4 = _make_test_mp4(root / "base.mp4", ffmpeg, duration=2.0, color="0x111827", size="540x960")
            out_mp4 = root / "overlaid.mp4"
            st = screen_overlays.normalize_screen_texts([
                {"style": "system", "start": 0.1, "end": 1.0, "title": "【系统提示】", "items": [{"text": "绑定万倍返利系统成功", "rarity": "传说"}]},
                {"style": "phone_msg", "start": 1.0, "end": 1.9, "sender": "林总监", "items": [{"text": "明天早上九点来办公室签合同！"}]},
            ])
            ov_res = screen_overlays.apply_screen_overlays(
                ffmpeg, src_mp4, out_mp4, st,
                width=540, height=960, fps=24.0, duration_seconds=2.0, work_dir=root / "ov_work",
            )
            self.assertTrue(ov_res["applied"])
            self.assertEqual(ov_res["overlay_count"], 2)
            self.assertTrue(out_mp4.is_file())
            self.assertTrue((root / "ov_work/overlay-props.json").is_file())

    def test_cost_preview_confirm_and_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "drama"
            write_json(proj / "project.json", {"project_id": "c1", "layout_version": "2.0"})
            ap = artifact_path(proj, "asset_prompts")
            ap.parent.mkdir(parents=True, exist_ok=True)
            ap.write_text(json.dumps({"asset_id": "CHR-001", "image_id": "CHR-001__face_ref", "reference_role": "face"}) + "\n", encoding="utf-8")

            check1 = cost_preview.check_cost_confirmation(proj, 9, require_confirmation=True)
            self.assertEqual(check1["status"], "confirmation_required")
            code = check1["preview"]["confirm_code"]

            receipt = cost_preview.confirm_cost_preview(proj, 9, code, confirmed_by="制片人")
            self.assertEqual(receipt["status"], "confirmed")
            check2 = cost_preview.check_cost_confirmation(proj, 9, require_confirmation=True)
            self.assertEqual(check2["status"], "confirmed")

            # Mutating prompts must invalidate previous confirmation
            ap.write_text(
                json.dumps({"asset_id": "CHR-001", "image_id": "CHR-001__face_ref", "reference_role": "face"}) + "\n"
                + json.dumps({"asset_id": "CHR-002", "image_id": "CHR-002__face_ref", "reference_role": "face"}) + "\n",
                encoding="utf-8",
            )
            check3 = cost_preview.check_cost_confirmation(proj, 9, require_confirmation=True)
            self.assertEqual(check3["status"], "confirmation_required")

    def test_offline_single_file_html_dashboard_and_cli_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "drama"
            novel = Path(tmp) / "novel.txt"
            novel.write_text("第一回 开局\n陆沉推开门，看见桌上放着那份离婚协议。", encoding="utf-8")

            with contextlib.redirect_stdout(io.StringIO()):
                rc = forge_cli.main([
                    "init", "--novel", str(novel), "--project", str(proj),
                    "--title", "看板测试剧", "--director-style", "lu_yang",
                ])
                self.assertEqual(rc, 0)
            meta = read_json(proj / "project.json")
            self.assertEqual(meta["director_style"], "lu_yang")

            # Write minimal script + show + prompt to test dashboard & static-check CLI
            write_json(artifact_path(proj, "script_json", ep="EP001"), {
                "episode_id": "EP001", "title": "开局反杀",
                "scenes": [{"scene_id": "SC001", "location": "会议室", "dialogue": [{"speaker": "陆沉", "text": "签了吧。"}]}],
            })
            write_json(artifact_path(proj, "show_json", ep="EP001"), {
                "episode_id": "EP001",
                "shots": [{
                    "shot_id": "S001", "scene_id": "SC001", "duration": 4.0, "route": "ref2va",
                    "shot_size": "近景", "camera_move": "缓推", "context_id": "E11",
                    "primary_action": "陆沉签下名字", "dialogue": [{"line_id": "L1", "speaker": "陆沉", "text": "签了吧。"}],
                }],
            })
            write_json(artifact_path(proj, "prompts_index"), [{
                "episode_id": "EP001", "shot_id": "S001", "route": "ref2va", "expected_duration": 4.0,
                "prompt": "No subtitles, no captions, no on-screen text, no watermark.\nintegrated_multimodal_description: <Picture 1> 陆沉不要笑，眼神坚定签字。\noverall_soundscape: 笔尖摩擦纸张。\nnon_diegetic_music: 无。\n画面中不得出现任何字幕、文字、招牌字或水印。",
            }])

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_sc = forge_cli.main(["static-check", "--project", str(proj), "--autofix"])
            self.assertEqual(rc_sc, 0)
            sc_out = json.loads(buf.getvalue())
            self.assertEqual(sc_out["autofix_applied_count"], 1)

            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc_dash = forge_cli.main(["dashboard", "--project", str(proj), "--stage", "11"])
            self.assertEqual(rc_dash, 0)
            dash_info = json.loads(buf2.getvalue())
            html_file = Path(dash_info["html_path"])
            self.assertTrue(html_file.is_file())
            content = html_file.read_text(encoding="utf-8")
            self.assertIn("看板测试剧", content)
            self.assertIn("E11", content)
            self.assertTrue((proj / "studio-dashboard.html").is_file())

            buf3 = io.StringIO()
            with contextlib.redirect_stdout(buf3):
                rc_ds = forge_cli.main(["director-styles", "--id", "xu_ke"])
            self.assertEqual(rc_ds, 0)
            self.assertIn("徐克", buf3.getvalue())


class VisualQualityAndContinuityRegressionTests(unittest.TestCase):
    def test_prompt_fallback_uses_real_scene_and_costume_never_ming_dynasty(self):
        import prompt_fallback
        canon = {
            "look": "现代都市豪门写实电影质感",
            "characters": [
                {"asset_id": "CHAR-CHENMO", "name": "陈默", "base_styling": "黑色修身西装、白衬衫、深色领带"},
            ],
            "scenes": [
                {"asset_id": "SCENE-L01", "name": "豪华酒店宴会包厢", "description": "水晶吊灯暖黄光、红木圆桌"},
            ],
        }
        shot = {
            "shot_id": "S001", "scene_id": "EP001-SC001", "shot_size": "close_up",
            "camera_move": "push_in", "characters": ["CHAR-CHENMO"], "route": "ref2va",
            "primary_action": "陈默手持离婚协议逼近桌面并抬腕看表倒数三秒",
            "dialogue": [{"speaker": "陈默", "text": "签了，三秒。"}],
        }
        text = prompt_fallback.build_prompt(shot, canon, has_scene_ref=True)
        self.assertNotIn("明代江南", text)
        self.assertNotIn("丁仙祠", text)
        self.assertNotIn("CHAR-CHENMO", text)
        self.assertIn("陈默", text)
        self.assertIn("黑色修身西装", text)
        self.assertIn("水晶吊灯", text)
        self.assertIn("<Picture 1>", text)
        self.assertIn("<Picture 2>", text)

    def test_h3_contract_excludes_body_ref_and_fivegrid_and_injects_scene_master(self):
        assets = {
            "CHAR-CHENMO": [
                {"asset_id": "CHAR-CHENMO", "image_id": "IMG-CHAR-CHENMO-FACE-01", "reference_role": "face_ref", "path": "09/face.png"},
                {"asset_id": "CHAR-CHENMO", "image_id": "IMG-CHAR-CHENMO-BODY-01", "reference_role": "body_ref", "path": "09/body.png"},
            ],
            "SCENE-L01": [
                {"asset_id": "SCENE-L01", "image_id": "IMG-SCENE-L01-MASTER-01", "reference_role": "scene_master", "path": "09/scene_master.png"},
                {"asset_id": "SCENE-L01", "image_id": "IMG-SCENE-L01-FIVEGRID-01", "reference_role": "scene_five_grid", "path": "09/scene_fivegrid.png"},
            ],
            "PROP-01": [
                {"asset_id": "PROP-01", "image_id": "IMG-PROP-01", "reference_role": "prop_ref", "path": "09/prop.png"},
            ],
        }
        refs = h3_contract._refs(["CHAR-CHENMO", "SCENE-L01", "PROP-01"], assets, skip_body=True)
        self.assertEqual(refs, ["09/face.png", "09/scene_master.png", "09/prop.png"])

    def test_video_visual_qa_detects_gray_backdrop_and_burned_subtitles(self):
        import video_visual_qa
        from PIL import Image, ImageDraw
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Flat gray studio backdrop frame
            gray_p = root / "gray.png"
            Image.new("RGB", (384, 672), (110, 112, 114)).save(gray_p)
            r_gray = video_visual_qa.run_shot_visual_qa([gray_p], expect_real_scene=True)
            self.assertEqual(r_gray["status"], "FAIL")
            self.assertEqual(r_gray["gray_backdrop_frames"], 1)

            # 2. Rich warm banquet frame with NO subtitles -> PASS
            rich_p = root / "rich.png"
            im = Image.new("RGB", (384, 672), (48, 32, 22))
            dr = ImageDraw.Draw(im)
            for y in range(0, 672, 16):
                dr.rectangle([0, y, 384, y + 8], fill=(90 + (y % 60), 55, 25))
            im.save(rich_p)
            r_clean = video_visual_qa.run_shot_visual_qa([rich_p], expect_real_scene=True)
            self.assertEqual(r_clean["status"], "PASS")

            # 3. Same frame with high-contrast white+black-outlined subtitle strokes -> FAIL
            sub_p = root / "sub.png"
            im2 = im.copy()
            dr2 = ImageDraw.Draw(im2)
            for x in range(48, 336, 12):
                dr2.rectangle([x - 2, 460, x + 6, 490], fill=(10, 10, 10))
                dr2.rectangle([x, 462, x + 4, 488], fill=(248, 248, 248))
            im2.save(sub_p)
            r_sub = video_visual_qa.run_shot_visual_qa([sub_p], expect_real_scene=True)
            self.assertEqual(r_sub["status"], "FAIL")
            self.assertEqual(r_sub["burned_in_subtitle_frames"], 1)

    def test_lint_catches_missing_establishing_shot_and_vague_action_stub(self):
        show = {
            "episode_id": "EP001",
            "shots": [
                {"shot_id": "S001", "scene_id": "SC001", "duration": 3.5, "shot_size": "close_up", "camera_move": "推", "primary_action": "泼酒", "edit": {"role": "single"}},
                {"shot_id": "S002", "scene_id": "SC001", "duration": 3.5, "shot_size": "close_up", "camera_move": "摇", "primary_action": "争论", "edit": {"role": "single"}},
                {"shot_id": "S003", "scene_id": "SC001", "duration": 3.5, "shot_size": "close_up", "camera_move": "跟", "primary_action": "甩协议", "edit": {"role": "single"}},
            ],
        }
        res = script_lint.lint_storyboard(show)
        codes = {w["code"] for w in res["warnings"]}
        self.assertIn("L16_MISSING_ESTABLISHING_SHOT", codes)
        self.assertIn("L17_VAGUE_ACTION_STUB", codes)


if __name__ == "__main__":
    unittest.main()
