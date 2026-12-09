"""Offline tests for the episode boundary, cleared audience view and resume behavior."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipeline_io import read_json, write_json
from screenplay_writing import READ_WINDOW, WRITE, write_episodes


class EpisodeWritingTests(unittest.TestCase):
    def test_write_prompt_enforces_modern_colloquial_dialogue_and_buzzword_budget(self):
        self.assertIn("现代口语化", WRITE)
        self.assertIn("网络热词", WRITE)
        self.assertIn("0–1 次", WRITE)
        self.assertNotIn("古装场景默认不用", WRITE)

    def test_read_write_review_and_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            ids = ["EP001", "EP002"]
            write_json(project / "project.json", {
                "title": "河岸", "format": {"language": "zh-CN", "aspect_ratio": "16:9"},
                "episodes": {"selected": ids, "target_seconds": 90},
            })
            write_json(project / "story/story-bible.json", {"theme": "关系修复"})
            write_json(project / "story/production-bible.json", {"secret": "PRIVATE_BIBLE"})
            outlines = [{"episode_id": ep, "source_chapters": [i], "goal": "PRIVATE_OUTLINE"}
                        for i, ep in enumerate(ids, 1)]
            (project / "story/episode-map.jsonl").write_text("\n".join(json.dumps(o) for o in outlines), encoding="utf-8")
            chapters = ["甲" * READ_WINDOW + "第一章末尾", "PRIVATE_SOURCE_2"]
            for i, chapter in enumerate(chapters, 1):
                write_json(project / f"source-analysis/chapters/ch-{i:03d}.json", {"text": chapter})

            observed = []
            review_count = 0
            broken = True
            def ask(instruction, context):
                nonlocal review_count, broken
                material = json.loads(context)
                if instruction.startswith("[本集原文回读]"):
                    observed.append(material["source"]["text"])
                    return {"evidence": "一根麻绳浸湿了"}
                if instruction.startswith("[观众盲读]"):
                    self.assertNotIn("PRIVATE", context)
                    review_count += 1
                    issues = ["绳子来源不明"] if review_count == 1 else []
                    return {"retell": "两人看着浸湿的绳子", "confusions": issues, "revision_issues": issues,
                            "want_next": "谁会过河", "clarity": 8, "engagement": 7,
                            "remembered_after": "观众看见一根湿绳"}
                ep = material["outline"]["episode_id"]
                if ep == "EP002":
                    if broken:
                        broken = False
                        raise RuntimeError("mock interruption")
                    self.assertIn(chapters[1], context)
                    self.assertEqual(material["opening_state"]["props"]["绳子"], "湿")
                    self.assertEqual(material["previous_viewer_memory"], "观众看见一根湿绳")
                return {
                    "script": {"episode_id": ep, "title": "湿绳", "director_note": "PRIVATE_DIRECTOR",
                               "scenes": [{"setting": "外", "location": "河岸", "time": "黎明",
                                           "geo": {"landmarks": "树 河", "distance": "三步", "axis": "岸线", "key_light": "东侧"},
                                           "ambient_sound": "河声", "beats": [
                                               {"action": "船夫拎起麻绳。", "dialogue": []},
                                               {"action": "旅人摇头。", "sound": "滴水", "tags": [{"type": "伏笔", "text": "PRIVATE_FUTURE"}]}]}]},
                    "continuity": {"viewer_recap": "湿绳", "knowledge": {}, "relationships": {},
                                   "props": {"绳子": "湿"}, "appearance": {}},
                }

            with self.assertRaisesRegex(RuntimeError, "mock interruption"):
                write_episodes(project, ask)
            self.assertEqual("".join(observed), chapters[0])
            self.assertEqual(len(read_json(project / "episodes/EP001/viewer-review.json")["readings"]), 2)
            outputs = write_episodes(project, ask)
            self.assertEqual("".join(observed), chapters[0])
            self.assertEqual(review_count, 3)
            self.assertTrue(all((project / item).is_file() for item in outputs))
            script = read_json(project / "episodes/EP002/script.json")
            self.assertEqual(script["scenes"][0]["scene_id"], "EP002-SC001")
            self.assertEqual(script["scenes"][0]["beats"][1]["dialogue"], [])
            self.assertEqual(read_json(project / "story/continuity-ledger.json")["closing_state"]["props"], {"绳子": "湿"})
            write_episodes(project, lambda *_: self.fail("unchanged inputs should resume"))


if __name__ == "__main__":
    unittest.main()
