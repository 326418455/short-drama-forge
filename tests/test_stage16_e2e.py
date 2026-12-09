"""End-to-end stage 16 regression on synthetic media (real ffmpeg, stub ASR).

The test builds a throwaway project with two tiny generated clips, one cut
record, one MOSS SFX wav and a stub ASR adapter, then runs the real
``stage_run(project, 16)`` dispatch.  It exercises the whole post chain:
per-line Wav2Lip lookup, ASR evidence refresh, frame-exact trim, concat,
SFX mix, loudnorm and final media/ASR review.

No real H3 / IndexTTS / Wav2Lip / MOSS backend is called.
"""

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
import media_evidence
from audio_timeline import aligned_voice
from configuration import load_configuration
from lipsync_processing import input_fingerprint
from pipeline_io import read_json, write_json

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
REQUIRES_AV = unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg/ffprobe required")

FPS = 24
SOURCE_SECONDS = 2.0        # 48 frames per synthetic clip
CUT_IN, CUT_OUT = 4, 44     # 40 frames => 1.6667 s per shot
LINE_ONE = "你好，世界。"
LINE_TWO = "别走。"
SFX_ID = "SFX-001"


def _ffmpeg(args):
    subprocess.run([FFMPEG, "-y", *args], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _make_clip(path, color):
    path.parent.mkdir(parents=True, exist_ok=True)
    _ffmpeg([
        "-f", "lavfi", "-i", "color=c=%s:s=320x240:r=%d:d=%.3f" % (color, FPS, SOURCE_SECONDS),
        "-f", "lavfi", "-i", "sine=frequency=440:duration=%.3f" % SOURCE_SECONDS,
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path),
    ])


