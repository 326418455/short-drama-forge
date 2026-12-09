"""Comprehensive positive & negative test suite for short-drama-forge V1.0 enhancements."""

from __future__ import annotations

import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import approval_gates  # noqa: E402
import asset_governance  # noqa: E402
import compliance_scanner  # noqa: E402
import configuration  # noqa: E402
import forge_cli  # noqa: E402
import generation_budget  # noqa: E402
import grid_and_motion_qa  # noqa: E402
import h3_contract  # noqa: E402
import h3_locator  # noqa: E402
import independent_review  # noqa: E402
import novel_to_drama as ntd  # noqa: E402
import postprocess  # noqa: E402
import script_lint  # noqa: E402
import voice_f0_audit  # noqa: E402
import whitemodel_runner  # noqa: E402
from pipeline_io import StageBlocked, read_json, write_json  # noqa: E402
from stage_layout import artifact_path, ensure_initial_dirs  # noqa: E402


def _write_sine_wav(path: Path, freq_hz: float, duration_s: float = 0.8, sr: int = 16000, amp: float = 0.4) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(sr * duration_s)
    samples = [int(max(-32767, min(32767, amp * 32767 * math.sin(2.0 * math.pi * freq_hz * i / sr)))) for i in range(n)]
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(struct.pack(f"<{n}h", *samples))


class H1LocatorAndConfigTests(unittest.TestCase):
    def test_standalone_config_and_bundled_h3_runtime_without_external_deps(self):
        skill_root = Path(__file__).resolve().parents[1]
        old = os.environ.pop(configuration.CONFIG_ENV, None)
        try:
            resolved = configuration.config_path()
            self.assertEqual(resolved, (skill_root / "config.local.jsonc").resolve())
        finally:
            if old is not None:
                os.environ[configuration.CONFIG_ENV] = old

    def test_h3_locator_discovers_bundled_runtime_and_audits_capabilities(self):
        info = h3_locator.resolve_h3_root()
        self.assertIsNotNone(info.get("root"))
        self.assertIsNotNone(h3_locator.find_h3_script("h3_show_validate.py", info["root"]))
        audit = h3_locator.audit_local_tools()
        self.assertIn("ffmpeg", audit["tools"])
        self.assertIn("h3_runtime", audit["tools"])
        self.assertEqual(audit["tools"]["h3_runtime"]["status"], "active")
        self.assertIn("latentsync", audit["capabilities"])
        self.assertIn(audit["capabilities"]["latentsync"]["status"], ("active", "standby"))


