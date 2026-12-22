# -*- coding: utf-8 -*-
"""Phase 2 tests: OpenCode V1/V2 + JSONC, Codex TOML quoted headers, gateway models, cache-read keys, CDP/engine usage."""
import io
import json
import os
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import MagicMock, patch

import trae_agents as A
import trae_anthropic as ANT
import trae_proxy as P


class OpenCodeConfig(unittest.TestCase):
    def apply(self, models):
        with tempfile.TemporaryDirectory(prefix="opencode-") as tmp:
            path = os.path.join(tmp, "opencode.json")
            ctx = {"base_url_v1": "http://127.0.0.1:8791/v1", "api_key": "sk-fixture",
                   "models": models}
            written = A._apply_opencode({"config": path}, ctx)
            # The applier returns {path: rendered json text}; the caller writes it.
            return json.loads(written[path])

    def provider(self, doc):
        return doc["provider"][A.PROVIDER_ID]

    def test_models_are_keyed_by_id_with_limits(self):
        doc = self.apply([
            {"id": "glm-5.3", "name": "GLM-5.3", "context_window": 200000, "max_output": 32000},
            {"id": "kimi-k3"},
            {"name": "no id"},
        ])
        provider = self.provider(doc)
        self.assertEqual(provider["npm"], "@ai-sdk/openai-compatible")
        self.assertEqual(provider["package"], "@opencode/ai/providers/openai-compatible")
        self.assertEqual(provider["options"]["baseURL"], "http://127.0.0.1:8791/v1")
        self.assertEqual(provider["settings"], {
            "baseURL": "http://127.0.0.1:8791/v1",
            "apiKey": "sk-fixture",
        })
        self.assertIsInstance(provider["models"], dict)
        self.assertEqual(sorted(provider["models"]), ["glm-5.3", "kimi-k3"])
        self.assertEqual(provider["models"]["glm-5.3"], {
            "name": "GLM-5.3",
            "modelID": "glm-5.3",
            "limit": {"context": 200000, "output": 32000},
        })
        self.assertEqual(provider["models"]["kimi-k3"], {
            "name": "kimi-k3",
            "modelID": "kimi-k3",
        })

    def test_multimodal_model_emits_modalities(self):
        doc = self.apply([
            {"id": "vision-1", "name": "Vision 1", "multimodal": True,
             "capabilities": {"vision": True, "tool_calls": True}},
            {"id": "text-1", "name": "Text 1", "multimodal": False,
             "capabilities": {"vision": False}},
            {"id": "cap-only", "capabilities": {"vision": True}},
            {"id": "entry-max", "context_length": 128000, "max_output_tokens": 16384},
        ])
        models = self.provider(doc)["models"]
        self.assertEqual(models["vision-1"]["modalities"],
                         {"input": ["text", "image"], "output": ["text"]})
        self.assertEqual(models["cap-only"]["modalities"],
                         {"input": ["text", "image"], "output": ["text"]})
        self.assertNotIn("modalities", models["text-1"])
        self.assertEqual(models["entry-max"]["limit"],
                         {"context": 128000, "output": 16384})

    def test_existing_config_is_preserved(self):
        with tempfile.TemporaryDirectory(prefix="opencode-") as tmp:
            path = os.path.join(tmp, "opencode.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"theme": "dark", "provider": {"other": {"models": {"x": {}}}}},
                          handle)
            ctx = {"base_url_v1": "http://127.0.0.1:8791/v1", "api_key": "sk-fixture",
                   "models": [{"id": "glm-5.3"}]}
            written = A._apply_opencode({"config": path}, ctx)
            doc = json.loads(written[path])
        self.assertEqual(doc["theme"], "dark")
        self.assertIn("other", doc["provider"])
        self.assertIn("glm-5.3", self.provider(doc)["models"])

    def test_jsonc_detection_comments_trailing_commas_and_url_strings(self):
        with tempfile.TemporaryDirectory(prefix="opencode-home-") as tmp:
            cfg_dir = os.path.join(tmp, ".config", "opencode")
            os.makedirs(cfg_dir)
            jsonc_path = os.path.join(cfg_dir, "opencode.jsonc")
            json_path = os.path.join(cfg_dir, "opencode.json")
            # Both exist -> opencode.jsonc wins.
            with open(json_path, "w", encoding="utf-8") as handle:
                handle.write("{}")
            with open(jsonc_path, "w", encoding="utf-8") as handle:
                handle.write(
                    '{\n'
                    '  // line comment before schema\n'
                    '  "$schema": "https://opencode.ai/config.json",\n'
                    '  /* block comment\n'
                    '     across lines */\n'
                    '  "plugin": ["oh-my-openagent@5.1.27",],\n'
                    '  "agent": {"goal": {"prompt": "keep /* not a comment */ and https://example.com//path",},},\n'
                    '  "mcp": {"srv": {"command": "node",},},\n'
                    '  "provider": {\n'
                    '    "other": {\n'
                    '      "options": {"baseURL": "http://127.0.0.1:4010/v1",},\n'
                    '      "models": {"m": {"name": "m",},},\n'
                    '    },\n'
                    '  },\n'
                    '}\n'
                )
            resolved = A.CLIENTS["opencode"]["files"](tmp)["config"]
            self.assertEqual(resolved, jsonc_path)
            written = A._apply_opencode({"config": resolved}, {
                "base_url_v1": "http://127.0.0.1:8791/v1",
                "api_key": "sk-test",
                "models": [{"id": "glm-5.3", "name": "GLM-5.3"}],
            })
            doc = json.loads(written[jsonc_path])
            self.assertEqual(doc["$schema"], "https://opencode.ai/config.json")
            self.assertEqual(doc["plugin"], ["oh-my-openagent@5.1.27"])
            self.assertEqual(doc["agent"]["goal"]["prompt"],
                             "keep /* not a comment */ and https://example.com//path")
            self.assertIn("srv", doc["mcp"])
            self.assertIn("other", doc["provider"])
            self.assertEqual(doc["provider"]["other"]["options"]["baseURL"],
                             "http://127.0.0.1:4010/v1")
            self.assertIn(A.PROVIDER_ID, doc["provider"])

    def test_fetch_models_from_gateway_preserves_rich_fields(self):
        fake_payload = {
            "data": [{
                "id": "vl-model",
                "name": "VL Model",
                "context_length": 131072,
                "max_output_tokens": 16384,
                "multimodal": True,
                "capabilities": {"vision": True, "reasoning": True},
                "reasoning_efforts": ["low", "high"],
                "consumption_rate": 0.5,
            }]
        }
        resp = MagicMock()
        resp.__enter__.return_value.read.return_value = json.dumps(fake_payload).encode("utf-8")
        with patch("urllib.request.urlopen", return_value=resp):
            models = A.fetch_models_from_gateway("http://127.0.0.1:8791", "sk-test")
        self.assertEqual(len(models), 1)
        m = models[0]
        self.assertEqual(m["id"], "vl-model")
        self.assertEqual(m["context_window"], 131072)
        self.assertEqual(m["max_output"], 16384)
        self.assertTrue(m["multimodal"])
        self.assertEqual(m["capabilities"], {"vision": True, "reasoning": True})
        self.assertEqual(m["reasoning_efforts"], ["low", "high"])
        self.assertEqual(m["consumption_rate"], 0.5)


