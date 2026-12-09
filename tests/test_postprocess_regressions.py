"""Regressions for configuration privacy, episode collisions and timing/rollback."""

import json
import os
import shutil
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import artifact_versions
import novel_to_drama as pipeline
from audio_timeline import aligned_voice, effective_dialogue_lead
from configuration import (ConfigurationError, command_template, load_configuration,
                           remote_passwords, strip_json_comments, tool_path)
from pipeline_io import read_json, write_json
from postprocess import collect_shots
from subtitles import (line_cues, resolve_subtitle_font, split_text_chunks,
                       srt_timestamp, visible_text, wrap_caption_lines, write_ass)


class ConfigurationTest(unittest.TestCase):
    def test_comments_preserve_urls_and_escaped_quotes(self):
        source = '{/* a */"url":"https://example.test/a//b",// comment\n"value":"a\\\"//b"}'
        value = json.loads(strip_json_comments(source))
        self.assertEqual(value["url"], "https://example.test/a//b")
        self.assertEqual(value["value"], 'a"//b')

    def test_bad_configuration_does_not_echo_secret_values(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.jsonc"
            path.write_text('{"password":"private-test-credential",oops}', encoding="utf-8")
            with self.assertRaises(ConfigurationError) as caught:
                load_configuration(path)
        self.assertNotIn("private-test-credential", str(caught.exception))
        self.assertIn("test.jsonc", str(caught.exception))

    def test_environment_selected_configuration_merges_commented_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.jsonc"
            path.write_text('// local override\n{"postprocess":{"dialogue_lead_seconds":0.4}}', encoding="utf-8")
            with mock.patch.dict(os.environ, {"STORY2DRAMA_CONFIG": str(path)}):
                value = load_configuration()
        self.assertEqual(value["postprocess"]["dialogue_lead_seconds"], 0.4)
        self.assertEqual(value["postprocess"]["audio_sample_rate"], 48000)

    def test_command_template_expands_portable_python_and_skill_root(self):
        with mock.patch.dict(os.environ, {"STORY2DRAMA_ASR_COMMAND": '"{python}" "{skill_root}/scripts/remote_media.py" asr'}):
            expanded = command_template("STORY2DRAMA_ASR_COMMAND")
        self.assertIn(Path(sys.executable).as_posix(), expanded)
        self.assertIn("scripts/remote_media.py", expanded)
        self.assertNotIn("{python}", expanded)
        self.assertNotIn("{skill_root}", expanded)

    def test_tool_path_from_env_does_not_prepend_skill_root_to_bare_command(self):
        with mock.patch.dict(os.environ, {"FFMPEG_BIN": "nonexistent_ffmpeg_binary_xyz"}):
            resolved = tool_path("FFMPEG_BIN")
        self.assertEqual(resolved, "nonexistent_ffmpeg_binary_xyz")

    def test_remote_passwords_env_override_disables_config_alternates(self):
        cfg = {"ssh_233": {"password": "old", "alternate_passwords": ["alt1", "alt2"]}}
        with mock.patch.dict(os.environ, {"STORY2DRAMA_REMOTE_PASSWORD": "env-secret"}):
            self.assertEqual(remote_passwords(cfg), ["env-secret"])
        env_clean = {k: v for k, v in os.environ.items() if k != "STORY2DRAMA_REMOTE_PASSWORD"}
        with mock.patch.dict(os.environ, env_clean, clear=True):
            self.assertEqual(remote_passwords(cfg), ["old", "alt1", "alt2"])

    def test_h3_output_dir_reads_tool_paths_from_config(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            out = root / "comfy-out"
            out.mkdir()
            cfg = root / "cfg.jsonc"
            cfg.write_text(json.dumps({"tool_paths": {"H3_OUTPUT_DIR": str(out)}}), encoding="utf-8")
            clean_env = {k: v for k, v in os.environ.items()
                         if k not in ("H3LITE_OUTPUT_DIR", "STORY2DRAMA_H3_OUTPUT_DIR", "H3LITE_COMFYUI")}
            clean_env["STORY2DRAMA_CONFIG"] = str(cfg)
            with mock.patch.dict(os.environ, clean_env, clear=True):
                self.assertEqual(pipeline.h3_output_dir(), out.resolve())


class PublicationTest(unittest.TestCase):
    def test_failed_bundle_rename_restores_all_previous_outputs(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            old, evidence = project / "delivery/final.mp4", project / "qa/final.json"
            staged, review = project / "work/final.mp4", project / "work/final.json"
            for path, content in ((old, b"old-video"), (evidence, b"old-review"),
                                  (staged, b"new-video"), (review, b"new-review")):
                path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(content)
            original_replace = artifact_versions.os.replace
            def fail_second(source, target):
                if Path(source) == review:
                    raise OSError("simulated sharing violation")
                return original_replace(source, target)
            with mock.patch.object(artifact_versions.os, "replace", side_effect=fail_second):
                with self.assertRaises(OSError):
                    artifact_versions.publish_bundle(project, [(staged, old), (review, evidence)], "test-run")
            self.assertEqual(old.read_bytes(), b"old-video")
            self.assertEqual(evidence.read_bytes(), b"old-review")
            self.assertEqual(staged.read_bytes(), b"new-video")

    def test_self_publication_cannot_delete_current_file(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder); path = project / "final.mp4"; path.write_bytes(b"current")
            with self.assertRaises(ValueError):
                artifact_versions.publish_file(project, path, path)
            self.assertEqual(path.read_bytes(), b"current")

    def test_backup_and_work_files_do_not_change_pipeline_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder); (project / "script.json").write_text("{}")
            before = pipeline.project_snapshot_hash(project)
            for relative in ("backup/run/delivery/final.mp4", ".postprocess-work/run/final.mp4",
                             "production/lipsync/.work/run/s01.json", "production/videos/.work/run/s01.mp4"):
                path = project / relative; path.parent.mkdir(parents=True); path.write_bytes(b"old")
            self.assertEqual(pipeline.project_snapshot_hash(project), before)

    def test_prune_backups_retains_newest_versions(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            for idx in range(5):
                entry = project / "backup" / ("20261204T00000%dZ-abcd" % idx) / "delivery/final.mp4"
                entry.parent.mkdir(parents=True)
                entry.write_bytes(b"v")
            removed = artifact_versions.prune_backups(project, keep=2)
            self.assertEqual(len(removed), 3)
            remaining = sorted(p.name for p in (project / "backup").iterdir())
            self.assertEqual(remaining, ["20261204T000003Z-abcd", "20261204T000004Z-abcd"])


class EpisodeScopeTest(unittest.TestCase):
    def test_stage15_resolves_existing_videos_and_returns_the_actual_qa_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            for episode in ("EP001", "EP002"):
                source = project / "production/videos" / episode / "s01.mp4"
                source.parent.mkdir(parents=True); source.write_bytes(b"fixture")
                write_json(project / "episodes" / episode / "show.json",
                           {"episode_id": episode, "shots": [{"shot_id": "s01", "scene_id": episode + "-SC001"}]})
            seen = []
            def review(root, video, shot, policy):
                seen.append((video.parent.name, shot["scene_id"]))
                return {"status": "PASS", "path": video.relative_to(root).as_posix()}
            with mock.patch.object(pipeline, "materialize_batch_videos", return_value=[]), \
                    mock.patch.object(pipeline, "media_shot_review", side_effect=review):
                outputs = pipeline.stage_run(project, 15)
            self.assertEqual(seen, [("EP001", "EP001-SC001"), ("EP002", "EP002-SC001")])
            self.assertIn("qa/shots/EP001-s01.json", outputs)
            self.assertIn("qa/shots/EP002-s01.json", outputs)
            self.assertTrue(all((project / path).exists() for path in outputs))

    def test_duplicate_shot_ids_are_resolved_by_their_episodes(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            write_json(project / "project.json", {"episodes": {"count": 2}})
            for episode in ("EP001", "EP002"):
                source = project / "production/videos" / episode / "s01.mp4"
                source.parent.mkdir(parents=True); source.write_bytes(episode.encode())
                write_json(project / "episodes" / episode / "show.json",
                           {"episode_id": episode, "shots": [{"shot_id": "s01", "scene_id": episode + "-SC001"}]})
                write_json(project / "qa/shots" / episode / "s01.json",
                           {"episode_id": episode, "shot_id": "s01", "path": source.relative_to(project).as_posix(), "status": "PASS"})
            _, selected, accepted = collect_shots(pipeline, project)
            self.assertEqual(selected, ["EP001", "EP002"])
            self.assertEqual([path.read_bytes() for _, path in accepted], [b"EP001", b"EP002"])
            self.assertEqual([pipeline._ep_shot_key(shot, path) for shot, path in accepted], ["EP001/s01", "EP002/s01"])
            (project / "qa/shots/EP002/s01.json").unlink()
            with self.assertRaises(pipeline.StageBlocked):
                collect_shots(pipeline, project)

    def test_cut_templates_with_repeated_ids_cannot_overwrite_each_other(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            pairs = [(dict(shot_id=shot, scene_id=episode + "-SC001"), project / episode / (shot + ".mp4"))
                     for episode in ("EP001", "EP002") for shot in ("s01", "s02")]
            pipeline._cut_evidence_review(project, pairs, block=False)
            first = read_json(project / "qa/cuts/EP001/s01-to-s02.json")
            second = read_json(project / "qa/cuts/EP002/s01-to-s02.json")
            self.assertEqual((first["episode_id"], second["episode_id"]), ("EP001", "EP002"))


class SubtitleTimingTest(unittest.TestCase):
    def test_measured_sentence_uses_the_same_lead_and_trim(self):
        cues = line_cues({"line_id": "L1", "text": "[whisper]别走。"}, 1.2, 0.2, 0.1, 2)
        self.assertAlmostEqual(cues[0]["start"], 0.1)
        self.assertAlmostEqual(cues[0]["end"], 1.3)
        self.assertEqual(cues[0]["text"], "别走。")
        self.assertEqual(cues[0]["timing_source"], "measured-tts-duration")

    def test_cut_cannot_remove_speech(self):
        with self.assertRaises(ValueError):
            line_cues({"text": "你好。"}, 1.2, 0.2, 0.5, 2)
        with self.assertRaises(ValueError):
            line_cues({"text": "你好。"}, 1.2, 0.2, 0, 1)

    def test_word_timing_requires_the_actual_line_text(self):
        line = {"text": "你好。", "tts": {"words": [{"text": "再见。", "start": 0, "end": 1}]}}
        with self.assertRaises(ValueError):
            line_cues(line, 1, 0.2, 0, 2)
        self.assertEqual(srt_timestamp(3600.123), "01:00:00,123")

    def test_long_line_without_word_timestamps_splits_at_punctuation(self):
        text = "不瞒老先生。嘉兴选书的几十金，替朋友垫了。如今盘费将尽，想问个财路。"
        cues = line_cues({"line_id": "L12", "text": "[Whisper]" + text}, 6.0, 0.2, 0.0, 6.5, max_characters=22)
        self.assertGreaterEqual(len(cues), 2)
        self.assertEqual("".join(cue["text"] for cue in cues), text)
        self.assertTrue(all(len(cue["text"]) <= 22 for cue in cues))
        self.assertAlmostEqual(cues[0]["start"], 0.2, places=4)
        self.assertAlmostEqual(cues[-1]["end"], 6.2, places=4)
        self.assertEqual(visible_text("[LAUGH]哈哈"), "哈哈")

    def test_portrait_ass_wraps_and_linux_falls_back_from_windows_font(self):
        self.assertEqual(resolve_subtitle_font({"subtitle_font": "Microsoft YaHei"}, "Linux"), "Noto Sans CJK SC")
        self.assertIn("\n", wrap_caption_lines("天下何人不识君，既遇着老夫不必求签。", 16))
        with tempfile.TemporaryDirectory() as folder:
            ass = Path(folder) / "test.ass"
            write_ass(ass, [{"start": 0.2, "end": 2.2, "text": r"天下何人不识君，既遇着老夫\N不必求签。"}],
                      768, 1344, {"subtitle_font": "Microsoft YaHei", "subtitle_line_max_characters": 16})
            content = ass.read_text(encoding="utf-8")
        self.assertIn(r"\N", content)

    def test_effective_dialogue_lead_preserves_short_cut_and_protects_long_handle_cut(self):
        short_cut = {"edit": {"cut_in": {"cut_frame": 4}, "cut_out": {"cut_frame": 44}}}
        self.assertAlmostEqual(effective_dialogue_lead(short_cut, 24.0, 0.2, spoken=1.0, total_seconds=2.0), 0.2)
        handle_cut = {"edit": {"cut_in": {"cut_frame": 8}, "cut_out": {"cut_frame": 96}}}
        lead = effective_dialogue_lead(handle_cut, 24.0, 0.2, spoken=2.0, total_seconds=4.5)
        self.assertAlmostEqual(lead, 8 / 24.0 + 0.2, places=6)
        cues = line_cues({"line_id": "L1", "text": "测试台词。"}, 2.0, lead, 8 / 24.0, (96 - 8) / 24.0)
        self.assertAlmostEqual(cues[0]["start"], 0.2, places=6)

    def test_natural_edit_sort_orders_numeric_scenes_correctly(self):
        s2 = {"episode_id": "EP001", "scene_id": "EP001-SC2", "shot_id": "s01", "edit": {"sequence": 1}}
        s10 = {"episode_id": "EP001", "scene_id": "EP001-SC10", "shot_id": "s01", "edit": {"sequence": 1}}
        self.assertLess(pipeline._edit_sort_key(s2), pipeline._edit_sort_key(s10))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
class VoiceTimelineTest(unittest.TestCase):
    def test_driver_has_exact_silence_lead_and_source_sample_count(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder); source = project / "production/tts/EP001/L1.wav"
            source.parent.mkdir(parents=True)
            with wave.open(str(source), "wb") as handle:
                handle.setnchannels(1); handle.setsampwidth(2); handle.setframerate(48000)
                handle.writeframes(b"\xe8\x03" * 48000)
            shot = {"shot_id": "s01", "scene_id": "EP001-SC001", "dialogue": [{"text": "测试", "tts": {"path": source.relative_to(project).as_posix()}}]}
            output = aligned_voice(pipeline, project, shot, project / "EP001/s01.mp4", 2.0, 0.2)
            with wave.open(str(output), "rb") as handle:
                self.assertEqual(handle.getnframes(), 96000)
                self.assertEqual(handle.readframes(9600), b"\0\0" * 9600)
                self.assertEqual(handle.readframes(1), b"\xe8\x03")


if __name__ == "__main__":
    unittest.main()
