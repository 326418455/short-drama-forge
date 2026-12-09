import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pipeline_io import write_json
from screenplay_planning import (allocate, assess_capacity, chapter_card, duplicate_outline_errors,
                                 normalize_arcs, outline_groups, valid_outline)


class PlanningTests(unittest.TestCase):
    def test_source_over_old_limit_and_cached_resume(self):
        # One long chapter contains a reversal after the previous 50,000-character cutoff.
        text = "雨声。" * 18001 + "末行：交出旧钥匙。"
        row = {"sequence": 1, "title": "雨", "line_start": 1, "line_end": 1}
        parts = {}
        calls = []

        def ask(instruction, context):
            purpose = instruction.splitlines()[0]
            calls.append(purpose)
            data = json.loads(context)
            note = {"summary": "雨中等待", "beats": [], "characters": [], "world_rules": [], "props": [], "info_changes": []}
            if purpose == "[screenplay/chapter-part]":
                parts[data["start"]] = data["text"]
                return note
            self.assertEqual(purpose, "[screenplay/chapter]")
            self.assertTrue(data["source_anchors"]["ending"].endswith("旧钥匙。"))
            return dict(note, keep="core", function="payoff", hook_strength=5, reason="归还伏笔")

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            write_json(project / "source-analysis/chapters/ch-001.json", {"chapter": row, "text": text})
            first = chapter_card(project, ask, row, {})
            self.assertEqual("".join(parts[k] for k in sorted(parts)), text)
            count = len(calls)
            self.assertEqual(chapter_card(project, ask, row, {}), first)
            self.assertEqual(len(calls), count)

    def test_weighted_arc_budgets_and_batch_boundaries(self):
        for chapters, episodes in ((3, 50), (100, 8), (16, 16), (2, 2)):
            sequence = list(range(1, chapters + 1))
            cards = {n: {"hook_strength": n % 5 + 1} for n in sequence}
            arcs = [{"name": "上", "role": "opening", "first_chapter": 1, "last_chapter": 1},
                    {"name": "下", "role": "resolution", "first_chapter": 2, "last_chapter": chapters}]
            one_to_one = episodes == chapters
            budgets = allocate(arcs, sequence, episodes, one_to_one)
            groups = [group for arc in budgets for group in outline_groups(arc, cards, one_to_one)]
            self.assertEqual([i for ids, _ in groups for i in ids], [f"EP{n:03d}" for n in range(1, episodes + 1)])
            self.assertEqual({n for _, source in groups for n in source}, set(sequence))
            self.assertTrue(all(source and 1 <= len(ids) <= 5 for ids, source in groups))
            if one_to_one:
                self.assertTrue(all(len(ids) == len(source) for ids, source in groups))

    def test_malformed_outline_can_be_corrected(self):
        with self.assertRaises(ValueError):
            valid_outline({"episode_map": [None]}, ["EP001"], [1], False)

    def test_capacity_expansion_and_duplicate_outline(self):
        cards = [{"sequence": 1, "beats": ["a", "b"]}, {"sequence": 2, "beats": ["c"]}]
        decisions = [{"sequence": 1, "keep": "core"}, {"sequence": 2, "keep": "core"}]
        capacity = assess_capacity(cards, decisions, 10, 90, False, 2000)
        self.assertEqual(capacity["route"], "original_expansion")
        self.assertEqual(capacity["supported_episodes"], 2)
        self.assertEqual(capacity["expansion_episodes"], 8)
        self.assertIn("原创扩写", capacity["message"])
        compact = assess_capacity(cards, decisions, 2, 90, False, 2000)
        self.assertEqual(compact["route"], "compress")

        first = {"episode_id": "EP001", "goal": "夺回账本", "turn": "账本是假的", "hook": "门外有人叫名"}
        second = dict(first, episode_id="EP002")
        self.assertTrue(duplicate_outline_errors([first, second]))
        self.assertEqual(duplicate_outline_errors([first, dict(second, turn="账本被烧")]), [])

    def test_arc_normalization_repairs_overlap_and_gap(self):
        selected = [1, 2, 3, 4, 5]
        arcs = [{"name": "上", "role": "opening", "first_chapter": 1, "last_chapter": 3},
                {"name": "下", "role": "resolution", "first_chapter": 3, "last_chapter": 6}]
        normalized, repairs = normalize_arcs(arcs, selected)
        self.assertEqual([arc["source_chapters"] for arc in normalized], [[1, 2], [3, 4, 5]])
        self.assertEqual(normalized[0]["last_chapter"], 2)
        self.assertTrue(any(item["type"] == "repartition" for item in repairs))

    def test_more_arcs_than_target_episodes_are_merged_before_allocation(self):
        selected = [1, 2, 3, 4, 5]
        arcs = [{"name": f"弧{n}", "role": "build", "first_chapter": n, "last_chapter": n}
                for n in selected]
        normalized, repairs = normalize_arcs(arcs, selected, max_arcs=2)
        self.assertEqual(len(normalized), 2)
        self.assertTrue(any(item["type"] == "merged" for item in repairs))
        budget = allocate(normalized, selected, 2, False)
        self.assertEqual(sum(arc["episodes"] for arc in budget), 2)

    def test_eighty_episode_outline_has_unique_beats_and_source_anchors(self):
        rows = []
        for n in range(1, 81):
            rows.append({
                "episode_id": f"EP{n:03d}", "title": f"第{n}集", "open_payoff": f"承接{n - 1}",
                "goal": f"目标{n}", "obstacle": f"阻碍{n}", "turn": f"转折{n}", "climax": f"高潮{n}",
                "hook": f"钩子{n}", "hook_type": "悬念", "hook_strength": n % 5 + 1,
                "estimated_seconds": 90, "source_chapters": [1], "scenes": [f"场{n}"],
                "info_state": {"观众": f"信息{n}"}, "content_origin": "original_expansion",
            })
        ids = [row["episode_id"] for row in rows]
        valid_outline({"episode_map": rows}, ids, [1], False, expansion=True)
        self.assertEqual(duplicate_outline_errors(rows), [])
        repeated = [dict(rows[0], episode_id="EP081"), dict(rows[1], episode_id="EP082")]
        self.assertTrue(duplicate_outline_errors(rows + repeated))

    def test_expansion_outline_can_reuse_source_anchor_but_not_repeat_hook(self):
        def row(episode, goal, turn, hook):
            return {"episode_id": episode, "title": "集", "open_payoff": "前情", "goal": goal,
                    "obstacle": "阻挡", "turn": turn, "climax": "对抗", "hook": hook, "hook_type": "悬念",
                    "hook_strength": 3, "estimated_seconds": 90, "source_chapters": [1],
                    "scenes": ["场"], "info_state": {"观众": "未知"}, "content_origin": "original_expansion"}
        valid_outline({"episode_map": [row("EP001", "甲目标", "甲转折", "甲钩子"),
                                       row("EP002", "乙目标", "乙转折", "乙钩子")]},
                      ["EP001", "EP002"], [1], False, expansion=True)
        with self.assertRaises(ValueError):
            valid_outline({"episode_map": [row("EP002", "甲目标", "甲转折", "甲钩子")]},
                          ["EP002"], [1], False,
                          prior_rows=[row("EP001", "甲目标", "甲转折", "甲钩子")], expansion=True)


if __name__ == "__main__":
    unittest.main()