class CodexTomlQuotedHeaders(unittest.TestCase):
    def test_double_and_single_quoted_table_roundtrip(self):
        for header in ('[model_providers."trae2api-hub"]', "[model_providers.'trae2api-hub']"):
            with self.subTest(header=header):
                original = (
                    'model_provider = "other"\n'
                    '\n'
                    '%s\n'
                    'name = "Old Name"\n'
                    'base_url = "http://127.0.0.1:9999/v1"\n'
                    'wire_api = "responses"\n'
                    'requires_openai_auth = true\n'
                    'supports_websockets = true\n'
                    'stream_idle_timeout_ms = 60000\n'
                    'stream_max_retries = 3\n'
                    'request_max_retries = 3\n'
                ) % header
                with tempfile.TemporaryDirectory(prefix="codex-") as tmp:
                    cfg_path = os.path.join(tmp, "config.toml")
                    auth_path = os.path.join(tmp, "auth.json")
                    with open(cfg_path, "w", encoding="utf-8") as handle:
                        handle.write(original)
                    written = A._apply_codex(
                        {"config": cfg_path, "auth": auth_path},
                        {"base_url_v1": "http://127.0.0.1:8791/v1", "api_key": "sk-codex",
                         "model": "glm-5.3", "models": []},
                    )
                    rendered = written[cfg_path]
                # Original quote style preserved, no duplicate table header.
                self.assertEqual(rendered.count(header), 1)
                self.assertNotIn("[model_providers.trae2api-hub]", rendered)
                parsed = tomllib.loads(rendered)
                prov = parsed["model_providers"]["trae2api-hub"]
                self.assertEqual(prov["name"], A.PROVIDER_NAME)
                self.assertEqual(prov["base_url"], "http://127.0.0.1:8791/v1")
                self.assertEqual(prov["wire_api"], "responses")
                self.assertIs(prov["requires_openai_auth"], True)
                self.assertIs(prov["supports_websockets"], False)
                self.assertEqual(prov["stream_idle_timeout_ms"], 300000)
                self.assertEqual(prov["stream_max_retries"], 3)
                self.assertEqual(prov["request_max_retries"], 3)
                self.assertNotIn("env_key", prov)

    def test_top_key_stops_before_quoted_table_header(self):
        original = (
            '[model_providers."trae2api-hub"]\n'
            'name = "Trae2API-Hub"\n'
            'base_url = "http://127.0.0.1:8791/v1"\n'
        )
        updated = A.toml_upsert_top_key(original, "model_provider", "trae2api-hub")
        parsed = tomllib.loads(updated)
        self.assertEqual(parsed["model_provider"], "trae2api-hub")
        self.assertEqual(parsed["model_providers"]["trae2api-hub"]["name"], "Trae2API-Hub")

    def test_existing_custom_env_key_is_preserved(self):
        original = (
            '[model_providers."trae2api-hub"]\n'
            'name = "Trae2API-Hub"\n'
            'env_key = "CUSTOM_TRAE_KEY"\n'
            'requires_openai_auth = true\n'
        )
        with tempfile.TemporaryDirectory(prefix="codex-") as tmp:
            cfg_path = os.path.join(tmp, "config.toml")
            auth_path = os.path.join(tmp, "auth.json")
            with open(cfg_path, "w", encoding="utf-8") as handle:
                handle.write(original)
            written = A._apply_codex(
                {"config": cfg_path, "auth": auth_path},
                {"base_url_v1": "http://127.0.0.1:8791/v1", "api_key": "sk-codex", "models": []},
            )
            parsed = tomllib.loads(written[cfg_path])
        self.assertEqual(parsed["model_providers"]["trae2api-hub"]["env_key"], "CUSTOM_TRAE_KEY")


