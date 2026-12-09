import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import novel_to_drama as pipeline
from pipeline_io import read_json, write_json


def shot(shot_id, scene_id, sequence):
    return {
        "shot_id": shot_id,
        "scene_id": scene_id,
        "duration": 4,
        "characters": ["CHR-001"],
        "props": [],
        "dialogue": [],
        "sound": "room_tone",
        "route": "i2va",
        "acceptance": {},
        "edit": {
            "role": "single", "sequence": sequence,
            "cut_in": {"type": "action_cut", "match_on": "action",
                       "action_phase": "mid", "handle_frames": 8},
            "cut_out": {"type": "action_cut", "match_on": "gesture",
                        "action_phase": "late", "handle_frames": 10},
            "screen_direction": "left_to_right",
            "axis_id": scene_id + "-AXIS",
            "audio_bridge": "j_cut", "ambience": "room_tone_continue",
        },
    }


def valid_cut(from_id, to_id, episode_id):
    return {
        "cut_id": "%s-to-%s" % (from_id, to_id),
        "from_shot": from_id, "to_shot": to_id, "episode_id": episode_id,
        "cut_frame": 48, "type": "action_cut", "match_on": "action",
        "handle_in_frames": 8, "handle_out_frames": 10,
        "screen_direction": {"ok": True}, "eyeline": {"ok": True},
        "light": {"ok": True}, "prop_state": {"ok": True},
        "audio": {"room_tone_continuous": True, "click": False, "gap_frames": 0},
        "status": "PASS",
    }


class CutEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name)
        self.pairs = [
            (shot("EP001-S001", "EP001-SC001", 1), self.project / "s1.mp4"),
            (shot("EP001-S002", "EP001-SC001", 2), self.project / "s2.mp4"),
            (shot("EP002-S001", "EP002-SC001", 1), self.project / "s3.mp4"),
        ]

    def tearDown(self):
        self.tmp.cleanup()

    def test_non_blocking_writes_templates_per_episode(self):
        errors = pipeline._cut_evidence_review(self.project, self.pairs, block=False)
        self.assertEqual(errors, [])
        created = sorted(path.stem for path in (self.project / "qa/cuts").rglob("*.json"))
        self.assertEqual(created, ["EP001-S001-to-EP001-S002"])
        record = read_json(self.project / "qa/cuts/EP001/EP001-S001-to-EP001-S002.json")
        self.assertEqual(record["status"], "PENDING_REVIEW")

    def test_blocking_reports_missing_templates(self):
        errors = pipeline._cut_evidence_review(self.project, self.pairs, block=True)
        self.assertEqual(len(errors), 1)
        self.assertTrue(all("缺少 qa/cuts" in error for error in errors))

    def test_blocking_passes_with_valid_records(self):
        write_json(self.project / "qa/cuts/EP001-S001-to-EP001-S002.json",
                   valid_cut("EP001-S001", "EP001-S002", "EP001"))
        errors = pipeline._cut_evidence_review(self.project, self.pairs, block=True)
        self.assertEqual(errors, [])

    def test_edit_sort_key_keeps_episodes_apart(self):
        self.assertLess(pipeline._edit_sort_key(shot("EP001-S009", "EP001-SC001", 9)),
                        pipeline._edit_sort_key(shot("EP002-S001", "EP002-SC001", 1)))

    def test_shot_trim_prefers_explicit_frames_and_falls_back_to_full_clip(self):
        original = pipeline.media_evidence.probe_video
        pipeline.media_evidence.probe_video = lambda *args, **kwargs: {"actual_frames": 100}
        try:
            explicit = shot("EP001-S001", "EP001-SC001", 1)
            explicit["edit"]["cut_in"]["cut_frame"] = 8
            explicit["edit"]["cut_out"]["cut_frame"] = 80
            trim = pipeline._shot_trim(self.project, explicit, self.project / "s1.mp4", 24)
            self.assertEqual((trim["mode"], trim["in_frame"], trim["out_frame"]),
                             ("explicit_frames", 8, 80))
            fallback = pipeline._shot_trim(self.project, shot("EP001-S002", "EP001-SC001", 2),
                                           self.project / "s2.mp4", 24)
            self.assertEqual((fallback["mode"], fallback["in_frame"]), ("full_clip", 0))
        finally:
            pipeline.media_evidence.probe_video = original


class AudioAssetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_voice_library_ready_from_existing_base_voice(self):
        voice = self.project / "production/voices/V1.wav"
        voice.parent.mkdir(parents=True)
        voice.write_bytes(b"RIFF")
        write_json(self.project / "production/voices/plan.json", {"voices": [{
            "voice_id": "V1", "engine": "VoxCPM2", "description": "沙哑男声",
            "path": "production/voices/V1.wav",
        }]})
        result = pipeline.ensure_voice_assets(self.project)
        self.assertEqual(result["status"], "READY")
        self.assertEqual(result["voices"][0]["engine"], "VoxCPM2")
        self.assertTrue((self.project / "production/voices/manifest.json").is_file())

    def test_voice_library_blocks_when_audio_missing_without_command(self):
        write_json(self.project / "production/voices/plan.json", {"voices": [{
            "voice_id": "V1", "engine": "VoxCPM2", "description": "沙哑男声",
            "path": "production/voices/V1.wav",
        }]})
        with mock.patch.dict(os.environ, {"STORY2DRAMA_VOICE_COMMAND": ""}):
            with self.assertRaises(pipeline.StageBlocked):
                pipeline.ensure_voice_assets(self.project)

    def test_sfx_assets_skip_legacy_project_and_ready_with_existing_wav(self):
        self.assertEqual(pipeline.ensure_sfx_assets(self.project)["status"], "SKIPPED")
        wav = self.project / "production/sfx/EP001/S1.wav"
        wav.parent.mkdir(parents=True)
        wav.write_bytes(b"RIFF")
        write_json(self.project / "production/sfx/plan.json", {"items": [{
            "sfx_id": "S1", "episode_id": "EP001", "prompt": "雨夜雷声",
            "duration": 2.0, "sample_rate": 48000, "path": "production/sfx/EP001/S1.wav",
        }]})
        result = pipeline.ensure_sfx_assets(self.project)
        self.assertEqual(result["status"], "READY")
        self.assertEqual(result["items"][0]["engine"], "MOSS-SoundEffect v2.0")

    def test_mix_sfx_builds_silent_bed_for_video_without_audio(self):
        video = self.project / "delivery/final.mp4"
        video.parent.mkdir(parents=True)
        video.write_bytes(b"video")
        sfx = self.project / "production/sfx/S1.wav"
        sfx.parent.mkdir(parents=True)
        sfx.write_bytes(b"RIFF")
        manifest = {"items": [{"sfx_id": "S1", "path": "production/sfx/S1.wav",
                               "start_seconds": 1.0, "gain_db": -6, "status": "READY"}]}
        captured = {}
        original_probe = pipeline.media_evidence.probe_video
        original_run = pipeline.run_command

        def fake_run(command, timeout=0):
            captured["command"] = command
            Path(command[-1]).write_bytes(b"out")
            return 0, "", ""

        pipeline.media_evidence.probe_video = lambda *args, **kwargs: {"has_audio": False}
        pipeline.run_command = fake_run
        try:
            result, errors = pipeline._mix_sfx(self.project, video, "ffmpeg", manifest)
        finally:
            pipeline.media_evidence.probe_video = original_probe
            pipeline.run_command = original_run
        self.assertEqual(errors, [])
        self.assertEqual(result, self.project / "delivery/final-with-sfx.mp4")
        command = " ".join(captured["command"])
        self.assertIn("anullsrc", command)
        self.assertIn("[2:a]", command)
        self.assertIn("adelay=delays=1000", command)
        self.assertIn("amix=inputs=2", command)
        self.assertIn("alimiter=limit=0.95", command)

    def test_voice_library_blocks_path_traversal(self):
        write_json(self.project / "production/voices/plan.json", {"voices": [{
            "voice_id": "V1", "engine": "VoxCPM2", "description": "沙哑男声",
            "path": "../escaped/V1.wav",
        }]})
        with self.assertRaises(pipeline.StageBlocked):
            pipeline.ensure_voice_assets(self.project)

    def test_tts_dangling_ref_is_blocked(self):
        episodes = [{"episode_id": "EP001", "shots": [{
            "shot_id": "S001", "characters": ["C1"],
            "dialogue": [{"line_id": "L01", "speaker": "阿红", "text": "别动。",
                          "tts": {"engine": "IndexTTS-2.5", "ref": "production/voices/missing.wav"}}],
        }]}]
        with self.assertRaises(pipeline.StageBlocked) as caught:
            pipeline.ensure_tts_assets(self.project, episodes)
        self.assertIn("音色参考文件缺失", caught.exception.reason)


class ValidateProjectTest(unittest.TestCase):
    def test_corrupt_json_reports_fail_instead_of_raising(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / "canon.json").write_text("{not json", encoding="utf-8")
            result = pipeline.validate_project(project)
        self.assertEqual(result["status"], "FAIL")
        self.assertTrue(any("无法读取或解析" in error for error in result["errors"]))


if __name__ == "__main__":
    unittest.main()
