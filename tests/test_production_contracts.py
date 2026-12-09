import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import production_contracts as contracts


def script_fixture():
    return {
        "episode_id": "EP001",
        "scenes": [{
            "scene_id": "EP001-SC001",
            "beats": [{"dialogue": [{"speaker": "甲", "text": "你终于来了。"}]}],
        }],
    }


def edit_fixture(sequence=1, cut_in_handle=8, cut_out_handle=10):
    return {
        "role": "single", "sequence": sequence,
        "cut_in": {"type": "action_cut", "match_on": "action", "action_phase": "mid",
                   "handle_frames": cut_in_handle},
        "cut_out": {"type": "action_cut", "match_on": "gesture", "action_phase": "late",
                    "handle_frames": cut_out_handle},
        "screen_direction": "left_to_right", "axis_id": "EP001-SC001-AXIS",
        "audio_bridge": "j_cut", "ambience": "room_tone_continue",
    }


def show_fixture():
    return {
        "episode_id": "EP001",
        "shots": [{
            "shot_id": "EP001-S001", "scene_id": "EP001-SC001", "duration": 4,
            "shot_size": "close", "camera_angle_deg": 0, "camera_move": "fixed",
            "primary_action": "甲抬头",
            "characters": ["CHR-001"], "props": ["PRP-001"], "face_count": 1,
            "speaker_visibility": "in_frame", "lip_sync_method": "wav2lip_full_frame",
            "lip_sync": {"method": "wav2lip_full_frame", "tempo": 1.0},
            "dialogue": [{"line_id": "L00", "speaker": "甲", "text": "你终于来了。",
                          "tts": {"duration": 2.0, "tempo": 1.0,
                                  "path": "production/tts/EP001/L00.wav"}}],
            "edit": edit_fixture(),
            "sound": {"environment": []}, "route": "Ref2VA", "acceptance": ["身份稳定"],
        }],
    }


def canon_fixture():
    return {"characters": {"CHR-001": {"name": "甲"}, "CHR-002": {"name": "乙"}},
            "props": {"PRP-001": {"name": "信"}}}


def prompt_fixture(text="你终于来了。"):
    return "画面中只有甲一人，没有第二个人。甲说：「%s」" % text


