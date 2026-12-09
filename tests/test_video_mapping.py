"""Stage 14/15 hand-off: real H3 outputs must be mapped into the project."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import novel_to_drama as pipeline  # noqa: E402
from pipeline_io import write_json  # noqa: E402


class MaterializeVideoTests(unittest.TestCase):
    def test_manifest_outputs_are_copied_to_production_videos(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            output_dir = project / "comfy-output"
            output_dir.mkdir()
            (output_dir / "EP001-S001_00001_.mp4").write_bytes(b"video")
            write_json(project / "production/show_manifest-h3-EP001.show.json", {
                "shots": {
                    "EP001-S001": {
                        "state": "completed",
                        "outputs": {"9": {"gifs": [{"filename": "EP001-S001_00001_.mp4",
                                                     "subfolder": "", "type": "output"}]}},
                    },
                },
            })

            records = pipeline.materialize_batch_videos(project, output_dir)

            self.assertEqual(len(records), 1)
            target = project / "production/videos/EP001/EP001-S001.mp4"
            self.assertTrue(target.is_file())
            self.assertEqual(records[0]["path"], target)
            self.assertEqual(records[0]["source"], str((output_dir / "EP001-S001_00001_.mp4").resolve()))

    def test_removed_or_missing_outputs_are_not_invented(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            write_json(project / "production/show_manifest-h3-EP001.show.json", {
                "shots": {"EP001-S001": {"state": "completed",
                                          "outputs": {"9": {"gifs": [{"filename": "missing.mp4"}]}}}},
            })

            self.assertEqual(pipeline.materialize_batch_videos(project, None), [])

    def test_replacing_a_materialized_video_preserves_the_previous_source(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            output_dir = project / "comfy-output"
            output_dir.mkdir()
            source = output_dir / "EP001-S001_00002_.mp4"
            source.write_bytes(b"new-h3-video")
            target = project / "production/videos/EP001/EP001-S001.mp4"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"previous-accepted-video")
            write_json(project / "production/show_manifest-h3-EP001.show.json", {
                "shots": {"EP001-S001": {"state": "completed", "outputs": {
                    "9": {"gifs": [{"filename": source.name, "subfolder": "", "type": "output"}]}}}}})
            pipeline.materialize_batch_videos(project, output_dir)
            self.assertEqual(target.read_bytes(), b"new-h3-video")
            backups = list(project.glob("backup/*/production/videos/EP001/EP001-S001.mp4"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), b"previous-accepted-video")


if __name__ == "__main__":
    unittest.main()