class GatewayAgentsAndApply(unittest.TestCase):
    def test_gateway_models_for_agents_unpacks_three_tuples_and_dicts(self):
        tuples = [
            ("glm-5.3", {
                "display_name": "GLM-5.3",
                "context_window": 200000,
                "max_tokens": 32000,
                "multimodal": True,
                "consumption_rate": 0.25,
                "thinking_config": {"options": ["low", "high"]},
            }, "cn"),
        ]
        with patch.object(P, "fetch_models_merged", return_value=tuples):
            res = P.gateway_models_for_agents(realm="cn")
        models = res["models"]
        self.assertEqual(len(models), 1)
        item = models[0]
        self.assertEqual(item["id"], "GLM-5.3")
        self.assertEqual(item["name"], "GLM-5.3")
        self.assertEqual(item["context_window"], 200000)
        self.assertEqual(item["max_output"], 32000)
        self.assertTrue(item["multimodal"])
        self.assertIn("vision", item["capabilities"])
        self.assertEqual(item["consumption_rate"], 0.25)

        # Also tolerate mocked dict entries.
        with patch.object(P, "fetch_models_merged", return_value=[
            {"id": "d-1", "name": "D1", "context_length": 64000, "max_output_tokens": 8192}
        ]):
            res2 = P.gateway_models_for_agents()
        self.assertEqual(res2["models"][0]["id"], "d-1")
        self.assertEqual(res2["models"][0]["context_window"], 64000)
        self.assertEqual(res2["models"][0]["max_output"], 8192)

    def test_agents_apply_opencode_populates_local_models_without_fetch(self):
        handler = object.__new__(P.Handler)
        handler.path = "/agents/apply"
        handler.headers = {}
        handler._panel_ok = lambda: True
        handler._client_is_loopback = lambda: True
        handler._request_realm = lambda: "cn"
        handler._payload_or_error = lambda: {
            "client": "opencode",
            "base_url": "http://127.0.0.1:8791",
            "api_key": "sk-local",
        }
        captured = {}
        handler._json = lambda code, body: captured.update({"code": code, "body": body})
        with patch.object(P, "fetch_models", return_value=[("glm-5.3", {"display_name": "GLM-5.3", "context_window": 128000})]), \
             patch.object(P.trae_agents, "integrate", return_value={"ok": True}) as mock_int:
            handler._do_POST_inner()
        self.assertEqual(captured["code"], 200)
        passed_models = mock_int.call_args.kwargs.get("models")
        self.assertTrue(passed_models, "opencode /agents/apply must populate local models")
        self.assertEqual(passed_models[0]["id"], "GLM-5.3")


