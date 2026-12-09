"""Exercise the boundary between a revised script and previously generated assets."""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import novel_to_drama as pipeline
from pipeline_io import read_json, write_json


class ScreenplayResumeTests(unittest.TestCase):
    def test_revise_outline_and_explicitly_redraft(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            root = Path(folder)
            novel = root / "book.txt"
            novel.write_text("序：她收下一封信。\n第一章\n她拆信。\n第二章\n她回信。", encoding="utf-8")
            project = root / "film"
            args = pipeline.build_parser().parse_args([
                "init", "--novel", str(novel), "--project", str(project),
                "--title", "回信", "--adaptation-mode", "one-to-one",
            ])
            pipeline.init_project(args)
            project_data = read_json(project / "project.json")
            self.assertEqual(project_data["episodes"]["count"], 2)
            self.assertEqual(project_data["layout_version"], "2.0")
            self.assertTrue(read_json(project / "03-init/chapters/ch-001.json")["text"].startswith("序"))
            outline = project / "05-episode-planning/episode-map.jsonl"
            outline.write_text("old outline", encoding="utf-8")
            state = pipeline.load_state(project)
            for stage in state["stages"][:7]:
                stage["status"] = "passed"
                if stage["id"] >= 4 and stage["id"] <= 6:
                    stage["screenplay_inputs"] = pipeline.screenplay_inputs(project, stage["id"])
            self.assertEqual(pipeline.prepare_screenplay_run(project, state, 8, 8, False), 8)

            write_json(project / "06-script/EP001/script.json", {"title": "old script"})
            write_json(project / "07-visual-setup/canon.json", {"edition": "old"})
            outline.write_text("revised outline", encoding="utf-8")
            self.assertEqual(pipeline.prepare_screenplay_run(project, state, 8, 8, False), 6)
            backup = project / state["previous_screenplay_archive"]
            self.assertEqual(read_json(backup / "07-visual-setup/canon.json"), {"edition": "old"})
            self.assertTrue((backup / "06-script/EP001/script.json").is_file())
            self.assertEqual(outline.read_text(encoding="utf-8"), "revised outline")
            self.assertEqual([s["status"] for s in state["stages"][4:7]], ["passed", "pending", "pending"])

            pipeline.prepare_screenplay_run(project, state, 6, 6, True)
            self.assertEqual(set(state["screenplay_attempts"]), {"6"})
            first_attempt = state["screenplay_attempts"]["6"]
            pipeline.prepare_screenplay_run(project, state, 6, 6, False)
            self.assertEqual(state["screenplay_attempts"]["6"], first_attempt)


if __name__ == "__main__":
    unittest.main()
