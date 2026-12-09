"""Verify legacy artifact scanning and safe removal without touching valid files."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from legacy_cleanup import clean_legacy_artifacts, scan_legacy_artifacts
from pipeline_io import write_json


class LegacyCleanupTests(unittest.TestCase):
    def test_scan_and_apply_removes_only_incompatible_legacy_artifacts(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            write_json(project / "project.json", {"project_id": "p1", "episodes": {"count": 5}})
            # Valid current-contract files that must be preserved.
            (project / "source").mkdir()
            (project / "source/novel.txt").write_text("原著正文", encoding="utf-8")
            write_json(project / "episodes/EP001/script.json", {"episode_id": "EP001", "scenes": []})
            write_json(project / "episodes/EP001/show.json", {
                "episode_id": "EP001", "shots": [{"shot_id": "s01", "duration": 4.0}],
            })
            (project / "production/lipsync/EP001").mkdir(parents=True)
            (project / "production/lipsync/EP001/s02.mp4").write_bytes(b"good-lip")
            write_json(project / "production/lipsync/EP001/s02.json", {"status": "PASS"})
            (project / "backup/20261204/delivery").mkdir(parents=True)
            (project / "backup/20261204/delivery/final.mp4").write_bytes(b"backup-data")

            # Incompatible legacy files that must be flagged and deleted.
            write_json(project / "episodes/EP002/show.json", {
                "deliverable": {}, "shots": [{"id": "s01", "length": 96}],
            })
            write_json(project / "episodes/EP002/canon.json", {"characters": {}})
            write_json(project / "qa/shots/s01.json", {"shot_id": "s01", "status": "PASS"})
            write_json(project / "qa/cuts/s01-s02.json", {"from": "s01", "to": "s02", "screen_direction": "consistent"})
            write_json(project / "qa/lipsync/s01.json", {"shot_id": "s01", "face_count": 2})
            write_json(project / "delivery/manifest.json", {
                "schema_version": "1.1",
                "project": {"episodes": {"count": 80}},
                "files": [{"path": "delivery/final.mp4", "sha256": "abc"}],
            })
            (project / "delivery/checksums.sha256").write_text("abc  delivery/final.mp4\n", encoding="utf-8")
            write_json(project / "delivery/editing-sheet.json", {"video": "delivery/final.mp4", "shots": []})
            (project / "delivery/final-native.mp4").write_bytes(b"old")
            (project / "delivery/EP002_儒林外史.mp4").write_bytes(b"old")
            (project / "delivery/title.png").write_bytes(b"old")
            (project / "production/lipsync/EP001/s01.mp4").write_bytes(b"unreceipted-old-lip")
            (project / "production/lipsync/.work/stale-run").mkdir(parents=True)
            (project / "production/lipsync/.work/stale-run/s01.json").write_text("{}", encoding="utf-8")

            preview = clean_legacy_artifacts(project, apply=False)
            flagged = {item["path"] for item in preview["items"]}
            self.assertEqual(preview["deleted_count"], 0)
            self.assertIn("episodes/EP002/show.json", flagged)
            self.assertIn("episodes/EP002/canon.json", flagged)
            self.assertIn("qa/shots/s01.json", flagged)
            self.assertIn("qa/cuts/s01-s02.json", flagged)
            self.assertIn("qa/lipsync/s01.json", flagged)
            self.assertIn("delivery/manifest.json", flagged)
            self.assertIn("delivery/checksums.sha256", flagged)
            self.assertIn("delivery/editing-sheet.json", flagged)
            self.assertIn("delivery/final-native.mp4", flagged)
            self.assertIn("delivery/EP002_儒林外史.mp4", flagged)
            self.assertIn("delivery/title.png", flagged)
            self.assertIn("production/lipsync/EP001/s01.mp4", flagged)
            self.assertIn("production/lipsync/.work/stale-run", flagged)
            self.assertNotIn("source/novel.txt", flagged)
            self.assertNotIn("episodes/EP001/script.json", flagged)
            self.assertNotIn("episodes/EP001/show.json", flagged)
            self.assertNotIn("production/lipsync/EP001/s02.mp4", flagged)
            self.assertNotIn("backup/20261204/delivery/final.mp4", flagged)

            applied = clean_legacy_artifacts(project, apply=True)
            self.assertEqual(applied["deleted_count"], len(flagged))
            self.assertEqual(scan_legacy_artifacts(project), [])
            self.assertTrue((project / "source/novel.txt").is_file())
            self.assertTrue((project / "episodes/EP001/show.json").is_file())
            self.assertTrue((project / "production/lipsync/EP001/s02.mp4").is_file())
            self.assertTrue((project / "backup/20261204/delivery/final.mp4").is_file())


if __name__ == "__main__":
    unittest.main()