class CacheReadKeyUnification(unittest.TestCase):
    KEYS = (
        "cache_read_input_tokens",
        "prompt_cache_hit_tokens",
        "cached_tokens",
        "cache_read_input_tokens_total",
    )

    def test_all_three_normalizers_support_four_keys(self):
        for key in self.KEYS:
            with self.subTest(key=key):
                u = {"prompt_tokens": 100, "completion_tokens": 10, key: 37}
                fields, meta = P.usage_fields(u)
                self.assertEqual(fields["cached_tokens"], 37)
                self.assertTrue(meta["cached_reported"])
                self.assertEqual(P._extract_usage(u)["cached_tokens"], 37)
                ru = P._responses_usage(u)
                self.assertEqual(ru["input_tokens_details"]["cached_tokens"], 37)
                au = ANT.chat_usage_to_anthropic(u)
                self.assertEqual(au["cache_read_input_tokens"], 37)
                self.assertEqual(au["input_tokens"], 63)

                # prompt_tokens_details fallback
                u_det = {"prompt_tokens": 100, "completion_tokens": 10,
                         "prompt_tokens_details": {key: 23}}
                self.assertEqual(P._extract_usage(u_det)["cached_tokens"], 23)
                self.assertEqual(P._responses_usage(u_det)["input_tokens_details"]["cached_tokens"], 23)
                self.assertEqual(ANT.chat_usage_to_anthropic(u_det)["cache_read_input_tokens"], 23)

        # completion_tokens_details.cached_tokens must NOT be treated as prompt cache read.
        bad = {"prompt_tokens": 100, "completion_tokens": 10,
               "completion_tokens_details": {"cached_tokens": 15}}
        fields, meta = P.usage_fields(bad)
        self.assertEqual(fields["cached_tokens"], 0)
        self.assertFalse(meta["cached_reported"])
        self.assertEqual(P._responses_usage(bad)["input_tokens_details"]["cached_tokens"], 0)
        self.assertEqual(ANT.chat_usage_to_anthropic(bad)["cache_read_input_tokens"], 0)