class TwoPassLoudnessTests(unittest.TestCase):
    def test_two_pass_loudnorm_hits_minus_16_lufs_and_records_evidence(self):
        ffmpeg = ntd.command_path("ffmpeg", configuration.tool_path("FFMPEG_BIN"))
        if not ffmpeg:
            self.skipTest("ffmpeg not available")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vid = root / "in.mp4"
            aud = root / "sine.wav"
            out = root / "out.mp4"
            _write_sine_wav(aud, freq_hz=440.0, duration_s=3.0, sr=48000, amp=0.5)
            subprocess.run(
                [ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=320x240:r=24:d=3",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid)],
                check=True,
            )
            settings = {"audio_lufs": -16, "audio_true_peak_dbtp": -1.5, "audio_lra": 11.0,
                        "audio_sample_rate": 48000, "audio_bitrate": "192k"}
            postprocess._mux(ntd, ffmpeg, vid, aud, out, 3.0, settings, normalize=True)
            self.assertTrue(out.is_file())
            measured = postprocess.measure_loudness(ntd, ffmpeg, out, settings)
            self.assertEqual(measured["method"], "two_pass_loudnorm")
            self.assertIsNotNone(measured["integrated_lufs"])
            self.assertLessEqual(abs(measured["integrated_lufs"] - (-16.0)), 0.7)
            self.assertLessEqual(measured["true_peak_dbtp"], -1.0)


class ComplianceScannerTests(unittest.TestCase):
    def test_hits_high_risk_term_and_allows_explicit_waiver(self):
        script = {
            "episode_id": "EP001",
            "scenes": [
                {"scene_id": "SC001", "action": "反派一刀斩向对手造成断肢", "dialogue": [{"text": "小心伤口！"}]},
            ],
        }
        # Default mode: WARN with physical replacement suggestion; normal "伤口" not flagged
        res = compliance_scanner.scan_script(script, config={"enforce": False})
        self.assertEqual(res["status"], "WARN")
        self.assertEqual(res["finding_count"], 1)
        self.assertEqual(res["findings"][0]["term"], "断肢")
        self.assertIn("受力", res["findings"][0]["replacement"])

        # Enforce mode without waiver -> FAIL
        res_fail = compliance_scanner.scan_script(script, config={"enforce": True})
        self.assertEqual(res_fail["status"], "FAIL")

        # Enforce mode WITH explicit approved_risks -> PASS
        waivers = [{"term": "断肢", "location": "SC001.action", "approved_by": "导演", "reason": "已改为剪影处理"}]
        res_waived = compliance_scanner.scan_script(script, config={"enforce": True}, approved_risks=waivers)
        self.assertEqual(res_waived["status"], "PASS")
        self.assertEqual(res_waived["waived_count"], 1)


class AssetGovernanceTests(unittest.TestCase):
    def test_dedup_stylings_prop_economics_and_style_lock_separation(self):
        # Duplicate character name with parenthetical suffix -> FAIL
        bad_canon = {
            "characters": [
                {"id": "CHR-001", "name": "林小雨（主角）"},
                {"id": "CHR-002", "name": "林小雨"},
            ],
            "scenes": [
                {"id": "SCN-001", "location": "老宅客厅", "time": "夜"},
                {"id": "SCN-002", "location": "老宅客厅", "time": "夜"},
            ],
            "props": [
                {"id": "PRP-1", "name": "玉佩", "keep_reason": "plot_critical", "episodes": ["EP001"]},
                {"id": "PRP-2", "name": "银针", "keep_reason": "plot_critical", "episodes": ["EP001"]},
                {"id": "PRP-3", "name": "密信", "keep_reason": "recurring_closeup", "episodes": ["EP001"]},
                {"id": "PRP-4", "name": "茶杯", "keep_reason": "recurring_closeup", "episodes": ["EP001"]},
            ],
        }
        res = asset_governance.validate_asset_governance(bad_canon, episode_count=1)
        self.assertEqual(res["status"], "FAIL")
        self.assertTrue(any("角色重复" in e for e in res["errors"]))
        self.assertTrue(any("场景重复" in e for e in res["errors"]))
        self.assertTrue(any("道具数量超标" in e for e in res["errors"]))

        # Clean canon with minor styling hint warning + style lock prefix separation
        good_canon = {
            "characters": [{
                "id": "CHR-001", "name": "林小雨", "base_styling": "青色布衫",
                "stylings": [{"name": "晚宴礼服", "styling": "深蓝长裙"}, {"name": "卷袖口状态", "styling": "卷袖口"}],
                "ref_state": "REF",
            }],
            "scenes": [{"id": "SCN-001", "location": "老宅客厅", "time": "夜"}],
            "props": [{"id": "PRP-1", "name": "玉佩", "keep_reason": "plot_critical", "episodes": ["EP001"]}],
            "continuity_locks": [{"lock_id": "LOCK-001", "locked_phrase": "右眉尾浅疤"}],
        }
        res_ok = asset_governance.validate_asset_governance(good_canon, episode_count=1)
        self.assertEqual(res_ok["status"], "WARN")
        self.assertEqual(res_ok["errors"], [])
        self.assertTrue(any("轻微状态词" in w for w in res_ok["warnings"]))

        # Style lock prefix applies ONLY to asset prompts, never video prompts
        style = {"frozen_style_prompt": "写实古装质感，冷青低饱和，1:5 单侧光"}
        self.assertTrue(asset_governance.apply_style_lock_prefix("白底正脸", style, is_video=False).startswith("写实古装质感"))
        self.assertEqual(asset_governance.apply_style_lock_prefix("人物推门转身", style, is_video=True), "人物推门转身")


class GenerationBudgetAndStopLossTests(unittest.TestCase):
    def test_same_hash_3_strike_and_max_attempts_and_5d_scorecard(self):
        shows = [{"episode_id": "EP001", "shots": [
            {"shot_id": "S001", "dialogue": [{"text": "hi"}]},
            {"shot_id": "S002", "edit": {"role": "insert"}},
        ]}]
        budget = generation_budget.build_generation_budget(shows)
        self.assertEqual(budget["shots"]["EP001/S001"]["tier"], "hero")
        self.assertEqual(budget["shots"]["EP001/S002"]["tier"], "transition")

        h = generation_budget.prompt_hash("same bad prompt")
        # 2 consecutive failures -> still allowed
        attempts_2 = [{"shot_key": "EP001/S001", "prompt_sha256": h, "status": "failed"}] * 2
        self.assertTrue(generation_budget.check_attempt_guard("EP001/S001", h, attempts_2, budget)["allowed"])
        # 3 consecutive failures with identical hash -> blocked
        attempts_3 = [{"shot_key": "EP001/S001", "prompt_sha256": h, "status": "failed"}] * 3
        guard = generation_budget.check_attempt_guard("EP001/S001", h, attempts_3, budget)
        self.assertFalse(guard["allowed"])
        self.assertIn("三次止损", guard["reason"])
        # Changing prompt hash resets consecutive counter -> allowed
        h2 = generation_budget.prompt_hash("revised better prompt")
        self.assertTrue(generation_budget.check_attempt_guard("EP001/S001", h2, attempts_3, budget)["allowed"])

        # 5D scorecard positive & negative
        pass_card = generation_budget.evaluate_shot_score({"face": 4, "lighting": 4, "space": 3, "motion": 3, "acting": 4}, "hero")
        self.assertEqual(pass_card["verdict"], "accept")
        fail_card = generation_budget.evaluate_shot_score({"face": 4, "lighting": 4, "space": 2, "motion": 4, "acting": 5}, "hero")
        self.assertEqual(fail_card["verdict"], "retry")


class ApprovalGatesTests(unittest.TestCase):
    def test_review_gates_blocks_until_approved_and_invalidates_on_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            write_json(project / "project.json", {"layout_version": "2.0"})
            ensure_initial_dirs(project, staged=True)
            ep_map = artifact_path(project, "episode_map")
            ep_map.write_text('{"episode_id": "EP001"}\n', encoding="utf-8")

            # Auto mode passes and writes mode=auto
            auto_res = approval_gates.check_approval_gate(project, 5, review_gates=False)
            self.assertEqual(auto_res["mode"], "auto")

            # --review-gates blocks because only auto token exists
            with self.assertRaises(StageBlocked) as ctx:
                approval_gates.check_approval_gate(project, 5, review_gates=True)
            self.assertIn("awaiting_approval", ctx.exception.reason)

            # Human approve passes
            approval_gates.write_approval(project, 5, approved_by="总导演", note="通过", mode="human")
            ok = approval_gates.check_approval_gate(project, 5, review_gates=True)
            self.assertEqual(ok["mode"], "human")

            # Mutating upstream artifact invalidates the token
            ep_map.write_text('{"episode_id": "EP001", "revised": true}\n', encoding="utf-8")
            with self.assertRaises(StageBlocked) as ctx2:
                approval_gates.check_approval_gate(project, 5, review_gates=True)
            self.assertIn("已失效", ctx2.exception.reason)


class IndependentReviewTests(unittest.TestCase):
    def test_cross_provider_routing_conclusions_rule_ceiling_and_hook_guard(self):
        routes = [{"name": "any-gemini"}, {"name": "opencode"}, {"name": "chatgpt"}]
        pick = independent_review.select_reviewer_route(routes, author_provider="any-gemini")
        self.assertEqual(pick["mode"], "independent_model")
        self.assertEqual(pick["reviewer_provider"], "opencode")

        # Blocker -> REVISE
        rev1 = independent_review.validate_and_conclude_review([
            {"id": "REV-001", "severity": "blocker", "location": "S01", "evidence": "缺台词", "impact": "断链", "fix": "补拍", "rule_tier": "reviewed_invariant"},
        ])
        self.assertEqual(rev1["conclusion"], "REVISE")
        self.assertFalse(rev1["delivery_allowed"])

        # Only minor -> APPROVE_WITH_NOTES
        rev2 = independent_review.validate_and_conclude_review([
            {"id": "REV-002", "severity": "minor", "location": "S02", "evidence": "微偏暗", "impact": "观感略沉", "fix": "微调", "rule_tier": "craft_default"},
        ])
        self.assertEqual(rev2["conclusion"], "APPROVE_WITH_NOTES")
        self.assertTrue(rev2["delivery_allowed"])

        # taste_option escalated to major -> schema error
        rev_bad = independent_review.validate_and_conclude_review([
            {"id": "REV-003", "severity": "major", "location": "S03", "evidence": "不喜欢冷色", "impact": "审美", "fix": "改暖", "rule_tier": "taste_option"},
        ])
        self.assertFalse(rev_bad["schema_valid"])

        # Missing materials -> PROVISIONAL
        rev3 = independent_review.validate_and_conclude_review([], missing_materials=["EP001.mp4 音轨未听"])
        self.assertEqual(rev3["conclusion"], "PROVISIONAL")

        # Hook deletion guard
        deleted = independent_review.detect_deleted_strong_hooks(
            [{"location": "EP001-L01", "text": "三年前你推我下崖，今天该还债了！", "is_hook": True}],
            [{"location": "EP001-L01", "text": "今天天气不错。"}],
        )
        self.assertEqual(len(deleted), 1)
        md = independent_review.render_review_markdown({**rev2, "deleted_strong_hooks": deleted}, "EP001")
        self.assertIn("## 被删的强钩子", md)


class ScriptLintAndPremiseTests(unittest.TestCase):
    def test_12_visual_rules_dialogue_ai_smell_and_premise_gates(self):
        # Negative: bad premise missing fatal_cost
        p_res = script_lint.validate_premise_gates({"protagonist": "林风", "desire": "复仇", "obstacle": "家主"})
        self.assertEqual(p_res["status"], "WARN")
        self.assertTrue(any("FATAL_COST" in w["code"] for w in p_res["warnings"]))

        # Negative: dialogue AI smell (>=40 chars without particles, >=20 chars without pause, written connector)
        bad_script = {
            "episode_id": "EP001",
            "scenes": [{"scene_id": "SC1", "dialogue": [
                {"speaker": "A", "text": "因此我们必须认识到这件事从根本上决定了我们所有家族成员的未来命运走向并且绝对没有任何退路可言"},
            ]}],
        }
        d_res = script_lint.lint_dialogue_naturalness(bad_script)
        codes = {w["code"] for w in d_res["warnings"]}
        self.assertIn("D01_WRITTEN_STIFF", codes)
        self.assertIn("D02_NO_BREATH_PAUSE", codes)
        self.assertIn("D03_LONG_MONOTONE", codes)

        # Positive: natural spoken Chinese triggers 0 warnings
        good_script = {
            "episode_id": "EP001",
            "scenes": [{"scene_id": "SC1", "dialogue": [
                {"speaker": "A", "text": "滚出去！这账，今天算不清了啊！"},
            ]}],
        }
        self.assertEqual(script_lint.lint_dialogue_naturalness(good_script)["warning_count"], 0)

        # Storyboard lint: 3 consecutive static + framing mismatch + sparse action
        show = {
            "episode_id": "EP001",
            "shots": [
                {"shot_id": "S1", "duration": 7.0, "shot_size": "特写", "camera_move": "固定", "visual": "双脚快步移动", "dialogue": [{"speaker": "A", "text": "好"}]},
                {"shot_id": "S2", "duration": 5.0, "shot_size": "中景", "camera_move": "固定", "visual": "窗外冷光室内桌椅", "dialogue": [{"speaker": "A", "text": "嗯"}]},
                {"shot_id": "S3", "duration": 5.0, "shot_size": "中景", "camera_move": "固定", "visual": "窗外冷光室内桌椅", "dialogue": [{"speaker": "A", "text": "行"}]},
                {"shot_id": "S4", "duration": 5.0, "shot_size": "全景", "camera_move": "推镜", "visual": "雨夜街巷逆光", "shot_category": "action_combat", "action_events": ["出拳"]},
            ],
        }
        sb_res = script_lint.lint_storyboard(show)
        sb_codes = {w["code"] for w in sb_res["warnings"]}
        self.assertIn("L01_LONG_DIALOGUE_SHOT", sb_codes)
        self.assertIn("L05_SPEAKER_MONOPOLY", sb_codes)
        self.assertIn("L06_FRAMING_BODY_MISMATCH", sb_codes)
        self.assertIn("L07_STATIC_CAMERA_OVERUSE", sb_codes)
        self.assertIn("L11_ACTION_EVENT_SPARSE", sb_codes)


class AcousticF0AndGridMotionQATests(unittest.TestCase):
    def test_f0_audit_catches_drift_and_cast_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a1 = root / "a1.wav"
            a2 = root / "a2.wav"
            b1 = root / "b1.wav"
            _write_sine_wav(a1, 130.0)
            _write_sine_wav(a2, 180.0)  # ~5.6 semitones drift for same char A -> WARN
            _write_sine_wav(b1, 134.0)  # only 4 Hz from A1 -> cast collision WARN
            res = voice_f0_audit.audit_voice_consistency([
                {"character": "A", "wav_path": str(a1), "scene_id": "SC1", "line_id": "L1"},
                {"character": "A", "wav_path": str(a2), "scene_id": "SC2", "line_id": "L2"},
                {"character": "B", "wav_path": str(b1), "scene_id": "SC1", "line_id": "L3"},
            ])
            codes = {w["code"] for w in res["warnings"]}
            self.assertIn("VOICE_F0_DRIFT", codes)
            self.assertIn("VOICE_CAST_COLLISION", codes)

    def test_grid_seam_and_action_static_detection(self):
        # Construct synthetic 256x256 grayscale frame with strong 128px seam
        w, h = 256, 256
        clean_buf = bytes((x // 2) % 256 for _ in range(h) for x in range(w))
        self.assertEqual(grid_and_motion_qa.compute_grid_seam_ratio(w, h, clean_buf)["status"], "clean")

        seam_rows = []
        for y in range(h):
            for x in range(w):
                val = 40 if (x < 128 and y < 128) else (190 if (x >= 128 and y < 128) else (180 if x < 128 else 50))
                seam_rows.append(val)
        self.assertEqual(grid_and_motion_qa.compute_grid_seam_ratio(w, h, bytes(seam_rows))["status"], "suspected")

        # Static action frames -> slow_motion_suspected; moving frames -> PASS
        static_frames = [bytes([100] * 1000) for _ in range(8)]
        self.assertEqual(grid_and_motion_qa.analyze_action_motion(static_frames, 0.5)["status"], "slow_motion_suspected")
        moving_frames = [bytes([(i * 30) % 255] * 1000) for i in range(8)]
        self.assertEqual(grid_and_motion_qa.analyze_action_motion(moving_frames, 0.5)["status"], "PASS")


class H3PhysicalGuardsAndSpatialPrevisTests(unittest.TestCase):
    def test_h3_contract_blocks_481_frames_and_unaligned_canvas(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            write_json(project / "project.json", {
                "project_id": "bad", "format": {"width": 770, "height": 1344, "fps": 24},
            })
            write_json(project / "canon.json", {"characters": {}})
            (project / "assets/generated").mkdir(parents=True)
            write_json(project / "assets/generated/manifest.json", {"assets": []})
            (project / "episodes/EP001").mkdir(parents=True)
            show = project / "episodes/EP001/show.json"
            write_json(show, {"episode_id": "EP001", "shots": []})
            with self.assertRaises(ValueError) as ctx:
                h3_contract.compile_h3_spec(project, show)
            self.assertIn("32", str(ctx.exception))

    def test_stage10_builds_spatial_layout_from_stage6_script_without_show_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            write_json(project / "project.json", {"layout_version": "2.0"})
            ensure_initial_dirs(project, staged=True)
            write_json(artifact_path(project, "canon"), {"scenes": [{"id": "SCN-1", "location": "雨夜巷口"}]})
            write_json(artifact_path(project, "script_json", ep="EP001"), {
                "episode_id": "EP001",
                "scenes": [{"scene_id": "EP001-SC001", "location_id": "SCN-1", "characters": ["CHR-1", "CHR-2"]}],
            })
            res = whitemodel_runner.build_spatial_layouts(project, skip_previz=False)
            self.assertEqual(len(res["manifest"]["episodes"]), 1)
            layout = read_json(artifact_path(project, "spatial_layout", ep="EP001"))
            self.assertEqual(layout["scenes"][0]["axis_180_camera_side"], "-Y")
            self.assertEqual(len(layout["scenes"][0]["initial_positions"]), 2)


class ForgeCliEndToEndTests(unittest.TestCase):
    def test_cli_init_benchmark_approve_lint_plan_check_models_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            novel = root / "novel.txt"
            novel.write_text("第一章 雨夜重逢\n主角林风推门而入，与反派冷眼对峙。\n", encoding="utf-8")
            proj = root / "demo_drama"
            self.assertEqual(forge_cli.main([
                "init", "--novel", str(novel), "--project", str(proj),
                "--title", "雨夜归来", "--genre", "action", "--review-gates",
            ]), 0)
            self.assertEqual(forge_cli.main([
                "benchmark", "--project", str(proj), "--title", "爆款对标剧",
                "--transferable", "3秒强冲突开门;每15秒反转", "--non-transferable", "原剧人名设定",
            ]), 0)
            self.assertTrue((proj / "00-benchmark" / "benchmark-card.json").is_file())
            self.assertEqual(forge_cli.main(["models-audit", "--local-only"]), 0)
            self.assertEqual(forge_cli.main(["lint", "--project", str(proj)]), 0)


if __name__ == "__main__":
    unittest.main()