class ProductionContractTests(unittest.TestCase):
    def test_valid_shot_and_prompt(self):
        show = show_fixture()
        self.assertEqual(contracts.validate_shot_contract(show, script_fixture(), canon_fixture()), [])
        prompts = [{"episode_id": "EP001", "shot_id": "EP001-S001", "prompt": prompt_fixture()}]
        self.assertEqual(contracts.validate_prompt_contract([show], prompts), [])

    def test_missing_fields_bad_references_and_truncated_dialogue_fail(self):
        show = show_fixture()
        shot = show["shots"][0]
        del shot["sound"]
        shot["duration"] = 0
        shot["characters"] = ["CHR-MISSING"]
        shot["route"] = "wav2lip"
        shot["dialogue"][0]["text"] = "你终于"
        errors = contracts.validate_shot_contract(show, script_fixture(), canon_fixture())
        self.assertTrue(any("缺少 sound" in error for error in errors))
        self.assertTrue(any("duration" in error for error in errors))
        self.assertTrue(any("引用悬空" in error for error in errors))
        self.assertTrue(any("route" in error for error in errors))
        self.assertTrue(any("截断" in error for error in errors))

    def test_prompt_count_and_full_dialogue_are_enforced(self):
        show = show_fixture()
        errors = contracts.validate_prompt_contract([show], [])
        self.assertTrue(any("数量" in error for error in errors))
        prompts = [{"episode_id": "EP001", "shot_id": "EP001-S001",
                    "prompt": "画面中只有甲一人，没有第二个人。甲说：「你终于」"}]
        errors = contracts.validate_prompt_contract([show], prompts)
        self.assertTrue(any("完整台词" in error for error in errors))
        split = [{"episode_id": "EP001", "shot_id": "EP001-S001",
                  "prompt": "画面中只有甲一人，没有第二个人。甲说：「你终于来了。」3秒后切到乙。"}]
        errors = contracts.validate_prompt_contract([show], split)
        self.assertTrue(any("切机位" in error for error in errors))

    def test_asr_and_smoke_route(self):
        expected = "你终于来了"
        actual = "你，终于来了！"
        self.assertEqual(contracts.asr_similarity(expected, actual), 1.0)
        native = contracts.smoke_verdict(True, True, 0.81)
        self.assertEqual(native["audio_policy"], "native")
        fallback = contracts.smoke_verdict(True, True, 0.5)
        self.assertEqual(fallback["status"], "POST_DUB_REQUIRED")
        self.assertTrue(fallback["batch_post_dub_allowed"])
        self.assertFalse(fallback["batch_native_allowed"])
        self.assertEqual(contracts.smoke_verdict(True, True, None)["status"], "BLOCKED")
        self.assertEqual(contracts.smoke_verdict(False, True, 0.9)["status"], "BLOCKED")

    def test_natural_padding_tolerance_and_audio(self):
        receipt = {"status": "PASS", "expected_frames": 96, "actual_frames": 104}
        passed = contracts.evaluate_timing(4.0, 24, 4.333, 104, True, padding_receipt=receipt)
        self.assertEqual(passed["status"], "PASS_WITH_NOTES")
        self.assertEqual(passed["extra_frames"], 8)
        self.assertEqual(passed["frame_tolerance"], 8)
        missing = contracts.evaluate_timing(4.0, 24, 4.333, 104, True)
        self.assertEqual(missing["status"], "FAIL")
        self.assertIn("natural_padding_receipt_missing", missing["errors"])
        failed = contracts.evaluate_timing(4.0, 24, 4.4, 105, True)
        self.assertEqual(failed["status"], "FAIL")
        self.assertIn("natural_frame_padding_exceeds_tolerance", failed["errors"])
        short = contracts.evaluate_timing(4.0, 24, 3.9, 93, True)
        self.assertIn("natural_frame_short_beyond_2", short["errors"])
        no_audio = contracts.evaluate_timing(4.0, 24, 4.0, 96, False)
        self.assertIn("audio_stream_missing", no_audio["errors"])
        self.assertEqual(contracts.evaluate_timing(3.0, 24, 3.20, 77, True,
                                                   padding_receipt={"status": "PASS", "expected_frames": 72,
                                                                    "actual_frames": 77})["frame_tolerance"], 6)

    def test_lip_sync_policy(self):
        self.assertEqual(contracts.lip_sync_errors(1, 1, "wav2lip_full_frame"), [])
        self.assertTrue(contracts.lip_sync_errors(2, 1, "wav2lip_full_frame"))
        self.assertTrue(contracts.lip_sync_errors(1, 1, "native_time_alignment"))
        self.assertEqual(contracts.lip_sync_errors(2, 0, "wav2lip_full_frame"), [])

    def test_dialogue_shot_must_be_single_face_single_speaker(self):
        show = show_fixture()
        shot = show["shots"][0]
        shot["characters"] = ["CHR-001", "CHR-002"]
        shot["face_count"] = 2
        errors = contracts.validate_shot_contract(show, script_fixture(), canon_fixture())
        self.assertTrue(any("单人单脸" in error or "face_count" in error for error in errors))

    def test_dialogue_shot_requires_tts_and_tail(self):
        show = show_fixture()
        shot = show["shots"][0]
        shot["duration"] = 3.0
        shot["dialogue"][0]["tts"] = {"duration": 3.2, "tempo": 1.0}
        shot["dialogue"][0]["line_id"] = "L00"
        shot["face_count"] = 1
        shot["speaker_visibility"] = "in_frame"
        shot["lip_sync"] = {"method": "wav2lip_full_frame", "tempo": 1.0}
        errors = contracts.validate_shot_contract(show, script_fixture(), canon_fixture())
        self.assertTrue(any("TTS" in error or "duration" in error for error in errors))

    def test_tempo_above_102_is_hard_error(self):
        show = show_fixture()
        shot = show["shots"][0]
        shot["dialogue"][0]["tts"] = {"duration": 1.0, "tempo": 1.7}
        shot["dialogue"][0]["line_id"] = "L00"
        errors = contracts.validate_shot_contract(show, script_fixture(), canon_fixture())
        self.assertTrue(any("tempo" in error or "1.02" in error for error in errors))

    def test_edit_contract_requires_handles_and_angle(self):
        show = show_fixture()
        shot = show["shots"][0]
        shot["edit"] = edit_fixture(cut_in_handle=4)
        errors = contracts.validate_shot_contract(show, script_fixture(), canon_fixture())
        self.assertTrue(any("handle" in error for error in errors))

    def test_edit_contract_requires_continuity_and_reverse_angle(self):
        show = show_fixture()
        first = show["shots"][0]
        second = dict(first)
        second["shot_id"] = "EP001-S002"
        second["edit"] = edit_fixture(sequence=3)
        second["dialogue"] = []
        second["lip_sync"] = None
        second["camera_angle_deg"] = 10
        show["shots"].append(second)
        errors = contracts.validate_edit_contract(show)
        self.assertTrue(any("sequence" in error for error in errors))
        self.assertTrue(any("30" in error or "同景别" in error for error in errors))
        second["edit"]["screen_direction"] = "right_to_left"
        errors = contracts.validate_edit_contract(show)
        self.assertTrue(any("reverse_angle" in error for error in errors))

    def test_dialogue_timing_must_fit_the_shot(self):
        show = show_fixture()
        shot = show["shots"][0]
        shot["duration"] = 3
        del shot["dialogue"][0]["tts"]
        shot["dialogue"][0]["text"] = "这是一句明显超过三秒钟的中文台词用来验证计时约束"
        errors = contracts.validate_shot_contract(show, script_fixture(), canon_fixture())
        self.assertTrue(any("tts.duration" in error or "4.5 字/秒" in error for error in errors))

    def test_legacy_project_missing_edit_and_tts_warns_in_non_strict_mode(self):
        show = show_fixture()
        shot = show["shots"][0]
        del shot["edit"]
        del shot["dialogue"][0]["tts"]
        errors = contracts.validate_shot_contract(show, script_fixture(), canon_fixture(), strict=False)
        self.assertTrue(any("WARNING" in error and ("edit" in error or "tts" in error)
                            for error in errors))
        strict_errors = contracts.validate_shot_contract(show, script_fixture(), canon_fixture(), strict=True)
        self.assertTrue(any("缺少 edit" in error for error in strict_errors))

    def test_legacy_voice_engine_warns_in_non_strict_mode(self):
        show = show_fixture()
        show["shots"][0]["dialogue"][0]["tts"]["engine"] = "CosyVoice3"
        errors = contracts.validate_shot_contract(show, script_fixture(), canon_fixture(), strict=False)
        self.assertTrue(any("WARNING" in error and "旧配音引擎" in error for error in errors))
        strict_errors = contracts.validate_shot_contract(show, script_fixture(), canon_fixture(), strict=True)
        self.assertTrue(any("tts.engine" in error for error in strict_errors))

    def test_prompt_contract_rejects_internal_cut_on_any_shot(self):
        show = show_fixture()
        shot = show["shots"][0]
        shot["dialogue"] = []
        shot["lip_sync"] = None
        shot["characters"] = ["CHR-001", "CHR-002"]
        shot["face_count"] = 2
        prompts = [{"episode_id": "EP001", "shot_id": "EP001-S001",
                    "prompt": "画面中有甲和乙，两人不说话。3秒后切到乙。"}]
        errors = contracts.validate_prompt_contract([show], prompts)
        self.assertTrue(any("切机位" in error for error in errors))

    def test_twenty_shot_contract_and_prompt_count(self):
        scenes, shots, prompts = [], [], []
        for index in range(1, 21):
            scene_id = f"EP001-SC{index:03d}"
            shot_id = f"EP001-S{index:03d}"
            text = f"第{index}句台词"
            scenes.append({"scene_id": scene_id, "beats": [{"dialogue": [{"speaker": "甲", "text": text}]}]})
            shots.append({
                "shot_id": shot_id, "scene_id": scene_id, "duration": 4,
                "shot_size": "close", "camera_angle_deg": 0, "camera_move": "fixed",
                "primary_action": "甲点头", "characters": ["CHR-001"], "props": [],
                "face_count": 1, "speaker_visibility": "in_frame",
                "lip_sync_method": "wav2lip_full_frame",
                "lip_sync": {"method": "wav2lip_full_frame", "tempo": 1.0},
                "dialogue": [{"line_id": f"L{index:02d}", "speaker": "甲", "text": text,
                              "tts": {"duration": 1.5, "tempo": 1.0}}],
                "edit": edit_fixture(),
                "sound": {"environment": []}, "route": "ref2va", "acceptance": ["身份稳定"],
            })
            prompts.append({"episode_id": "EP001", "shot_id": shot_id,
                            "prompt": "画面中只有甲一人，没有第二个人。甲说：「%s」" % text})
        show = {"episode_id": "EP001", "shots": shots}
        script = {"episode_id": "EP001", "scenes": scenes}
        self.assertEqual(contracts.validate_shot_contract(show, script, canon_fixture()), [])
        self.assertEqual(contracts.validate_prompt_contract([show], prompts), [])
        self.assertEqual(len(prompts), 20)

    def test_hand_and_multi_speaker_fields_are_required(self):
        show = show_fixture()
        shot = show["shots"][0]
        shot["primary_action"] = "甲把信递给乙"
        errors = contracts.validate_shot_contract(show, script_fixture(), canon_fixture())
        self.assertTrue(any("hand_constraints" in error for error in errors))
        shot["hand_constraints"] = "只有两只手：甲右手递信，乙左手接信"
        shot["characters"] = ["CHR-001", "CHR-002"]
        shot["face_count"] = 2
        errors = contracts.validate_shot_contract(show, script_fixture(), canon_fixture())
        self.assertTrue(any("face_count" in error or "单人单脸" in error for error in errors))

    def test_three_person_dialogue_is_hard_failure(self):
        self.assertTrue(contracts.lip_sync_errors(3, 3, ""))
        self.assertTrue(contracts.lip_sync_errors(3, 3, "native_time_alignment"))
        self.assertTrue(contracts.lip_sync_errors(3, 3, "speaker_crop_composite"))
        self.assertEqual(contracts.lip_sync_errors(1, 1, "wav2lip_full_frame"), [])

    def test_coverage_plan_contract(self):
        show = show_fixture()
        plan = {"episode_id": "EP001", "scenes": [{
            "scene_id": "EP001-SC001", "axis_id": "EP001-SC001-AXIS",
            "master_shot": "EP001-S001",
            "shots": [{"shot_id": "EP001-S001", "role": "master"}],
            "cuts": [],
        }]}
        self.assertEqual(contracts.validate_coverage_contract(plan, show), [])
        plan["scenes"][0]["master_shot"] = "EP001-S999"
        self.assertTrue(contracts.validate_coverage_contract(plan, show))

    def test_lipsync_and_cut_evidence(self):
        good_lipsync = {
            "status": "PASS", "method": "wav2lip_full_frame",
            "face_count_min": 1, "face_count_max": 1, "mouth_visibility": 0.98,
            "tempo": 1.0, "asr_similarity": 0.97, "identity": "PASS", "artifacts": [],
        }
        self.assertEqual(contracts.lipsync_evidence_errors(good_lipsync), [])
        bad = dict(good_lipsync, face_count_max=2)
        self.assertTrue(contracts.lipsync_evidence_errors(bad))
        pending = dict(good_lipsync, asr_similarity=None)
        self.assertTrue(contracts.lipsync_evidence_errors(pending))
        self.assertEqual(contracts.lipsync_evidence_errors(pending, require_asr=False), [])
        good_cut = {
            "from_shot": "S1", "to_shot": "S2", "status": "PASS",
            "handle_in_frames": 8, "handle_out_frames": 10,
            "screen_direction": {"ok": True}, "eyeline": {"ok": True},
            "light": {"ok": True}, "prop_state": {"ok": True},
            "audio": {"room_tone_continuous": True, "click": False, "gap_frames": 0},
        }
        self.assertEqual(contracts.cut_evidence_errors(good_cut), [])
        broken = dict(good_cut, audio={"room_tone_continuous": False, "click": True, "gap_frames": 20})
        self.assertTrue(contracts.cut_evidence_errors(broken))

    def test_asset_content_qa_and_approved_deviation(self):
        manifest = {"assets": [{"asset_id": "CHR-001", "kind": "character"}]}
        qa = {"assets": [{
            "asset_id": "CHR-001", "single_subject": True,
            "checks": {"identity": "FAIL", "shape": "PASS", "no_text_watermark": "PASS", "hands": "PASS"},
            "approved_deviations": [],
        }]}
        self.assertTrue(contracts.asset_qa_errors(manifest, qa))
        qa["assets"][0]["approved_deviations"] = [{"check": "identity", "approved_by": "agent", "reason": "approved"}]
        self.assertEqual(contracts.asset_qa_errors(manifest, qa), [])
        qa["assets"][0]["checks"]["no_text_watermark"] = "FAIL"
        self.assertTrue(any("裁除" in error for error in contracts.asset_qa_errors(manifest, qa)))

    def test_delivery_rejects_unlisted_and_state_mismatch(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            delivery = project / "delivery"
            delivery.mkdir()
            video = delivery / "final.mp4"
            video.write_bytes(b"video")
            digest = hashlib.sha256(b"video").hexdigest()
            (delivery / "manifest.json").write_text(json.dumps({
                "project": {"project_id": "p1"},
                "files": [{"path": "delivery/final.mp4", "sha256": digest}],
            }), encoding="utf-8")
            (delivery / "checksums.sha256").write_text(digest + "  delivery/final.mp4\n", encoding="utf-8")
            (project / "project.json").write_text(json.dumps({"project_id": "p1"}), encoding="utf-8")
            state = {"current_stage": 18, "stages": [{"id": i, "status": "passed"} for i in range(1, 19)]}
            (project / "pipeline_state.json").write_text(json.dumps(state), encoding="utf-8")
            self.assertEqual(contracts.delivery_errors(project, True), [])
            (delivery / "unlisted.txt").write_text("bad", encoding="utf-8")
            self.assertTrue(any("未列出" in error for error in contracts.delivery_errors(project, True)))
            (delivery / "unlisted.txt").unlink()
            state["stages"][17]["status"] = "running"
            (project / "pipeline_state.json").write_text(json.dumps(state), encoding="utf-8")
            self.assertTrue(any("18 阶段" in error for error in contracts.delivery_errors(project, True)))

    def test_final_review_requires_media_evidence(self):
        self.assertTrue(contracts.final_evidence_errors({}))
        evidence = {
            "media_probe": {"status": "PASS"},
            "frame_review": {"status": "PASS_WITH_NOTES"},
            "asr_review": {"status": "PASS", "similarity": 0.89},
        }
        self.assertEqual(contracts.final_evidence_errors(evidence), [])
        evidence["asr_review"]["similarity"] = 0.86
        self.assertTrue(contracts.final_evidence_errors(evidence))

    def test_tts_route_engine_and_tags(self):
        line = {"tts": {"engine": "IndexTTS-2.5"}}
        self.assertEqual(contracts.tts_route_errors(line), [])
        line["tts"] = {"engine": "FishAudio S2-Pro", "tags": ["[laugh]"]}
        self.assertEqual(contracts.tts_route_errors(line), [])
        line["tts"] = {"engine": "IndexTTS-2.5", "tags": ["[sigh]"]}
        self.assertTrue(any("FishAudio S2-Pro" in error for error in contracts.tts_route_errors(line)))
        line["tts"] = {"engine": "VoxCPM2"}
        self.assertTrue(any("音色库" in error for error in contracts.tts_route_errors(line)))
        line["tts"] = {"engine": "CosyVoice3"}
        self.assertTrue(any("tts.engine" in error for error in contracts.tts_route_errors(line)))
        line["tts"] = {"engine": "FishAudio S2-Pro", "tags": ["[cry]"]}
        self.assertTrue(any("[cry]" in error for error in contracts.tts_route_errors(line)))

    def test_voice_and_emotion_library_contracts(self):
        voices = {"voices": [{
            "voice_id": "VOICE-01", "engine": "Qwen3-TTS VoiceDesign",
            "description": "沙哑男声", "path": "production/voices/one.wav",
        }]}
        self.assertEqual(contracts.voice_library_errors(voices), [])
        voices["voices"].append(dict(voices["voices"][0]))
        self.assertTrue(any("重复" in error for error in contracts.voice_library_errors(voices)))
        voices["voices"] = [{"voice_id": "V1", "engine": "IndexTTS-2.5"}]
        errors = contracts.voice_library_errors(voices)
        self.assertTrue(any("engine" in error for error in errors))
        self.assertTrue(any("description" in error or "声线" in error for error in errors))
        self.assertTrue(any("path" in error for error in errors))
        emotions = {"emotions": [{"emotion_id": "E1", "label": "冷笑", "path": "e1.wav"}]}
        self.assertEqual(contracts.emotion_library_errors(emotions), [])
        emotions["emotions"][0]["label"] = ""
        self.assertTrue(contracts.emotion_library_errors(emotions))

    def test_sfx_plan_contract(self):
        plan = {"items": [{
            "sfx_id": "SFX-01", "prompt": "一记清脆耳光", "duration": 1.5,
            "start_seconds": 2.0, "sample_rate": 48000, "kind": "foley",
            "engine": "MOSS-SoundEffect v2.0",
        }]}
        self.assertEqual(contracts.sfx_plan_errors(plan), [])
        plan["items"][0]["duration"] = 31
        self.assertTrue(any("30" in error for error in contracts.sfx_plan_errors(plan)))
        plan["items"][0]["duration"] = 1.5
        plan["items"][0]["sample_rate"] = 44100
        self.assertTrue(any("48000" in error for error in contracts.sfx_plan_errors(plan)))
        plan["items"][0]["sample_rate"] = 48000
        plan["items"][0]["prompt"] = ""
        self.assertTrue(any("提示词" in error for error in contracts.sfx_plan_errors(plan)))

    def test_smoke_candidate_prefers_marked_short_chinese_shot(self):
        def shot(shot_id, text, characters, acceptance, duration=4):
            return {"shot_id": shot_id, "duration": duration, "characters": characters,
                    "dialogue": [{"speaker": "甲", "text": text}], "acceptance": acceptance}

        shows = [
            {"episode_id": "EP001", "shots": [
                shot("S001", "这一句对白明显太长超过五秒的估算上限需要排除", ["CHR-001"], []),
                shot("S002", "你终于来了。", ["CHR-001", "CHR-002"], []),
                shot("S003", "你终于来了。", ["CHR-001"], []),
                shot("S004", "走吧。", ["CHR-001"], ["smoke_candidate"]),
            ]},
        ]
        self.assertEqual(contracts.smoke_candidate(shows)["shot_id"], "S004")
        self.assertEqual(contracts.smoke_candidate_errors(shows), [])
        long_take = [{"episode_id": "EP001", "shots": [
            shot("S001", "走吧。", ["CHR-001"], ["smoke_candidate"], duration=8)]}]
        self.assertIsNone(contracts.smoke_candidate(long_take))
        self.assertTrue(any("3–5" in error for error in contracts.smoke_candidate_errors(long_take)))
        self.assertTrue(contracts.smoke_candidate_errors([{"episode_id": "EP001", "shots": []}]))
        english = [{"episode_id": "EP001", "shots": [shot("S001", "Hello there.", ["CHR-001"], [])]}]
        self.assertIsNone(contracts.smoke_candidate(english))


if __name__ == "__main__":
    unittest.main()