"""Compile the business shot contract into an H3-valid executable spec."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from h3_contract import compile_h3_specs  # noqa: E402
from h3_locator import find_h3_script  # noqa: E402
from pipeline_io import read_json, write_json  # noqa: E402


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class H3ContractTests(unittest.TestCase):
    def test_compiled_spec_passes_the_native_h3_validator(self):
        validator = find_h3_script("h3_show_validate.py")
        if not validator or not validator.is_file():
            self.skipTest("h3lite validator is not installed beside the skill")
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            write_json(project / "project.json", {
                "project_id": "fixture", "title": "样片",
                "format": {"aspect_ratio": "9:16", "width": 768, "height": 1344, "fps": 24},
            })
            write_json(project / "canon.json", {
                "look": "Naturalistic period drama.",
                "characters": {"CHR-001": {"name": "甲", "identity": "圆脸中年书生，灰蓝长衫。",
                                            "voice": "自然普通话，男声，中速。"}},
                "props": {},
            })
            (project / "assets/generated").mkdir(parents=True)
            image = project / "assets/generated/chor.png"
            image.write_bytes(b"fake-png")
            write_json(project / "assets/generated/manifest.json", {
                "assets": [{"asset_id": "CHR-001", "image_id": "CHR-001-face",
                            "kind": "character", "path": "assets/generated/chor.png",
                            "sha256": sha(image)}],
            })
            write_json(project / "assets/generated/content-qa.json", {
                "assets": [{"asset_id": "CHR-001", "image_id": "CHR-001-face", "single_subject": True,
                            "checks": {"identity": "PASS", "shape": "PASS",
                                       "no_text_watermark": "PASS", "hands": "PASS"},
                            "approved_deviations": []}],
            })
            (project / "prompts/EP001").mkdir(parents=True)
            (project / "prompts/EP001/s01.txt").write_text(
                "integrated_multimodal_description: <Picture 1> 是圆脸中年书生。\n"
                "overall_soundscape: 室内安静，衣料轻响。\n"
                "non_diegetic_music: none.\n"
                "甲说：「你终于来了。」\n", encoding="utf-8")
            write_json(project / "prompts/index.json", [{
                "episode_id": "EP001", "shot_id": "s01", "route": "ref2va",
                "prompt": (project / "prompts/EP001/s01.txt").read_text(encoding="utf-8"),
            }])
            write_json(project / "episodes/EP001/show.json", {
                "episode_id": "EP001",
                "shots": [{
                    "shot_id": "s01", "scene_id": "EP001-SC001", "duration": 4,
                    "shot_size": "中近景", "camera_move": "固定", "primary_action": "甲抬头",
                    "characters": ["CHR-001"], "props": [],
                    "dialogue": [{"speaker": "甲", "text": "你终于来了。"}],
                    "sound": {"environment": ["室内底声"]}, "route": "ref2va",
                    "acceptance": ["身份稳定", "smoke_candidate"],
                    "ref_images": ["CHR-001-face"],
                    "first_frame": "assets/generated/chor.png",
                }],
            })
            outputs = compile_h3_specs(project)
            self.assertIn("h3-EP001.show.json", outputs)
            spec = read_json(project / "h3-EP001.show.json")
            self.assertEqual(spec["schema_version"], 1)
            self.assertIsNone(spec["shots"][0]["first_frame"])
            self.assertEqual(spec["shots"][0]["mode"], "ref2va")
            self.assertEqual(spec["shots"][0]["ref_images"], ["assets/generated/chor.png"])
            completed = subprocess.run(
                [sys.executable, str(validator), "--spec", str(project / "h3-EP001.show.json"),
                 "--strict", "--check-sha", "--json"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
            )
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)


if __name__ == "__main__":
    unittest.main()