class CdpUsageAndEngineField(unittest.TestCase):
    def _make_handler(self):
        h = object.__new__(P.Handler)
        h.headers = {}
        h.key_entry = None
        h.captured = []
        h._json = lambda code, body: h.captured.append(("json", code, body))
        h._error = lambda code, msg, etype="invalid_request_error": h.captured.append(("error", code, msg, etype))
        return h

    def test_handle_agent_ui_records_usage_on_success_and_error(self):
        import trae_cdp_bridge

        # Success path
        h = self._make_handler()
        with patch.object(trae_cdp_bridge, "invoke_trae_bridge", return_value={"ok": True, "text": "hello", "session": "s1"}), \
             patch.object(P, "record_usage") as mock_rec:
            h._handle_agent_ui({"model": "deepseek-v4.1-flash", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(h.captured[0][0], "json")
        self.assertEqual(h.captured[0][1], 200)
        mock_rec.assert_called_once()
        self.assertIsNone(mock_rec.call_args.args[1])
        self.assertEqual(mock_rec.call_args.kwargs.get("engine"), "cdp")
        self.assertEqual(mock_rec.call_args.kwargs.get("status"), 200)
        self.assertIsInstance(mock_rec.call_args.kwargs.get("elapsed_ms"), int)

        # Bridge ok=False error path
        h2 = self._make_handler()
        with patch.object(trae_cdp_bridge, "invoke_trae_bridge", return_value={"ok": False, "error": "boom"}), \
             patch.object(P, "record_usage") as mock_rec2:
            h2._handle_agent_ui({"model": "deepseek-v4.1-flash", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(h2.captured[0][1], 502)
        mock_rec2.assert_called_once()
        self.assertIsNone(mock_rec2.call_args.args[1])
        self.assertEqual(mock_rec2.call_args.kwargs.get("engine"), "cdp")
        self.assertEqual(mock_rec2.call_args.kwargs.get("status"), 502)

        # Timeout error path
        h3 = self._make_handler()
        with patch.object(trae_cdp_bridge, "invoke_trae_bridge", side_effect=subprocess.TimeoutExpired("cmd", 75)), \
             patch.object(P, "record_usage") as mock_rec3:
            h3._handle_agent_ui({"model": "deepseek-v4.1-flash", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(h3.captured[0][1], 504)
        mock_rec3.assert_called_once()
        self.assertEqual(mock_rec3.call_args.kwargs.get("engine"), "cdp")
        self.assertEqual(mock_rec3.call_args.kwargs.get("status"), 504)

    def test_record_usage_stores_engine_and_missing_usage_honestly(self):
        rows = []
        with patch.object(P, "_persist_usage", side_effect=lambda row, summary, label: rows.append(row)):
            P.record_usage("deepseek-v4.1-flash", None, stream=False, elapsed_ms=123,
                           engine="cdp", status=200)
            P.record_usage("glm-5.3", {"prompt_tokens": 10, "completion_tokens": 5},
                           stream=True, elapsed_ms=50, engine="v5")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["engine"], "cdp")
        self.assertEqual(rows[0]["status"], 200)
        self.assertTrue(rows[0]["usage_missing"])
        self.assertEqual(rows[0]["usage_source"], "missing")
        self.assertEqual(rows[1]["engine"], "v5")
        self.assertFalse(rows[1]["usage_missing"])

    def test_detect_response_engine_helper(self):
        V5StreamResponse = type("V5StreamResponse", (), {})
        V3AgentStreamResponse = type("V3AgentStreamResponse", (), {})
        self.assertEqual(P._detect_response_engine(V5StreamResponse(), solo=True), "v5")
        self.assertEqual(P._detect_response_engine(V3AgentStreamResponse(), solo=True), "v3")
        self.assertEqual(P._detect_response_engine(io.BytesIO(b""), solo=True), "solo")
        self.assertEqual(P._detect_response_engine(io.BytesIO(b""), solo=False), "raw")


class ReviewRegressionTests(unittest.TestCase):
    def test_handle_agent_ui_responses_stream_disconnect_records_499_without_error(self):
        import trae_cdp_bridge

        h = object.__new__(P.Handler)
        h.headers = {}
        h.key_entry = None
        h.close_connection = False
        h.captured = []
        h._json = lambda code, body: h.captured.append(("json", code, body))
        h._error = lambda code, msg, etype="invalid_request_error": h.captured.append(("error", code, msg, etype))
        h._sse_begin = lambda: h.captured.append(("sse_begin",))
        h._sse_end = lambda: h.captured.append(("sse_end",))
        writes = [0]

        def _flaky_write(data):
            writes[0] += 1
            if writes[0] >= 2:
                raise BrokenPipeError("client disconnected")

        h._sse_write = _flaky_write
        with patch.object(trae_cdp_bridge, "invoke_trae_bridge", return_value={"ok": True, "text": "hello", "session": "s1"}), \
             patch.object(P, "record_usage") as mock_rec:
            h._handle_agent_ui({"model": "deepseek-v4.1-flash", "stream": True, "input": "hi"}, responses_mode=True)
        self.assertTrue(h.close_connection)
        self.assertFalse(any(ev[0] == "error" for ev in h.captured),
                         "must not call _error() after SSE headers have been sent")
        mock_rec.assert_called_once()
        self.assertEqual(mock_rec.call_args.kwargs.get("engine"), "cdp")
        self.assertEqual(mock_rec.call_args.kwargs.get("status"), 499)
        self.assertTrue(mock_rec.call_args.kwargs.get("stream"))

    def test_gateway_models_for_agents_prefers_available_cross_realm_duplicate(self):
        rows = [
            {
                "id": "GLM-5.3",
                "name": "GLM-5.3",
                "owned_by": "trae",
                "upstream_key": "glm-5.3",
                "available": False,
                "context_length": 64000,
                "realm": "cn",
            },
            {
                "id": "GLM-5.3",
                "name": "GLM-5.3",
                "owned_by": "trae",
                "upstream_key": "glm-5.3",
                "available": True,
                "context_length": 200000,
                "realm": "intl",
            },
        ]
        with patch.object(P, "fetch_models_merged", return_value=rows):
            res = P.gateway_models_for_agents()
        self.assertEqual(len(res["models"]), 1)
        self.assertEqual(res["models"][0]["context_window"], 200000)

    def test_aggregate_with_envelope_retry_forwards_usage_ctx(self):
        usage_ctx = {"engine": "v5", "realm": "cn", "realm_reason": ""}
        calls = [0]

        def fake_aggregate(resp, model, *_a, **_kw):
            calls[0] += 1
            if calls[0] == 1:
                raise P.UpstreamStatus(418, "transient envelope")
            return {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}

        def fake_opener(payload, session_key=None, target_realm=None, session_scope=None, usage_ctx=None):
            if usage_ctx is not None:
                usage_ctx["engine"] = "v3"
            return io.BytesIO(b""), MagicMock(uid="acct-2"), b"{}"

        with patch.object(P, "aggregate_stream", side_effect=fake_aggregate), \
             patch.object(P, "should_retry_envelope", return_value=True), \
             patch.object(P, "_handle_envelope_account_cooldown"), \
             patch.object(P.time, "sleep"):
            obj, _ = P.aggregate_with_envelope_retry(
                io.BytesIO(b""), {"model": "glm-5.3"}, "sk", "cn", "glm-5.3",
                {}, MagicMock(uid="acct-1"), opener=fake_opener, usage_ctx=usage_ctx,
            )
        self.assertEqual(usage_ctx["engine"], "v3")
        self.assertEqual(obj["usage"]["prompt_tokens"], 5)

    def test_opencode_and_codex_handle_utf8_bom(self):
        with tempfile.TemporaryDirectory(prefix="bom-") as tmp:
            oc_path = os.path.join(tmp, "opencode.jsonc")
            with open(oc_path, "wb") as fh:
                fh.write(b'\xef\xbb\xbf{\n  // bom comment\n  "theme": "dark",\n}\n')
            oc_written = A._apply_opencode({"config": oc_path}, {
                "base_url_v1": "http://127.0.0.1:8791/v1",
                "api_key": "sk-bom",
                "models": [{"id": "glm-5.3"}],
            })
            oc_doc = json.loads(oc_written[oc_path])
            self.assertEqual(oc_doc["theme"], "dark")
            self.assertIn(A.PROVIDER_ID, oc_doc["provider"])

            cx_path = os.path.join(tmp, "config.toml")
            cx_auth = os.path.join(tmp, "auth.json")
            with open(cx_path, "wb") as fh:
                fh.write(
                    b'\xef\xbb\xbf[model_providers."trae2api-hub"]\n'
                    b'name = "Old"\nstream_max_retries = 3\n'
                )
            cx_written = A._apply_codex(
                {"config": cx_path, "auth": cx_auth},
                {"base_url_v1": "http://127.0.0.1:8791/v1", "api_key": "sk-bom", "models": []},
            )
            parsed = tomllib.loads(cx_written[cx_path])
            self.assertEqual(cx_written[cx_path].count('[model_providers."trae2api-hub"]'), 1)
            self.assertEqual(parsed["model_providers"]["trae2api-hub"]["stream_max_retries"], 3)

    def test_opencode_multimodal_ensures_image_and_skips_bad_limits(self):
        with tempfile.TemporaryDirectory(prefix="opencode-edge-") as tmp:
            path = os.path.join(tmp, "opencode.json")
            written = A._apply_opencode({"config": path}, {
                "base_url_v1": "http://127.0.0.1:8791/v1",
                "api_key": "sk-edge",
                "models": [
                    {"id": "vl-fix", "multimodal": True, "modalities": {"input": ["text"]}},
                    {"id": "bad-lim", "context_window": "N/A", "max_output": "bad"},
                ],
            })
            models = json.loads(written[path])["provider"][A.PROVIDER_ID]["models"]
            self.assertEqual(models["vl-fix"]["modalities"],
                             {"input": ["text", "image"], "output": ["text"]})
            self.assertNotIn("limit", models["bad-lim"])

    def test_toml_upsert_table_preserves_crlf_without_mixed_endings(self):
        original = (
            '[model_providers."trae2api-hub"]\r\n'
            'name = "Old"\r\n'
            'stream_max_retries = 3\r\n'
        )
        updated = A.toml_upsert_table(
            original, "model_providers.trae2api-hub",
            {"name": "New", "base_url": "http://127.0.0.1:8791/v1"},
        )
        self.assertNotIn("\n", updated.replace("\r\n", ""))
        parsed = tomllib.loads(updated)
        self.assertEqual(parsed["model_providers"]["trae2api-hub"]["name"], "New")
        self.assertEqual(parsed["model_providers"]["trae2api-hub"]["stream_max_retries"], 3)


if __name__ == "__main__":
    unittest.main()
