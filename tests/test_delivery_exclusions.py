"""Ensure title/end cards never enter delivery manifests or exports."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import novel_to_drama as pipeline
from pipeline_io import read_json, write_json


class DeliveryExclusionTests(unittest.TestCase):
    def test_title_and_end_cards_are_excluded_from_stage_18_and_export(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / "project"
            output = root / "export"
            write_json(project / "project.json", {"project_id": "test-project", "title": "story"})
            write_json(project / "pipeline_state.json", {
                "current_stage": 18,
                "stages": [{"id": stage, "status": "passed"} for stage in range(1, 19)],
            })
            write_json(project / "source-analysis/_index.json", {})
            write_json(project / "qa/final-review.json", {"status": "PASS"})
            (project / "source").mkdir(parents=True)
            (project / "source/novel.txt").write_text("story", encoding="utf-8")
            for relative in (
                "delivery/final.mp4",
                "delivery/keep.png",
                "delivery/title.png",
                "delivery/end.png",
                "delivery/nested/story.png",
                "delivery/nested/TITLE.PNG",
                "delivery/nested/END.PNG",
            ):
                path = project / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(relative.encode("utf-8"))

            write_json(project / "qa/final-review.json", {
                "status": "PASS", "video_sha256": pipeline.sha256_file(project / "delivery/final.mp4")})

            pipeline.stage_run(project, 18)
            manifest = read_json(project / "delivery/manifest.json")
            delivered_names = [Path(item["path"]).name.lower() for item in manifest["files"]]
            self.assertIn("final.mp4", delivered_names)
            self.assertIn("keep.png", delivered_names)
            self.assertIn("story.png", delivered_names)
            self.assertNotIn("title.png", delivered_names)
            self.assertNotIn("end.png", delivered_names)
            checksums = (project / "delivery/checksums.sha256").read_text(encoding="utf-8").lower()
            self.assertNotIn("title.png", checksums)
            self.assertNotIn("end.png", checksums)

            with contextlib.redirect_stdout(io.StringIO()):
                pipeline.export_project(project, output)
            self.assertTrue((output / "delivery/final.mp4").is_file())
            self.assertTrue((output / "delivery/keep.png").is_file())
            self.assertTrue((output / "delivery/nested/story.png").is_file())
            self.assertFalse((output / "delivery/title.png").exists())
            self.assertFalse((output / "delivery/end.png").exists())
            self.assertFalse((output / "delivery/nested/TITLE.PNG").exists())
            self.assertFalse((output / "delivery/nested/END.PNG").exists())
            export_manifest = json.loads((output / "export-manifest.json").read_text(encoding="utf-8"))
            exported_names = [Path(item["path"]).name.lower() for item in export_manifest["files"]]
            self.assertNotIn("title.png", exported_names)
            self.assertNotIn("end.png", exported_names)

    def test_replaced_video_cannot_reuse_a_previous_passing_delivery_review(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            video = project / "delivery/final.mp4"
            video.parent.mkdir(parents=True)
            video.write_bytes(b"previous-reviewed-video")
            write_json(project / "qa/final-review.json", {
                "status": "PASS", "video_sha256": pipeline.sha256_file(video)})
            previous = project / "delivery/manifest.json"
            previous.write_text("previous delivery manifest", encoding="utf-8")
            video.write_bytes(b"new-unreviewed-video")
            with self.assertRaises(pipeline.StageBlocked):
                pipeline.stage_run(project, 18)
            self.assertEqual(previous.read_text(encoding="utf-8"), "previous delivery manifest")

    def test_current_content_review_cannot_validate_stale_media_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            video = project / "delivery/final.mp4"
            video.parent.mkdir(parents=True)
            video.write_bytes(b"current-video")
            write_json(project / "qa/content-review.json", {
                "status": "PASS", "video_sha256": pipeline.sha256_file(video)})
            stale = {"media_probe": {"status": "PASS", "probe": {"video_sha256": "previous-video-hash"}},
                     "frame_review": {"status": "PASS"}, "asr_review": {"status": "PASS", "similarity": 1.0}}
            with mock.patch.object(pipeline, "validate_project", return_value={"errors": []}), \
                    mock.patch.object(pipeline, "final_media_evidence", return_value=stale):
                with self.assertRaises(pipeline.StageBlocked) as caught:
                    pipeline.stage_run(project, 17)
            self.assertIn("成片媒体证据与当前视频哈希不一致", caught.exception.reason)
            self.assertEqual(read_json(project / "qa/final-review.json")["status"], "BLOCKED")

    def test_exclusion_matches_only_title_and_end_cards(self):
        self.assertTrue(pipeline.is_excluded_image_name("title.png"))
        self.assertTrue(pipeline.is_excluded_image_name("nested/END.PNG"))
        self.assertTrue(pipeline.is_excluded_image_name("title"))
        self.assertTrue(pipeline.is_excluded_image_name("end.webp"))
        self.assertFalse(pipeline.is_excluded_image_name("end.txt"))
        self.assertFalse(pipeline.is_excluded_image_name("ending.png"))
        self.assertFalse(pipeline.is_excluded_image_name("the-end.mp4"))


if __name__ == "__main__":
    unittest.main()
