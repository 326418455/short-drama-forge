"""Offline tests for prioritized image generation and remote fallback."""

import base64
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import novel_to_drama as pipeline
from pipeline_io import StageBlocked, read_json


def provider_config():
    return {
        "image_routes": [
            {
                "provider": "chatgpt-primary",
                "generation_url": "https://ai.fukoai.xyz/v1/images/generations",
                "bearer": "test-primary-key",
                "api_key": "",
                "models": [
                    {"id": "gpt-image-2.6-sunburst", "quality": "max"},
                    {"id": "gpt-image-2.6-flare", "quality": "max"},
                ],
            },
            {
                "provider": "legacy",
                "generation_url": "https://legacy.test/v1/images/generations",
                "bearer": "test-legacy-bearer",
                "api_key": "test-legacy-key",
                "models": [{"id": "gpt-image-2.6", "quality": ""}],
            },
        ],
        "remote_image_model": "Qwen-Image 2.1",
        "remote_host": "192.0.2.20",
        "remote_user": "root",
        "remote_image_command": "",
    }


class ImageProviderTests(unittest.TestCase):
    def make_project(self, root):
        project = Path(root)
        prompts = project / "assets/prompts"
        prompts.mkdir(parents=True)
        (prompts / "assets.jsonl").write_text(
            json.dumps({"asset_id": "CHR-001", "kind": "character", "prompt": "three views"}) + "\n",
            encoding="utf-8",
        )
        return project

    def test_new_models_fail_over_before_legacy_and_redact_manifest(self):
        calls = []

        def fake_http_json(url, payload, headers=None, timeout=180):
            calls.append({"url": url, "payload": payload, "headers": headers or {}, "timeout": timeout})
            if payload["model"] != "gpt-image-2.6":
                raise urllib.error.URLError("offline test failure")
            return {"data": [{"b64_json": base64.b64encode(b"test-image").decode("ascii")}]}

        with tempfile.TemporaryDirectory() as folder:
            project = self.make_project(folder)
            with mock.patch.object(pipeline, "provider_config", return_value=provider_config()), \
                    mock.patch.object(pipeline, "asset_qa_errors", return_value=[]), \
                    mock.patch.object(pipeline, "http_json", side_effect=fake_http_json):
                outputs = pipeline.stage_images(project)
            manifest = read_json(project / outputs[0])
            self.assertTrue((project / "assets/generated/CHR-001.png").is_file())
            self.assertFalse((project / "runtime/fallback-queue.jsonl").exists())

        self.assertEqual(
            list(dict.fromkeys(call["payload"]["model"] for call in calls)),
            ["gpt-image-2.6-sunburst", "gpt-image-2.6-flare", "gpt-image-2.6"],
        )
        first_by_model = {}
        for call in calls:
            first_by_model.setdefault(call["payload"]["model"], call["payload"].get("quality"))
        self.assertEqual(
            [first_by_model[m] for m in ("gpt-image-2.6-sunburst", "gpt-image-2.6-flare", "gpt-image-2.6")],
            ["max", "max", None],
        )
        self.assertTrue(all(call["timeout"] == 600 for call in calls))
        self.assertEqual(calls[0]["headers"]["Authorization"], "Bearer test-primary-key")
        self.assertEqual(calls[-1]["headers"]["Authorization"], "Bearer test-legacy-bearer")
        asset = manifest["assets"][0]
        self.assertEqual(asset["provider"], "legacy")
        self.assertEqual(asset["model"], "gpt-image-2.6")
        serialized = json.dumps(manifest)
        self.assertNotIn("test-primary-key", serialized)
        self.assertNotIn("test-legacy-key", serialized)
        self.assertNotIn("test-legacy-bearer", serialized)

    def test_title_and_end_cards_are_not_generated(self):
        calls = []

        def always_succeed(url, payload, headers=None, timeout=180):
            calls.append(payload["prompt"])
            return {"data": [{"b64_json": base64.b64encode(b"story-image").decode("ascii")}]}

        with tempfile.TemporaryDirectory() as folder:
            project = self.make_project(folder)
            rows = [
                {"asset_id": "title", "kind": "cover", "prompt": "title card"},
                {"asset_id": "END", "kind": "cover", "prompt": "end card"},
                {"asset_id": "CHR-001", "kind": "character", "prompt": "three views"},
            ]
            (project / "assets/prompts/assets.jsonl").write_text(
                "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8",
            )
            with mock.patch.object(pipeline, "provider_config", return_value=provider_config()), \
                    mock.patch.object(pipeline, "asset_qa_errors", return_value=[]), \
                    mock.patch.object(pipeline, "http_json", side_effect=always_succeed):
                outputs = pipeline.stage_images(project)
            manifest = read_json(project / outputs[0])
            self.assertFalse((project / "assets/generated/title.png").exists())
            self.assertFalse((project / "assets/generated/end.png").exists())
            self.assertTrue((project / "assets/generated/CHR-001.png").is_file())
            self.assertEqual([asset["asset_id"] for asset in manifest["assets"]], ["CHR-001"])

        self.assertEqual(calls, ["three views"])

    def test_generated_asset_cannot_pass_without_content_qa(self):
        def always_succeed(url, payload, headers=None, timeout=180):
            return {"data": [{"b64_json": base64.b64encode(b"story-image").decode("ascii")}]}

        with tempfile.TemporaryDirectory() as folder:
            project = self.make_project(folder)
            with mock.patch.object(pipeline, "provider_config", return_value=provider_config()), \
                    mock.patch.object(pipeline, "http_json", side_effect=always_succeed):
                with self.assertRaises(StageBlocked):
                    pipeline.stage_images(project)
            qa = read_json(project / "assets/generated/content-qa.json")
            self.assertEqual(qa["assets"][0]["status"], "PENDING_CONTENT_REVIEW")
            self.assertTrue((project / "assets/generated/CHR-001.png").is_file())

    def test_remote_queue_is_used_only_after_all_cloud_models_fail(self):
        calls = []

        def always_fail(url, payload, headers=None, timeout=180):
            calls.append(payload["model"])
            raise urllib.error.URLError("offline test failure")

        with tempfile.TemporaryDirectory() as folder:
            project = self.make_project(folder)
            with mock.patch.object(pipeline, "provider_config", return_value=provider_config()), \
                    mock.patch.object(pipeline, "http_json", side_effect=always_fail):
                with self.assertRaises(StageBlocked):
                    pipeline.stage_images(project)
            queue = project / "runtime/fallback-queue.jsonl"
            dispatch = read_json(project / "runtime/remote-image-dispatch.json")
            self.assertTrue(queue.is_file())
            self.assertEqual(dispatch["status"], "pending")
            self.assertEqual(dispatch["model_priority"], ["Qwen-Image 2.1", "Z-Image Turbo", "FLUX.1-dev"])

        self.assertEqual(list(dict.fromkeys(calls)), ["gpt-image-2.6-sunburst", "gpt-image-2.6-flare", "gpt-image-2.6"])


if __name__ == "__main__":
    unittest.main()
