"""Offline tests for ordered OpenCode/aili/ChatGPT text-provider failover."""

import io
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import novel_to_drama as pipeline
from configuration import load_configuration


class TextProviderTests(unittest.TestCase):
    def test_shipped_defaults_order_opencode_aili_chatgpt(self):
        defaults = load_configuration(Path(__file__).resolve().parents[1] / "config.example.jsonc")
        names = [item["name"] for item in defaults["text_providers"]]
        self.assertEqual(names, ["opencode", "aili", "chatgpt"])
        opencode = defaults["text_providers"][0]
        self.assertEqual([model["id"] for model in opencode["models"]],
                         ["deepseek-v4.1-flash"])
        aili = defaults["text_providers"][1]
        self.assertEqual(
            aili["base_url"],
            "https://ws-your-workspace-id.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        )
        self.assertEqual(aili["api_key"], "")
        self.assertEqual([model["id"] for model in aili["models"]],
                         ["deepseek-v4.1-flash-1017"])
        self.assertEqual(aili["models"][0]["reasoning_effort"], "max")
        self.assertEqual(
            pipeline.openai_chat_completions_url(aili["base_url"]),
            "https://ws-your-workspace-id.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions",
        )

    def test_aili_retries_without_reasoning_effort_on_http_400(self):
        route = {
            "provider": "aili",
            "base_url": "https://aili.test/compatible-mode/v1",
            "api_key": "test-aili-key",
            "models": [{"id": "deepseek-v4.1-flash-1017", "reasoning_effort": "max"}],
        }
        calls = []

        def fake_http_json(url, payload, headers=None, timeout=180):
            calls.append(payload)
            if "reasoning_effort" in payload:
                error = urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(b""))
                try:
                    raise error
                finally:
                    error.close()
            return {"choices": [{"message": {"content": '{"status":"ok"}'}}]}

        config = {"text_routes": [route], "remote_ollama_url": "", "remote_text_model": "qwen3:32b"}
        with mock.patch.object(pipeline, "provider_config", return_value=config), \
                mock.patch.object(pipeline, "http_json", side_effect=fake_http_json):
            result = pipeline.llm_json(Path("offline-project"), "instruction", "context")

        self.assertEqual(result, {"status": "ok"})
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["reasoning_effort"], "max")
        self.assertNotIn("reasoning_effort", calls[1])
        self.assertEqual(calls[0]["model"], "deepseek-v4.1-flash-1017")

    def test_opencode_models_fail_over_before_chatgpt(self):
        routes = [
            {
                "provider": "opencode",
                "base_url": "https://opencode.ai/zen/go",
                "api_key": "test-opencode-key",
                "models": [
                    {"id": "deepseek-v4.1-flash", "reasoning_effort": "max"},
                ],
            },
            {
                "provider": "chatgpt",
                "base_url": "https://ai.fukoai.xyz/v1",
                "api_key": "test-chatgpt-key",
                "models": [
                    {"id": "gpt-6.2-astra", "reasoning_effort": "max"},
                    {"id": "gpt-6.2-sol", "reasoning_effort": "max"},
                ],
            },
        ]
        calls = []

        def fake_http_json(url, payload, headers=None, timeout=180):
            calls.append({"url": url, "payload": payload, "headers": headers or {}, "timeout": timeout})
            if payload["model"] != "gpt-6.2-sol":
                raise urllib.error.URLError("offline test failure")
            return {"choices": [{"message": {"content": '{"status":"ok"}'}}]}

        config = {"text_routes": routes, "remote_ollama_url": "", "remote_text_model": "qwen3:32b"}
        with mock.patch.object(pipeline, "provider_config", return_value=config), \
                mock.patch.object(pipeline, "http_json", side_effect=fake_http_json), \
                mock.patch.object(pipeline, "remote_ollama_json") as remote:
            result = pipeline.llm_json(Path("offline-project"), "instruction", "context")

        self.assertEqual(result, {"status": "ok"})
        remote.assert_not_called()
        self.assertEqual(
            [call["payload"]["model"] for call in calls],
            ["deepseek-v4.1-flash", "gpt-6.2-astra", "gpt-6.2-sol"],
        )
        self.assertEqual(
            [call["payload"]["reasoning_effort"] for call in calls],
            ["max", "max", "max"],
        )
        self.assertTrue(all(call["url"] == "https://opencode.ai/zen/go/v1/chat/completions" for call in calls[:1]))
        self.assertTrue(all(call["url"] == "https://ai.fukoai.xyz/v1/chat/completions" for call in calls[1:]))
        sessions = [call["headers"]["x-opencode-session"] for call in calls[:1]]
        self.assertEqual(len(set(sessions)), 1)
        self.assertTrue(sessions[0].startswith("short-drama-forge-"))
        self.assertTrue(all("x-opencode-session" not in call["headers"] for call in calls[1:]))
        self.assertEqual(calls[0]["headers"]["Authorization"], "Bearer test-opencode-key")
        self.assertEqual(calls[-1]["headers"]["Authorization"], "Bearer test-chatgpt-key")

    def test_long_season_request_uses_600_seconds_and_high_effort(self):
        route = {
            "provider": "chatgpt", "base_url": "https://chatgpt.test/v1", "api_key": "test-key",
            "models": [{"id": "gpt-6.2-astra", "reasoning_effort": "max"}],
        }
        calls = []

        def success(url, payload, headers=None, timeout=180):
            calls.append((payload, timeout))
            return {"choices": [{"message": {"content": '{"ok":true}'}}]}

        config = {"text_routes": [route], "remote_ollama_url": "", "remote_text_model": "qwen3:32b"}
        with mock.patch.object(pipeline, "provider_config", return_value=config), \
                mock.patch.object(pipeline, "http_json", side_effect=success):
            pipeline.llm_json(Path("offline-project"), "[screenplay/season]", "{}")
        payload, timeout = calls[0]
        self.assertEqual(timeout, 600)
        self.assertEqual(payload["reasoning_effort"], "high")
        self.assertNotIn("timeout", payload)
        self.assertNotIn("effort", payload)

    def test_model_override_and_public_manifest_redaction(self):
        credentials = {
            "text_providers": [{
                "name": "opencode",
                "base_url": "https://example.test/go",
                "api_key": "must-not-leak",
                "models": [{"id": "deepseek-v4.1-flash", "reasoning_effort": "max"}],
            }],
        }
        with mock.patch.dict(os.environ, {
            "STORY2DRAMA_OPENCODE_MODELS": "custom-model-1,custom-model-2",
        }, clear=False):
            routes = pipeline.text_provider_routes(credentials)
        self.assertEqual([item["id"] for item in routes[0]["models"]], ["custom-model-1", "custom-model-2"])
        public = pipeline.public_text_routes({"text_routes": routes})
        serialized = json.dumps(public)
        self.assertNotIn("must-not-leak", serialized)
        self.assertNotIn("api_key", serialized)
        self.assertEqual(public[0]["base_url"], "https://example.test/go")


if __name__ == "__main__":
    unittest.main()