def _make_wav(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    _ffmpeg(["-f", "lavfi", "-i", "sine=frequency=880:duration=1.000",
             "-ar", "48000", "-ac", "2", str(path)])


def _shot(shot_id, sequence, text):
    return {
        "shot_id": shot_id,
        "scene_id": "EP001-SC001",
        "duration": (CUT_OUT - CUT_IN) / FPS,
        "characters": ["CHR-001"],
        "props": [],
        "dialogue": [{
            "line_id": "L%02d" % sequence,
            "speaker": "CHR-001",
            "text": text,
            "tts": {"engine": "IndexTTS-2.5", "duration": 1.0,
                    "path": "production/tts/EP001/L%02d.wav" % sequence},
        }],
        "edit": {
            "role": "single", "sequence": sequence,
            "cut_in": {"type": "action_cut", "match_on": "action",
                       "handle_frames": 8, "cut_frame": CUT_IN},
            "cut_out": {"type": "action_cut", "match_on": "gesture",
                        "handle_frames": 10, "cut_frame": CUT_OUT},
            "screen_direction": "left_to_right", "axis_id": "EP001-AXIS",
            "audio_bridge": "j_cut", "ambience": "room_tone_continue",
        },
    }


def _lipsync_evidence(shot_id, line_id):
    return {
        "shot_id": shot_id, "line_id": line_id,
        "method": "wav2lip_full_frame",
        "face_count_min": 1, "face_count_max": 1,
        "mouth_visibility": 0.98, "tempo": 1.0,
        "identity": "PASS", "artifacts": [],
        "status": "PENDING_REVIEW",
        "note": "stage 15 handed off; stage 16 attaches per-line ASR",
    }


def _cut_record(from_id, to_id):
    return {
        "cut_id": "%s-to-%s" % (from_id, to_id),
        "from_shot": from_id, "to_shot": to_id, "episode_id": "EP001",
        "cut_frame": 48, "type": "action_cut", "match_on": "action",
        "handle_in_frames": 8, "handle_out_frames": 10,
        "screen_direction": {"ok": True}, "eyeline": {"ok": True},
        "light": {"ok": True}, "prop_state": {"ok": True},
        "audio": {"room_tone_continuous": True, "click": False, "gap_frames": 0},
        "status": "PASS",
    }


def _write_stub_asr(root):
    stub = root / "stub_asr.py"
    stub.write_text(
        "import json, os, pathlib, sys\n"
        "mapping = json.loads(pathlib.Path(os.environ['E2E_ASR_MAP']).read_text(encoding='utf-8'))\n"
        "video = pathlib.Path(sys.argv[1])\n"
        "output = pathlib.Path(sys.argv[2])\n"
        "text = mapping.get(video.stem, '')\n"
        "output.parent.mkdir(parents=True, exist_ok=True)\n"
        "output.write_text(json.dumps({'text': text}, ensure_ascii=False), encoding='utf-8')\n"
        "print(json.dumps({'text': text}, ensure_ascii=False))\n",
        encoding="utf-8",
    )
    return stub


def _build_project(root, with_lipsync=True):
    project = root / "project"
    shots = [_shot("EP001-S001", 1, LINE_ONE), _shot("EP001-S002", 2, LINE_TWO)]

    write_json(project / "project.json", {"project_id": "e2e", "format": {"fps": FPS}})
    write_json(project / "production/smoke/receipt.json", {"audio_policy": "native"})
    write_json(project / "episodes/EP001/show.json",
               {"episode_id": "EP001", "shots": shots})
    env = _asr_env(root)

    for index, shot in enumerate(shots, 1):
        shot_id = shot["shot_id"]
        source = project / "production/videos/EP001" / (shot_id + ".mp4")
        _make_clip(source, "red" if index == 1 else "blue")
        write_json(project / "qa/shots" / (shot_id + ".json"), {
            "episode_id": "EP001", "shot_id": shot_id, "status": "PASS",
            "path": str(source.relative_to(project)),
        })
        _make_wav(project / shot["dialogue"][0]["tts"]["path"])
        write_json(project / "qa/lipsync/EP001" / (shot_id + ".json"),
                   _lipsync_evidence(shot_id, "L%02d" % index))
        if with_lipsync:
            target = project / "production/lipsync/EP001" / (shot_id + ".mp4")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            # The backend is a documented fixture; all media/timing operations
            # below still use real ffmpeg and real PCM files.
            with mock.patch.dict(os.environ, env, clear=False):
                settings = load_configuration()["postprocess"]
                audio = aligned_voice(pipeline, project, shot, source, SOURCE_SECONDS, 0.2)
                receipt = {"fingerprint": input_fingerprint(pipeline, source, audio, FPS, settings, ""),
                           "source_sha256": pipeline.sha256_file(source),
                           "audio_sha256": pipeline.sha256_file(audio),
                           "video_sha256": pipeline.sha256_file(target),
                           "face_review": _lipsync_evidence(shot_id, "L%02d" % index)}
                write_json(target.with_suffix(".json"), receipt)

    write_json(project / "qa/cuts/EP001-S001-to-EP001-S002.json",
               _cut_record("EP001-S001", "EP001-S002"))

    _make_wav(project / "production/sfx/EP001" / (SFX_ID + ".wav"))
    write_json(project / "production/sfx/plan.json", {"items": [{
        "sfx_id": SFX_ID, "episode_id": "EP001", "scene_id": "EP001-SC001",
        "kind": "effect", "prompt": "雨夜雷声与远处脚步", "duration": 1.0,
        "start_seconds": 0.2, "engine": "MOSS-SoundEffect v2.0",
        "sample_rate": 48000,
        "path": "production/sfx/EP001/%s.wav" % SFX_ID,
    }]})

    return project, shots


def _asr_env(root):
    config = root / "test-config.jsonc"
    write_json(config, {"postprocess": {"mouth_only_blend": False},
                        "remote_media": {"model_revision": ""}})
    mapping = root / "asr-map.json"
    mapping.write_text(json.dumps({
        "EP001-S001": LINE_ONE,
        "EP001-S002": LINE_TWO,
        "final": LINE_ONE + LINE_TWO,
        "EP001": LINE_ONE + LINE_TWO,
    }, ensure_ascii=False), encoding="utf-8")
    stub = _write_stub_asr(root)
    template = '"%s" "%s" "{video}" "{output}"' % (sys.executable, stub.as_posix())
    return {
        "STORY2DRAMA_CONFIG": str(config),
        "STORY2DRAMA_ASR_COMMAND": template,
        "STORY2DRAMA_WAV2LIP_COMMAND": "",
        "STORY2DRAMA_FACE_REVIEW_COMMAND": "",
        "STORY2DRAMA_SFX_COMMAND": "",
        "STORY2DRAMA_INDEXTTS_COMMAND": "",
        "STORY2DRAMA_FISH_COMMAND": "",
        "STORY2DRAMA_TTS_COMMAND": "",
        "E2E_ASR_MAP": str(mapping),
    }


@REQUIRES_AV
class Stage16EndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_full_post_chain_produces_verified_final(self):
        project, shots = _build_project(self.root)
        env = _asr_env(self.root)

        with mock.patch.dict(os.environ, env, clear=False):
            outputs = pipeline.stage_run(project, 16)

        self.assertIn("delivery/final.mp4", outputs)
        self.assertIn("delivery/editing-sheet.json", outputs)
        final = project / "delivery/final.mp4"
        self.assertTrue(final.is_file())

        sheet = read_json(project / "delivery/editing-sheet.json")
        self.assertTrue(sheet["strict_edit"])
        self.assertEqual(sheet["audio_policy"], "native")
        self.assertEqual(sheet["audio_routing"]["dialogue_primary"], "IndexTTS-2.5")
        self.assertEqual(sheet["audio_routing"]["dialogue_expressive"], "FishAudio S2-Pro")
        self.assertEqual(sheet["audio_routing"]["foley"], "MOSS-SoundEffect v2.0")
        self.assertEqual(sheet["sfx_manifest"], "production/sfx/manifest.json")
        self.assertEqual(len(sheet["shots"]), len(shots))
        for shot in shots:
            trim = sheet["trim"]["EP001/" + shot["shot_id"]]
            self.assertEqual(trim["mode"], "explicit_frames")
            self.assertEqual((trim["in_frame"], trim["out_frame"]), (CUT_IN, CUT_OUT))

        for shot in shots:
            evidence = read_json(project / "qa/lipsync/EP001" / (shot["shot_id"] + ".json"))
            self.assertEqual(evidence["status"], "PASS")
            self.assertGreaterEqual(evidence["asr_similarity"], 0.90)

        sfx = read_json(project / "production/sfx/manifest.json")
        self.assertEqual(sfx["status"], "READY")
        self.assertEqual(sfx["sample_rate"], 48000)
        self.assertEqual([item["sfx_id"] for item in sfx["items"]], [SFX_ID])

        final_evidence = read_json(project / "qa/final-evidence.json")
        self.assertEqual(final_evidence["status"], "PASS")
        self.assertEqual(final_evidence["asr_review"]["similarity"], 1.0)
        self.assertEqual(final_evidence["frame_review"]["status"], "PASS")

        probe = media_evidence.probe_video(final, FFPROBE)
        self.assertTrue(probe["media_ok"])
        expected = (CUT_OUT - CUT_IN) / FPS * len(shots)
        self.assertAlmostEqual(probe["duration"], expected, delta=0.35)
        self.assertEqual(probe["actual_frames"], (CUT_OUT - CUT_IN) * len(shots))
        self.assertTrue((project / "delivery/episodes/EP001.mp4").is_file())
        subtitle = (project / "delivery/subtitles/EP001.srt").read_text(encoding="utf-8")
        self.assertIn(LINE_ONE, subtitle)
        self.assertIn("00:00:00,033 --> 00:00:01,033", subtitle)
        self.assertEqual((project / "delivery/final.srt").read_text(encoding="utf-8"), subtitle)
        self.assertEqual(sheet["dialogue_source"], "aligned_per_line_tts")
        self.assertNotIn(".postprocess-work", json.dumps(final_evidence))
        # Burned captions are visibly present on an otherwise solid test clip.
        frame = self.root / "caption.png"
        _ffmpeg(["-ss", "0.5", "-i", str(final), "-frames:v", "1", str(frame)])
        from PIL import Image
        pixels = Image.open(frame).convert("RGB")
        self.assertTrue(any(min(pixel) > 180 for pixel in pixels.getdata()))

    def test_failed_final_review_preserves_previous_delivery(self):
        project, _ = _build_project(self.root)
        previous = project / "delivery/final.mp4"
        previous.parent.mkdir(parents=True, exist_ok=True)
        previous.write_bytes(b"previous-successful-delivery")
        with mock.patch.dict(os.environ, _asr_env(self.root), clear=False), \
                mock.patch.object(pipeline, "final_video_evidence", return_value={"status": "FAIL"}):
            with self.assertRaises(pipeline.StageBlocked) as caught:
                pipeline.stage_run(project, 16)
        self.assertIn("成片检查未通过", caught.exception.reason)
        self.assertEqual(previous.read_bytes(), b"previous-successful-delivery")

    def test_legacy_shots_without_edit_still_require_passing_lip_evidence(self):
        project, shots = _build_project(self.root)
        for shot in shots:
            del shot["edit"]
        write_json(project / "episodes/EP001/show.json", {"episode_id": "EP001", "shots": shots})
        path = project / "qa/lipsync/EP001" / (shots[0]["shot_id"] + ".json")
        evidence = read_json(path)
        evidence.update(face_count_max=2, status="FAIL")
        write_json(path, evidence)
        previous = project / "delivery/final.mp4"
        previous.parent.mkdir(parents=True, exist_ok=True)
        previous.write_bytes(b"previous-successful-delivery")
        with mock.patch.dict(os.environ, _asr_env(self.root), clear=False), \
                mock.patch.object(pipeline, "_refresh_lipsync_evidence", return_value=[]):
            with self.assertRaises(pipeline.StageBlocked) as caught:
                pipeline.stage_run(project, 16)
        self.assertIn("口型或剪辑证据未通过", caught.exception.reason)
        self.assertEqual(previous.read_bytes(), b"previous-successful-delivery")

    def test_legacy_shots_can_publish_without_fabricating_cut_evidence(self):
        project, shots = _build_project(self.root)
        for shot in shots:
            del shot["edit"]
        write_json(project / "episodes/EP001/show.json", {"episode_id": "EP001", "shots": shots})
        shutil.rmtree(project / "qa/cuts")
        with mock.patch.dict(os.environ, _asr_env(self.root), clear=False):
            pipeline.stage_run(project, 16)
        self.assertEqual(media_evidence.probe_video(project / "delivery/final.mp4", FFPROBE)["actual_frames"], 96)
        self.assertFalse((project / "qa/cuts").exists())

    def test_zero_db_sfx_has_six_db_more_level_than_minus_six(self):
        import math
        import wave
        from array import array
        from postprocess import _mix_pcm
        project = self.root / "project"
        sound = project / "production/sfx/S1.wav"
        sound.parent.mkdir(parents=True)
        source_samples = array("h", [int(4000 * math.sin(2 * math.pi * 440 * n / 48000)) for n in range(48000)])
        with wave.open(str(sound), "wb") as wav:
            wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            wav.writeframes(source_samples.tobytes())
        program = project / "silent.wav"
        with wave.open(str(program), "wb") as wav:
            wav.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\0" * (48000 * 4))
        levels = []
        for gain in (0, -6):
            output = project / ("gain%s.wav" % gain)
            _mix_pcm(pipeline, project, FFMPEG, program, output,
                     [{"sfx_id": "S1", "path": "production/sfx/S1.wav", "start_seconds": 0, "gain_db": gain}],
                     1, 48000)
            with wave.open(str(output), "rb") as wav:
                samples = array("h")
                samples.frombytes(wav.readframes(wav.getnframes()))
            levels.append(math.sqrt(sum(sample * sample for sample in samples) / len(samples)))
        self.assertAlmostEqual(20 * math.log10(levels[0] / levels[1]), 6, delta=0.02)

    def test_successful_publication_backs_up_previous_delivery(self):
        project, _ = _build_project(self.root)
        previous = project / "delivery/final.mp4"
        previous.parent.mkdir(parents=True, exist_ok=True)
        previous.write_bytes(b"previous-successful-delivery")
        with mock.patch.dict(os.environ, _asr_env(self.root), clear=False):
            pipeline.stage_run(project, 16)
        backups = list(project.glob("backup/*/delivery/final.mp4"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b"previous-successful-delivery")
        self.assertNotEqual(previous.read_bytes(), b"previous-successful-delivery")

    def test_two_episodes_with_identical_shot_ids_keep_distinct_clips_and_subtitles(self):
        import copy
        project, first = _build_project(self.root)
        second = copy.deepcopy(first)
        env = _asr_env(self.root)
        for index, shot in enumerate(second, 1):
            shot_id = shot["shot_id"]  # Deliberately repeated in the second episode.
            shot["scene_id"] = "EP002-SC001"
            shot["dialogue"][0]["tts"]["path"] = "production/tts/EP002/L%02d.wav" % index
            source = project / "production/videos/EP002" / (shot_id + ".mp4")
            target = project / "production/lipsync/EP002" / (shot_id + ".mp4")
            _make_clip(source, "green" if index == 1 else "purple")
            _make_wav(project / shot["dialogue"][0]["tts"]["path"])
            target.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(source, target)
            write_json(project / "qa/shots/EP002" / (shot_id + ".json"), {
                "episode_id": "EP002", "shot_id": shot_id, "path": source.relative_to(project).as_posix(), "status": "PASS"})
            with mock.patch.dict(os.environ, env):
                settings = load_configuration()["postprocess"]
                audio = aligned_voice(pipeline, project, shot, source, SOURCE_SECONDS, 0.2)
                write_json(target.with_suffix(".json"), {
                    "fingerprint": input_fingerprint(pipeline, source, audio, FPS, settings, ""),
                    "video_sha256": pipeline.sha256_file(target), "source_sha256": pipeline.sha256_file(source),
                    "audio_sha256": pipeline.sha256_file(audio), "face_review": _lipsync_evidence(shot_id, "L%02d" % index)})
        write_json(project / "episodes/EP002/show.json", {"episode_id": "EP002", "shots": second})
        data = read_json(project / "project.json"); data["episodes"] = {"count": 2}; write_json(project / "project.json", data)
        cut = _cut_record(second[0]["shot_id"], second[1]["shot_id"]); cut["episode_id"] = "EP002"
        write_json(project / "qa/cuts/EP002/one-to-two.json", cut)
        mapping = json.loads(Path(env["E2E_ASR_MAP"]).read_text(encoding="utf-8"))
        mapping.update(EP002=LINE_ONE + LINE_TWO, final=(LINE_ONE + LINE_TWO) * 2)
        write_json(Path(env["E2E_ASR_MAP"]), mapping)
        with mock.patch.dict(os.environ, env):
            pipeline.stage_run(project, 16)
        sheet = read_json(project / "delivery/editing-sheet.json")
        self.assertEqual(len(sheet["trim"]), 4)
        self.assertEqual(sheet["actual_frames"], 160)
        for episode in ("EP001", "EP002"):
            self.assertEqual(media_evidence.probe_video(project / "delivery/episodes" / (episode + ".mp4"), FFPROBE)["actual_frames"], 80)
            self.assertIn(LINE_ONE, (project / "delivery/subtitles" / (episode + ".srt")).read_text(encoding="utf-8"))
        first_clip = project / "production/postprocess/clips/EP001" / (first[0]["shot_id"] + ".mp4")
        second_clip = project / "production/postprocess/clips/EP002" / (second[0]["shot_id"] + ".mp4")
        self.assertNotEqual(pipeline.sha256_file(first_clip), pipeline.sha256_file(second_clip))

    def test_dialogue_shot_without_wav2lip_output_blocks(self):
        project, _ = _build_project(self.root, with_lipsync=False)
        env = _asr_env(self.root)

        with mock.patch.dict(os.environ, env, clear=False):
            with self.assertRaises(pipeline.StageBlocked) as caught:
                pipeline.stage_run(project, 16)

        self.assertIn("Wav2Lip", caught.exception.reason)
        self.assertFalse((project / "delivery/final.mp4").exists())


if __name__ == "__main__":
    unittest.main()
