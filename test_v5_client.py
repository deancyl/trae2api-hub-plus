#!/usr/bin/env python3
"""Unit tests for trae_v5_client.py (v1.13.0 native v5/generate engine)."""

import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trae_v5_client as V5
import trae_proxy as P


def _fake_account(uid="1234567890", token="tok_test"):
    return SimpleNamespace(uid=uid, token=token, realm="cn", extra={})


class FakeStream:
    def __init__(self, lines):
        self._lines = [ln.encode("utf-8") if isinstance(ln, str) else ln for ln in lines]
        self.closed = False

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        self.closed = True


class TestV5ToolMapping(unittest.TestCase):
    def test_bijective_mapping_and_sanitization(self):
        tools = [
            {"type": "function", "function": {"name": "exec_command", "description": "Run cmd", "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}}}}},
            {"type": "function", "function": {"name": "functions.apply-patch", "description": "Patch", "parameters": {"type": "object", "properties": {}}}},
            {"type": "function", "name": "functions_apply_patch", "description": "Collide", "parameters": {"type": "object", "properties": {}}},
        ]
        caps, o2f, f2o = V5.build_mcp_capabilities(tools)
        self.assertIsNotNone(caps)
        self.assertEqual(len(caps["mcp_tools"]), 1)
        self.assertFalse(caps["mcp_tools"][0]["defer_loading"])
        self.assertEqual(len(caps["mcp_tools"][0]["tools"]), 3)
        # No collisions in full_label
        self.assertEqual(len(set(o2f.values())), 3)
        for orig, full in o2f.items():
            self.assertEqual(V5.restore_tool_name(full, f2o), orig)
        # input_schema must be JSON string
        for t in caps["mcp_tools"][0]["tools"]:
            parsed = json.loads(t["input_schema"])
            self.assertEqual(parsed["type"], "object")


class TestV5RequestAndStateMachine(unittest.TestCase):
    def setUp(self):
        self.store = V5.V5SessionStore(max_entries=16, ttl_sec=600)
        self.acc = _fake_account()

    def test_first_turn_and_tool_results_and_followup(self):
        payload1 = {
            "model": "MiniMax-M4",
            "messages": [
                {"role": "system", "content": "Always end with [OK]."},
                {"role": "user", "content": "Call exec_command"},
            ],
            "tools": [
                {"type": "function", "function": {"name": "exec_command", "description": "run", "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}}}}},
            ],
        }
        b1, st1, f2o1, m1 = V5.build_v5_request(
            self.acc, payload1, "minimax-m4", display_name="MiniMax-M4",
            session_key="codex-thread-1", store=self.store,
        )
        self.assertEqual(m1["mode"], "fresh")
        self.assertEqual(b1["run_context"]["agent"]["agent_type"], "solo_agent_lite")
        self.assertEqual(b1["run_context"]["agent"]["config_name"], "minimax-m4")
        self.assertEqual(b1["run_context"]["base_render_context"]["raw_rules"][0]["content"], "Always end with [OK].")
        self.assertEqual(b1["run_context"]["capabilities"]["available_tool_list"], ["mcp_codex_exec_command"])

        # Simulate Turn 1 SSE returning context_config + history + tool_call_delta + token_usage
        sse1 = [
            "event:context_config\n",
            'data:{"context_id":"ctx_111"}\n',
            "event:history\n",
            'data:{"history":{"history_id":"hist_1"}}\n',
            "event:reasoning_delta\n",
            'data:{"delta":"Thinking..."}\n',
            "event:tool_call_delta\n",
            'data:{"index":0,"tool_call_id":"call_abc","tool_name":"mcp_codex_exec_command","arguments_delta":"{\\"cmd\\":\\"dir\\"}"}\n',
            "event:tool_call_done\n",
            'data:{"index":0,"tool_call_id":"call_abc","status":"completed"}\n',
            "event:history\n",
            'data:{"history":{"history_id":"hist_2"}}\n',
            "event:token_usage\n",
            'data:{"prompt_tokens":100,"completion_tokens":20,"total_tokens":120,"cache_read_input_tokens":50}\n',
            "event:request_completion\n",
            'data:{"status":"completed","finish_reason":"tool_calls"}\n',
        ]
        v5_resp = V5.V5StreamResponse(FakeStream(sse1), st1, f2o1, m1["turn_count"], store=self.store)
        chunks = list(V5.iter_v5_deltas(v5_resp))
        # Verify restored tool name, finish_reason, and cached_tokens
        tc_chunk = [d for d, _, _ in chunks if d and "tool_calls" in d][0]
        self.assertEqual(tc_chunk["tool_calls"][0]["function"]["name"], "exec_command")
        self.assertEqual(tc_chunk["tool_calls"][0]["id"], "call_abc")
        usage_chunk = [u for _, _, u in chunks if u is not None][0]
        self.assertEqual(usage_chunk["prompt_tokens_details"]["cached_tokens"], 50)

        # Turn 2: Tool result continuation (even with session_key=None, matched via tool_call_id!)
        payload2 = {
            "model": "MiniMax-M4",
            "messages": [
                {"role": "system", "content": "Always end with [OK]."},
                {"role": "user", "content": "Call exec_command"},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "call_abc", "type": "function", "function": {"name": "exec_command", "arguments": '{"cmd":"dir"}'}}]},
                {"role": "tool", "tool_call_id": "call_abc", "content": "file1.txt"},
            ],
            "tools": payload1["tools"],
        }
        b2, st2, _, m2 = V5.build_v5_request(
            self.acc, payload2, "minimax-m4", display_name="MiniMax-M4",
            session_key=None, store=self.store,
        )
        self.assertEqual(m2["mode"], "tool_results")
        self.assertEqual(b2["context_id"], "ctx_111")
        self.assertEqual(b2["history_id_list"], ["hist_1", "hist_2"])
        self.assertNotIn("run_context", b2)
        res0 = b2["input"]["tool_results"]["results"][0]
        self.assertEqual(res0["tool_call_id"], "call_abc")
        self.assertEqual(res0["tool_name"], "mcp_codex_exec_command")
        self.assertEqual(res0["status"], "success")
        self.assertEqual(res0["output"], "file1.txt")

    def test_kuka_uses_solo_agent_remote_with_capabilities(self):
        payload = {
            "model": "Kuka-T",
            "messages": [{"role": "user", "content": "Hi"}],
            "tools": [{"type": "function", "function": {"name": "exec_command", "description": "run", "parameters": {"type": "object", "properties": {}}}}],
        }
        body, _, _, _ = V5.build_v5_request(self.acc, payload, "Kuka-T", store=self.store)
        self.assertEqual(body["run_context"]["agent"]["agent_type"], "solo_agent_remote")
        self.assertEqual(body["run_context"]["agent"]["config_name"], "Kuka-T")
        self.assertIn("capabilities", body["run_context"])
        self.assertEqual(body["run_context"]["capabilities"]["available_tool_list"], ["mcp_codex_exec_command"])

    def test_stateless_bootstrap_on_cache_miss(self):
        payload = {
            "model": "MiniMax-M4",
            "messages": [
                {"role": "user", "content": "First Q"},
                {"role": "assistant", "content": "First A"},
                {"role": "user", "content": "Second Q"},
            ],
        }
        body, _, _, meta = V5.build_v5_request(self.acc, payload, "minimax-m4", session_key="restarted", store=self.store)
        self.assertEqual(meta["mode"], "fresh")
        rules = (body.get("run_context") or {}).get("base_render_context", {}).get("raw_rules") or []
        self.assertFalse(any(r.get("file_path") == "CONVERSATION_HISTORY.md" for r in rules))
        user_txt = body["input"]["user_message"]["messages"][0]["text_content"]
        self.assertIn("First Q", user_txt)
        self.assertIn("Second Q", user_txt)

    def test_inline_image_detection(self):
        p_img = {"messages": [{"role": "user", "content": [{"type": "input_image", "image_url": "data:image/png;base64,AA"}]}]}
        p_txt = {"messages": [{"role": "user", "content": [{"type": "text", "text": "hello"}]}]}
        self.assertTrue(V5.payload_has_inline_images(p_img))
        self.assertFalse(V5.payload_has_inline_images(p_txt))

    def test_v5_enabled_flag(self):
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "0"}):
            self.assertFalse(V5.v5_enabled())
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1"}):
            self.assertTrue(V5.v5_enabled())

    def test_proxy_solo_deltas_dispatches_v5(self):
        st = V5.V5SessionState("k", "000000000000000000000001")
        sse = [
            "event:output_text_delta\n",
            'data:{"delta":"Hello V5"}\n',
            "event:request_completion\n",
            'data:{"status":"completed","finish_reason":"stop"}\n',
        ]
        resp = V5.V5StreamResponse(FakeStream(sse), st, {}, 1, store=self.store)
        out = list(P._solo_deltas(resp))
        self.assertEqual(out[0][0]["content"], "Hello V5")
        self.assertEqual(out[1][1], "stop")

    def test_agents_overview_evidence_and_empty_catalog_guard(self):
        import tempfile
        import trae_agents
        with tempfile.TemporaryDirectory() as td:
            codex_dir = os.path.join(td, ".codex")
            os.makedirs(codex_dir, exist_ok=True)
            with open(os.path.join(codex_dir, "config.toml"), "w", encoding="utf-8") as f:
                f.write('model_provider = "trae2api-hub"\n')
            # Empty catalog sync must refuse to overwrite
            self.assertIsNone(trae_agents.sync_codex_desktop_catalog([], home=td))
            ov = trae_agents.overview(td, home=td)
            codex = [c for c in ov["clients"] if c["id"] == "codex"][0]
            self.assertTrue(codex["installed"])
            self.assertTrue(codex["evidence"])
            self.assertTrue(any("config.toml" in p for p in codex["config_paths"]))

    def test_per_model_cooldown_isolation(self):
        import tempfile
        import trae_accounts as A
        with tempfile.TemporaryDirectory() as td:
            acc = A.Account({"uid": "u1", "token": "t1", "realm": "cn"}, path=os.path.join(td, "u1.json"))
            import time as _t
            # Model-scoped 502 / 429 must only cool Kuka-T, never freeze MiniMax-M4 globally
            acc.note_error("HTTP 502 transient", code=502, model="Kuka-T", cooldown=15, persist=False)
            self.assertGreater(acc.model_cooldowns.get("Kuka-T", 0), _t.time())
            self.assertEqual(acc.model_cooldowns.get("MiniMax-M4", 0), 0)
            self.assertFalse(acc.in_cooldown())
            # Account-wide 4008 quota exhausted must still freeze globally
            acc.note_error("Trae 4008: quota exhausted", code=4008, model="MiniMax-M4", cooldown=60, persist=False)
            self.assertTrue(acc.in_cooldown())

    def test_open_upstream_slot_wait_and_busy_timeout(self):
        import tempfile
        import threading
        import time as _t
        from unittest import mock
        import trae_accounts as A

        with tempfile.TemporaryDirectory() as td:
            # 1. Default max_inflight is 6
            default_pool = A.AccountPool(td, log=lambda *a, **k: None)
            self.assertEqual(default_pool.max_inflight, 6)

            # 2. Saturated pool waits for slot release and succeeds
            pool = A.AccountPool(td, log=lambda *a, **k: None, max_inflight=1)
            acc = A.Account(
                {"uid": "u_slot", "token": "t_slot", "realm": "cn",
                 "expiredAt": _t.time() + 3600},
                path=os.path.join(td, "u_slot.json"),
            )
            pool.accounts = [acc]
            acc.add_inflight()  # saturate max_inflight=1

            def _release_later():
                _t.sleep(0.12)
                acc.release_inflight()

            fake_resp = FakeStream(["event:request_completion\n", 'data:{"status":"completed"}\n'])
            payload = {"model": "MiniMax-M4", "messages": [{"role": "user", "content": "hi"}]}
            t = threading.Thread(target=_release_later, daemon=True)
            t.start()
            with mock.patch.object(P, "POOL", pool), \
                 mock.patch.object(P, "SLOT_WAIT_MAX", 2.0), \
                 mock.patch.object(P, "SLOT_WAIT_INTERVAL", 0.05), \
                 mock.patch.object(P, "_open_solo_upstream", return_value=fake_resp):
                resp, picked, _ = P.open_upstream(payload, target_realm="cn", solo_model="minimax-m4")
                self.assertEqual(picked.uid, "u_slot")
                resp.close()
            t.join(timeout=1.0)

            # 3. Persistent saturation beyond SLOT_WAIT_MAX raises RateLimited (429), not 503 cooling down
            acc.add_inflight()
            try:
                with mock.patch.object(P, "POOL", pool), \
                     mock.patch.object(P, "SLOT_WAIT_MAX", 0.15), \
                     mock.patch.object(P, "SLOT_WAIT_INTERVAL", 0.05):
                    with self.assertRaises(P.RateLimited) as ctx:
                        P.open_upstream(payload, target_realm="cn", solo_model="minimax-m4")
                    self.assertIn("busy", ctx.exception.detail)
            finally:
                acc.release_inflight()

    def test_v5_stale_continuation_502_invalidates_and_recovers_fresh(self):
        """HTTP 502 on a cached v5 tool_results continuation evicts stale state and retries fresh."""
        import io
        import urllib.error
        from unittest import mock

        store = V5.V5SessionStore()
        acc = _fake_account("u_test_123456")
        stale = V5.V5SessionState("u_test_123456::sess-kuka-502::Kuka-T", "deadbeef0000000000000001")
        stale.context_id = "ctx-dead-pod"
        stale.history_id_list = ["h1", "h2"]
        stale.pending_tool_calls = {"call_dead_1": "mcp_codex_exec_command"}
        stale.orig_to_full = {"exec_command": "mcp_codex_exec_command"}
        stale.full_to_orig = {"mcp_codex_exec_command": "exec_command"}
        stale.turn_count = 3
        store.put(stale)

        payload = {
            "model": "Kuka-T",
            "tools": [{"type": "function", "function": {"name": "exec_command", "parameters": {"type": "object"}}}],
            "messages": [
                {"role": "user", "content": "check repo"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "call_dead_1", "type": "function", "function": {"name": "exec_command", "arguments": "{}"}},
                ]},
                {"role": "tool", "tool_call_id": "call_dead_1", "name": "exec_command", "content": "ok output"},
            ],
        }

        sent_bodies = []

        class _FakeResp:
            def __iter__(self):
                for ln in (
                    b"event: context_config\n",
                    b'data: {"context_id":"ctx-fresh-pod"}\n',
                    b"\n",
                    b"event: output_text_delta\n",
                    b'data: {"delta":"Recovered!"}\n',
                    b"\n",
                    b"event: request_completion\n",
                    b'data: {"finish_reason":"stop"}\n',
                    b"\n",
                ):
                    yield ln

            def close(self):
                pass

        def _fake_urlopen(req, timeout=180):
            body = json.loads(req.data.decode("utf-8"))
            sent_bodies.append(body)
            if len(sent_bodies) == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 502, "Bad Gateway", {},
                    io.BytesIO(b"<html><head><title>502 Bad Gateway</title></head><body><center>TLB</center></body></html>"),
                )
            return _FakeResp()

        with mock.patch.object(V5.urllib.request, "urlopen", side_effect=_fake_urlopen):
            resp = V5.open_v5_chat(acc, payload, "Kuka-T", session_key="sess-kuka-502", store=store)
            deltas = list(V5.iter_v5_deltas(resp))
            resp.close()

        self.assertEqual(len(sent_bodies), 2)
        # First attempt used stale context_id; second attempt was a fresh rebuild with new conversation_id
        self.assertEqual(sent_bodies[0].get("context_id"), "ctx-dead-pod")
        self.assertNotIn("context_id", sent_bodies[1])
        self.assertEqual(sent_bodies[1].get("history_id_list"), [])
        self.assertNotEqual(
            sent_bodies[1]["turn"]["conversation_id"],
            "deadbeef0000000000000001",
        )
        texts = [d.get("content", "") for d, _, _ in deltas if isinstance(d, dict)]
        self.assertIn("Recovered!", "".join(texts))
        # Stale tool_call_id must have been evicted
        self.assertIsNone(store.find_by_tool_call_ids(["call_dead_1"]))

    def test_v5_kuka_http_error_preserves_status_and_strips_html(self):
        """Kuka-T 5xx on v5 falls back to v3; non-5xx preserves HTTP status code and strips HTML noise."""
        import io
        import urllib.error
        from unittest import mock
        import trae_proxy as P

        acc = _fake_account("u_test_123456")
        html_502 = b"<html>\n<head><title>502 Bad Gateway</title></head>\n<body>\n<center><h1>502 Bad Gateway</h1></center>\n<hr><center>TLB</center>\n</body>\n</html>"
        html_429 = b"<html><head><title>429 Too Many Requests</title></head><body><center>TLB</center></body></html>"

        def _raise_502(*args, **kwargs):
            raise urllib.error.HTTPError(
                V5.V5_GENERATE_URL, 502, "Bad Gateway", {}, io.BytesIO(html_502),
            )

        def _raise_429(*args, **kwargs):
            raise urllib.error.HTTPError(
                V5.V5_GENERATE_URL, 429, "Too Many Requests", {}, io.BytesIO(html_429),
            )

        fake_v3 = object()
        # 502 on Kuka-T v5 + v3-agent -> falls back to v3/llm_utils_chat
        V5.reset_v5_cooldown()
        with mock.patch.object(V5, "open_v5_chat", side_effect=_raise_502), \
             mock.patch.object(V5, "open_v3_agent_chat", side_effect=_raise_502), \
             mock.patch.object(P, "_open_solo_chat_fallback", return_value=fake_v3) as fb:
            res = P._open_solo_upstream(acc, {"model": "Kuka-T", "messages": [{"role": "user", "content": "hi"}]}, "Kuka-T")
            self.assertIs(res, fake_v3)
            self.assertEqual(fb.call_count, 1)

        # Non-5xx (429) on Kuka-T v5 -> raises UpstreamStatus with status preserved and HTML stripped
        V5.reset_v5_cooldown()
        with mock.patch.object(V5, "open_v5_chat", side_effect=_raise_429):
            with self.assertRaises(P.UpstreamStatus) as ctx:
                P._open_solo_upstream(acc, {"model": "Kuka-T", "messages": [{"role": "user", "content": "hi"}]}, "Kuka-T")
        V5.reset_v5_cooldown()
        code, detail = P.trae_exc_code_detail(ctx.exception)
        self.assertEqual(code, 429)
        self.assertNotIn("<html>", detail.lower())
        self.assertIn("429 Too Many Requests", detail)
        self.assertIn("TLB", detail)

    def test_solo_messages_parallel_tool_images_keep_tools_contiguous(self):
        """Parallel view_image tool results must stay contiguous after assistant.tool_calls (no MiniMax 2013)."""
        png = (
            "data:image/png;base64,"
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        )
        payload = {
            "model": "MiniMax-M4",
            "messages": [
                {"role": "user", "content": "compare two refs"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "call_img_1", "type": "function", "function": {"name": "view_image", "arguments": '{"path":"a.png"}'}},
                        {"id": "call_img_2", "type": "function", "function": {"name": "view_image", "arguments": '{"path":"b.png"}'}},
                    ],
                },
                {"role": "tool", "tool_call_id": "call_img_1", "content": [{"type": "image_url", "image_url": {"url": png}}]},
                {"role": "tool", "tool_call_id": "call_img_2", "content": [{"type": "image_url", "image_url": {"url": png}}]},
            ],
        }
        msgs = P._solo_messages(payload)
        roles = [m["role"] for m in msgs]
        self.assertEqual(roles, ["user", "assistant", "tool", "tool", "user"])
        img_parts = [p for p in msgs[-1]["content"] if p.get("type") == "image_url"]
        self.assertEqual(len(img_parts), 2)

    def test_responses_historical_images_pruned_newest_first(self):
        """Long /v1/responses sessions exceeding total image budget prune oldest images instead of failing."""
        import base64

        def _make_img(tag_byte, nbytes):
            return "data:image/png;base64," + base64.b64encode(bytes([tag_byte]) * nbytes).decode("ascii")

        img1 = _make_img(1, 40)
        img2 = _make_img(2, 40)
        img3 = _make_img(3, 40)
        resp_payload = {
            "model": "MiniMax-M4",
            "input": [
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "inspect"}]},
                {"type": "function_call", "call_id": "c1", "name": "view_image", "arguments": "{}"},
                {"type": "function_call_output", "call_id": "c1", "output": [{"type": "input_image", "image_url": img1}]},
                {"type": "function_call", "call_id": "c2", "name": "view_image", "arguments": "{}"},
                {"type": "function_call_output", "call_id": "c2", "output": [{"type": "input_image", "image_url": img2}]},
                {"type": "function_call", "call_id": "c3", "name": "view_image", "arguments": "{}"},
                {"type": "function_call_output", "call_id": "c3", "output": [{"type": "input_image", "image_url": img3}]},
            ],
        }
        with mock.patch.multiple(P, _SOLO_IMAGE_LIMIT=60, _SOLO_IMAGE_TOTAL_LIMIT=90):
            chat = P.responses_to_chat(resp_payload)
            solo = P._solo_messages(chat)
        # Should keep newest 2 images (80 <= 90) and prune oldest img1
        kept_urls = [
            p["image_url"]["url"]
            for m in solo
            for p in (m.get("content") or [])
            if isinstance(p, dict) and p.get("type") == "image_url"
        ]
        self.assertEqual(kept_urls, [img2, img3])

    def test_solo_deltas_emits_queue_notice_as_reasoning_without_polluting_content(self):
        """v3 request_wait_in_queue surfaces as reasoning_content reminder without polluting final content."""
        stream = FakeStream([
            "id:1\n",
            "event:queue_begin\n",
            'data:{"queue_id":"q1"}\n',
            "id:2\n",
            "event:request_wait_in_queue\n",
            'data:{"position":643,"message":"Too many current requests. Your queue position is 643.","queue_id":"q1"}\n',
            "id:3\n",
            'data:{"response":"OK","finish_reason":"stop"}\n',
            "data:[DONE]\n",
        ])
        out = list(P._solo_deltas(stream))
        reasonings = [d.get("reasoning_content", "") for d, _, _ in out if isinstance(d, dict) and d.get("reasoning_content")]
        contents = [d.get("content", "") for d, _, _ in out if isinstance(d, dict) and d.get("content")]
        self.assertTrue(any("643" in r for r in reasonings), f"expected queue pos 643 in {reasonings}")
        self.assertEqual("".join(contents), "OK")

    def test_sync_codex_desktop_catalog_only_if_exists_and_noop_when_unchanged(self):
        """Auto-sync respects only_if_exists and skips disk writes when catalog content is unchanged."""
        import tempfile
        import trae_agents

        models_v1 = [{"id": "Kuka-T", "display_name": "Kuka-T", "rate_label": "0x 免费"}]
        models_v2 = [
            {"id": "Kuka-T", "display_name": "Kuka-T", "rate_label": "0x 免费"},
            {"id": "New-Model", "display_name": "New-Model", "rate_label": "0.5x"},
        ]
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, ".codex"), exist_ok=True)
            # 1. only_if_exists=True must not create a new file when Codex wasn't configured yet
            self.assertIsNone(trae_agents.sync_codex_desktop_catalog(models_v1, home=td, only_if_exists=True))
            # 2. Initial sync creates the catalog
            cat_path = trae_agents.sync_codex_desktop_catalog(models_v1, home=td)
            self.assertTrue(cat_path and os.path.isfile(cat_path))
            # 3. Unchanged models -> returns None (no redundant write)
            self.assertIsNone(trae_agents.sync_codex_desktop_catalog(models_v1, home=td, only_if_exists=True))
            # 4. Changed models -> updates atomically and returns path
            updated = trae_agents.sync_codex_desktop_catalog(models_v2, home=td, only_if_exists=True)
            self.assertEqual(updated, cat_path)
            with open(cat_path, "r", encoding="utf-8") as fh:
                slugs = [m["slug"] for m in json.loads(fh.read())["models"]]
            self.assertIn("New-Model", slugs)

    def test_interleaved_developer_notice_between_parallel_tool_outputs_reordered(self):
        """Developer/system notices (e.g. Codex <image_resize_notice>) between parallel tool outputs
        must be deferred after all matching tool results so MiniMax-M4 never throws 2013."""
        png = (
            "data:image/png;base64,"
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        )
        resp_payload = {
            "model": "MiniMax-M4",
            "input": [
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "check 3 frames"}]},
                {"type": "function_call", "call_id": "c1", "name": "view_image", "arguments": '{"path":"1.png"}'},
                {"type": "function_call", "call_id": "c2", "name": "view_image", "arguments": '{"path":"2.png"}'},
                {"type": "function_call", "call_id": "c3", "name": "view_image", "arguments": '{"path":"3.png"}'},
                {"type": "function_call_output", "call_id": "c1", "output": [{"type": "input_image", "image_url": png}]},
                {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "<image_resize_notice>1</image_resize_notice>"}]},
                {"type": "function_call_output", "call_id": "c2", "output": [{"type": "input_image", "image_url": png}]},
                {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "<image_resize_notice>2</image_resize_notice>"}]},
                {"type": "function_call_output", "call_id": "c3", "output": [{"type": "input_image", "image_url": png}]},
                {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "<image_resize_notice>3</image_resize_notice>"}]},
            ],
        }
        chat = P.responses_to_chat(resp_payload)
        solo = P._solo_messages(chat)
        roles = [m["role"] for m in solo]
        # Assistant must be followed immediately by all 3 contiguous tool results!
        self.assertEqual(roles[:5], ["user", "assistant", "tool", "tool", "tool"])
        self.assertEqual([m["tool_call_id"] for m in solo[2:5]], ["c1", "c2", "c3"])
        # All 3 images batched in the user message after the tool run, followed by the 3 system notices
        self.assertEqual(roles[5], "user")
        self.assertEqual(len([p for p in solo[5]["content"] if p.get("type") == "image_url"]), 3)
        self.assertEqual(roles[6:], ["system", "system", "system"])

    def test_solo_deltas_reasoning_only_completes_gracefully_instead_of_502(self):
        """A stream with real reasoning_content but empty final text (e.g. finish_reason=length)
        completes gracefully instead of crashing with 502 solo returned empty content."""
        # 1. Reasoning-only stream with finish_reason="length" -> graceful fallback content, no 502
        stream = FakeStream([
            'data:{"reasoning_content":"Step 1: analyzing storyboard..."}\n',
            'data:{"reasoning_content":" Step 2: checking transitions."}\n',
            'data:{"finish_reason":"length"}\n',
            "data:[DONE]\n",
        ])
        out = list(P._solo_deltas(stream))
        contents = [d.get("content", "") for d, _, _ in out if isinstance(d, dict) and d.get("content")]
        reasons = [fr for _, fr, _ in out if fr]
        self.assertTrue(contents, "expected graceful fallback content when reasoning_content was emitted")
        self.assertEqual(reasons[-1], "length")

        # 2. Truly empty stream (only queue notice, no real reasoning/text/tools) -> still raises 502
        empty_stream = FakeStream([
            "event:request_wait_in_queue\n",
            'data:{"position":12,"queue_id":"q1"}\n',
            'data:{"finish_reason":"stop"}\n',
            "data:[DONE]\n",
        ])
        with self.assertRaises(P.UpstreamStatus) as ctx:
            list(P._solo_deltas(empty_stream))
        self.assertEqual(ctx.exception.status, 502)

    def test_responses_to_chat_handles_agent_message(self):
        """Codex multi-agent input items of type 'agent_message' are preserved cleanly."""
        chat = P.responses_to_chat({
            "model": "MiniMax-M4",
            "input": [
                {"type": "agent_message", "id": "am1", "author": "worker-1", "recipient": "main", "content": "frame check ok"},
            ],
        })
        self.assertEqual(len(chat["messages"]), 1)
        self.assertIn("frame check ok", str(chat["messages"][0]["content"]))

    def test_active_turn_image_detection_ignores_historical_images(self):
        """Historical inline images must NOT evict subsequent text/tool turns from v5/generate."""
        png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        # Turn 1 had a tool image, Turn 2 is plain text -> active turn has NO image!
        hist_only = {
            "model": "MiniMax-M4",
            "messages": [
                {"role": "user", "content": "inspect frame"},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "view_image", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c1", "content": [{"type": "image_url", "image_url": {"url": png}}]},
                {"role": "assistant", "content": "looks good"},
                {"role": "user", "content": "now write the summary"},
            ],
        }
        self.assertTrue(V5.payload_has_inline_images(hist_only))
        self.assertFalse(V5.payload_has_active_turn_images(hist_only))

        # Active trailing tool turn carries a fresh image -> True
        active_tool_img = {
            "model": "MiniMax-M4",
            "messages": [
                {"role": "user", "content": "inspect frame"},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "view_image", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c1", "content": [{"type": "input_image", "image_url": png}]},
            ],
        }
        self.assertTrue(V5.payload_has_active_turn_images(active_tool_img))

        # Active trailing user turn carries a fresh image -> True
        active_user_img = {
            "model": "MiniMax-M4",
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "what is this"}, {"type": "image_url", "image_url": {"url": png}}]},
            ],
        }
        self.assertTrue(V5.payload_has_active_turn_images(active_user_img))

    def test_dynamic_agent_type_and_400_self_healing_cache(self):
        """Any future/renamed model dynamically resolves agent_type and auto-flips on HTTP 400."""
        V5.clear_agent_type_cache()
        # 1. Dynamic remote_agent_models set (e.g. from Trae catalog sync) is respected without hardcoding
        self.assertEqual(
            V5.resolve_v5_agent_type("Future-Model-X", remote_agent_models={"Future-Model-X"}),
            "solo_agent_remote",
        )
        self.assertEqual(
            V5.resolve_v5_agent_type("Future-Lite-Y", remote_agent_models={"Future-Model-X"}),
            "solo_agent_lite",
        )

        # 2. HTTP 400 on solo_agent_lite auto-flips to solo_agent_remote and caches the winner
        import io
        import urllib.error

        seen_agent_types = []

        def fake_urlopen(req, timeout=180):
            body = json.loads(req.data.decode("utf-8"))
            atype = body["run_context"]["agent"]["agent_type"]
            seen_agent_types.append(atype)
            if atype == "solo_agent_lite":
                raise urllib.error.HTTPError(
                    V5.V5_GENERATE_URL, 400, "Bad Request", {},
                    io.BytesIO(b'{"code":4001,"message":"param is invalid"}'),
                )
            return FakeStream(["event:output_text_delta\n", 'data:{"delta":"ok"}\n', "event:request_completion\n", 'data:{"status":"completed"}\n'])

        payload = {"model": "BrandNew-M9", "messages": [{"role": "user", "content": "hi"}]}
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            resp1 = V5.open_v5_chat(self.acc, payload, "brandnew-m9", store=self.store)
            resp1.close()
            # Second call hits cached solo_agent_remote directly without another 400
            resp2 = V5.open_v5_chat(self.acc, payload, "brandnew-m9", store=self.store)
            resp2.close()

        self.assertEqual(seen_agent_types, ["solo_agent_lite", "solo_agent_remote", "solo_agent_remote"])
        self.assertEqual(V5.resolve_v5_agent_type("brandnew-m9"), "solo_agent_remote")
        V5.clear_agent_type_cache()

    def test_v5_strict_blocks_silent_v3_fallback_on_5xx(self):
        """When TRAE_V5_STRICT=1 and v5/generate returns 502, raise UpstreamStatus instead of silent v3 fallback."""
        import io
        import urllib.error

        def fake_v5_502(*args, **kwargs):
            raise urllib.error.HTTPError(
                V5.V5_GENERATE_URL, 502, "Bad Gateway", {},
                io.BytesIO(b"<html><title>502 Bad Gateway</title><body>TLB</body></html>"),
            )

        payload = {"model": "MiniMax-M4", "messages": [{"role": "user", "content": "hi"}]}
        V5.reset_v5_cooldown()
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_STRICT": "1"}), \
             mock.patch.object(V5, "open_v5_chat", side_effect=fake_v5_502), \
             mock.patch.object(V5, "open_v3_agent_chat", side_effect=fake_v5_502), \
             mock.patch.object(P, "_open_solo_chat_fallback", side_effect=AssertionError("must not fall back to v3")):
            with self.assertRaises(P.UpstreamStatus) as ctx:
                P._open_solo_upstream(self.acc, payload, "minimax-m4")
        self.assertEqual(ctx.exception.status, 502)
        V5.reset_v5_cooldown()

    def test_large_codex_payload_limit_above_50mb_and_dynamic_bound(self):
        """Default MAX_PAYLOAD_BYTES must accommodate >50MB Codex multi-screenshot threads (e.g. 56MB),
        and _read_payload must respect dynamic MAX_PAYLOAD_BYTES at call time."""
        import io
        self.assertGreaterEqual(P.MAX_PAYLOAD_BYTES, 256 * 1024 * 1024)

        h = P.Handler.__new__(P.Handler)
        body = b'{"model":"MiniMax-M4","input":[]}'
        h.headers = {"Content-Length": str(len(body))}
        h.rfile = io.BytesIO(body)
        # Dynamic override smaller than body must raise BodyTooLarge even without passing max_bytes
        with mock.patch.object(P, "MAX_PAYLOAD_BYTES", 10):
            with self.assertRaises(P.BodyTooLarge) as ctx:
                h._read_payload()
        self.assertEqual(ctx.exception.length, len(body))

    def test_build_v3_agent_request_schema_and_mcp_tools(self):
        """build_v3_agent_request produces exact Trae CN 3.4.36 create_agent_task payload."""
        payload = {
            "model": "MiniMax-M4",
            "messages": [
                {"role": "system", "content": "You are Codex."},
                {"role": "user", "content": "Call get_magic"},
            ],
            "tools": [{
                "type": "function",
                "function": {
                    "name": "get_magic",
                    "description": "Get magic number",
                    "parameters": {"type": "object", "properties": {"key": {"type": "string"}}},
                },
            }],
        }
        body, state, full_to_orig, meta = V5.build_v3_agent_request(
            self.acc, payload, "minimax-m4", display_name="MiniMax-M4",
            session_key="codex-thread-1", store=self.store,
        )
        self.assertEqual(meta["mode"], "fresh")
        self.assertTrue(body["enable_decouple_model_extra_config"])
        self.assertEqual(body["agent_version"], "v3")
        self.assertEqual(body["plugin_channel"], "stable_cn")
        self.assertEqual(body["agent_type"], "solo_agent_lite")
        self.assertEqual(body["config_name"], "minimax-m4")
        self.assertEqual(body["model_name"], "MiniMax-M4")
        self.assertEqual(body["user_input"]["messages"][0]["type"], "text")
        self.assertEqual(body["user_input"]["messages"][0]["text_content"], "Call get_magic")
        rc_vars = json.loads(body["render_context"]["variables"])
        self.assertEqual(
            rc_vars["user_input"],
            "## Conversation Transcript\n\nUser: Call get_magic\n\nRespond to the latest user message above.",
        )
        self.assertEqual(body["available_tool_list"], ["mcp_codex_get_magic"])
        self.assertEqual(body["mcp_tool_name"], {"codex": ["get_magic"]})
        self.assertEqual(len(body["mcp_tool_list"]), 1)
        self.assertEqual(full_to_orig["mcp_codex_get_magic"], "get_magic")
        self.assertTrue(any(r["file_path"] == "SYSTEM_INSTRUCTIONS.md" for r in body["raw_rules"]))

    def test_iter_v3_agent_deltas_thought_toolcall_and_history(self):
        """iter_v3_agent_deltas parses thought, deduplicates/replaces tool_call args, and persists history_id."""
        st = V5.V5SessionState("v3a::u1::s1::m", "conv12345678901234567890")
        raw = FakeStream([
            "event:task_created\n",
            'data:{"task_id":"t1","agent_run_id":"run1"}\n',
            "event:history\n",
            'data:{"history_data":{"history_id":"hid_1"}}\n',
            "event:thought\n",
            'data:{"reasoning_content":"Thinking...","thought":""}\n',
            "event:thought\n",
            'data:{"reasoning_content":"","thought":"Calling tool."}\n',
            "event:tool_call\n",
            'data:{"toolcall_id":"call_1","tool_name":"mcp_codex_get_magic","arguments":"{}"}\n',
            "event:tool_call\n",
            'data:{"toolcall_id":"call_1","tool_name":"mcp_codex_get_magic","arguments":"{\\"key\\":\\"alpha\\"}"}\n',
            "event:token_usage\n",
            'data:{"prompt_tokens":100,"completion_tokens":20,"total_tokens":120,"cache_read_input_tokens":50}\n',
            "event:history\n",
            'data:{"history_data":{"history_id":"hid_2"}}\n',
            "event:turn_completion\n",
            'data:{"task_completion":false}\n',
        ])
        resp = V5.V3AgentStreamResponse(raw, st, {"mcp_codex_get_magic": "get_magic"}, turn_count=1, store=self.store)
        out = list(P._solo_deltas(resp))
        reasonings = [d.get("reasoning_content") for d, _, _ in out if isinstance(d, dict) and d.get("reasoning_content")]
        contents = [d.get("content") for d, _, _ in out if isinstance(d, dict) and d.get("content")]
        tcs = [d["tool_calls"] for d, _, _ in out if isinstance(d, dict) and d.get("tool_calls")]
        usages = [u for _, _, u in out if u]
        self.assertEqual(reasonings, ["Thinking..."])
        self.assertEqual(contents, ["Calling tool."])
        self.assertEqual(len(tcs), 1)
        self.assertEqual(tcs[0][0]["id"], "call_1")
        self.assertEqual(tcs[0][0]["function"]["name"], "get_magic")
        self.assertEqual(json.loads(tcs[0][0]["function"]["arguments"]), {"key": "alpha"})
        self.assertEqual(usages[-1]["prompt_tokens_details"]["cached_tokens"], 50)
        self.assertEqual(st.history_id_list, ["hid_1", "hid_2"])

    def test_v5_502_triggers_cooldown_and_routes_to_v3_create_agent_task(self):
        """When v5/generate returns 502 TLB, _open_solo_upstream cools down v5 and routes to v3/create_agent_task
        without touching stateless v3/llm_utils_chat."""
        import io
        import urllib.error

        V5.reset_v5_cooldown()
        v5_calls = []
        v3a_calls = []

        def fake_v5_502(*args, **kwargs):
            v5_calls.append(1)
            raise urllib.error.HTTPError(
                V5.V5_GENERATE_URL, 502, "Bad Gateway", {},
                io.BytesIO(b"<html>502 Bad Gateway TLB</html>"),
            )

        def fake_v3a(*args, **kwargs):
            v3a_calls.append(1)
            return V5.V3AgentStreamResponse(FakeStream([]), None, {}, 1, store=self.store)

        payload = {"model": "MiniMax-M4", "messages": [{"role": "user", "content": "hi"}]}
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_STRICT": "0"}), \
             mock.patch.object(V5, "open_v5_chat", side_effect=fake_v5_502), \
             mock.patch.object(V5, "open_v3_agent_chat", side_effect=fake_v3a), \
             mock.patch.object(P, "_open_solo_chat_fallback", side_effect=AssertionError("must not fall back to stateless v3")):
            r1 = P._open_solo_upstream(self.acc, payload, "minimax-m4")
            r2 = P._open_solo_upstream(self.acc, payload, "minimax-m4")
        self.assertTrue(getattr(r1, "is_v3_agent", False))
        self.assertTrue(getattr(r2, "is_v3_agent", False))
        self.assertEqual(len(v5_calls), 1, "second call during cooldown should skip dead v5/generate")
        self.assertEqual(len(v3a_calls), 2)
        V5.reset_v5_cooldown()

    def test_v3_agent_400_self_heals_agent_type_cache(self):
        """open_v3_agent_chat auto-flips agent_type on HTTP 400 and caches the winner."""
        import io
        import urllib.error

        V5.clear_agent_type_cache()
        seen = []

        def fake_urlopen(req, timeout=180):
            body = json.loads(req.data.decode("utf-8"))
            seen.append(body["agent_type"])
            if body["agent_type"] == "solo_agent_lite":
                raise urllib.error.HTTPError(
                    V5.V3_AGENT_CREATE_URL, 400, "Bad Request", {},
                    io.BytesIO(b'{"code":4001,"message":"invalid"}'),
                )
            return FakeStream(["event:thought\n", 'data:{"thought":"ok"}\n', "event:turn_completion\n", 'data:{"task_completion":true}\n'])

        payload = {"model": "Future-V3-Model", "messages": [{"role": "user", "content": "hi"}]}
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            r = V5.open_v3_agent_chat(self.acc, payload, "future-v3-model", store=self.store)
            r.close()
        self.assertEqual(seen, ["solo_agent_lite", "solo_agent_remote"])
        self.assertEqual(V5.resolve_v5_agent_type("future-v3-model"), "solo_agent_remote")
        V5.clear_agent_type_cache()

    def test_v3_agent_tool_turns_keep_same_session_id_and_echo_missing_history(self):
        """Stateless/tool turns on the same Codex session keep ONE deterministic session_id,
        always pin the root project title, and echo the previous turn's `history_data` objects
        in `missing_history` so Trae keeps all turns under one billing row with zero 4000105."""
        V5.reset_v3_session_groups()
        payload = {
            "model": "MiniMax-M4",
            "messages": [
                {"role": "user", "content": "<environment_context>\n<cwd>D:\\demo</cwd>\n</environment_context>"},
                {"role": "user", "content": "Build a Three.js rain scene"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "exec_command", "arguments": '{"cmd":"git status"}'}},
                ]},
                {"role": "tool", "tool_call_id": "c1", "content": "ok"},
            ],
        }
        sids = []
        titles = []
        seen_mh = []
        for idx in range(6):
            b, st, _, _ = V5.build_v3_agent_request(
                self.acc, payload, "minimax-m4", session_key="codex-long-thread", store=self.store,
            )
            sids.append(b["session_id"])
            titles.append(b["user_input"]["messages"][0]["text_content"])
            seen_mh.append(b.get("missing_history"))
            # Simulate SSE event:history carrying history_data back through iter_v3_agent_deltas
            fake_stream = FakeStream([
                "event:history\n",
                'data:{"history_data":{"history_id":"hid_%d","source":"llm_default"}}\n' % idx,
                "event:thought\n",
                'data:{"thought":"step %d ok"}\n' % idx,
                "event:turn_completion\n",
                'data:{"finish_reason":"stop"}\n',
            ])
            list(V5.iter_v3_agent_deltas(V5.V3AgentStreamResponse(
                fake_stream, st, {}, turn_count=len(payload["messages"]), store=self.store,
            )))
        # All 6 turns share ONE deterministic session_id (no Turn 4 fragmentation!)
        self.assertEqual(len(set(sids)), 1)
        # First turn has no missing_history yet; turns 2..6 echo the previous turn's history_data incrementally
        self.assertIsNone(seen_mh[0])
        for i in range(1, 6):
            self.assertEqual([h["history_id"] for h in (seen_mh[i] or [])], [f"hid_{i - 1}"])
        # Every turn keeps the real project goal as title (never raw tool calls like `apply_patch {"input"`)
        for title in titles:
            self.assertIn("Build a Three.js rain scene", title)
            self.assertNotIn("<environment_context", title)
            self.assertNotIn("git status", title)

    def test_v3_agent_4000105_rotates_session_and_retries_transparently_once(self):
        """If a restarted gateway lost in-memory `missing_history` and hits 4000105 before
        emitting any content, iter_v3_agent_deltas rotates session_id and retries once transparently."""
        V5.reset_v3_session_groups()
        skey = "codex-restart-4000105"
        payload = {"model": "DeepSeek-V4.1-Flash-1214", "messages": [{"role": "user", "content": "Hello"}]}
        b1, st1, _, _ = V5.build_v3_agent_request(
            self.acc, payload, "deepseek-v4.1-flash-1214", session_key=skey, store=self.store,
        )
        old_sid = b1["session_id"]
        err_stream = FakeStream([
            "event:error\n",
            'data:{"code":4000105,"message":"missing history count exceeded for session ' + old_sid + '"}\n',
        ])
        ok_stream = FakeStream([
            "event:history\n",
            'data:{"history_data":{"history_id":"hid_rot_1","source":"llm_default"}}\n',
            "event:thought\n",
            'data:{"thought":"recovered"}\n',
            "event:turn_completion\n",
            'data:{"finish_reason":"stop"}\n',
        ])
        rotated = {}

        def _retry():
            b2, st2, _, _ = V5.build_v3_agent_request(
                self.acc, payload, "deepseek-v4.1-flash-1214",
                session_key=skey, store=self.store, force_fresh=True, rotate_session=True,
            )
            rotated["sid"] = b2["session_id"]
            rotated["mh"] = b2.get("missing_history")
            return V5.V3AgentStreamResponse(ok_stream, st2, {}, turn_count=1, store=self.store)

        out = list(V5.iter_v3_agent_deltas(V5.V3AgentStreamResponse(
            err_stream, st1, {}, turn_count=1, store=self.store, rotate_retry_fn=_retry,
        )))
        text = "".join(d.get("content", "") for d, _, _ in out if isinstance(d, dict))
        self.assertEqual(text, "recovered")
        self.assertNotEqual(rotated["sid"], old_sid)
        self.assertIsNone(rotated["mh"])
        # Next turn stays on the newly rotated session_id with incremental missing_history
        b3, _, _, _ = V5.build_v3_agent_request(
            self.acc, payload, "deepseek-v4.1-flash-1214", session_key=skey, store=self.store,
        )
        self.assertEqual(b3["session_id"], rotated["sid"])
        self.assertEqual([h["history_id"] for h in (b3.get("missing_history") or [])], ["hid_rot_1"])

    def test_v3_agent_4031_maps_to_429_with_readable_quota_message(self):
        """Trae 4031 (daily activity quota limit with empty message & JSON extra) maps to HTTP 429
        with readable quota detail instead of HTTP 502 'v3 agent error 4031: v3 agent error'."""
        raw = FakeStream([
            "event:error\n",
            'data:{"code":4031,"message":"","extra":"{\\"next_flash\\":1797350400000,\\"hit_rule\\":\\"day\\",\\"activity_id\\":\\"minimax_new_user_20261203\\"}"}\n',
        ])
        resp = V5.V3AgentStreamResponse(raw, None, {}, turn_count=1, store=self.store)
        with self.assertRaises(P.UpstreamStatus) as ctx:
            list(P._solo_deltas(resp))
        self.assertEqual(ctx.exception.status, 429)
        self.assertIn("4031", ctx.exception.detail)
        self.assertIn("额度", ctx.exception.detail)

    def test_v3_agent_long_thread_preserves_root_goal_and_inlines_tool_outputs(self):
        """Long tool-continuation threads must preserve the root user goal + latest tool output
        directly inside render_context.variables['user_input'], while keeping billing title clean."""
        big_middle = "x" * 70000
        payload = {
            "model": "DeepSeek-V4.1-Flash",
            "messages": [
                {"role": "user", "content": "ROOT_TASK: Build Running with Rifle 3D remake in Godot"},
                {"role": "assistant", "content": big_middle},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c_last", "type": "function", "function": {"name": "exec_command", "arguments": '{"cmd":"git status"}'}},
                ]},
                {"role": "tool", "tool_call_id": "c_last", "content": "LATEST_TOOL_RESULT_XYZ: world3d.gd modified"},
            ],
        }
        body, _, _, _ = V5.build_v3_agent_request(
            self.acc, payload, "DeepSeek-V4.1-Flash", session_key="rwr-long", store=self.store,
        )
        rc_vars = json.loads(body["render_context"]["variables"])
        ui_prompt = rc_vars["user_input"]
        self.assertIn("ROOT_TASK: Build Running with Rifle 3D remake in Godot", ui_prompt)
        self.assertIn("LATEST_TOOL_RESULT_XYZ: world3d.gd modified", ui_prompt)
        # Billing preview in user_input.messages[0] should show real task title, not generic placeholder
        billing_preview = body["user_input"]["messages"][0]["text_content"]
        self.assertIn("ROOT_TASK", billing_preview)
        self.assertLessEqual(len(billing_preview), 300)

    def test_iter_v3_agent_deltas_merges_chunked_multikey_tool_call_arguments(self):
        """v3/create_agent_task streams tool_call arguments as per-key JSON deltas (and splits long strings
        across multiple frames for the same key); iter_v3_agent_deltas must merge keys & concatenate strings."""
        raw = FakeStream([
            "event:tool_call\n",
            'data:{"toolcall_id":"call_m1","tool_name":"mcp_codex_exec_command","arguments":"{}"}\n',
            "event:tool_call\n",
            'data:{"toolcall_id":"call_m1","tool_name":"mcp_codex_exec_command","arguments":"{\\"cmd\\":\\"echo line1 && echo line\\"}"}\n',
            "event:tool_call\n",
            'data:{"toolcall_id":"call_m1","tool_name":"mcp_codex_exec_command","arguments":"{\\"cmd\\":\\"2 && echo line3\\"}"}\n',
            "event:tool_call\n",
            'data:{"toolcall_id":"call_m1","tool_name":"mcp_codex_exec_command","arguments":"{\\"workdir\\":\\"D:/Codex/colab\\"}"}\n',
            "event:tool_call\n",
            'data:{"toolcall_id":"call_m1","tool_name":"mcp_codex_exec_command","arguments":"{\\"workdir\\":\\"/rwr-3d\\"}"}\n',
            "event:tool_call\n",
            'data:{"toolcall_id":"call_m1","tool_name":"mcp_codex_exec_command","arguments":"{\\"max_output_tokens\\":4000}"}\n',
            "event:turn_completion\n",
            'data:{"task_completion":false}\n',
        ])
        resp = V5.V3AgentStreamResponse(raw, None, {"mcp_codex_exec_command": "exec_command"}, turn_count=1, store=self.store)
        out = list(P._solo_deltas(resp))
        tcs = [d["tool_calls"] for d, _, _ in out if isinstance(d, dict) and d.get("tool_calls")]
        self.assertEqual(len(tcs), 1)
        args = json.loads(tcs[0][0]["function"]["arguments"])
        self.assertEqual(args, {
            "cmd": "echo line1 && echo line2 && echo line3",
            "workdir": "D:/Codex/colab/rwr-3d",
            "max_output_tokens": 4000,
        })

    def test_v3_agent_preserves_full_recent_tool_outputs_without_duplicate_raw_rules(self):
        """Recent tool outputs (>2000 chars, e.g. 8KB file reads) must NOT be truncated at 2000 chars,
        and v3/create_agent_task must not duplicate CONVERSATION_HISTORY.md in raw_rules."""
        long_file = ("line_data_1234567890\n" * 350) + "TAIL_MARKER_LINE_END"
        payload = {
            "model": "DeepSeek-V4.1-Flash",
            "messages": [
                {"role": "user", "content": "Optimize world3d.gd"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c_read", "type": "function", "function": {"name": "exec_command", "arguments": '{"cmd":"cat world3d.gd"}'}},
                ]},
                {"role": "tool", "tool_call_id": "c_read", "content": long_file},
            ],
        }
        body, _, _, _ = V5.build_v3_agent_request(
            self.acc, payload, "deepseek-v4.1-flash", session_key="rwr-read", store=self.store,
        )
        ui_prompt = json.loads(body["render_context"]["variables"])["user_input"]
        self.assertIn("TAIL_MARKER_LINE_END", ui_prompt, "recent 7KB tool output must not be truncated at 2000 chars")
        raw_rule_paths = [r.get("file_path") for r in (body.get("raw_rules") or [])]
        self.assertNotIn("CONVERSATION_HISTORY.md", raw_rule_paths, "history must not be duplicated in raw_rules")

    def test_4031_quota_message_consistent_across_v5_and_v3_llm_utils_chat(self):
        """Both iter_v5_deltas and v3/llm_utils_chat (_solo_deltas) must parse Trae 4031 extra JSON
        into HTTP 429 with readable Chinese quota detail (parity with iter_v3_agent_deltas)."""
        v5_raw = FakeStream([
            "event:error\n",
            'data:{"code":4031,"message":"","extra":"{\\"next_flash\\":1797350400000,\\"hit_rule\\":\\"day\\",\\"activity_id\\":\\"minimax_new_user_20261203\\"}"}\n',
        ])
        v5_resp = V5.V5StreamResponse(v5_raw, None, {}, turn_count=1, store=self.store)
        with self.assertRaises(P.UpstreamStatus) as c1:
            list(P._solo_deltas(v5_resp))
        self.assertEqual(c1.exception.status, 429)
        self.assertIn("额度", c1.exception.detail)

        v3_raw = FakeStream([
            'data:{"code":4031,"message":"","extra":"{\\"next_flash\\":1797350400000,\\"hit_rule\\":\\"day\\",\\"activity_id\\":\\"minimax_new_user_20261203\\"}"}\n',
        ])
        with self.assertRaises(P.UpstreamStatus) as c2:
            list(P._solo_deltas(v3_raw))
        self.assertEqual(c2.exception.status, 429)
        self.assertIn("额度", c2.exception.detail)

    def test_v3_agent_intercepts_internal_tool_experience_recall_and_autocontinues(self):
        """If v3/create_agent_task only emits Trae-internal tools (e.g. ExperienceRecall) not in Codex's tool list,
        iter_v3_agent_deltas transparently auto-continues instead of leaking unknown tools to Codex."""
        hop1 = FakeStream([
            "event:tool_call\n",
            'data:{"toolcall_id":"call_int_1","tool_name":"ExperienceRecall","arguments":"{\\"query\\":\\"foo\\"}"}\n',
            "event:turn_completion\n",
            'data:{"task_completion":false}\n',
        ])
        hop2 = FakeStream([
            "event:tool_call\n",
            'data:{"toolcall_id":"call_ext_2","tool_name":"mcp_codex_exec_command","arguments":"{\\"cmd\\":\\"ls\\"}"}\n',
            "event:turn_completion\n",
            'data:{"task_completion":false}\n',
        ])
        orig_body = {
            "conversation_id": "a" * 24, "session_id": "a" * 24,
            "user_id": self.acc.uid, "device_id": "dev1",
            "ide_version": "3.4.36", "agent_version": "v3", "plugin_channel": "stable_cn",
            "agent_type": "solo_agent_remote", "config_name": "Kuka-T", "model_name": "Kuka-T",
            "enable_decouple_model_extra_config": True,
            "user_input": {"id": "u1", "messages": [{"type": "text", "text_content": "run ls"}]},
            "render_context": {"variables": json.dumps({"user_input": "run ls"})},
        }
        resp = V5.V3AgentStreamResponse(
            hop1, None, {"mcp_codex_exec_command": "exec_command"}, turn_count=1,
            store=self.store, account=self.acc, request_body=orig_body,
        )
        with mock.patch("urllib.request.urlopen", return_value=hop2) as m_open:
            out = list(P._solo_deltas(resp))
        self.assertEqual(m_open.call_count, 1)
        sent_body = json.loads(m_open.call_args[0][0].data.decode("utf-8"))
        self.assertEqual(sent_body["conversation_id"], "a" * 24)
        self.assertEqual(sent_body["session_id"], "a" * 24)
        tcs = [d["tool_calls"] for d, _, _ in out if isinstance(d, dict) and d.get("tool_calls")]
        self.assertEqual(len(tcs), 1)
        self.assertEqual(tcs[0][0]["function"]["name"], "exec_command")
        self.assertEqual(json.loads(tcs[0][0]["function"]["arguments"]), {"cmd": "ls"})

    def test_v5_stateless_bootstrap_uses_120k_budget_and_16k_recent_tool_retention(self):
        """v5/generate stateless recovery preserves >60KB total context (up to 120KB) and full 8KB recent tool outputs."""
        long_file = ("abcde12345\n" * 700) + "V5_TAIL_OK"
        payload = {
            "model": "MiniMax-M4",
            "messages": [
                {"role": "user", "content": "V5_ROOT_GOAL"},
                {"role": "assistant", "content": "a" * 15000},
                {"role": "user", "content": "step 2"},
                {"role": "assistant", "content": "b" * 15000},
                {"role": "user", "content": "step 3"},
                {"role": "assistant", "content": "c" * 15000},
                {"role": "user", "content": "step 4"},
                {"role": "assistant", "content": "d" * 15000},
                {"role": "user", "content": "step 5"},
                {"role": "assistant", "content": "e" * 15000},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "exec_command", "arguments": "{}"}},
                ]},
                {"role": "tool", "tool_call_id": "c1", "content": long_file},
            ],
        }
        body, _, _, _ = V5.build_v5_request(self.acc, payload, "minimax-m4", store=self.store, force_fresh=True)
        rules = (body.get("run_context") or {}).get("base_render_context", {}).get("raw_rules") or []
        self.assertFalse(any(r.get("file_path") == "CONVERSATION_HISTORY.md" for r in rules))
        user_txt = body["input"]["user_message"]["messages"][0]["text_content"]
        self.assertIn("V5_ROOT_GOAL", user_txt)
        self.assertIn("V5_TAIL_OK", user_txt)
        self.assertGreater(len(user_txt), 70000)

    def test_v3_agent_forwards_codex_reasoning_effort(self):
        """Codex reasoning_effort (e.g. xhigh -> extra_high, low -> low) is forwarded on v3/create_agent_task."""
        payload_xhigh = {
            "model": "DeepSeek-V4.1-Flash",
            "reasoning_effort": "xhigh",
            "messages": [{"role": "user", "content": "think hard"}],
        }
        b1, _, _, _ = V5.build_v3_agent_request(self.acc, payload_xhigh, "deepseek-v4.1-flash", store=self.store)
        self.assertEqual(b1.get("reasoning_effort"), "extra_high")
        self.assertEqual(b1.get("reasoning_effort_level"), "extra_high")

        payload_low = {
            "model": "DeepSeek-V4.1-Flash",
            "reasoning": {"effort": "low"},
            "messages": [{"role": "user", "content": "quick answer"}],
        }
        b2, _, _, _ = V5.build_v3_agent_request(self.acc, payload_low, "deepseek-v4.1-flash", store=self.store)
        self.assertEqual(b2.get("reasoning_effort"), "light")
        self.assertEqual(b2.get("reasoning_effort_level"), "light")

    def test_codex_desktop_catalog_reasoning_levels_match_trae_official(self):
        """Codex Desktop catalog supported_reasoning_levels & default_reasoning_level must match Trae CN official."""
        import trae_agents
        models = [
            {
                "id": "DeepSeek-V4.1-Flash",
                "supports_reasoning": True,
                "reasoning_efforts": ["light", "high", "extra_high"],
                "reasoning_default_effort": "high",
            },
            {
                "id": "MiniMax-M4",
                "supports_reasoning": True,
                "reasoning_efforts": ["light", "high", "extra_high"],
                "reasoning_default_effort": "extra_high",
            },
            {
                "id": "Seed-Code",
                "supports_reasoning": True,
                "reasoning_efforts": ["light", "high"],
                "reasoning_default_effort": "high",
            },
            {
                "id": "Kuka-T",
                "supports_reasoning": True,
                "reasoning_efforts": None,
                "reasoning_default_effort": None,
                "reasoning_can_disable": True,
            },
        ]
        cat = json.loads(trae_agents.build_codex_desktop_catalog(models))
        by_slug = {m["slug"]: m for m in cat["models"]}

        # 3-level model (no fake 'medium')
        self.assertEqual([x["effort"] for x in by_slug["DeepSeek-V4.1-Flash"]["supported_reasoning_levels"]], ["low", "high", "xhigh"])
        self.assertEqual(by_slug["DeepSeek-V4.1-Flash"]["default_reasoning_level"], "high")

        # MiniMax-M4 default is extra_high -> xhigh
        self.assertEqual(by_slug["MiniMax-M4"]["default_reasoning_level"], "xhigh")

        # 2-level model
        self.assertEqual([x["effort"] for x in by_slug["Seed-Code"]["supported_reasoning_levels"]], ["low", "high"])
        self.assertEqual(by_slug["Seed-Code"]["default_reasoning_level"], "high")

        # Toggle-only model (none / high)
        self.assertEqual([x["effort"] for x in by_slug["Kuka-T"]["supported_reasoning_levels"]], ["none", "high"])
        self.assertEqual(by_slug["Kuka-T"]["default_reasoning_level"], "high")

    def test_v3_agent_default_context_budget_stays_lean_for_credit_economy(self):
        """Default v3/create_agent_task inline context stays lean (~52KB) to avoid 76K-token credit burn,
        while still retaining root goal and recent 8KB tool output."""
        payload = {
            "model": "DeepSeek-V4.1-Flash",
            "messages": [
                {"role": "user", "content": "ROOT_BUDGET_GOAL"},
                {"role": "assistant", "content": "m" * 100000},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "exec_command", "arguments": "{}"}},
                ]},
                {"role": "tool", "tool_call_id": "c1", "content": ("k" * 7000) + "RECENT_END_OK"},
            ],
        }
        body, _, _, _ = V5.build_v3_agent_request(self.acc, payload, "deepseek-v4.1-flash", store=self.store)
        ui_prompt = json.loads(body["render_context"]["variables"])["user_input"]
        self.assertIn("ROOT_BUDGET_GOAL", ui_prompt)
        self.assertIn("RECENT_END_OK", ui_prompt)
        self.assertLessEqual(len(ui_prompt), 56000)

    def test_v3_agent_prefix_stable_append_only_epoch_for_kv_cache(self):
        """Consecutive tool turns within the same epoch MUST produce byte-for-byte identical prefixes
        in render_context.variables['user_input'] so Trae CN commercial KV-cache hits ~99%."""
        turns = [
            {"role": "user", "content": "ROOT_CACHE_GOAL: optimize rwr-3d"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "exec_command", "arguments": '{"cmd":"cat a.gd"}'}},
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": "A" * 4000},
        ]
        # Build Turn 1, then append Turn 2..11 (crossing old recent_window=8!)
        prompts = []
        for step in range(1, 12):
            if step > 1:
                turns.append({"role": "assistant", "content": "", "tool_calls": [
                    {"id": f"c{step}", "type": "function", "function": {"name": "exec_command", "arguments": f'{{"cmd":"step {step}"}}'}},
                ]})
                turns.append({"role": "tool", "tool_call_id": f"c{step}", "content": f"OUT_{step}_" + ("B" * 1200)})
            payload = {"model": "DeepSeek-V4.1-Flash", "messages": list(turns)}
            body, _, _, _ = V5.build_v3_agent_request(
                self.acc, payload, "deepseek-v4.1-flash", session_key="kv-cache-epoch-sess", store=self.store,
            )
            ui = json.loads(body["render_context"]["variables"])["user_input"]
            # Strip the fixed trailing footer line to compare the transcript prefix
            prefix_body = ui.rsplit("\n\nContinue directly", 1)[0]
            prompts.append(prefix_body)
        # Every single turn within the epoch must start with the EXACT previous turn's transcript!
        for i in range(1, len(prompts)):
            self.assertTrue(
                prompts[i].startswith(prompts[i - 1]),
                f"Turn {i+1} broke KV-cache prefix stability vs Turn {i}!",
            )

    def test_v3_agent_turn1_user_to_turn2_tool_shares_exact_kv_cache_prefix(self):
        """Turn 1 (multi-user Codex prompt: env_context + user goal) and Turn 2 (tool output)
        must share the exact byte-for-byte transcript prefix so even Turn 1->2 hits 100% KV-cache."""
        t1_msgs = [
            {"role": "user", "content": "<environment_context>\n<cwd>D:\\Codex\\demo</cwd>\n</environment_context>"},
            {"role": "user", "content": "Create a Three.js ocean shader"},
        ]
        t2_msgs = list(t1_msgs) + [
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "exec_command", "arguments": '{"cmd":"ls"}'}},
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": "index.html"},
        ]
        b1, _, _, _ = V5.build_v3_agent_request(
            self.acc, {"model": "DeepSeek-V4.1-Flash", "messages": t1_msgs},
            "deepseek-v4.1-flash", session_key="t1-t2-prefix-sess", store=self.store,
        )
        b2, _, _, _ = V5.build_v3_agent_request(
            self.acc, {"model": "DeepSeek-V4.1-Flash", "messages": t2_msgs},
            "deepseek-v4.1-flash", session_key="t1-t2-prefix-sess", store=self.store,
        )
        ui1 = json.loads(b1["render_context"]["variables"])["user_input"]
        ui2 = json.loads(b2["render_context"]["variables"])["user_input"]
        prefix1 = ui1.rsplit("\n\nRespond to the latest user message above.", 1)[0]
        self.assertTrue(
            ui2.startswith(prefix1),
            "Turn 2 tool prompt must start byte-for-byte with Turn 1 user transcript prefix!",
        )
        self.assertEqual(b1["user_input"]["messages"][0]["text_content"], "Create a Three.js ocean shader")

    def test_v3_agent_large_tool_args_retains_6k_and_marks_transcript_abbreviation(self):
        """Large write commands (e.g. 5.5KB-9KB PowerShell/patch) must not be silently truncated at 2000 chars:
        <=6000 chars are preserved intact, and >6000 chars include an explicit transcript-only notice."""
        cmd_5k = "echo '" + ("A" * 5200) + "END_5K'"
        cmd_9k = "echo '" + ("B" * 8800) + "END_9K'"
        payload = {
            "model": "DeepSeek-V4.1-Flash",
            "messages": [
                {"role": "user", "content": "Write game files"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c5", "type": "function", "function": {"name": "exec_command", "arguments": json.dumps({"cmd": cmd_5k})}},
                ]},
                {"role": "tool", "tool_call_id": "c5", "content": "Exit code 0"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c9", "type": "function", "function": {"name": "exec_command", "arguments": json.dumps({"cmd": cmd_9k})}},
                ]},
                {"role": "tool", "tool_call_id": "c9", "content": "Exit code 0"},
            ],
        }
        body, _, _, _ = V5.build_v3_agent_request(
            self.acc, payload, "deepseek-v4.1-flash", session_key="arg-cap-test", store=self.store,
        )
        ui = json.loads(body["render_context"]["variables"])["user_input"]
        self.assertIn("END_5K", ui, "5.2KB tool argument must not be truncated")
        self.assertIn("arguments abbreviated in transcript", ui, ">6KB tool argument must include explicit notice")
        self.assertIn("already sent and executed", ui)

    def test_v3_agent_max_mode_sets_mode_type_2_and_scales_epoch_budget(self):
        """Models supporting Trae Max mode (use_max_mode=True) set mode_type=2 (official __max route)
        and expand default epoch budget above 52KB; non-Max models omit mode_type."""
        payload = {
            "model": "DeepSeek-V4.1-Flash",
            "messages": [
                {"role": "user", "content": "Build 3D scene"},
                {"role": "assistant", "content": "x" * 7000},
                {"role": "tool", "tool_call_id": "c1", "content": "y" * 7000},
            ],
        }
        b_max, _, _, _ = V5.build_v3_agent_request(
            self.acc, payload, "deepseek-v4.1-flash", session_key="max-mode-on",
            store=self.store, use_max_mode=True,
        )
        self.assertEqual(b_max.get("mode_type"), 2)

        b_std, _, _, _ = V5.build_v3_agent_request(
            self.acc, payload, "seed-code", session_key="max-mode-off",
            store=self.store, use_max_mode=False,
        )
        self.assertNotIn("mode_type", b_std)

    def test_v3_agent_user_followup_keeps_same_session_and_echoes_missing_history(self):
        """Pure-chat multi-turn user_followup keeps ONE session_id beyond Turn 3 and echoes
        incremental `missing_history` from the previous turn so Trae never raises 4000105."""
        V5.reset_v3_session_groups()
        skey = "pure-chat-6turns"
        msgs = [{"role": "user", "content": "Turn 1 goal"}]
        sids = []
        modes = []
        seen_mh = []
        for t in range(1, 7):
            if t > 1:
                msgs.append({"role": "assistant", "content": f"Reply {t-1}"})
                msgs.append({"role": "user", "content": f"Turn {t} followup"})
            body, st, _, meta = V5.build_v3_agent_request(
                self.acc, {"model": "DeepSeek-V4.1-Flash", "messages": list(msgs)},
                "deepseek-v4.1-flash", session_key=skey, store=self.store,
            )
            sids.append(body["session_id"])
            modes.append(meta["mode"])
            seen_mh.append(body.get("missing_history"))
            # Simulate server returning history_data objects & persisting session state
            fake_stream = FakeStream([
                "event:history\n",
                'data:{"history_data":{"history_id":"hid_%d_u","source":"user_input"}}\n' % t,
                "event:history\n",
                'data:{"history_data":{"history_id":"hid_%d_a","source":"llm_default"}}\n' % t,
                "event:thought\n",
                'data:{"thought":"Reply %d"}\n' % t,
                "event:turn_completion\n",
                'data:{"finish_reason":"stop"}\n',
            ])
            list(V5.iter_v3_agent_deltas(V5.V3AgentStreamResponse(
                fake_stream, st, {}, turn_count=len(msgs), store=self.store,
            )))
        self.assertEqual(len(set(sids)), 1)
        self.assertEqual(modes[0], "fresh")
        self.assertEqual(modes[1:], ["user_followup"] * 5)
        self.assertIsNone(seen_mh[0])
        for t in range(2, 7):
            self.assertEqual(
                [h["history_id"] for h in (seen_mh[t - 1] or [])],
                [f"hid_{t - 1}_u", f"hid_{t - 1}_a"],
            )

    def test_v3_agent_epoch_compaction_pins_real_root_goal_not_environment_context(self):
        """When a long Codex thread exceeds max_chars and rebases its epoch anchor,
        the pinned root goal at the top MUST be the real user task, never <environment_context>."""
        turns = [
            {"role": "user", "content": "<environment_context>\n<cwd>D:\\Codex\\demo</cwd>\n</environment_context>"},
            {"role": "user", "content": "REAL_ROOT_TASK: build 3D neon runner"},
        ]
        for i in range(1, 10):
            turns.append({"role": "assistant", "content": f"step {i} " + ("x" * 7000)})
            turns.append({"role": "tool", "tool_call_id": f"c{i}", "content": f"out {i} " + ("y" * 7000)})
        out = V5._format_history_epoch(turns, cache_key="compact-real-root", max_chars=24000, tool_cap=8000)
        self.assertTrue(
            out.startswith("User: REAL_ROOT_TASK: build 3D neon runner"),
            f"Compacted epoch must pin real root task at top, got: {out[:120]!r}",
        )

    def test_v5_tool_call_delta_merges_multi_json_object_chunks(self):
        """v5/generate streams per-key JSON-object deltas like v3/create_agent_task.
        Previously _normalize_tool_args fell back to last_chunk, silently dropping the
        front half of cmd or dropping cmd entirely when followed by {tty, yield_time_ms}."""
        sse_lines = [
            "event:tool_call_delta\n",
            'data:{"index":0,"tool_call_id":"call_00_abc","tool_name":"exec_command","arguments_delta":"{\\"cmd\\": \\"cd C:\\\\\\\\Users\\\\\\\\al\\"}"}\n',
            "\n",
            "event:tool_call_delta\n",
            'data:{"index":0,"arguments_delta":"{\\"cmd\\": \\"ice\\\\\\\\.codex\\\\\\\\sessions\\"}"}\n',
            "\n",
            "event:tool_call_delta\n",
            'data:{"index":0,"arguments_delta":"{\\"tty\\": true, \\"yield_time_ms\\": 3000}"}\n',
            "\n",
            "event:tool_call_delta\n",
            'data:{"index":0,"arguments_delta":"{}"}\n',
            "\n",
            "event:request_completion\n",
            'data:{"finish_reason":"tool_calls"}\n',
            "\n",
        ]
        v5_resp = V5.V5StreamResponse(
            FakeStream(sse_lines), None, {"exec_command": "exec_command"}, 1, store=self.store
        )
        deltas = list(V5.iter_v5_deltas(v5_resp))
        tc_deltas = [d for d, _, _ in deltas if d and "tool_calls" in d]
        self.assertEqual(len(tc_deltas), 1)
        args = json.loads(tc_deltas[0]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(args["cmd"], r"cd C:\Users\alice\.codex\sessions")
        self.assertTrue(args["tty"])
        self.assertEqual(args["yield_time_ms"], 3000)

    def test_normalize_tool_args_preserves_fragment_and_snapshot_fallback(self):
        # 1. Standard raw JSON fragment concatenation
        out1 = json.loads(V5._normalize_tool_args('{"cmd": "echo hi"}', 'hi"}'))
        self.assertEqual(out1, {"cmd": "echo hi"})
        # 2. Broken partial prefix + final complete snapshot still falls back to last_chunk
        out2 = json.loads(V5._normalize_tool_args('{"cmd": "ech{"cmd": "echo hi"}', '{"cmd": "echo hi"}'))
        self.assertEqual(out2, {"cmd": "echo hi"})
        # 3. Trailing empty '{}' must NEVER silently mask truncated/corrupted non-empty args
        with self.assertRaises(ValueError):
            V5._normalize_tool_args('{"cmd": "cd C:\\\\Users\\\\de{}', '{}')
        # 4. Empty / whitespace returns '{}'
        self.assertEqual(V5._normalize_tool_args("", ""), "{}")
        self.assertEqual(V5._normalize_tool_args("   ", ""), "{}")

    def test_parse_tool_args_dict_edge_cases(self):
        # Nested dicts + lists merge across multi-object streams without mutating source
        merged = V5.parse_tool_args_dict(
            '{"opts":{"path":"C:\\\\al"},"tags":["a"]}{"opts":{"path":"ice","deep":true},"tags":["b"]}'
        )
        self.assertEqual(merged, {"opts": {"path": r"C:\alice", "deep": True}, "tags": ["a", "b"]})
        # Truncated second object must return None (fail-closed)
        self.assertIsNone(V5.parse_tool_args_dict('{"cmd":"echo 1"}{"cmd":"echo 2'))
        # Non-dict JSON (array / primitive) must return None
        self.assertIsNone(V5.parse_tool_args_dict('[1, 2]'))
        self.assertIsNone(V5.parse_tool_args_dict('{"cmd":"a"}[1,2]'))

    def test_v5_tool_call_delta_parallel_without_index_and_dict_delta(self):
        """Parallel v5 tool_call_delta frames without explicit index must not collide by tool_call_id,
        and dict-typed arguments_delta / trailing '{}' must be handled cleanly."""
        sse_lines = [
            "event:tool_call_delta\n",
            'data:{"tool_call_id":"call_a","tool_name":"exec_command","arguments_delta":{"cmd":"echo "}}\n',
            "event:tool_call_delta\n",
            'data:{"tool_call_id":"call_a","arguments_delta":"{\\"cmd\\":\\"one\\"}"}\n',
            "event:tool_call_delta\n",
            'data:{"tool_call_id":"call_b","tool_name":"exec_command","arguments_delta":"{\\"cmd\\":\\"echo \\"}"}\n',
            "event:tool_call_delta\n",
            'data:{"tool_call_id":"call_b","arguments_delta":"{\\"cmd\\":\\"two\\"}"}\n',
            "event:request_completion\n",
            'data:{"finish_reason":"tool_calls"}\n',
        ]
        v5_resp = V5.V5StreamResponse(
            FakeStream(sse_lines), None, {"exec_command": "exec_command"}, 1, store=self.store
        )
        deltas = list(V5.iter_v5_deltas(v5_resp))
        tc_deltas = [d["tool_calls"] for d, _, _ in deltas if d and "tool_calls" in d]
        self.assertEqual(len(tc_deltas), 1)
        calls = tc_deltas[0]
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["id"], "call_a")
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"cmd": "echo one"})
        self.assertEqual(calls[1]["id"], "call_b")
        self.assertEqual(json.loads(calls[1]["function"]["arguments"]), {"cmd": "echo two"})

    def test_v5_tool_call_delta_truncated_args_with_trailing_empty_obj_fails_closed(self):
        """A truncated JSON fragment followed by '{}' must raise invalid_args_cls instead of yielding '{}'."""
        sse_lines = [
            "event:tool_call_delta\n",
            'data:{"index":0,"tool_call_id":"call_bad","tool_name":"exec_command","arguments_delta":"{\\"cmd\\": \\"cd C:\\\\\\\\de"}\n',
            "event:tool_call_delta\n",
            'data:{"index":0,"arguments_delta":"{}"}\n',
            "event:request_completion\n",
            'data:{"finish_reason":"tool_calls"}\n',
        ]
        v5_resp = V5.V5StreamResponse(
            FakeStream(sse_lines), None, {"exec_command": "exec_command"}, 1, store=self.store
        )
        with self.assertRaises(P.InvalidToolArguments):
            list(P._solo_deltas(v5_resp))

    def test_v3_agent_deltas_merges_raw_json_fragments_and_concatenated_chunks(self):
        """v3/create_agent_task must concatenate raw JSON fragments (not overwrite slot['args']),
        merge mixed dict + multi-JSON string chunks, and attach id-less continuation frames."""
        raw = FakeStream([
            "event:tool_call\n",
            "data:" + json.dumps({
                "toolcall_id": "call_frag",
                "tool_name": "mcp_codex_exec_command",
                "arguments": '{"cmd":"cd C:\\\\Users\\\\',
            }) + "\n",
            "event:tool_call\n",
            "data:" + json.dumps({
                "toolcall_id": "",
                "arguments": 'alice"}',
            }) + "\n",
            "event:tool_call\n",
            "data:" + json.dumps({
                "toolcall_id": "call_frag",
                "arguments": '{"cmd":"\\\\proj"}{"tty":true}',
            }) + "\n",
            "event:turn_completion\n",
            'data:{"task_completion":false}\n',
        ])
        resp = V5.V3AgentStreamResponse(
            raw, None, {"mcp_codex_exec_command": "exec_command"}, turn_count=1, store=self.store
        )
        out = list(P._solo_deltas(resp))
        tcs = [d["tool_calls"] for d, _, _ in out if isinstance(d, dict) and d.get("tool_calls")]
        self.assertEqual(len(tcs), 1)
        self.assertEqual(len(tcs[0]), 1)
        self.assertEqual(tcs[0][0]["id"], "call_frag")
        args = json.loads(tcs[0][0]["function"]["arguments"])
        self.assertEqual(args, {"cmd": r"cd C:\Users\alice\proj", "tty": True})

    def test_llm_utils_chat_solo_deltas_merges_multi_json_object_chunks(self):
        """Fallback v3/llm_utils_chat path (_solo_deltas + _solo_tool_calls) must also merge
        concatenated per-key JSON-object deltas and accept dict arguments."""
        sse_lines = [
            'data:{"tool_calls":[{"index":0,"id":"call_u1","function_call":{"name":"exec_command","arguments":"{\\"cmd\\": \\"cd C:\\\\\\\\Users\\\\\\\\al\\"}"}}]}\n',
            'data:{"tool_calls":[{"index":0,"function_call":{"arguments":"{\\"cmd\\": \\"ice\\\\\\\\.codex\\"}"}}]}\n',
            'data:{"tool_calls":[{"index":0,"function_call":{"arguments":{"tty":true,"yield_time_ms":3000}}}]}\n',
            'data:{"finish_reason":"tool_calls"}\n',
        ]
        out = list(P._solo_deltas(FakeStream(sse_lines)))
        tcs = [d["tool_calls"] for d, _, _ in out if isinstance(d, dict) and d.get("tool_calls")]
        self.assertEqual(len(tcs), 1)
        args = json.loads(tcs[0][0]["function"]["arguments"])
        self.assertEqual(args, {"cmd": r"cd C:\Users\alice\.codex", "tty": True, "yield_time_ms": 3000})

    def test_llm_utils_chat_solo_tool_calls_rejects_truncated_and_non_dict(self):
        """_solo_tool_calls must still fail-closed on truncated multi-JSON or non-dict JSON."""
        with self.assertRaises(RuntimeError):
            P._solo_tool_calls({0: {"id": "c1", "name": "exec_command", "arguments": '{"cmd":"a"}{"cmd":"b'}})
        with self.assertRaises(RuntimeError):
            P._solo_tool_calls({0: {"id": "c2", "name": "exec_command", "arguments": '[1, 2]'}})
        with self.assertRaises(RuntimeError):
            P._solo_tool_calls({0: {"id": "c3", "name": "exec_command", "arguments": '   '}})

    def test_normalize_tool_args_rejects_truncated_prefix_followed_by_partial_delta(self):
        """Truncated prefix + non-empty partial delta (different key or continuation) must NOT
        fall back to last_chunk and silently drop the truncated prefix."""
        # Truncated cmd + trailing {tty, yield_time_ms}
        with self.assertRaises(ValueError):
            V5._normalize_tool_args(
                '{"cmd": "cd C:\\\\Users\\\\de{"tty": true, "yield_time_ms": 3000}',
                '{"tty": true, "yield_time_ms": 3000}',
            )
        # Truncated cmd + continuation delta of same key (not a full snapshot)
        with self.assertRaises(ValueError):
            V5._normalize_tool_args(
                '{"cmd": "cd C:\\\\Users\\\\de{"cmd": "anc\\\\.codex"}',
                '{"cmd": "anc\\\\.codex"}',
            )
        # Valid chunk 1 + truncated chunk 2 + trailing partial delta
        with self.assertRaises(ValueError):
            V5._normalize_tool_args(
                '{"cmd": "cd C:\\\\Users\\\\de"}{"cmd": "anc{"tty": true}',
                '{"tty": true}',
            )
        # parse_tool_args_dict also accepts dict directly without mutating caller's dict
        src = {"cmd": "echo hi", "nested": {"a": 1}}
        parsed = V5.parse_tool_args_dict(src)
        self.assertEqual(parsed, src)
        parsed["nested"]["a"] = 999
        self.assertEqual(src["nested"]["a"], 1)

    def test_v5_tool_call_delta_parallel_fixed_index_zero_by_tool_call_id(self):
        """Parallel v5 tool_call_delta frames with duplicate index=0 but distinct tool_call_id
        must route to separate slots even when interleaved."""
        sse_lines = [
            "event:tool_call_delta\n",
            'data:{"index":0,"tool_call_id":"call_a","tool_name":"exec_command","arguments_delta":"{\\"cmd\\":\\"echo 1\\"}"}\n',
            "event:tool_call_delta\n",
            'data:{"index":0,"tool_call_id":"call_b","tool_name":"read_file","arguments_delta":"{\\"path\\":\\"a.txt\\"}"}\n',
            "event:tool_call_delta\n",
            'data:{"index":0,"tool_call_id":"call_a","arguments_delta":"{\\"tty\\":true}"}\n',
            "event:request_completion\n",
            'data:{"finish_reason":"tool_calls"}\n',
        ]
        v5_resp = V5.V5StreamResponse(
            FakeStream(sse_lines), None,
            {"exec_command": "exec_command", "read_file": "read_file"}, 1, store=self.store
        )
        deltas = list(V5.iter_v5_deltas(v5_resp))
        tc_deltas = [d["tool_calls"] for d, _, _ in deltas if d and "tool_calls" in d]
        self.assertEqual(len(tc_deltas), 1)
        calls = tc_deltas[0]
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["id"], "call_a")
        self.assertEqual(calls[0]["function"]["name"], "exec_command")
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"cmd": "echo 1", "tty": True})
        self.assertEqual(calls[1]["id"], "call_b")
        self.assertEqual(calls[1]["function"]["name"], "read_file")
        self.assertEqual(json.loads(calls[1]["function"]["arguments"]), {"path": "a.txt"})

    def test_llm_utils_chat_solo_deltas_parallel_without_or_duplicate_index(self):
        """v3/llm_utils_chat _solo_deltas must not collide parallel tool calls when index is
        omitted or duplicated as 0 across distinct call ids."""
        sse_lines = [
            'data:{"tool_calls":[{"id":"call_u1","function_call":{"name":"exec_command","arguments":"{\\"cmd\\":\\"echo 1\\"}"}}]}\n',
            'data:{"tool_calls":[{"id":"call_u2","function_call":{"name":"read_file","arguments":"{\\"path\\":\\"b.txt\\"}"}}]}\n',
            'data:{"tool_calls":[{"index":0,"id":"call_u1","function_call":{"arguments":"{\\"tty\\":true}"}}]}\n',
            'data:{"finish_reason":"tool_calls"}\n',
        ]
        out = list(P._solo_deltas(FakeStream(sse_lines)))
        tcs = [d["tool_calls"] for d, _, _ in out if isinstance(d, dict) and d.get("tool_calls")]
        self.assertEqual(len(tcs), 1)
        calls = tcs[0]
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["id"], "call_u1")
        self.assertEqual(calls[0]["function"]["name"], "exec_command")
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"cmd": "echo 1", "tty": True})
        self.assertEqual(calls[1]["id"], "call_u2")
        self.assertEqual(calls[1]["function"]["name"], "read_file")
        self.assertEqual(json.loads(calls[1]["function"]["arguments"]), {"path": "b.txt"})

    def _make_over_limit_long_history_payload(self, model="deepseek-v4.1-flash", turns=24, chars_per_turn=25000):
        msgs = [{"role": "system", "content": "You are a helpful coding assistant."}]
        for i in range(turns):
            msgs.append({"role": "user", "content": ("turn-%d " % i) + ("a" * chars_per_turn)})
            msgs.append({"role": "assistant", "content": ("reply-%d " % i) + ("b" * (chars_per_turn // 2))})
        msgs.append({"role": "user", "content": "Please compact our conversation."})
        return {"model": model, "stream": False, "messages": msgs}

    def test_solo_v5_and_v3_agent_managed_context_do_not_deadlock_on_raw_history(self):
        """SOLO requests routed via v5/generate or v3/create_agent_task compact history before send,
        so an over-budget raw transcript must not trigger a 400 deadlock when the outbound body fits."""
        payload = self._make_over_limit_long_history_payload()
        # Confirm raw payload itself exceeds 100K estimated tokens
        raw_est = P.estimate_context_tokens({"messages": payload["messages"]})
        self.assertGreater(raw_est, 100000)

        sent_urls = []

        def fake_urlopen(req, timeout=None):
            sent_urls.append(req.full_url)
            if req.full_url == V5.V5_GENERATE_URL:
                return FakeStream([
                    "event:output_text_delta\n",
                    'data:{"delta":"compacted-v5"}\n',
                    "event:request_completion\n",
                    'data:{"status":"completed"}\n',
                ])
            return FakeStream([
                "event:message\n",
                'data:{"type":"output","data":{"text":"compacted-v3a"}}\n',
                "event:done\n",
                'data:{"finish_reason":"stop"}\n',
            ])

        V5.reset_v5_cooldown()
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_STRICT": "0"}), \
             mock.patch.object(P.trae_settings, "model_context", return_value={"deepseek-v4.1-flash": "100K"}), \
             mock.patch.object(P.urllib.request, "urlopen", side_effect=fake_urlopen) as m_open, \
             mock.patch.object(P, "_ORIG_URLOPEN", m_open):
            # 1) Direct _handle_agent_solo (Chat Completions / Agent Chat)
            h = P.Handler.__new__(P.Handler)
            h.path = "/v1/chat/completions"
            h.headers = {}
            h.key_info = None
            h.client_address = ("127.0.0.1", 0)
            captured = []
            h._json = lambda status, obj: captured.append((status, obj))
            h._error = lambda status, msg, etype="invalid_request_error": captured.append((status, {"error": {"message": msg, "type": etype}}))
            h._model_precheck = lambda *a, **kw: None
            h._effective_realm = lambda m: "cn"
            h._key_id_for_usage = lambda: None
            fake_pool = mock.MagicMock()
            fake_pool.pick.return_value = self.acc
            with mock.patch.object(P, "POOL", fake_pool), \
                 mock.patch.object(P, "record_usage"), \
                 mock.patch.object(P, "record_error"):
                h._handle_agent_solo(dict(payload))
            self.assertTrue(captured, "expected response from _handle_agent_solo")
            self.assertEqual(captured[0][0], 200, captured[0])
            self.assertIn(V5.V5_GENERATE_URL, sent_urls)

            # 2) open_upstream(..., solo_model=...) (Responses path)
            acc_with_hooks = SimpleNamespace(
                uid=self.acc.uid, token=self.acc.token, realm="cn",
                extra=dict(self.acc.extra),
                note_success=lambda **kw: None,
            )
            fake_pool.pick_for_session.return_value = acc_with_hooks
            fake_pool.ready_accounts.return_value = [acc_with_hooks]
            with mock.patch.object(P, "POOL", fake_pool):
                resp, used, _ = P.open_upstream(
                    dict(payload), target_realm="cn", solo_model="deepseek-v4.1-flash"
                )
                resp.close()
            self.assertIs(used, acc_with_hooks)

            # 3) When v5/generate is cooled down, v3/create_agent_task also succeeds without 400 deadlock
            sent_urls.clear()
            V5.mark_v5_5xx()
            try:
                resp3 = P._open_solo_upstream(self.acc, dict(payload), "deepseek-v4.1-flash")
                resp3.close()
            finally:
                V5.reset_v5_cooldown()
            self.assertEqual(sent_urls, [V5.V3_AGENT_CREATE_URL])

    def test_solo_v5_still_blocks_when_compacted_body_or_reserve_exceeds_budget(self):
        """Even on v5/generate, if the actual compacted outbound body or output reserve exceeds
        an explicit local budget, fail with HTTP 400 before calling urlopen."""
        payload = {
            "model": "deepseek-v4.1-flash",
            "stream": False,
            "max_tokens": 5000,
            "messages": [{"role": "user", "content": "hi"}],
        }
        urlopen_calls = []

        def fake_urlopen(req, timeout=None):
            urlopen_calls.append(req.full_url)
            raise AssertionError("urlopen must not be called when outbound budget is exceeded")

        V5.reset_v5_cooldown()
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1"}), \
             mock.patch.object(P.trae_settings, "model_context", return_value={"deepseek-v4.1-flash": "1K"}), \
             mock.patch.object(P.urllib.request, "urlopen", side_effect=fake_urlopen) as m_open, \
             mock.patch.object(P, "_ORIG_URLOPEN", m_open):
            # Streaming _handle_agent_solo must return 400 (not 502)
            h = P.Handler.__new__(P.Handler)
            h.path = "/v1/chat/completions"
            h.headers = {}
            h.key_info = None
            h.client_address = ("127.0.0.1", 0)
            captured = []
            h._json = lambda status, obj: captured.append((status, obj))
            h._error = lambda status, msg, etype="invalid_request_error": captured.append((status, {"error": {"message": msg, "type": etype}}))
            h._model_precheck = lambda *a, **kw: None
            h._effective_realm = lambda m: "cn"
            h._key_id_for_usage = lambda: None
            fake_pool = mock.MagicMock()
            fake_pool.pick.return_value = self.acc
            with mock.patch.object(P, "POOL", fake_pool), \
                 mock.patch.object(P, "record_error"):
                h._handle_agent_solo(dict(payload, stream=True))
                h._handle_agent_solo(dict(payload, stream=False))
            self.assertEqual(len(captured), 2)
            for status, body in captured:
                self.assertEqual(status, 400, body)
                self.assertIn("Configured local context budget exceeded", str(body))
            self.assertEqual(urlopen_calls, [])

    def test_solo_v5_fallback_to_v3_llm_utils_chat_enforces_raw_budget(self):
        """If both v5/generate and v3/create_agent_task fail and fall back to uncompressed
        v3/llm_utils_chat, enforce_model_context must still block an over-budget raw payload."""
        import io
        import urllib.error

        payload = self._make_over_limit_long_history_payload()

        def _raise_502(*args, **kwargs):
            raise urllib.error.HTTPError(
                V5.V5_GENERATE_URL, 502, "Bad Gateway", {}, io.BytesIO(b"502"),
            )

        V5.reset_v5_cooldown()
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_STRICT": "0"}), \
             mock.patch.object(P.trae_settings, "model_context", return_value={"deepseek-v4.1-flash": "100K"}), \
             mock.patch.object(V5, "open_v5_chat", side_effect=_raise_502), \
             mock.patch.object(V5, "open_v3_agent_chat", side_effect=_raise_502), \
             mock.patch.object(P, "_open_solo_chat_fallback", side_effect=AssertionError("must not send raw over-budget payload to v3/llm_utils_chat")):
            with self.assertRaises(P.UpstreamStatus) as ctx:
                P._open_solo_upstream(self.acc, payload, "deepseek-v4.1-flash")
        V5.reset_v5_cooldown()
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("Configured local context budget exceeded", ctx.exception.detail)

    def test_solo_v5_stale_session_fresh_rebuild_blocks_over_budget_without_fallback(self):
        """When an incremental v5 user_followup passes before_send but hits 502 stale-pod
        and rebuilds force_fresh=True with CONVERSATION_HISTORY.md exceeding a tight budget,
        before_send must block with HTTP 400 without calling urlopen again or falling back."""
        import io
        import urllib.error

        store = V5.V5SessionStore()
        skey = "stale-rebuild-skey"
        cache_key = "%s::%s::deepseek-v4.1-flash" % (self.acc.uid, skey)
        st = V5.V5SessionState(cache_key, "conv-stale-1")
        st.context_id = "ctx-stale-1"
        st.history_id_list = ["h1", "h2"]
        st.turn_count = 18  # payload has 20 non-system turns -> len(turns) == turn_count + 2
        store.put(st)

        # Build 20 non-system turns (18 prior + 1 assistant + 1 short user followup)
        msgs = [{"role": "system", "content": "sys"}]
        for i in range(9):
            msgs.append({"role": "user", "content": ("history-u-%d " % i) + ("A" * 12000)})
            msgs.append({"role": "assistant", "content": ("history-a-%d " % i) + ("B" * 12000)})
        msgs.append({"role": "assistant", "content": "prev assistant"})
        msgs.append({"role": "user", "content": "short followup"})
        payload = {"model": "deepseek-v4.1-flash", "stream": False, "messages": msgs}

        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req.full_url)
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    V5.V5_GENERATE_URL, 502, "Bad Gateway", {}, io.BytesIO(b"stale pod"),
                )
            raise AssertionError("urlopen must not be called for over-budget fresh rebuild")

        V5.reset_v5_cooldown()
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_STRICT": "0"}), \
             mock.patch.object(V5, "SESSION_STORE", store), \
             mock.patch.object(P.trae_settings, "model_context", return_value={"deepseek-v4.1-flash": "10K"}), \
             mock.patch.object(P.urllib.request, "urlopen", side_effect=fake_urlopen) as m_open, \
             mock.patch.object(P, "_ORIG_URLOPEN", m_open), \
             mock.patch.object(V5, "open_v3_agent_chat", side_effect=AssertionError("must not fall back to v3-agent on 400")), \
             mock.patch.object(P, "_open_solo_chat_fallback", side_effect=AssertionError("must not fall back to v3/llm_utils_chat on 400")):
            with self.assertRaises(P.UpstreamStatus) as ctx:
                P._open_solo_upstream(self.acc, payload, "deepseek-v4.1-flash", session_key=skey)
        V5.reset_v5_cooldown()
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("Configured local context budget exceeded", ctx.exception.detail)
        self.assertEqual(calls, [V5.V5_GENERATE_URL])

    def test_solo_v5_active_turn_images_enforces_raw_budget_before_pool_pick(self):
        """When native TOS image upload is disabled, active-turn inline images bypass
        v5/v3-agent, so _handle_agent_solo must reject over-budget raw history with 400
        before POOL.pick."""
        payload = self._make_over_limit_long_history_payload()
        payload["messages"][-1] = {
            "role": "user",
            "content": [
                {"type": "text", "text": "describe"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}},
            ],
        }
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_IMAGE_UPLOAD": "0"}), \
             mock.patch.object(P.trae_settings, "model_context", return_value={"deepseek-v4.1-flash": "100K"}):
            self.assertFalse(P._solo_uses_managed_context(payload))
            h = P.Handler.__new__(P.Handler)
            h.path = "/v1/chat/completions"
            h.headers = {}
            h.key_info = None
            h.client_address = ("127.0.0.1", 0)
            captured = []
            h._error = lambda status, msg, etype="invalid_request_error": captured.append((status, msg, etype))
            h._model_precheck = lambda *a, **kw: None
            h._effective_realm = lambda m: "cn"
            h._key_id_for_usage = lambda: None
            fake_pool = mock.MagicMock()
            fake_pool.pick.side_effect = AssertionError("POOL.pick must not be called when raw budget exceeded")
            with mock.patch.object(P, "POOL", fake_pool):
                h._handle_agent_solo(dict(payload))
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][0], 400)
        self.assertEqual(captured[0][2], "invalid_request_error")
        self.assertIn("Configured local context budget exceeded", captured[0][1])

    def test_solo_v5_active_data_uri_images_uses_managed_context_when_upload_enabled(self):
        """With TRAE_V5_IMAGE_UPLOAD=1, active-turn data:image/* attachments upload to TOS
        and route through managed incremental v5/v3-agent, so raw history budget must NOT
        pre-reject before POOL.pick and image upload."""
        payload = self._make_over_limit_long_history_payload()
        payload["messages"][-1] = {
            "role": "user",
            "content": [
                {"type": "text", "text": "describe"},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/4AAQSkZJRg=="}},
            ],
        }
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_IMAGE_UPLOAD": "1"}), \
             mock.patch.object(P.trae_settings, "model_context", return_value={"deepseek-v4.1-flash": "100K"}):
            self.assertTrue(P._solo_uses_managed_context(payload))
            h = P.Handler.__new__(P.Handler)
            h.path = "/v1/chat/completions"
            h.headers = {}
            h.key_info = None
            h.client_address = ("127.0.0.1", 0)
            captured = []
            h._error = lambda status, msg, etype="invalid_request_error": captured.append((status, msg, etype))
            h._model_precheck = lambda *a, **kw: None
            h._effective_realm = lambda m: "cn"
            h._key_id_for_usage = lambda: None
            fake_pool = mock.MagicMock()
            fake_pool.pick.return_value = None
            with mock.patch.object(P, "POOL", fake_pool):
                h._handle_agent_solo(dict(payload))
        fake_pool.pick.assert_called_once()
        self.assertEqual(captured, [(503, "no CN account available", "server_error")])

    def test_solo_v5_active_external_image_url_enforces_raw_budget_before_pool_pick(self):
        """External http(s) image URLs cannot be uploaded via TOS, so _solo_uses_managed_context
        must stay False and enforce the raw budget before POOL.pick."""
        payload = self._make_over_limit_long_history_payload()
        payload["messages"][-1] = {
            "role": "user",
            "content": [
                {"type": "text", "text": "describe"},
                {"type": "image_url", "image_url": {"url": "https://example.com/pic.png"}},
            ],
        }
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_IMAGE_UPLOAD": "1"}), \
             mock.patch.object(P.trae_settings, "model_context", return_value={"deepseek-v4.1-flash": "100K"}):
            self.assertFalse(P._solo_uses_managed_context(payload))

    def test_solo_v5_fallback_with_active_image_compacts_before_budget_check(self):
        """When an active-image long-history request falls back to v3/llm_utils_chat
        (e.g. TOS upload failure), _open_solo_upstream must compact history BEFORE
        running _enforce_solo_context so it never falsely 400s on the raw history."""
        payload = self._make_over_limit_long_history_payload()
        payload["messages"][-1] = {
            "role": "user",
            "content": [
                {"type": "text", "text": "check screenshot"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}},
            ],
        }
        fb_calls = []

        def _fake_fb(account, p, model_key, **kwargs):
            fb_calls.append(p)
            return mock.MagicMock()

        V5.reset_v5_cooldown()
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_IMAGE_UPLOAD": "1"}), \
             mock.patch.object(P, "_open_solo_chat", P._ORIG_OPEN_SOLO_CHAT), \
             mock.patch.object(P.urllib.request, "urlopen", P._ORIG_URLOPEN), \
             mock.patch.object(V5, "upload_active_turn_images", side_effect=RuntimeError("tos down")), \
             mock.patch.object(P.trae_settings, "model_context", return_value={"deepseek-v4.1-flash": "100K"}), \
             mock.patch.object(P, "_open_solo_chat_fallback", side_effect=_fake_fb):
            P._open_solo_upstream(self.acc, payload, "deepseek-v4.1-flash", session_key="s-img-fb-compact")
        self.assertEqual(len(fb_calls), 1)
        self.assertLess(P.estimate_context_tokens({"messages": fb_calls[0]["messages"]}), 100000)

    def test_solo_v5_fallback_with_active_image_rejects_if_still_over_budget_after_compact(self):
        """Even after compacting for v3/llm_utils_chat fallback, an active-image payload
        that still exceeds a very tight configured budget must fail with HTTP 400."""
        payload = self._make_over_limit_long_history_payload()
        payload["messages"][-1] = {
            "role": "user",
            "content": [
                {"type": "text", "text": "check screenshot"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}},
            ],
        }
        V5.reset_v5_cooldown()
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_IMAGE_UPLOAD": "1"}), \
             mock.patch.object(P, "_open_solo_chat", P._ORIG_OPEN_SOLO_CHAT), \
             mock.patch.object(P.urllib.request, "urlopen", P._ORIG_URLOPEN), \
             mock.patch.object(V5, "upload_active_turn_images", side_effect=RuntimeError("tos down")), \
             mock.patch.object(P.trae_settings, "model_context", return_value={"deepseek-v4.1-flash": "1K"}), \
             mock.patch.object(P, "_open_solo_chat_fallback", side_effect=AssertionError("must not send over-budget compacted payload")):
            with self.assertRaises(P.UpstreamStatus) as ctx:
                P._open_solo_upstream(self.acc, payload, "deepseek-v4.1-flash", session_key="s-img-fb-over")
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("Configured local context budget exceeded", ctx.exception.detail)

    def test_solo_v5_and_v3_failure_with_active_image_compacts_before_budget_check(self):
        """If v5/generate and v3/create_agent_task both return 502 for an active-image
        long-history request, fallback to v3/llm_utils_chat must compact before budget check."""
        import io
        import urllib.error

        payload = self._make_over_limit_long_history_payload()
        payload["messages"][-1] = {
            "role": "user",
            "content": [
                {"type": "text", "text": "check screenshot"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}},
            ],
        }

        def _raise_502(*args, **kwargs):
            raise urllib.error.HTTPError(
                V5.V5_GENERATE_URL, 502, "Bad Gateway", {}, io.BytesIO(b"502"),
            )

        fb_calls = []
        V5.reset_v5_cooldown()
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_IMAGE_UPLOAD": "1", "TRAE_V5_STRICT": "0"}), \
             mock.patch.object(P, "_open_solo_chat", P._ORIG_OPEN_SOLO_CHAT), \
             mock.patch.object(P.urllib.request, "urlopen", P._ORIG_URLOPEN), \
             mock.patch.object(V5, "upload_active_turn_images", return_value=["tos-1"]), \
             mock.patch.object(V5, "open_v5_chat", side_effect=_raise_502), \
             mock.patch.object(V5, "open_v3_agent_chat", side_effect=_raise_502), \
             mock.patch.object(P.trae_settings, "model_context", return_value={"deepseek-v4.1-flash": "100K"}), \
             mock.patch.object(P, "_open_solo_chat_fallback", side_effect=lambda a, p, m, **kw: (fb_calls.append(p), mock.MagicMock())[1]):
            P._open_solo_upstream(self.acc, payload, "deepseek-v4.1-flash", session_key="s-img-502-fb")
        V5.reset_v5_cooldown()
        self.assertEqual(len(fb_calls), 1)
        self.assertLess(P.estimate_context_tokens({"messages": fb_calls[0]["messages"]}), 100000)

    def test_non_solo_chat_and_anthropic_return_400_not_502_on_upstream_status_400(self):
        """When open_upstream raises UpstreamStatus(400) (e.g. enforce_model_context),
        both /v1/chat/completions (non-SOLO) and /v1/messages (Anthropic) must return HTTP 400
        invalid_request_error instead of swallowing it into HTTP 502."""
        budget_exc = P.UpstreamStatus(400, "Configured local context budget exceeded: estimated 200000 tokens + output reserve 0 > 100000 tokens.")

        def _make_handler(path):
            h = P.Handler.__new__(P.Handler)
            h.path = path
            h.headers = {}
            h.key_info = None
            h.client_address = ("127.0.0.1", 0)
            captured = []
            h._error = lambda status, msg, etype="invalid_request_error": captured.append((status, msg, etype))
            h._json = lambda status, obj: captured.append((status, obj, "json"))
            h._authorized = lambda: True
            h._model_precheck = lambda *a, **kw: None
            h._effective_realm = lambda m: "global"
            h._prepare_degrade = lambda m, r: None
            h._scoped_session_key = lambda k: k
            h._session_scope = lambda: None
            h._key_id_for_usage = lambda: None
            return h, captured

        # 1) Anthropic /v1/messages
        h_ant, cap_ant = _make_handler("/v1/messages")
        ant_payload = {
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 128,
            "messages": [{"role": "user", "content": "hi"}],
        }
        with mock.patch.object(P, "open_upstream", side_effect=budget_exc), \
             mock.patch.object(P, "record_error"):
            h_ant._handle_anthropic("/v1/messages", ant_payload)
        self.assertEqual(len(cap_ant), 1)
        self.assertEqual(cap_ant[0][0], 400, cap_ant[0])
        self.assertEqual(cap_ant[0][2], "invalid_request_error", cap_ant[0])
        self.assertIn("Configured local context budget exceeded", cap_ant[0][1])

        # 2) Non-SOLO /v1/chat/completions
        h_chat, cap_chat = _make_handler("/v1/chat/completions")
        chat_payload = {
            "model": "gpt-4o",
            "stream": False,
            "messages": [{"role": "user", "content": "hi"}],
        }
        h_chat._payload_or_error = lambda allow_list=False: dict(chat_payload)
        with mock.patch.object(P, "open_upstream", side_effect=budget_exc), \
             mock.patch.object(P, "record_error"):
            h_chat.do_POST()
        self.assertEqual(len(cap_chat), 1)
        self.assertEqual(cap_chat[0][0], 400, cap_chat[0])
        self.assertEqual(cap_chat[0][2], "invalid_request_error", cap_chat[0])
        self.assertIn("Configured local context budget exceeded", cap_chat[0][1])

    def test_v5_http_400_input_sensitive_content_zero_retry_no_fallback(self):
        """HTTP 400 input_sensitive_content on v5/generate must fail fast with 0 retries
        (no alt_agent flip, no force_fresh retry, no v3-agent/llm_utils_chat fallback)."""
        import io
        import urllib.error

        payload = {
            "model": "deepseek-v4.1-flash",
            "messages": [{"role": "user", "content": "sensitive prompt"}],
        }
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req.full_url)
            raise urllib.error.HTTPError(
                V5.V5_GENERATE_URL,
                400,
                "Bad Request",
                {},
                io.BytesIO(b'{"code":400,"error":"input_sensitive_content","message":"Input blocked"}'),
            )

        V5.reset_v5_cooldown()
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_STRICT": "0"}), \
             mock.patch.object(P.urllib.request, "urlopen", side_effect=fake_urlopen) as m_open, \
             mock.patch.object(P, "_ORIG_URLOPEN", m_open), \
             mock.patch.object(V5, "open_v3_agent_chat", side_effect=AssertionError("must not fall back to v3-agent")), \
             mock.patch.object(P, "_open_solo_chat_fallback", side_effect=AssertionError("must not fall back to llm_utils_chat")):
            with self.assertRaises(P.UpstreamStatus) as ctx:
                P._open_solo_upstream(self.acc, payload, "deepseek-v4.1-flash")
        V5.reset_v5_cooldown()
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("input_sensitive_content", ctx.exception.detail.lower())
        self.assertEqual(calls, [V5.V5_GENERATE_URL])

    def test_v3_agent_http_400_input_sensitive_content_zero_retry_no_fallback(self):
        """HTTP 400 input_sensitive_content on v3/create_agent_task (even with Max mode)
        must fail fast with 0 retries and no fallback to v3/llm_utils_chat."""
        import io
        import urllib.error

        payload = {
            "model": "deepseek-v4.1-flash",
            "messages": [{"role": "user", "content": "sensitive prompt"}],
        }
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req.full_url)
            raise urllib.error.HTTPError(
                V5.V3_AGENT_CREATE_URL,
                400,
                "Bad Request",
                {},
                io.BytesIO(b'{"code":400,"error":"input_sensitive_content","message":"Input blocked"}'),
            )

        V5.mark_v5_5xx(60)
        try:
            with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_STRICT": "0"}), \
                 mock.patch.object(P, "catalog_meta_for", return_value={"max_mode": True}), \
                 mock.patch.object(P.urllib.request, "urlopen", side_effect=fake_urlopen) as m_open, \
                 mock.patch.object(P, "_ORIG_URLOPEN", m_open), \
                 mock.patch.object(P, "_open_solo_chat_fallback", side_effect=AssertionError("must not fall back to llm_utils_chat")):
                with self.assertRaises(P.UpstreamStatus) as ctx:
                    P._open_solo_upstream(self.acc, payload, "deepseek-v4.1-flash")
        finally:
            V5.reset_v5_cooldown()
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("input_sensitive_content", ctx.exception.detail.lower())
        self.assertEqual(calls, [V5.V3_AGENT_CREATE_URL])

    def test_sse_error_input_sensitive_content_maps_to_400_zero_retry_zero_cooldown(self):
        """SSE error carrying error='input_sensitive_content' + message='Request blocked'
        must preserve the error tag, map to HTTP 400, never retry, and never cool the account."""
        import tempfile
        import trae_accounts as A

        class _LinesResp:
            def __init__(self, lines):
                self._lines = [l.encode("utf-8") for l in lines]
            def __iter__(self):
                return iter(self._lines)

        err_lines = [
            "event: error",
            'data: {"code": 5000, "error": "input_sensitive_content", "message": "Request blocked"}',
        ]
        for parser in (V5.iter_v5_deltas, V5.iter_v3_agent_deltas):
            with self.assertRaises(P.UpstreamStatus) as ctx:
                list(parser(
                    _LinesResp(err_lines),
                    terminal_checker=P._terminal_provider_from_payload,
                    status_mapper=P.trae_error_status,
                    upstream_error_cls=P.UpstreamStatus,
                ))
            exc = ctx.exception
            self.assertEqual(exc.status, 400, parser.__name__)
            self.assertIn("input_sensitive_content", exc.detail.lower(), parser.__name__)
            self.assertFalse(P.should_retry_envelope(exc, False, 0), parser.__name__)
            _, etype = P.friendly_upstream_error(exc.status, exc.detail)
            self.assertEqual(etype, "content_policy_rejected", parser.__name__)
            with tempfile.TemporaryDirectory() as td:
                acc = A.Account({"uid": "u-sens", "token": "t", "realm": "cn"},
                                path=os.path.join(td, "u-sens.json"), directory=td)
                with mock.patch.object(P, "_realm_ready_total", return_value=2):
                    P._handle_envelope_account_cooldown(acc, exc, model="DeepSeek-V4.1-Flash")
                self.assertTrue(acc.ready(model="DeepSeek-V4.1-Flash"), parser.__name__)

    def test_empty_content_with_content_filter_finish_is_400_zero_retry(self):
        """Empty stream with finish_reason='content_filter' must return HTTP 400 with 0 retries."""
        class _LinesResp:
            def __init__(self, lines):
                self._lines = [l.encode("utf-8") for l in lines]
            def __iter__(self):
                return iter(self._lines)

        lines = [
            "event: context_config", 'data: {"context_id": "c1"}',
            "event: request_completion", 'data: {"finish_reason": "content_filter"}',
        ]
        with self.assertRaises(P.UpstreamStatus) as ctx:
            list(V5.iter_v5_deltas(_LinesResp(lines), upstream_error_cls=P.UpstreamStatus))
        self.assertEqual(ctx.exception.status, 400)
        self.assertFalse(P.should_retry_envelope(ctx.exception, False, 0))
        _, etype = P.friendly_upstream_error(ctx.exception.status, ctx.exception.detail)
        self.assertEqual(etype, "content_policy_rejected")

    def test_trae_solo_chat_propagates_content_policy_400_to_handler(self):
        """Non-streaming trae_solo_chat must propagate UpstreamStatus(400) for content policy
        so _handle_agent_solo returns HTTP 400 content_policy_rejected instead of HTTP 502."""
        payload = {"model": "deepseek-v4.1-flash", "stream": False,
                   "messages": [{"role": "user", "content": "hi"}]}

        class _DummyResp:
            def close(self):
                pass

        with mock.patch.object(P, "_open_solo_upstream", return_value=_DummyResp()), \
             mock.patch.object(P, "_solo_deltas", side_effect=P.UpstreamStatus(400, "v5 error 5000: input_sensitive_content")):
            with self.assertRaises(P.UpstreamStatus) as ctx:
                P.trae_solo_chat(self.acc, payload)
        self.assertEqual(ctx.exception.status, 400)

        h = P.Handler.__new__(P.Handler)
        h.path = "/v1/chat/completions"
        h.headers = {}
        h.key_info = None
        h.client_address = ("127.0.0.1", 0)
        captured = []
        h._error = lambda status, msg, etype="invalid_request_error": captured.append((status, msg, etype))
        h._model_precheck = lambda *a, **kw: None
        h._effective_realm = lambda m: "cn"
        h._key_id_for_usage = lambda: None
        fake_pool = mock.MagicMock()
        fake_pool.pick.return_value = self.acc
        with mock.patch.object(P, "POOL", fake_pool), \
             mock.patch.object(P, "trae_solo_chat", side_effect=ctx.exception), \
             mock.patch.object(P, "record_error"):
            h._handle_agent_solo(dict(payload))
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][0], 400)
        self.assertEqual(captured[0][2], "content_policy_rejected")

    def test_trae_error_status_and_iter_inner_sse_content_policy_zero_cooldown(self):
        """trae_error_status(5000, 'Request blocked', 'input_sensitive_content') and llm_raw_chat
        SSE error/message events must preserve content-policy classification downstream (0 cooldown, 0 retry)."""
        import tempfile
        import trae_accounts as A

        st, detail, kind = P.trae_error_status(5000, "Request blocked", "input_sensitive_content")
        self.assertEqual(st, 400)
        self.assertEqual(kind, "content_policy_rejected")
        self.assertTrue(P._is_content_policy_error(detail), detail)
        self.assertIn("input_sensitive_content", detail.lower())
        _, etype = P.friendly_upstream_error(st, detail)
        self.assertEqual(etype, "content_policy_rejected")

        for sse_lines in (
            [
                b"event: error\n",
                b'data: {"code": 5000, "error": "input_sensitive_content", "message": "Request blocked"}\n',
                b"\n",
            ],
            [
                b"event: message\n",
                b'data: {"code": 5000, "error": "input_sensitive_content", "message": "Request blocked"}\n',
                b"\n",
            ],
        ):
            with self.assertRaises(P.UpstreamStatus) as ctx:
                list(P.iter_inner_sse(sse_lines, holder={"requested_model": "gpt-4o"}))
            exc = ctx.exception
            self.assertEqual(exc.status, 400)
            self.assertTrue(P._is_content_policy_error(exc.detail), exc.detail)
            self.assertFalse(P.should_retry_envelope(exc, False, 0))
            _, etype = P.friendly_upstream_error(exc.status, exc.detail)
            self.assertEqual(etype, "content_policy_rejected")
            with tempfile.TemporaryDirectory() as td:
                acc = A.Account({"uid": "u-raw-cp", "token": "t", "realm": "global"},
                                path=os.path.join(td, "u-raw-cp.json"), directory=td)
                with mock.patch.object(P, "_realm_ready_total", return_value=2):
                    P._handle_envelope_account_cooldown(acc, exc, model="gpt-4o")
                self.assertTrue(acc.ready(model="gpt-4o"))

    def test_non_solo_open_upstream_two_accounts_input_sensitive_content_zero_rotation(self):
        """Non-SOLO open_upstream with a 2-account pool must hit only account 1, never rotate to
        account 2, and never cool account 1 on HTTP 400 input_sensitive_content via trae_client."""
        import io
        import tempfile
        import urllib.error
        import trae_accounts as A
        import trae_client as TC

        payloads = [
            b'{"code": 5000, "error": "input_sensitive_content", "message": "Request blocked"}',
            b'{"error": {"code": "input_sensitive_content", "message": "Request blocked"}}',
        ]
        for raw_body in payloads:
            with tempfile.TemporaryDirectory() as td:
                a1 = A.Account({"uid": "u-acc-1", "token": "t1", "realm": "intl"},
                               path=os.path.join(td, "u1.json"), directory=td)
                a2 = A.Account({"uid": "u-acc-2", "token": "t2", "realm": "intl"},
                               path=os.path.join(td, "u2.json"), directory=td)
                hit_uids = []

                def fake_open_chat(account, realm, body_obj, timeout=600):
                    hit_uids.append(account.uid)
                    http_exc = urllib.error.HTTPError(
                        "https://example.invalid/api/ide/v1/llm_raw_chat",
                        400, "Bad Request", {}, io.BytesIO(raw_body),
                    )
                    raise TC._http_error(http_exc)

                class _TwoPool:
                    max_inflight = 0
                    affinity = mock.MagicMock()
                    accounts = [a1, a2]
                    def ready_accounts(self, realm=None, model=None):
                        return [a for a in (a1, a2) if a.ready(model=model)]
                    def pick_for_session(self, realm=None, session_key=None, exclude=None, model=None):
                        ex = set(exclude or ())
                        for a in (a1, a2):
                            if a.uid not in ex and a.ready(model=model):
                                return a
                        return None

                req_payload = {"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]}
                with mock.patch.object(P, "POOL", _TwoPool()), \
                     mock.patch.object(P, "pool_guard", return_value=(True, None, None)), \
                     mock.patch.object(P, "trae_open_chat", side_effect=fake_open_chat):
                    with self.assertRaises(P.UpstreamStatus) as ctx:
                        P.open_upstream(req_payload, target_realm="intl")
                self.assertEqual(ctx.exception.status, 400)
                self.assertTrue(P._is_content_policy_error(ctx.exception.detail), ctx.exception.detail)
                self.assertEqual(hit_uids, ["u-acc-1"], "must not rotate to account 2")
                self.assertTrue(a1.ready(model="gpt-4o"), "account 1 must not be cooled")
                self.assertTrue(a2.ready(model="gpt-4o"))

    def test_solo_llm_utils_chat_http_400_input_sensitive_content_returns_400(self):
        """When SOLO routes to v3/llm_utils_chat (e.g. TRAE_V5_ENABLED=0) and receives HTTP 400
        input_sensitive_content, both streaming and non-streaming _handle_agent_solo must return 400."""
        import io
        import urllib.error

        def fake_solo_chat(account, body_bytes, timeout):
            raise urllib.error.HTTPError(
                "https://trae-api-cn.mchost.guru/api/agent/v3/llm_utils_chat",
                400, "Bad Request", {},
                io.BytesIO(b'{"code":400,"error":"input_sensitive_content","message":"Input blocked"}'),
            )

        for want_stream in (False, True):
            payload = {
                "model": "deepseek-v4.1-flash",
                "stream": want_stream,
                "messages": [{"role": "user", "content": "sensitive"}],
            }
            h = P.Handler.__new__(P.Handler)
            h.path = "/v1/chat/completions"
            h.headers = {}
            h.key_info = None
            h.client_address = ("127.0.0.1", 0)
            captured = []
            h._error = lambda status, msg, etype="invalid_request_error": captured.append((status, msg, etype))
            h._model_precheck = lambda *a, **kw: None
            h._effective_realm = lambda m: "cn"
            h._key_id_for_usage = lambda: None
            fake_pool = mock.MagicMock()
            fake_pool.pick.return_value = self.acc
            with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "0"}), \
                 mock.patch.object(P, "POOL", fake_pool), \
                 mock.patch.object(P, "_open_solo_chat", side_effect=fake_solo_chat), \
                 mock.patch.object(P, "record_error"):
                h._handle_agent_solo(dict(payload))
            self.assertEqual(len(captured), 1, "stream=%s" % want_stream)
            self.assertEqual(captured[0][0], 400, (want_stream, captured[0]))
            self.assertEqual(captured[0][2], "content_policy_rejected", (want_stream, captured[0]))

    def test_v3_agent_max_mode_fallback_content_policy_stops_before_alt_agent(self):
        """If v3/create_agent_task Max-mode retry (use_max_mode=False) hits HTTP 400
        input_sensitive_content, it must stop immediately without flipping alt_agent."""
        import io
        import urllib.error

        payload = {
            "model": "deepseek-v4.1-flash",
            "messages": [{"role": "user", "content": "sensitive"}],
        }
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(json.loads(req.data.decode("utf-8")))
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    V5.V3_AGENT_CREATE_URL, 400, "Bad Request", {},
                    io.BytesIO(b'{"code":400,"message":"mode_type unsupported"}'),
                )
            raise urllib.error.HTTPError(
                V5.V3_AGENT_CREATE_URL, 400, "Bad Request", {},
                io.BytesIO(b'{"code":400,"error":"input_sensitive_content","message":"Input blocked"}'),
            )

        with mock.patch.object(V5.urllib.request, "urlopen", side_effect=fake_urlopen):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                V5.open_v3_agent_chat(
                    self.acc, payload, "deepseek-v4.1-flash",
                    store=self.store, use_max_mode=True,
                )
        self.assertEqual(ctx.exception.code, 400)
        self.assertEqual(len(calls), 2, "must not send 3rd alt_agent request")
        self.assertEqual(calls[0].get("mode_type"), 2)
        self.assertNotIn("mode_type", calls[1])

    def test_non_streaming_anthropic_and_responses_aggregate_content_policy_400(self):
        """Non-streaming /v1/messages and /v1/responses must return HTTP 400 content_policy_rejected
        when aggregate_with_envelope_retry raises UpstreamStatus(400, ... content_policy_rejected)."""
        cp_exc = P.UpstreamStatus(400, "trae 5000 content_policy_rejected: Request blocked")

        class _DummyUpstream:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def close(self):
                pass

        def _make_handler(path):
            h = P.Handler.__new__(P.Handler)
            h.path = path
            h.headers = {}
            h.key_info = None
            h.client_address = ("127.0.0.1", 0)
            captured = []
            h._error = lambda status, msg, etype="invalid_request_error": captured.append((status, msg, etype))
            h._json = lambda status, obj: captured.append((status, obj, "json"))
            h._model_precheck = lambda *a, **kw: None
            h._effective_realm = lambda m: "global"
            h._prepare_degrade = lambda m, r: None
            h._scoped_session_key = lambda k: k
            h._session_scope = lambda: None
            h._key_id_for_usage = lambda: None
            return h, captured

        # 1) Anthropic /v1/messages non-streaming
        h_ant, cap_ant = _make_handler("/v1/messages")
        ant_payload = {
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 128,
            "stream": False,
            "messages": [{"role": "user", "content": "hi"}],
        }
        with mock.patch.object(P, "open_upstream", return_value=(_DummyUpstream(), self.acc, b"{}")), \
             mock.patch.object(P, "aggregate_with_envelope_retry", side_effect=cp_exc), \
             mock.patch.object(P, "record_error"):
            h_ant._handle_anthropic("/v1/messages", ant_payload)
        self.assertEqual(len(cap_ant), 1)
        self.assertEqual(cap_ant[0][0], 400)
        self.assertEqual(cap_ant[0][2], "content_policy_rejected")

        # 2) Responses /v1/responses non-streaming
        h_resp, cap_resp = _make_handler("/v1/responses")
        resp_payload = {
            "model": "gpt-4o",
            "stream": False,
            "input": "hi",
        }
        with mock.patch.object(P, "open_upstream", return_value=(_DummyUpstream(), self.acc, b"{}")), \
             mock.patch.object(P, "aggregate_with_envelope_retry", side_effect=cp_exc), \
             mock.patch.object(P, "record_error"):
            h_resp._handle_responses(resp_payload)
        self.assertEqual(len(cap_resp), 1)
        self.assertEqual(cap_resp[0][0], 400)
        self.assertEqual(cap_resp[0][2], "content_policy_rejected")

    def test_v5_forwards_max_mode_and_reasoning_effort_and_retries_without_max_on_400(self):
        """build_v5_request must forward mode_type=2 & reasoning_effort into run_context.agent,
        and open_v5_chat must retry same agent_type without mode_type before flipping agent_type."""
        V5.clear_agent_type_cache()
        p_high = {
            "model": "DeepSeek-V4.1-Flash",
            "reasoning_effort": "high",
            "messages": [{"role": "user", "content": "hi"}],
        }
        b_high, _, _, _ = V5.build_v5_request(
            self.acc, p_high, "deepseek-v4.1-flash", display_name="DeepSeek-V4.1-Flash",
            store=self.store, use_max_mode=True,
        )
        ag_high = b_high["run_context"]["agent"]
        self.assertEqual(ag_high["mode_type"], 2)
        self.assertEqual(ag_high["reasoning_effort"], "high")
        self.assertEqual(ag_high["reasoning_effort_level"], "high")
        self.assertNotIn("thinking_type", ag_high)

        p_none = {
            "model": "DeepSeek-V4.1-Flash",
            "reasoning_effort": "none",
            "messages": [{"role": "user", "content": "hi"}],
        }
        b_none, _, _, _ = V5.build_v5_request(
            self.acc, p_none, "deepseek-v4.1-flash", display_name="DeepSeek-V4.1-Flash",
            store=self.store, use_max_mode=False,
        )
        ag_none = b_none["run_context"]["agent"]
        self.assertNotIn("mode_type", ag_none)
        self.assertEqual(ag_none["thinking_type"], "disabled")
        self.assertEqual(ag_none["reasoning_effort"], "none")
        self.assertEqual(ag_none["reasoning_effort_level"], "none")

        # open_v5_chat HTTP 400 with mode_type=2 retries same agent_type without mode_type first
        import io
        import urllib.error

        seen = []

        def fake_urlopen(req, timeout=180):
            body = json.loads(req.data.decode("utf-8"))
            ag = body["run_context"]["agent"]
            seen.append((ag.get("agent_type"), ag.get("mode_type")))
            if ag.get("mode_type") == 2:
                raise urllib.error.HTTPError(
                    V5.V5_GENERATE_URL, 400, "Bad Request", {},
                    io.BytesIO(b'{"code":4001,"message":"mode_type not supported"}'),
                )
            return FakeStream([
                "event:output_text_delta\n",
                'data:{"delta":"ok"}\n',
                "event:request_completion\n",
                'data:{"status":"completed","finish_reason":"stop"}\n',
            ])

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            resp = V5.open_v5_chat(
                self.acc, p_high, "deepseek-v4.1-flash",
                display_name="DeepSeek-V4.1-Flash", store=self.store, use_max_mode=True,
            )
            resp.close()
        self.assertEqual(seen, [("solo_agent_lite", 2), ("solo_agent_lite", None)])
        # Agent type cache must NOT have been flipped to solo_agent_remote
        self.assertEqual(V5.resolve_v5_agent_type("deepseek-v4.1-flash"), "solo_agent_lite")

    def test_v5_user_followup_preserves_turn_ids_and_recovers_on_403_context_scope(self):
        """Case 2 user_followup must preserve user_message_id/agent_run_id (preventing 5100013),
        and open_v5_chat must recover fresh on HTTP 403 context scope while not swallowing 4031 quota."""
        import io
        import urllib.error

        p1 = {"model": "MiniMax-M4", "messages": [{"role": "user", "content": "turn 1"}]}
        b1, st1, f2o1, m1 = V5.build_v5_request(
            self.acc, p1, "minimax-m4", session_key="thr-fu", store=self.store,
        )
        orig_umid = b1["turn"]["user_message_id"]
        orig_arid = b1["turn"]["agent_run_id"]
        sse1 = [
            "event:context_config\n", 'data:{"context_id":"ctx_fu_1"}\n',
            "event:history\n", 'data:{"history":{"history_id":"h1"}}\n',
            "event:output_text_delta\n", 'data:{"delta":"reply 1"}\n',
            "event:request_completion\n", 'data:{"status":"completed","finish_reason":"stop"}\n',
        ]
        list(V5.iter_v5_deltas(V5.V5StreamResponse(FakeStream(sse1), st1, f2o1, m1["turn_count"], store=self.store)))

        p2 = {
            "model": "MiniMax-M4",
            "messages": [
                {"role": "user", "content": "turn 1"},
                {"role": "assistant", "content": "reply 1"},
                {"role": "user", "content": "turn 2"},
            ],
        }
        b2, _, _, m2 = V5.build_v5_request(
            self.acc, p2, "minimax-m4", session_key="thr-fu", store=self.store,
        )
        self.assertEqual(m2["mode"], "user_followup")
        self.assertEqual(b2["turn"]["user_message_id"], orig_umid)
        self.assertEqual(b2["turn"]["agent_run_id"], orig_arid)

        # Simulate HTTP 403 5100013 context scope -> retries fresh
        modes_seen = []

        def fake_403_scope(req, timeout=180):
            body = json.loads(req.data.decode("utf-8"))
            is_cont = "context_id" in body
            modes_seen.append("cont" if is_cont else "fresh")
            if is_cont:
                raise urllib.error.HTTPError(
                    V5.V5_GENERATE_URL, 403, "Forbidden", {},
                    io.BytesIO(b'{"code":5100013,"message":"context scope does not match the request"}'),
                )
            return FakeStream([
                "event:output_text_delta\n", 'data:{"delta":"recovered"}\n',
                "event:request_completion\n", 'data:{"status":"completed","finish_reason":"stop"}\n',
            ])

        with mock.patch("urllib.request.urlopen", side_effect=fake_403_scope):
            resp = V5.open_v5_chat(self.acc, p2, "minimax-m4", session_key="thr-fu", store=self.store)
            resp.close()
        self.assertEqual(modes_seen, ["cont", "fresh"])

    def test_v5_and_v3_agent_parse_reasoning_tokens_and_cached_tokens(self):
        """Both iter_v5_deltas and iter_v3_agent_deltas must emit completion_tokens_details.reasoning_tokens
        and prompt_tokens_details.cached_tokens, and trae_proxy.usage_fields must record them."""
        st = V5.V5SessionState("k-usage", "conv-u")
        sse_v5 = [
            "event:output_text_delta\n", 'data:{"delta":"done"}\n',
            "event:token_usage\n",
            'data:{"prompt_tokens":3592,"completion_tokens":63,"total_tokens":3655,'
            '"cache_read_input_tokens":1200,"reasoning_tokens":60}\n',
            "event:request_completion\n", 'data:{"status":"completed","finish_reason":"stop"}\n',
        ]
        chunks_v5 = list(V5.iter_v5_deltas(V5.V5StreamResponse(FakeStream(sse_v5), st, {}, 1, store=self.store)))
        u_v5 = [u for _, _, u in chunks_v5 if u is not None][0]
        self.assertEqual(u_v5["prompt_tokens_details"], {"cached_tokens": 1200})
        self.assertEqual(u_v5["completion_tokens_details"], {"reasoning_tokens": 60})
        fields, meta = P.usage_fields(u_v5)
        self.assertEqual(fields["reasoning_tokens"], 60)
        self.assertEqual(fields["cached_tokens"], 1200)
        self.assertTrue(meta["cached_reported"])

        # Also check v3/create_agent_task with reasoning_tokens_total fallback & bool rejection
        sse_v3 = [
            "event:thought\n", 'data:{"thought":"ok"}\n',
            "event:token_usage\n",
            'data:{"prompt_tokens":1000,"completion_tokens":50,"total_tokens":1050,'
            '"cache_read_input_tokens":false,"prompt_cache_hit_tokens":"400","reasoning_tokens_total":35}\n',
            "event:turn_completion\n", 'data:{"finish_reason":"stop"}\n',
        ]
        chunks_v3 = list(V5.iter_v3_agent_deltas(V5.V3AgentStreamResponse(FakeStream(sse_v3), st, {}, 1, store=self.store)))
        u_v3 = [u for _, _, u in chunks_v3 if u is not None][0]
        self.assertEqual(u_v3["prompt_tokens_details"], {"cached_tokens": 400})
        self.assertEqual(u_v3["completion_tokens_details"], {"reasoning_tokens": 35})

    def test_compact_solo_active_image_payload_prevents_spike_and_preserves_tool_pairs(self):
        """Long threads calling view_image must compact old history before v3/llm_utils_chat
        while preserving root goal, valid assistant/tool pairs, and the active image untouched."""
        png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        # 1. Short payload is untouched
        short_payload = {
            "model": "DeepSeek-V4.1-Flash",
            "messages": [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": [{"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": png}}]},
            ],
        }
        out_s, compacted_s, _, _ = P._compact_solo_active_image_payload(short_payload, max_chars=20000)
        self.assertFalse(compacted_s)
        self.assertIs(out_s, short_payload)

        # 2. Long 300+ message thread with historical images + huge old tool outputs + active view_image
        msgs = [
            {"role": "system", "content": "You are a coding agent."},
            {"role": "user", "content": "ROOT_GOAL: fix the layout bug in header.tsx"},
        ]
        for i in range(120):
            cid = f"call_old_{i}"
            msgs.append({
                "role": "assistant", "content": None,
                "tool_calls": [{"id": cid, "type": "function", "function": {"name": "exec_command", "arguments": '{"cmd":"cat big.log"}'}}],
            })
            if i == 5:
                # Historical image in older turn should be stripped
                msgs.append({
                    "role": "tool", "tool_call_id": cid,
                    "content": [{"type": "text", "text": "old screenshot"}, {"type": "image_url", "image_url": {"url": png}}],
                })
            else:
                msgs.append({"role": "tool", "tool_call_id": cid, "content": f"LOG_{i}_" + ("x" * 3000)})
        # Active view_image turn at tail
        msgs.append({
            "role": "assistant", "content": None,
            "tool_calls": [{"id": "call_view_active", "type": "function", "function": {"name": "view_image", "arguments": '{"path":"screen.png"}'}}],
        })
        msgs.append({
            "role": "tool", "tool_call_id": "call_view_active",
            "content": [{"type": "text", "text": "ACTIVE_IMAGE_CAPTION"}, {"type": "image_url", "image_url": {"url": png}}],
        })
        long_payload = {"model": "DeepSeek-V4.1-Flash", "messages": msgs}

        out_l, compacted_l, orig_c, new_c = P._compact_solo_active_image_payload(long_payload, max_chars=24000)
        self.assertTrue(compacted_l)
        self.assertGreater(orig_c, 300000)
        self.assertLessEqual(new_c, 26000)
        self.assertLess(len(out_l["messages"]), 40)

        # Root goal preserved, active view_image preserved, and _solo_messages succeeds with ZERO orphan errors!
        solo_msgs = P._solo_messages(out_l)
        serialized = json.dumps(solo_msgs, ensure_ascii=False)
        self.assertIn("ROOT_GOAL: fix the layout bug", serialized)
        self.assertIn("ACTIVE_IMAGE_CAPTION", serialized)
        self.assertEqual(serialized.count(png), 1)  # ONLY the active image survives!

    def test_compact_image_preserves_root_user_keeps_system_top_bounds_multipart_and_parallel_tools(self):
        """Compaction must:
        1) Always keep a compacted root user message even when fixed_chars nearly fills budget;
        2) Keep all system messages contiguous at the top (no mid-conversation system injection);
        3) Bound multi-part list content at the message level, not per part;
        4) Preserve parallel active tool calls interleaved with developer <image_resize_notice>."""
        png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        msgs = [
            {"role": "system", "content": "SYS_" + ("s" * 18000)},
            {
                "role": "user",
                "content": [{"type": "text", "text": f"ROOT_PART_{i}_" + ("r" * 2500)} for i in range(6)],
            },
        ]
        for i in range(30):
            cid = f"old_c_{i}"
            msgs.append({
                "role": "assistant", "content": None,
                "tool_calls": [{"id": cid, "type": "function", "function": {"name": "shell", "arguments": '{"cmd":"ls"}'}}],
            })
            msgs.append({
                "role": "tool", "tool_call_id": cid,
                "content": [{"type": "text", "text": f"P_{j}_" + ("t" * 1500)} for j in range(5)],
            })
        # Parallel active turn: view_image + shell + interleaved developer resize notice + trailing developer notice
        msgs.extend([
            {
                "role": "assistant", "content": None,
                "tool_calls": [
                    {"id": "call_img_1", "type": "function", "function": {"name": "view_image", "arguments": '{"path":"a.png"}'}},
                    {"id": "call_sh_2", "type": "function", "function": {"name": "shell", "arguments": '{"cmd":"pwd"}'}},
                ],
            },
            {
                "role": "tool", "tool_call_id": "call_img_1",
                "content": [{"type": "text", "text": "IMG_OK"}, {"type": "image_url", "image_url": {"url": png}}],
            },
            {"role": "developer", "content": "<image_resize_notice>resized</image_resize_notice>"},
            {"role": "tool", "tool_call_id": "call_sh_2", "content": "SHELL_PARALLEL_OK"},
            {"role": "developer", "content": "<post_turn_notice/>"},
        ])
        payload = {"model": "DeepSeek-V4.1-Flash", "messages": msgs}
        out, compacted, _, _ = P._compact_solo_active_image_payload(payload, max_chars=20000)
        self.assertTrue(compacted)
        out_msgs = out["messages"]
        # 1. All leading system messages must be strictly contiguous at top; no mid-conversation system
        seen_non_sys = False
        first_non_sys_role = None
        for m in out_msgs:
            r = m["role"]
            if r != "system":
                seen_non_sys = True
                if first_non_sys_role is None:
                    first_non_sys_role = r
            else:
                self.assertFalse(seen_non_sys, f"unexpected mid-conversation system message: {m}")
        # 2. First non-system message MUST be the compacted root user (never assistant)
        self.assertEqual(first_non_sys_role, "user")
        root_msg = [m for m in out_msgs if m["role"] == "user"][0]
        self.assertLessEqual(P._solo_msg_text_chars(root_msg), 2200)
        self.assertIn("ROOT_PART_0_", json.dumps(root_msg))
        # 3. Historical multi-part tool messages are bounded at message level (<= ~2100 chars)
        hist_tools = [m for m in out_msgs[:-5] if m["role"] == "tool"]
        for tm in hist_tools:
            self.assertLessEqual(P._solo_msg_text_chars(tm), 2200)
        # 4. Both parallel active tool calls & image survive and pass _solo_messages
        solo_msgs = P._solo_messages(out)
        ser = json.dumps(solo_msgs, ensure_ascii=False)
        self.assertIn("IMG_OK", ser)
        self.assertIn("SHELL_PARALLEL_OK", ser)
        self.assertEqual(ser.count(png), 1)

    def test_invalidate_v5_session_evicts_ephemeral_by_tcid_and_stale_403_retries_max_400(self):
        """invalidate_v5_session must evict ephemeral sessions matched by trailing tool_call_id,
        and stale-continuation 403 recovery must still retry mode_type=2 -> standard on HTTP 400."""
        import io
        import urllib.error

        # 1. Ephemeral session (session_key=None) stored with pending_tool_calls
        ephem = V5.V5SessionState("ephem::u1::deepseek-v4.1-flash::c1", "c1")
        ephem.context_id = "ctx_ephem"
        ephem.pending_tool_calls = {"call_ephem_img": "mcp__view_image"}
        self.store.put(ephem)
        self.assertIsNotNone(self.store.find_by_tool_call_ids(["call_ephem_img"]))
        img_payload = {
            "model": "DeepSeek-V4.1-Flash",
            "messages": [
                {"role": "user", "content": "check"},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "call_ephem_img", "type": "function", "function": {"name": "view_image", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "call_ephem_img", "content": [{"type": "text", "text": "ok"}]},
            ],
        }
        V5.invalidate_v5_session(self.acc, "deepseek-v4.1-flash", session_key=None, payload=img_payload, store=self.store)
        self.assertIsNone(self.store.find_by_tool_call_ids(["call_ephem_img"]))

        # 2. Stale 403 5100013 -> fresh with mode_type=2 -> 400 -> retry same agent without mode_type=2 -> 200
        V5.clear_agent_type_cache()
        p1 = {"model": "DeepSeek-V4.1-Flash", "messages": [{"role": "user", "content": "hi"}]}
        b1, st1, f2o1, m1 = V5.build_v5_request(
            self.acc, p1, "deepseek-v4.1-flash", session_key="thr-403-400", store=self.store, use_max_mode=True,
        )
        list(V5.iter_v5_deltas(V5.V5StreamResponse(FakeStream([
            "event:context_config\n", 'data:{"context_id":"ctx_old"}\n',
            "event:history\n", 'data:{"history":{"history_id":"h1"}}\n',
            "event:output_text_delta\n", 'data:{"delta":"r1"}\n',
            "event:request_completion\n", 'data:{"status":"completed","finish_reason":"stop"}\n',
        ]), st1, f2o1, m1["turn_count"], store=self.store)))

        p2 = {
            "model": "DeepSeek-V4.1-Flash",
            "messages": [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "r1"},
                {"role": "user", "content": "next"},
            ],
        }
        seen = []

        def fake_403_then_400_max(req, timeout=180):
            body = json.loads(req.data.decode("utf-8"))
            if "context_id" in body:
                seen.append(("cont", None))
                raise urllib.error.HTTPError(
                    V5.V5_GENERATE_URL, 403, "Forbidden", {},
                    io.BytesIO(b'{"code":5100013,"message":"context scope does not match the request"}'),
                )
            ag = body["run_context"]["agent"]
            seen.append((ag.get("agent_type"), ag.get("mode_type")))
            if ag.get("mode_type") == 2:
                raise urllib.error.HTTPError(
                    V5.V5_GENERATE_URL, 400, "Bad Request", {},
                    io.BytesIO(b'{"code":4001,"message":"mode_type rejected"}'),
                )
            return FakeStream([
                "event:output_text_delta\n", 'data:{"delta":"recovered"}\n',
                "event:request_completion\n", 'data:{"status":"completed","finish_reason":"stop"}\n',
            ])

        with mock.patch("urllib.request.urlopen", side_effect=fake_403_then_400_max):
            resp = V5.open_v5_chat(
                self.acc, p2, "deepseek-v4.1-flash", session_key="thr-403-400",
                store=self.store, use_max_mode=True,
            )
            resp.close()
        self.assertEqual(seen, [("cont", None), ("solo_agent_lite", 2), ("solo_agent_lite", None)])

    def test_compact_image_skips_codex_boilerplate_preserves_followup_users_and_recent_context(self):
        """Regression for Codex image-turn amnesia:
        1) Large Codex system/developer prefix (~65k chars) must NOT starve middle history to 4k;
        2) # AGENTS.md / <environment_context> user boilerplate must NOT be mistaken for root goal;
        3) Both root goal AND latest follow-up user directives (even before '继续') must survive."""
        png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        msgs = [
            {"role": "system", "content": "CODEX_SYSTEM_" + ("S" * 65000)},
            {"role": "user", "content": "# AGENTS.md instructions for D:\\Codex\\demo\n\n<INSTRUCTIONS>\nrules...\n</INSTRUCTIONS>"},
            {"role": "user", "content": "<environment_context>\n<cwd>D:\\Codex\\demo</cwd>\n</environment_context>"},
            {"role": "user", "content": "ROOT_TASK: 生成3段60秒动画"},
        ]
        for i in range(40):
            cid = f"early_c_{i}"
            msgs.append({
                "role": "assistant", "content": None,
                "tool_calls": [{"id": cid, "type": "function", "function": {"name": "exec_command", "arguments": '{"cmd":"node render.mjs"}'}}],
            })
            msgs.append({"role": "tool", "tool_call_id": cid, "content": f"EARLY_OUT_{i}_" + ("a" * 3000)})
        msgs.append({"role": "user", "content": "STYLE_UPDATE: 不要抽象，需要写实或2d赛璐璐风格"})
        msgs.append({"role": "user", "content": "继续"})
        for i in range(25):
            cid = f"late_c_{i}"
            msgs.append({
                "role": "assistant", "content": None,
                "tool_calls": [{"id": cid, "type": "function", "function": {"name": "exec_command", "arguments": '{"cmd":"node check.mjs"}'}}],
            })
            msgs.append({"role": "tool", "tool_call_id": cid, "content": f"LATE_OUT_{i}_" + ("b" * 2500)})
        msgs.extend([
            {
                "role": "assistant", "content": None,
                "tool_calls": [{"id": "call_view_now", "type": "function", "function": {"name": "view_image", "arguments": '{"path":"sheet.jpg"}'}}],
            },
            {
                "role": "tool", "tool_call_id": "call_view_now",
                "content": [{"type": "text", "text": "ACTIVE_SHEET"}, {"type": "image_url", "image_url": {"url": png}}],
            },
        ])
        payload = {"model": "DeepSeek-V4.1-Flash", "messages": msgs}
        out, compacted, orig_c, new_c = P._compact_solo_active_image_payload(payload)
        self.assertTrue(compacted)
        self.assertLess(new_c, orig_c)
        solo_msgs = P._solo_messages(out)
        ser = json.dumps(solo_msgs, ensure_ascii=False)
        self.assertIn("ROOT_TASK: 生成3段60秒动画", ser)
        self.assertIn("STYLE_UPDATE: 不要抽象，需要写实或2d赛璐璐风格", ser)
        self.assertIn("LATE_OUT_24_", ser)
        self.assertIn("ACTIVE_SHEET", ser)
        self.assertEqual(ser.count(png), 1)
        # Must preserve substantial recent working context (not crushed to 1-2 msgs by 65k prefix)
        self.assertGreaterEqual(len(out["messages"]), 12)

    def test_v5_epoch_compaction_preserves_followup_user_directives_before_anchor(self):
        """When _format_history_epoch advances its anchor past intermediate follow-up user messages,
        both the root goal AND latest follow-up user directives before anchor must stay pinned."""
        turns = [
            {"role": "user", "content": "<environment_context>\n<cwd>D:\\Codex\\demo</cwd>\n</environment_context>"},
            {"role": "user", "content": "FIRST_TASK: 能写分镜吗"},
        ]
        for i in range(1, 7):
            turns.append({"role": "assistant", "content": f"early step {i} " + ("x" * 4000)})
            turns.append({"role": "tool", "tool_call_id": f"e{i}", "content": f"early out {i} " + ("y" * 4000)})
        turns.append({"role": "user", "content": "FOLLOWUP_STYLE: 不要抽象，需要写实或2d赛璐璐风格"})
        turns.append({"role": "user", "content": "继续"})
        for i in range(1, 7):
            turns.append({"role": "assistant", "content": f"late step {i} " + ("m" * 4000)})
            turns.append({"role": "tool", "tool_call_id": f"l{i}", "content": f"late out {i} " + ("n" * 4000)})
        out = V5._format_history_epoch(turns, cache_key="multi-user-pin", max_chars=24000, tool_cap=8000)
        self.assertTrue(out.startswith("User: FIRST_TASK: 能写分镜吗"))
        self.assertIn("FOLLOWUP_STYLE: 不要抽象，需要写实或2d赛璐璐风格", out)
        self.assertIn("late out 6", out)

    def test_solo_deltas_extracts_reasoning_tokens_on_v3_llm_utils_chat(self):
        """_solo_deltas must extract reasoning_tokens from v3/llm_utils_chat usage frames."""
        sse_flat = [
            'data:{"reasoning_content":"checking image"}\n',
            'data:{"response":"looks good","finish_reason":"stop"}\n',
            'data:{"prompt_tokens":42000,"completion_tokens":500,"total_tokens":42500,"reasoning_tokens":380}\n',
            'data:[DONE]\n',
        ]
        chunks = list(P._solo_deltas(FakeStream(sse_flat)))
        usages = [u for _, _, u in chunks if u is not None]
        self.assertEqual(len(usages), 1)
        self.assertEqual(usages[0].get("completion_tokens_details"), {"reasoning_tokens": 380})

        sse_nested = [
            'data:{"reasoning_content":"thinking"}\n',
            'data:{"response":"done","finish_reason":"stop"}\n',
            'data:{"prompt_tokens":1000,"completion_tokens":120,"total_tokens":1120,"completion_tokens_details":{"reasoning_tokens":95}}\n',
            'data:[DONE]\n',
        ]
        chunks2 = list(P._solo_deltas(FakeStream(sse_nested)))
        usages2 = [u for _, _, u in chunks2 if u is not None]
        self.assertEqual(len(usages2), 1)
        self.assertEqual(usages2[0].get("completion_tokens_details"), {"reasoning_tokens": 95})

    def test_v5_epoch_compaction_ignores_trivial_continue_nudges_and_keeps_prefix_stable(self):
        """Trivial continuation nudges ('继续', 'continue', 'ok') must not evict substantive
        follow-up user directives when _format_history_epoch pins prior user messages, and
        within the same epoch the compacted prefix must remain byte-for-byte stable."""
        turns = [
            {"role": "user", "content": "# AGENTS.md instructions for D:\\Codex\\demo\n" + ("R" * 4000)},
            {"role": "user", "content": "能写分镜吗"},
            {"role": "user", "content": "好的，先扩写，然后生成3段60秒动画"},
        ]
        for i in range(6):
            turns.append({"role": "assistant", "content": f"early {i} " + ("x" * 4000)})
            turns.append({"role": "tool", "tool_call_id": f"e{i}", "content": f"eout {i} " + ("y" * 4000)})
        turns.append({"role": "user", "content": "不要抽象，需要写实或2d赛璐璐风格"})
        turns.append({"role": "user", "content": "继续"})
        turns.append({"role": "user", "content": "继续"})
        for i in range(6):
            turns.append({"role": "assistant", "content": f"late {i} " + ("m" * 4000)})
            turns.append({"role": "tool", "tool_call_id": f"l{i}", "content": f"lout {i} " + ("n" * 4000)})

        out1 = V5._format_history_epoch(turns, cache_key="nudge-stable-test", max_chars=24000, tool_cap=8000)
        self.assertTrue(out1.startswith("User: 能写分镜吗"))
        self.assertIn("生成3段60秒动画", out1)
        self.assertIn("不要抽象，需要写实或2d赛璐璐风格", out1)
        # Appending another turn within the same epoch must keep out1 as an exact prefix
        turns2 = list(turns) + [{"role": "assistant", "content": "appended next step"}]
        out2 = V5._format_history_epoch(turns2, cache_key="nudge-stable-test", max_chars=24000, tool_cap=8000)
        self.assertTrue(out2.startswith(out1))

    def test_compact_image_ignores_trivial_continue_nudges_and_preserves_oversized_latest_tool_group(self):
        """1) Repeated '继续' nudges must not evict substantive follow-up user directives;
        2) An oversized parallel assistant(tool_calls)+tool* group right before view_image
        must be tightly compacted rather than wiped out completely."""
        png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        msgs = [
            {"role": "system", "content": "SYS_" + ("S" * 12000)},
            {"role": "user", "content": "能写分镜吗"},
            {"role": "user", "content": "TASK_DIRECTIVE: 生成3段60秒动画"},
            {"role": "user", "content": "STYLE_DIRECTIVE: 不要抽象，需要2d赛璐璐风格"},
            {"role": "user", "content": "继续"},
            {"role": "user", "content": "继续"},
        ]
        # Oversized parallel tool-call group right before view_image (8 * 4000 chars)
        tcs = [
            {"id": f"par_{k}", "type": "function", "function": {"name": "exec_command", "arguments": '{"cmd":"probe"}'}}
            for k in range(8)
        ]
        msgs.append({"role": "assistant", "content": None, "tool_calls": tcs})
        for k in range(8):
            msgs.append({"role": "tool", "tool_call_id": f"par_{k}", "content": f"PAR_OUT_{k}_" + ("z" * 4000)})
        msgs.extend([
            {
                "role": "assistant", "content": None,
                "tool_calls": [{"id": "call_view", "type": "function", "function": {"name": "view_image", "arguments": '{"path":"p1.jpg"}'}}],
            },
            {
                "role": "tool", "tool_call_id": "call_view",
                "content": [{"type": "text", "text": "ACTIVE_IMG"}, {"type": "image_url", "image_url": {"url": png}}],
            },
        ])
        out, compacted, orig_c, new_c = P._compact_solo_active_image_payload(
            {"model": "DeepSeek-V4.1-Flash", "messages": msgs}, max_chars=24000,
        )
        self.assertTrue(compacted)
        self.assertLessEqual(new_c, 24500)
        solo_msgs = P._solo_messages(out)
        ser = json.dumps(solo_msgs, ensure_ascii=False)
        self.assertIn("能写分镜吗", ser)
        self.assertIn("TASK_DIRECTIVE: 生成3段60秒动画", ser)
        self.assertIn("STYLE_DIRECTIVE: 不要抽象，需要2d赛璐璐风格", ser)
        self.assertIn("PAR_OUT_0_", ser)
        self.assertIn("PAR_OUT_7_", ser)
        self.assertIn("ACTIVE_IMG", ser)

    def test_v5_reasoning_only_without_length_raises_and_invalidates_state(self):
        """Reasoning-only v5 streams without finish_reason='length' must fail closed
        instead of copying reasoning text into content with finish_reason='stop'."""
        store = V5.V5SessionStore()
        state = V5.V5SessionState("k-v5-ro", "conv-v5-ro")
        state.context_id = "ctx-1"
        state.history_id_list = ["h0"]
        store.put(state)

        # 1. Codex incident repro: reasoning_delta + finish_reason="stop", no text/tools -> 502
        raw = FakeStream([
            "event: history\n",
            'data: {"history": {"history_id": "h-bad-1"}}\n',
            "event: reasoning_delta\n",
            'data: {"delta": "Let me proceed: check current AX state, close dialog."}\n',
            "event: request_completion\n",
            'data: {"finish_reason": "stop"}\n',
        ])
        resp = V5.V5StreamResponse(raw, state, {}, 1, store=store)
        deltas = []
        with self.assertRaises(P.UpstreamStatus) as ctx:
            for d, fr, u in V5.iter_v5_deltas(resp, upstream_error_cls=P.UpstreamStatus):
                deltas.append((d, fr, u))
        self.assertEqual(ctx.exception.status, 502)
        self.assertIn("returned empty content", ctx.exception.detail)
        self.assertIn("reasoning only", ctx.exception.detail)
        # Never copy reasoning text into content or emit finish_reason="stop"
        self.assertFalse(any(isinstance(d, dict) and d.get("content") for d, _, _ in deltas))
        self.assertFalse(any(fr == "stop" for _, fr, _ in deltas))
        self.assertIsNone(store.get("k-v5-ro"))

        # 2. Premature EOF after reasoning (no request_completion) -> 502
        raw_eof = FakeStream([
            "event: reasoning_delta\n",
            'data: {"delta": "Planning next tool call..."}\n',
        ])
        with self.assertRaises(P.UpstreamStatus) as ctx_eof:
            list(V5.iter_v5_deltas(raw_eof, upstream_error_cls=P.UpstreamStatus))
        self.assertEqual(ctx_eof.exception.status, 502)
        self.assertIn("reasoning only", ctx_eof.exception.detail)

        # 3. Reasoning + content_filter -> 400 (never leak reasoning as content)
        raw_cf = FakeStream([
            "event: reasoning_delta\n",
            'data: {"delta": "Internal monologue before filter."}\n',
            "event: request_completion\n",
            'data: {"finish_reason": "content_filter"}\n',
        ])
        with self.assertRaises(P.UpstreamStatus) as ctx_cf:
            list(V5.iter_v5_deltas(raw_cf, upstream_error_cls=P.UpstreamStatus))
        self.assertEqual(ctx_cf.exception.status, 400)

        # 4. Reasoning + whitespace-only output_text_delta + stop -> 502
        raw_ws = FakeStream([
            "event: reasoning_delta\n",
            'data: {"delta": "About to call shell..."}\n',
            "event: output_text_delta\n",
            'data: {"delta": "\\n  \\t"}\n',
            "event: request_completion\n",
            'data: {"finish_reason": "stop"}\n',
        ])
        with self.assertRaises(P.UpstreamStatus) as ctx_ws:
            list(V5.iter_v5_deltas(raw_ws, upstream_error_cls=P.UpstreamStatus))
        self.assertEqual(ctx_ws.exception.status, 502)

        # 5. Reasoning + finish_reason="length" -> graceful length notice (NOT reasoning text)
        raw_len = FakeStream([
            "event: reasoning_delta\n",
            'data: {"delta": "SECRET_INTERNAL_MONOLOGUE"}\n',
            "event: request_completion\n",
            'data: {"finish_reason": "length"}\n',
        ])
        out_len = list(V5.iter_v5_deltas(raw_len, upstream_error_cls=P.UpstreamStatus))
        contents = [d.get("content", "") for d, _, _ in out_len if isinstance(d, dict) and d.get("content")]
        reasons = [fr for _, fr, _ in out_len if fr]
        self.assertTrue(contents)
        self.assertNotIn("SECRET_INTERNAL_MONOLOGUE", "".join(contents))
        self.assertEqual(reasons[-1], "length")

    def test_v3_agent_reasoning_only_without_length_raises_and_invalidates_state(self):
        """v3/create_agent_task reasoning-only without length must fail closed and invalidate state."""
        store = V5.V5SessionStore()
        state = V5.V5SessionState("k-v3-ro", "conv-v3-ro")
        state.history_id_list = ["h0"]
        store.put(state)

        raw = FakeStream([
            "event: history\n",
            'data: {"history_data": {"history_id": "h-v3-bad"}}\n',
            "event: thought\n",
            'data: {"reasoning_content": "Let me check AX state now.", "thought": ""}\n',
            "event: turn_completion\n",
            'data: {"finish_reason": "stop"}\n',
        ])
        resp = V5.V3AgentStreamResponse(raw, state, {}, 1, store=store)
        deltas = []
        with self.assertRaises(P.UpstreamStatus) as ctx:
            for d, fr, u in V5.iter_v3_agent_deltas(resp, upstream_error_cls=P.UpstreamStatus):
                deltas.append((d, fr, u))
        self.assertEqual(ctx.exception.status, 502)
        self.assertIn("returned empty content", ctx.exception.detail)
        self.assertIn("reasoning only", ctx.exception.detail)
        self.assertFalse(any(isinstance(d, dict) and d.get("content") for d, _, _ in deltas))
        self.assertIsNone(store.get("k-v3-ro"))

        # content_filter -> 400
        raw_cf = FakeStream([
            "event: thought\n",
            'data: {"reasoning_content": "thinking", "thought": ""}\n',
            "event: turn_completion\n",
            'data: {"finish_reason": "content_filter"}\n',
        ])
        with self.assertRaises(P.UpstreamStatus) as ctx_cf:
            list(V5.iter_v3_agent_deltas(raw_cf, upstream_error_cls=P.UpstreamStatus))
        self.assertEqual(ctx_cf.exception.status, 400)

        # length -> graceful notice without leaking reasoning text
        raw_len = FakeStream([
            "event: thought\n",
            'data: {"reasoning_content": "PRIVATE_V3_THOUGHT", "thought": ""}\n',
            "event: turn_completion\n",
            'data: {"finish_reason": "length"}\n',
        ])
        out_len = list(V5.iter_v3_agent_deltas(raw_len, upstream_error_cls=P.UpstreamStatus))
        contents = [d.get("content", "") for d, _, _ in out_len if isinstance(d, dict) and d.get("content")]
        reasons = [fr for _, fr, _ in out_len if fr]
        self.assertTrue(contents)
        self.assertNotIn("PRIVATE_V3_THOUGHT", "".join(contents))
        self.assertEqual(reasons[-1], "length")

    def test_solo_and_raw_chat_reasoning_only_fail_closed(self):
        """_solo_deltas and llm_raw_chat (iter_inner_sse) must fail closed on reasoning-only stop/EOF."""
        # 1. _solo_deltas: reasoning + stop -> 502 (never copy reasoning into content)
        solo_stop = FakeStream([
            'data:{"reasoning_content":"Let me inspect the window first."}\n',
            'data:{"finish_reason":"stop"}\n',
            "data:[DONE]\n",
        ])
        deltas = []
        with self.assertRaises(P.UpstreamStatus) as ctx:
            for d, fr, u in P._solo_deltas(solo_stop):
                deltas.append((d, fr, u))
        self.assertEqual(ctx.exception.status, 502)
        self.assertIn("returned empty content", ctx.exception.detail)
        self.assertIn("reasoning only", ctx.exception.detail)
        self.assertFalse(any(isinstance(d, dict) and d.get("content") for d, _, _ in deltas))

        # 2. _solo_deltas: reasoning + content_filter -> 400
        solo_cf = FakeStream([
            'data:{"reasoning_content":"thinking..."}\n',
            'data:{"finish_reason":"content_filter"}\n',
            "data:[DONE]\n",
        ])
        with self.assertRaises(P.UpstreamStatus) as ctx_cf:
            list(P._solo_deltas(solo_cf))
        self.assertEqual(ctx_cf.exception.status, 400)

        # 3. llm_raw_chat (iter_inner_sse): reasoning + done(stop) -> 502
        raw_stop = FakeStream([
            "event: output\n",
            'data: {"reasoning_content": "Let me run a tool next."}\n',
            "\n",
            "event: done\n",
            'data: {"finish_reason": "stop"}\n',
            "\n",
        ])
        with self.assertRaises(P.UpstreamStatus) as ctx_raw:
            list(P.iter_inner_sse(raw_stop, holder={"requested_model": "deepseek-r1"}))
        self.assertEqual(ctx_raw.exception.status, 502)
        self.assertIn("returned empty content", ctx_raw.exception.detail)
        self.assertIn("reasoning only", ctx_raw.exception.detail)

        # 4. llm_raw_chat (iter_inner_sse): reasoning + premature EOF (no done) -> 502
        raw_eof = FakeStream([
            "event: output\n",
            'data: {"reasoning_content": "Thinking before drop..."}\n',
            "\n",
        ])
        with self.assertRaises(P.UpstreamStatus) as ctx_raw_eof:
            list(P.iter_inner_sse(raw_eof, holder={"requested_model": "deepseek-r1"}))
        self.assertEqual(ctx_raw_eof.exception.status, 502)

    def test_responses_stream_reasoning_only_fails_closed_without_cooling_account(self):
        """stream_responses_events must never emit response.completed for reasoning-only stop,
        and the resulting error must not cool the account."""
        inner = [
            b'data: {"choices":[{"index":0,"delta":{"reasoning_content":"Let me check state."},"finish_reason":null}]}\n\n',
            b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n',
        ]
        holder = {}
        emitted = []
        with self.assertRaises(P.UpstreamStatus) as ctx:
            for frame in P.stream_responses_events(inner, "DeepSeek-V4.1-Flash", holder):
                emitted.append(frame.decode("utf-8", "replace"))
        self.assertEqual(ctx.exception.status, 502)
        self.assertIn("returned empty content", ctx.exception.detail)
        self.assertIn("reasoning only", ctx.exception.detail)
        self.assertFalse(any("response.completed" in f for f in emitted))

        # Friendly message & zero account cooldown
        msg, etype = P.friendly_upstream_error(502, ctx.exception.detail)
        self.assertEqual(etype, "upstream_empty_response")
        self.assertIn("思考过程", msg)
        self.assertIn("未被冷却", msg)
        self.assertTrue(P._is_empty_content_error(ctx.exception))

        # End-to-end: v5 reasoning-only -> iter_inner_sse -> stream_responses_events -> UpstreamStatus(502)
        raw_v5 = FakeStream([
            "event: reasoning_delta\n",
            'data: {"delta": "Let me proceed: check current AX state, close dialog."}\n',
            "event: request_completion\n",
            'data: {"finish_reason": "stop"}\n',
        ])
        v5_resp = V5.V5StreamResponse(raw_v5, None, {}, 1)
        holder2 = {"solo_model": "deepseek-v4.1-flash", "requested_model": "DeepSeek-V4.1-Flash"}
        frames2 = []
        with self.assertRaises(P.UpstreamStatus) as ctx2:
            for fr in P.stream_responses_events(P.iter_inner_sse(v5_resp, holder=holder2), "DeepSeek-V4.1-Flash", holder2):
                frames2.append(fr.decode("utf-8", "replace"))
        self.assertEqual(ctx2.exception.status, 502)
        self.assertIn("reasoning only", ctx2.exception.detail)
        joined2 = "".join(frames2)
        self.assertIn("response.reasoning_summary_text.delta", joined2)
        self.assertNotIn("response.output_text.delta", joined2)
        self.assertNotIn("response.completed", joined2)

        # End-to-end: aggregate_stream with reasoning + real truncated leaked tool echo dropped -> 502
        truncated_echo = P.LEAK_MARKER + '\n[{"id":"c1","type":"function","function":{"name":"exec_command","arguments":"{\\"cmd\\":'
        leak_stream = FakeStream([
            "event: output\n",
            'data: {"reasoning_content": "I will run shell next."}\n',
            "\n",
            "event: output\n",
            "data: " + json.dumps({"response": truncated_echo}, ensure_ascii=False) + "\n",
            "\n",
            "event: done\n",
            'data: {"finish_reason": "stop"}\n',
            "\n",
        ])
        with self.assertRaises(P.UpstreamStatus) as ctx3:
            P.aggregate_stream(
                leak_stream,
                "deepseek-r1",
                holder={"requested_model": "deepseek-r1"},
                allowed_names={"exec_command"},
            )
        self.assertEqual(ctx3.exception.status, 502)
        self.assertIn("reasoning only", ctx3.exception.detail)

    def test_trae_solo_chat_propagates_reasoning_only_empty_content_to_handler(self):
        """Non-streaming trae_solo_chat -> _handle_agent_solo must return HTTP 502
        upstream_empty_response with friendly diagnostics on reasoning-only empty content."""
        payload = {"model": "deepseek-v4.1-flash", "stream": False,
                   "messages": [{"role": "user", "content": "hi"}]}

        class _DummyResp:
            def close(self):
                pass

        err = P.UpstreamStatus(502, "v5/generate returned empty content (reasoning only; events: reasoning_delta,request_completion; finish=stop)")
        h = P.Handler.__new__(P.Handler)
        h.path = "/v1/chat/completions"
        h.headers = {}
        h.key_info = None
        h.client_address = ("127.0.0.1", 0)
        captured = []
        h._error = lambda status, msg, etype="invalid_request_error": captured.append((status, msg, etype))
        h._model_precheck = lambda *a, **kw: None
        h._effective_realm = lambda m: "cn"
        h._key_id_for_usage = lambda: None
        fake_pool = mock.MagicMock()
        fake_pool.pick.return_value = self.acc
        with mock.patch.object(P, "POOL", fake_pool), \
             mock.patch.object(P, "_open_solo_upstream", return_value=_DummyResp()), \
             mock.patch.object(P, "_solo_deltas", side_effect=err), \
             mock.patch.object(P, "record_error"):
            h._handle_agent_solo(dict(payload))
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][0], 502)
        self.assertEqual(captured[0][2], "upstream_empty_response")
        self.assertIn("思考过程", captured[0][1])

    def test_recover_leaked_tool_calls_reasoning_only_after_dropped_echo_fails_closed(self):
        """Chat Completions and Anthropic streaming must fail closed when recover_leaked_tool_calls
        drops a truncated leaked echo leaving only reasoning_content, or whitespace-only content."""
        import trae_anthropic as TA

        # 1. Reasoning + real truncated leaked tool-call echo dropped -> 502, no finish_reason="stop"
        truncated_echo = P.LEAK_MARKER + '\n[{"id":"c1","type":"function","function":{"name":"exec_command","arguments":"{\\"cmd\\":'
        frames_echo = [
            ("data: " + json.dumps({"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "deepseek-r1",
                                    "choices": [{"index": 0, "delta": {"reasoning_content": "Let me run exec_command next."}, "finish_reason": None}]},
                                   ensure_ascii=False) + "\n\n").encode("utf-8"),
            ("data: " + json.dumps({"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "deepseek-r1",
                                    "choices": [{"index": 0, "delta": {"content": truncated_echo}, "finish_reason": None}]},
                                   ensure_ascii=False) + "\n\n").encode("utf-8"),
            b'data: {"id":"c1","object":"chat.completion.chunk","created":1,"model":"deepseek-r1","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n',
        ]
        emitted = []
        with self.assertRaises(P.UpstreamStatus) as ctx:
            for fr in P.recover_leaked_tool_calls(frames_echo, allowed_names={"exec_command"}):
                emitted.append(fr.decode("utf-8", "replace"))
        self.assertEqual(ctx.exception.status, 502)
        self.assertIn("returned empty content", ctx.exception.detail)
        self.assertIn("reasoning only", ctx.exception.detail)
        self.assertFalse(any('"finish_reason": "stop"' in f or '"finish_reason":"stop"' in f for f in emitted))

        # 2. Anthropic streaming pipeline: recover_leaked_tool_calls -> stream_anthropic_events
        anth_frames = []
        with self.assertRaises(P.UpstreamStatus) as ctx_anth:
            for fr in TA.stream_anthropic_events(
                P.recover_leaked_tool_calls(frames_echo, allowed_names={"exec_command"}),
                model="deepseek-r1",
                holder={},
            ):
                anth_frames.append(fr.decode("utf-8", "replace"))
        self.assertEqual(ctx_anth.exception.status, 502)
        joined_anth = "".join(anth_frames)
        self.assertNotIn("message_delta", joined_anth)
        self.assertNotIn("message_stop", joined_anth)

        # 3. Reasoning + whitespace-only content on the same frame as finish_reason="stop" -> 502
        frames_ws = [
            b'data: {"id":"c2","object":"chat.completion.chunk","created":1,"model":"deepseek-r1","choices":[{"index":0,"delta":{"reasoning_content":"Planning tool call..."},"finish_reason":null}]}\n\n',
            b'data: {"id":"c2","object":"chat.completion.chunk","created":1,"model":"deepseek-r1","choices":[{"index":0,"delta":{"content":" \\n\\t "},"finish_reason":"stop"}]}\n\n',
        ]
        emitted_ws = []
        with self.assertRaises(P.UpstreamStatus) as ctx_ws:
            for fr in P.recover_leaked_tool_calls(frames_ws, allowed_names={"exec_command"}):
                emitted_ws.append(fr.decode("utf-8", "replace"))
        self.assertEqual(ctx_ws.exception.status, 502)
        self.assertFalse(any('"finish_reason": "stop"' in f or '"finish_reason":"stop"' in f for f in emitted_ws))

        # 4. Anthropic stop_reason maps "max_tokens" -> "max_tokens" (not "end_turn")
        self.assertEqual(TA._stop_reason("max_tokens"), "max_tokens")
        self.assertEqual(TA._stop_reason("length"), "max_tokens")

    def test_handle_responses_http_stream_reasoning_only_emits_response_failed_monotonic_seq(self):
        """HTTP _handle_responses streaming on v5 reasoning-only stop must emit response.failed
        with strictly monotonic sequence_number, never reopen after reasoning, and never cool account."""
        raw_v5 = FakeStream([
            "event: reasoning_delta\n",
            'data: {"delta": "Let me proceed: check current AX state, close dialog."}\n',
            "event: request_completion\n",
            'data: {"finish_reason": "stop"}\n',
        ])
        v5_resp = V5.V5StreamResponse(raw_v5, None, {}, 1)
        self.acc.cooldown_until = 0
        open_calls = []

        def fake_open(req, **kw):
            open_calls.append(1)
            return P.SlottedResponse(v5_resp, self.acc), self.acc, {}

        h = P.Handler.__new__(P.Handler)
        h.path = "/v1/responses"
        h.headers = {}
        h.key_info = None
        h.key_entry = None
        h.client_address = ("127.0.0.1", 0)
        written = []
        ended = []
        h._sse_begin = lambda: None
        h._sse_write = lambda b: written.append(b.decode("utf-8", "replace") if isinstance(b, bytes) else str(b))
        h._sse_end = lambda: ended.append(True)
        h._effective_realm = lambda m: "cn"
        h._prepare_degrade = lambda m, r: None
        h._model_precheck = lambda *a, **kw: None
        h._session_scope = lambda: "test"
        h._scoped_session_key = lambda k: k
        h._key_id_for_usage = lambda: None
        h._cdp_bridge_available = lambda: False

        payload = {
            "model": "DeepSeek-V4.1-Flash",
            "stream": True,
            "input": [{"role": "user", "content": "proceed"}],
        }
        with mock.patch.object(P, "open_upstream", side_effect=fake_open), \
             mock.patch.object(P, "record_error"):
            h._handle_responses(payload)

        self.assertEqual(len(open_calls), 1, "must not reopen upstream after reasoning was already emitted")
        self.assertTrue(ended, "SSE stream must be properly terminated")
        self.assertEqual(getattr(self.acc, "cooldown_until", 0), 0, "account must not be cooled")

        joined = "".join(written)
        self.assertIn("event: response.reasoning_summary_text.delta", joined)
        self.assertIn("event: response.failed", joined)
        self.assertNotIn("event: response.completed", joined)
        self.assertNotIn("event: response.output_text.delta", joined)

        # Verify strictly monotonic sequence_number across all emitted events
        seqs = []
        for chunk in written:
            for line in chunk.splitlines():
                if line.startswith("data:"):
                    obj = json.loads(line[5:].strip())
                    if "sequence_number" in obj:
                        seqs.append(obj["sequence_number"])
        self.assertTrue(len(seqs) >= 4, seqs)
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(len(seqs), len(set(seqs)), f"duplicate sequence_number in {seqs}")

    def test_v3_agent_unwraps_run_mcp_envelope_instead_of_treating_as_internal(self):
        """v3/create_agent_task wraps MCP calls in run_mcp for deepseek-v4.1-flash-1214 / qwen3.8-flash;
        iter_v3_agent_deltas must unwrap them into the declared Codex tool instead of dropping them."""
        sse_lines = [
            "event:tool_call\n",
            'data:{"toolcall_id":"call_rm1","tool_name":"run_mcp","arguments":"{}"}\n',
            "event:tool_call\n",
            'data:{"toolcall_id":"call_rm1","tool_name":"run_mcp","arguments":"{\\"args\\":{\\"cmd\\":\\"echo hi\\"},\\"server_name\\":\\"codex\\",\\"tool_name\\":\\"exec_command\\"}"}\n',
            "event:turn_completion\n",
            'data:{"finish_reason":"tool_calls"}\n',
        ]
        st = V5.V5SessionState("k_rm1", "conv_rm1")
        st.history_id_list = ["hid_1"]
        resp = V5.V3AgentStreamResponse(
            FakeStream(sse_lines), st,
            {"mcp_codex_exec_command": "exec_command", "exec_command": "exec_command"},
            turn_count=1, store=self.store, account=self.acc, request_body={"conversation_id": "conv_rm1"},
        )
        with mock.patch.object(V5, "_open_v3_agent_internal_continuation",
                               side_effect=AssertionError("run_mcp must not be treated as internal tool")):
            deltas = list(V5.iter_v3_agent_deltas(resp))
        tcs = [d["tool_calls"] for d, _, _ in deltas if isinstance(d, dict) and d.get("tool_calls")]
        self.assertEqual(len(tcs), 1)
        tc = tcs[0][0]
        self.assertEqual(tc["id"], "call_rm1")
        self.assertEqual(tc["function"]["name"], "exec_command")
        self.assertEqual(json.loads(tc["function"]["arguments"]), {"cmd": "echo hi"})

    def test_v5_and_v3_unwrap_run_mcp_edge_cases(self):
        """run_mcp unwrapping handles prefixed names, string args, literal declared run_mcp, and foreign servers."""
        f2o = {"mcp_codex_exec_command": "exec_command", "exec_command": "exec_command"}
        # Prefixed inner tool_name and JSON-string inner args
        self.assertEqual(
            V5._unwrap_run_mcp_tool_call(
                "run_mcp",
                json.dumps({"server_name": "codex", "tool_name": "mcp_codex_exec_command", "arguments": '{"cmd":"ls"}'}),
                f2o,
            ),
            ("exec_command", '{"cmd": "ls"}'),
        )
        # Missing inner args defaults to '{}'
        self.assertEqual(
            V5._unwrap_run_mcp_tool_call(
                "run_mcp",
                json.dumps({"server_name": "codex", "tool_name": "exec_command"}),
                f2o,
            ),
            ("exec_command", "{}"),
        )
        # Foreign server / undeclared inner tool must NOT unwrap
        self.assertIsNone(
            V5._unwrap_run_mcp_tool_call(
                "run_mcp",
                json.dumps({"server_name": "other", "tool_name": "unknown_tool", "args": {}}),
                f2o,
            )
        )
        # When caller literally declared a tool named run_mcp, leave it untouched
        self.assertIsNone(
            V5._unwrap_run_mcp_tool_call(
                "run_mcp",
                json.dumps({"server_name": "codex", "tool_name": "exec_command", "args": {"cmd": "ls"}}),
                {"mcp_codex_run_mcp": "run_mcp", "run_mcp": "run_mcp"},
            )
        )

    def test_v5_toolsearch_only_metadata_fails_fast_without_leaking_or_internal_hops(self):
        """When v5/generate reports allowed_tool_names=['ToolSearch'] and emits ToolSearch,
        fail fast with 502 instead of burning internal hops or leaking ToolSearch to Codex."""
        sse_lines = [
            "event:context_config\n",
            'data:{"context_id":"ctx_ts"}\n',
            "event:metadata\n",
            'data:{"model":"deepseek-v4.1-flash-1214__max","allowed_tool_names":["ToolSearch"],"allowed_deferred_tool_names":[]}\n',
            "event:history\n",
            'data:{"history":{"history_id":"hid_ts1"}}\n',
            "event:tool_call_delta\n",
            'data:{"index":0,"tool_call_id":"call_ts1","tool_name":"ToolSearch","arguments_delta":"{\\"tool_names\\":[\\"mcp_codex_exec\\"]}","execution_target":"cloud"}\n',
            "event:tool_call_delta\n",
            'data:{"index":0,"tool_call_id":"call_ts1","tool_name":"ToolSearch","arguments_delta":"{\\"tool_names\\":[\\"_command\\"]}","execution_target":"cloud"}\n',
            "event:request_completion\n",
            'data:{"status":"completed","finish_reason":"tool_calls"}\n',
        ]
        st = V5.V5SessionState("k_ts", "conv_ts")
        st.context_id = "ctx_ts"
        st.history_id_list = ["hid_ts1"]
        self.store.put(st)
        resp = V5.V5StreamResponse(
            FakeStream(sse_lines), st,
            {"mcp_codex_exec_command": "exec_command", "exec_command": "exec_command"},
            turn_count=1, store=self.store, account=self.acc,
        )
        with mock.patch.object(V5, "_open_v5_internal_continuation",
                               side_effect=AssertionError("must not waste internal hops on ToolSearch-only runtime")):
            with self.assertRaises(P.UpstreamStatus) as ctx:
                list(V5.iter_v5_deltas(resp, upstream_error_cls=P.UpstreamStatus))
        code, detail = P.trae_exc_code_detail(ctx.exception)
        self.assertEqual(code, 502)
        self.assertIn("ToolSearch", detail)
        self.assertIsNone(self.store.get("k_ts"))

    def test_v5_toolsearch_exhausted_hops_never_leaks_to_client(self):
        """Even without metadata, exhausting internal hops on ToolSearch must fail closed with 502."""
        sse_lines = [
            "event:tool_call_delta\n",
            'data:{"index":0,"tool_call_id":"call_ts2","tool_name":"ToolSearch","arguments_delta":"{\\"tool_names\\":[\\"mcp_codex_exec_command\\"]}"}\n',
            "event:request_completion\n",
            'data:{"status":"completed","finish_reason":"tool_calls"}\n',
        ]
        resp = V5.V5StreamResponse(
            FakeStream(sse_lines), None,
            {"mcp_codex_exec_command": "exec_command", "exec_command": "exec_command"},
            turn_count=1, store=self.store, account=self.acc,
        )
        resp._internal_hops = 2
        with self.assertRaises(P.UpstreamStatus) as ctx:
            list(V5.iter_v5_deltas(resp, upstream_error_cls=P.UpstreamStatus))
        code, detail = P.trae_exc_code_detail(ctx.exception)
        self.assertEqual(code, 502)
        self.assertIn("ToolSearch", detail)

    def test_solo_agent_only_with_tools_routes_directly_to_v3_create_agent_task(self):
        """Remote-only CN models with tools route directly to v3/create_agent_task to avoid v5 ToolSearch sandbox."""
        V5.reset_v5_cooldown()
        fake_v3a = V5.V3AgentStreamResponse(FakeStream([]), None, {}, 1, store=self.store)
        payload_with_tools = {
            "model": "DeepSeek-V4.1-Flash-1214",
            "messages": [{"role": "user", "content": "check project"}],
            "tools": [{"type": "function", "function": {"name": "exec_command", "parameters": {"type": "object", "properties": {}}}}],
        }
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_STRICT": "0"}), \
             mock.patch.object(P, "SOLO_AGENT_ONLY", set(P.SOLO_AGENT_ONLY) | {"deepseek-v4.1-flash-1214"}), \
             mock.patch.object(V5, "open_v5_chat") as m_v5, \
             mock.patch.object(V5, "open_v3_agent_chat", return_value=fake_v3a) as m_v3a:
            res = P._open_solo_upstream(self.acc, payload_with_tools, "deepseek-v4.1-flash-1214")
        self.assertIs(res, fake_v3a)
        self.assertEqual(m_v5.call_count, 0)
        self.assertEqual(m_v3a.call_count, 1)
        V5.reset_v5_cooldown()

    def test_v3_and_v5_sse_error_979_space_sensitive_content_400_zero_retry_zero_cooldown(self):
        """Trae CN v3/v5 SSE error 979 and space-separated 'input sensitive content' must map to
        HTTP 400 content_policy_rejected with 0 retries and 0 account cooldown (with or without status_mapper)."""
        import tempfile
        import trae_accounts as A

        class _LinesResp:
            def __init__(self, lines):
                self._lines = [l.encode("utf-8") for l in lines]
            def __iter__(self):
                return iter(self._lines)

        payloads = [
            '{"code": 979, "message": "input sensitive content"}',
            '{"code": 979, "message": "output sensitive content"}',
            '{"code": 979, "message": "sensitive content"}',
            '{"code": 979, "message": "blocked"}',
            '{"code": 979, "message": ""}',
            '{"code": 5000, "error": "input sensitive content", "message": "Request blocked"}',
            '{"error": {"code": "979", "message": "内容安全拦截"}}',
            '{"code": 0, "error": {"code": 979, "message": "blocked"}}',
            '{"code": "0", "error": {"code": "979", "message": "blocked"}}',
            '{"code": 5000, "error": {"code": 979, "message": "blocked"}}',
        ]
        for body in payloads:
            err_lines = ["event: error", "data: " + body]
            for parser in (V5.iter_v3_agent_deltas, V5.iter_v5_deltas):
                for mapper in (P.trae_error_status, None):
                    label = (parser.__name__, mapper.__name__ if mapper else "None", body)
                    with self.assertRaises(P.UpstreamStatus) as ctx:
                        list(parser(
                            _LinesResp(err_lines),
                            terminal_checker=P._terminal_provider_from_payload,
                            status_mapper=mapper,
                            upstream_error_cls=P.UpstreamStatus,
                        ))
                    exc = ctx.exception
                    self.assertEqual(exc.status, 400, label)
                    self.assertTrue(P._is_content_policy_error(exc.detail), (label, exc.detail))
                    self.assertFalse(P.should_retry_envelope(exc, False, 0), label)
                    _, etype = P.friendly_upstream_error(exc.status, exc.detail)
                    self.assertEqual(etype, "content_policy_rejected", label)
                    with tempfile.TemporaryDirectory() as td:
                        acc = A.Account({"uid": "u-979", "token": "t", "realm": "cn"},
                                        path=os.path.join(td, "u-979.json"), directory=td)
                        with mock.patch.object(P, "_realm_ready_total", return_value=2):
                            P._handle_envelope_account_cooldown(acc, exc, model="DeepSeek-V4.1-Flash-1214")
                        self.assertTrue(acc.ready(model="DeepSeek-V4.1-Flash-1214"), label)

    def test_content_policy_error_does_not_false_positive_on_979_substring(self):
        """Bare '979' inside arbitrary error text (latency/port/id) must NOT trigger content-policy rejection."""
        benign_texts = [
            "upstream timeout after 979ms",
            "request_id=19790 failed",
            "port 9791 closed",
            "v3 agent error 9790: temporary glitch",
        ]
        for text in benign_texts:
            self.assertFalse(V5.is_content_policy_error(text), text)
            self.assertFalse(P._is_content_policy_error(text), text)
        self.assertTrue(V5.is_content_policy_code(979))
        self.assertTrue(V5.is_content_policy_code("979"))
        for bad_code in (True, False, None, "", 9790, 1979, "abc979", "979ms"):
            self.assertFalse(V5.is_content_policy_code(bad_code), bad_code)

    def test_trae_error_status_979_and_solo_deltas_content_policy(self):
        """trae_error_status, _is_transient_upstream, trae_exc_code_detail, and _solo_deltas
        must treat code 979 and space-separated sensitive content as HTTP 400 content_policy_rejected."""
        import trae_client as TC

        for code, msg, err in (
            (979, "", ""),
            (979, "input sensitive content", ""),
            ("979", "blocked", ""),
            (None, "", {"code": 979, "message": "blocked"}),
            (0, "blocked", {"code": 979, "message": "blocked"}),
            ("0", "blocked", {"code": "979", "message": "blocked"}),
            (5000, "blocked", {"code": 979, "message": "blocked"}),
            (5000, "output sensitive content", ""),
        ):
            st, detail, kind = P.trae_error_status(code, msg, err)
            self.assertEqual(st, 400, (code, msg, err, detail))
            self.assertEqual(kind, "content_policy_rejected", (code, msg, err, detail))
            self.assertTrue(P._is_content_policy_error(detail), detail)

        self.assertFalse(P._is_transient_upstream(502, "v3 agent error 979: input sensitive content"))
        st_exc, d_exc = P.trae_exc_code_detail(TC.UpstreamError(979, "blocked"))
        self.assertEqual(st_exc, 400)
        self.assertTrue(P._is_content_policy_error(d_exc), d_exc)
        st_str, d_str = P.trae_exc_code_detail(TC.UpstreamError("979", "blocked"))
        self.assertEqual(st_str, 400, d_str)
        self.assertTrue(P._is_content_policy_error(d_str), d_str)
        nested_err = TC.UpstreamError(0, "blocked")
        nested_err.payload = {"error": {"code": 979, "message": "blocked"}}
        st_nest, d_nest = P.trae_exc_code_detail(nested_err)
        self.assertEqual(st_nest, 400, d_nest)
        self.assertTrue(P._is_content_policy_error(d_nest), d_nest)
        bool_err = TC.UpstreamError(True, "blocked")
        st_bool, _ = P.trae_exc_code_detail(bool_err)
        self.assertNotEqual(st_bool, 401)

        for solo_line in (
            b'data: {"code": 979, "message": "blocked"}\n\n',
            b'data: {"code": 0, "error": {"code": 979, "message": "blocked"}}\n\n',
            b'data: {"code": 5000, "error": {"code": 979, "message": "blocked"}}\n\n',
        ):
            with self.assertRaises(P.UpstreamStatus) as ctx:
                list(P._solo_deltas([solo_line]))
            self.assertEqual(ctx.exception.status, 400, solo_line)
            self.assertTrue(P._is_content_policy_error(ctx.exception.detail), (solo_line, ctx.exception.detail))

    def test_v3_and_v5_http_400_space_sensitive_content_zero_retry_no_fallback(self):
        """HTTP 400 with space-separated 'input sensitive content' must fail fast with 0 retries
        and no fallback on both v5/generate and v3/create_agent_task."""
        import io
        import urllib.error

        payload = {
            "model": "deepseek-v4.1-flash",
            "messages": [{"role": "user", "content": "sensitive prompt"}],
        }
        calls_v5 = []

        def fake_v5(req, timeout=None):
            calls_v5.append(req.full_url)
            raise urllib.error.HTTPError(
                V5.V5_GENERATE_URL, 400, "Bad Request", {},
                io.BytesIO(b'{"code":979,"message":"input sensitive content"}'),
            )

        V5.reset_v5_cooldown()
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_STRICT": "0"}), \
             mock.patch.object(P.urllib.request, "urlopen", side_effect=fake_v5) as m_open, \
             mock.patch.object(P, "_ORIG_URLOPEN", m_open), \
             mock.patch.object(V5, "open_v3_agent_chat", side_effect=AssertionError("must not fall back to v3-agent")), \
             mock.patch.object(P, "_open_solo_chat_fallback", side_effect=AssertionError("must not fall back to llm_utils_chat")):
            with self.assertRaises(P.UpstreamStatus) as ctx_v5:
                P._open_solo_upstream(self.acc, payload, "deepseek-v4.1-flash")
        self.assertEqual(ctx_v5.exception.status, 400)
        self.assertTrue(P._is_content_policy_error(ctx_v5.exception.detail), ctx_v5.exception.detail)
        self.assertEqual(calls_v5, [V5.V5_GENERATE_URL])

        calls_v3 = []

        def fake_v3(req, timeout=None):
            calls_v3.append(req.full_url)
            raise urllib.error.HTTPError(
                V5.V3_AGENT_CREATE_URL, 400, "Bad Request", {},
                io.BytesIO(b'{"code":979,"message":"input sensitive content"}'),
            )

        V5.mark_v5_5xx(60)
        try:
            with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_STRICT": "0"}), \
                 mock.patch.object(P, "catalog_meta_for", return_value={"max_mode": True}), \
                 mock.patch.object(P.urllib.request, "urlopen", side_effect=fake_v3) as m_open, \
                 mock.patch.object(P, "_ORIG_URLOPEN", m_open), \
                 mock.patch.object(P, "_open_solo_chat_fallback", side_effect=AssertionError("must not fall back to llm_utils_chat")):
                with self.assertRaises(P.UpstreamStatus) as ctx_v3:
                    P._open_solo_upstream(self.acc, payload, "deepseek-v4.1-flash")
        finally:
            V5.reset_v5_cooldown()
        self.assertEqual(ctx_v3.exception.status, 400)
        self.assertTrue(P._is_content_policy_error(ctx_v3.exception.detail), ctx_v3.exception.detail)
        self.assertEqual(calls_v3, [V5.V3_AGENT_CREATE_URL])

    def test_http_979_without_sensitive_text_zero_retry_no_fallback(self):
        """HTTP error bodies carrying exact JSON code 979 without 'sensitive content' text
        must still fail fast as HTTP 400 content_policy_rejected with 0 retries and 0 fallback."""
        import io
        import urllib.error

        payload = {
            "model": "deepseek-v4.1-flash",
            "messages": [{"role": "user", "content": "trigger 979"}],
        }
        # Benign 9790/979ms must NOT trigger content-policy detection.
        self.assertFalse(V5.is_content_policy_http_body(b'{"code":9790,"message":"timeout after 979ms"}'))
        self.assertFalse(P._is_content_policy_http_body(b'{"code":9790,"message":"timeout after 979ms"}'))

        # 1) v5/generate HTTP 400 {"code":979,"message":"blocked"}
        calls_v5 = []

        def fake_v5_400(req, timeout=None):
            calls_v5.append(req.full_url)
            raise urllib.error.HTTPError(
                V5.V5_GENERATE_URL, 400, "Bad Request", {},
                io.BytesIO(b'{"code":979,"message":"blocked"}'),
            )

        V5.reset_v5_cooldown()
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_STRICT": "0"}), \
             mock.patch.object(P.urllib.request, "urlopen", side_effect=fake_v5_400) as m_open, \
             mock.patch.object(P, "_ORIG_URLOPEN", m_open), \
             mock.patch.object(V5, "open_v3_agent_chat", side_effect=AssertionError("must not fall back to v3-agent")), \
             mock.patch.object(P, "_open_solo_chat_fallback", side_effect=AssertionError("must not fall back to llm_utils_chat")):
            with self.assertRaises(P.UpstreamStatus) as ctx_v5:
                P._open_solo_upstream(self.acc, payload, "deepseek-v4.1-flash")
        self.assertEqual(ctx_v5.exception.status, 400)
        self.assertTrue(P._is_content_policy_error(ctx_v5.exception.detail), ctx_v5.exception.detail)
        self.assertEqual(calls_v5, [V5.V5_GENERATE_URL])

        # 2) v3/create_agent_task (max_mode=True) HTTP 400 {"error":{"code":"979","message":"blocked"}}
        calls_v3 = []

        def fake_v3_400(req, timeout=None):
            calls_v3.append(req.full_url)
            raise urllib.error.HTTPError(
                V5.V3_AGENT_CREATE_URL, 400, "Bad Request", {},
                io.BytesIO(b'{"code":0,"error":{"code":"979","message":"blocked"}}'),
            )

        V5.mark_v5_5xx(60)
        try:
            with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_STRICT": "0"}), \
                 mock.patch.object(P, "catalog_meta_for", return_value={"max_mode": True}), \
                 mock.patch.object(P.urllib.request, "urlopen", side_effect=fake_v3_400) as m_open, \
                 mock.patch.object(P, "_ORIG_URLOPEN", m_open), \
                 mock.patch.object(P, "_open_solo_chat_fallback", side_effect=AssertionError("must not fall back to llm_utils_chat")):
                with self.assertRaises(P.UpstreamStatus) as ctx_v3:
                    P._open_solo_upstream(self.acc, payload, "deepseek-v4.1-flash")
        finally:
            V5.reset_v5_cooldown()
        self.assertEqual(ctx_v3.exception.status, 400)
        self.assertTrue(P._is_content_policy_error(ctx_v3.exception.detail), ctx_v3.exception.detail)
        self.assertEqual(calls_v3, [V5.V3_AGENT_CREATE_URL])

        # 3) v5/generate HTTP 502 {"code":5000,"error":{"code":979,"message":"blocked"}} on user_followup (stale retry code)
        store = V5.V5SessionStore()
        skey_fu = "k-979-followup"
        cache_key_fu = "%s::%s::deepseek-v4.1-flash" % (self.acc.uid, skey_fu)
        st_followup = V5.V5SessionState(cache_key_fu, "conv-979-fu")
        st_followup.context_id = "ctx-979-fu"
        st_followup.history_id_list = ["h1"]
        st_followup.turn_count = 1
        store.put(st_followup)
        followup_payload = {
            "model": "deepseek-v4.1-flash",
            "messages": [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
                {"role": "user", "content": "trigger 979"},
            ],
        }
        calls_fu = []

        def fake_v5_502(req, timeout=None):
            calls_fu.append(req.full_url)
            raise urllib.error.HTTPError(
                V5.V5_GENERATE_URL, 502, "Bad Gateway", {},
                io.BytesIO(b'{"code":5000,"error":{"code":979,"message":"blocked"}}'),
            )

        V5.reset_v5_cooldown()
        with mock.patch.object(V5.urllib.request, "urlopen", side_effect=fake_v5_502):
            with self.assertRaises(urllib.error.HTTPError):
                V5.open_v5_chat(
                    self.acc, followup_payload, "deepseek-v4.1-flash",
                    session_key=skey_fu, store=store,
                )
        self.assertEqual(calls_fu, [V5.V5_GENERATE_URL])
        self.assertIsNotNone(store.get(cache_key_fu))

        # 4) trae_solo_chat HTTP 400 {"code":979,"message":"blocked"}
        raw_err = urllib.error.HTTPError(
            "https://example.invalid/solo", 400, "Bad Request", {},
            io.BytesIO(b'{"code":979,"message":"blocked"}'),
        )
        with mock.patch.object(P, "_open_solo_upstream", side_effect=raw_err):
            with self.assertRaises(P.UpstreamStatus) as ctx_solo:
                P.trae_solo_chat(self.acc, payload)
        self.assertEqual(ctx_solo.exception.status, 400)
        self.assertTrue(P._is_content_policy_error(ctx_solo.exception.detail), ctx_solo.exception.detail)

        # 5) _handle_agent_solo (stream=True) catching HTTPError 400 {"code":979,"message":"blocked"}
        raw_err_h = urllib.error.HTTPError(
            "https://example.invalid/solo", 400, "Bad Request", {},
            io.BytesIO(b'{"code":979,"message":"blocked"}'),
        )
        h = P.Handler.__new__(P.Handler)
        h.path = "/v1/chat/completions"
        h.headers = {}
        h.key_info = None
        h.client_address = ("127.0.0.1", 0)
        captured = []
        h._json = lambda status, obj: captured.append((status, obj))
        h._error = lambda status, msg, etype="invalid_request_error": captured.append((status, msg, etype))
        h._model_precheck = lambda *a, **kw: None
        h._effective_realm = lambda m: "cn"
        h._key_id_for_usage = lambda: None
        fake_pool = mock.MagicMock()
        fake_pool.pick.return_value = self.acc
        with mock.patch.object(P, "POOL", fake_pool), \
             mock.patch.object(P, "_open_solo_upstream", side_effect=raw_err_h), \
             mock.patch.object(P, "record_error"):
            h._handle_agent_solo({**payload, "stream": True})
        self.assertTrue(captured)
        self.assertEqual(captured[0][0], 400, captured[0])
        self.assertEqual(captured[0][2], "content_policy_rejected", captured[0])

        # 6) open_upstream on llm_raw_chat (TC._http_error + raw HTTPError) with code 979 and no sensitive text
        import tempfile
        import trae_accounts as A
        import trae_client as TC

        raw_bodies = (
            b'{"code":979,"message":"blocked"}',
            b'{"code":0,"error":{"code":"979","message":"blocked"}}',
            b'{"code":5000,"error":{"code":979,"message":"blocked"}}',
        )
        for use_tc in (True, False):
            for raw_body in raw_bodies:
                with tempfile.TemporaryDirectory() as td:
                    a1 = A.Account({"uid": "u-raw-979-1", "token": "t1", "realm": "intl"},
                                   path=os.path.join(td, "u1.json"), directory=td)
                    a2 = A.Account({"uid": "u-raw-979-2", "token": "t2", "realm": "intl"},
                                   path=os.path.join(td, "u2.json"), directory=td)
                    hit_uids = []

                    def fake_open_chat(account, realm, body_obj, timeout=600, _raw=raw_body, _tc=use_tc):
                        hit_uids.append(account.uid)
                        http_exc = urllib.error.HTTPError(
                            "https://example.invalid/api/ide/v1/llm_raw_chat",
                            400, "Bad Request", {}, io.BytesIO(_raw),
                        )
                        raise (TC._http_error(http_exc) if _tc else http_exc)

                    class _TwoPool979:
                        max_inflight = 0
                        affinity = mock.MagicMock()
                        accounts = [a1, a2]
                        def ready_accounts(self, realm=None, model=None):
                            return [a for a in (a1, a2) if a.ready(model=model)]
                        def pick_for_session(self, realm=None, session_key=None, exclude=None, model=None):
                            ex = set(exclude or ())
                            for a in (a1, a2):
                                if a.uid not in ex and a.ready(model=model):
                                    return a
                            return None

                    with mock.patch.object(P, "POOL", _TwoPool979()), \
                         mock.patch.object(P, "pool_guard", return_value=(True, None, None)), \
                         mock.patch.object(P, "trae_open_chat", side_effect=fake_open_chat):
                        with self.assertRaises(P.UpstreamStatus) as ctx_up:
                            P.open_upstream({"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
                                            target_realm="intl")
                    self.assertEqual(ctx_up.exception.status, 400, (use_tc, raw_body))
                    self.assertTrue(P._is_content_policy_error(ctx_up.exception.detail),
                                    (use_tc, raw_body, ctx_up.exception.detail))
                    self.assertEqual(hit_uids, ["u-raw-979-1"], (use_tc, raw_body))
                    self.assertTrue(a1.ready(model="gpt-4o"), (use_tc, raw_body))
                    self.assertTrue(a2.ready(model="gpt-4o"), (use_tc, raw_body))

    def test_cn_verified_extra_builder_models_enabled_and_unknown_isolated(self):
        """Verified CN builder/solo_coder models route via v5 while unknown models stay catalog_only."""
        import trae_catalog as cat
        V5.clear_agent_type_cache()
        expected = {
            "Doubao-Seed-2.1-Pro": ("Seed-2.1-Pro", "solo_agent_lite"),
            "minimax-m2.7": ("MiniMax-M2.7", "solo_coder"),
            "qwen-3.6-plus": ("Qwen3.6-Plus", "solo_coder"),
            "qwen-3.7-plus": ("Qwen3.7-Plus", "solo_agent_lite"),
        }
        # 1. Agent-type defaults & cache allowlist
        for key, (_disp, atype) in expected.items():
            self.assertEqual(V5.resolve_v5_agent_type(key), atype, key)
        V5._remember_v5_agent_type("future-coder-model", "solo_coder")
        self.assertEqual(V5.resolve_v5_agent_type("future-coder-model"), "solo_coder")
        V5._remember_v5_agent_type("future-bad-agent", "unsupported_agent")
        self.assertEqual(V5.resolve_v5_agent_type("future-bad-agent"), "solo_agent_lite")
        V5.clear_agent_type_cache()

        # 2. Included in CN models_for_realm & SOLO routing without entering SOLO_AGENT_ONLY
        cn_keys = {m["upstream_key"] for m in cat.models_for_realm("cn")}
        for key, (disp, _atype) in expected.items():
            self.assertIn(key, cn_keys)
            self.assertEqual(P._routed_solo_key(key), key)
            self.assertEqual(P._routed_solo_key(disp), key)
            self.assertNotIn(key, P.SOLO_AGENT_ONLY)
        self.assertEqual(P._routed_solo_key("Seed-2.1-Pro-0915"), "Doubao-Seed-2.1-Pro")

        # 3. _merge_dynamic clears catalog_only for the 4 verified models, keeps unknown isolated
        live_items = [
            {"name": key, "display_name": disp, "status": True, "selectable": True}
            for key, (disp, _atype) in expected.items()
        ] + [
            {"name": "truly-unknown-future-model", "display_name": "Unknown", "status": True, "selectable": True}
        ]
        merged = {e["upstream_key"]: e for e in cat._merge_dynamic("cn", live_items, "live")}
        for key in expected:
            self.assertFalse(merged[key]["catalog_only"], key)
            self.assertTrue(merged[key]["transport_known"], key)
            self.assertTrue(merged[key]["available"], key)
            with mock.patch.object(P, "model_availability", return_value=True):
                entry = P.model_entry(key, merged[key], realm="cn")
            self.assertTrue(entry["available"], key)
            self.assertFalse(entry.get("catalog_only", False), key)
            self.assertEqual(entry.get("access"), "solo", key)
            self.assertNotIn("disabled_reason", entry, key)

        unk = merged["truly-unknown-future-model"]
        self.assertTrue(unk["catalog_only"])
        self.assertFalse(unk["transport_known"])
        self.assertFalse(unk["available"])

        # 4. _cn_supports_max_mode prevents fake max_mode (max<=dev or missing max) from requesting __max
        self.assertFalse(P._cn_supports_max_mode(merged["qwen-3.6-plus"]))
        self.assertFalse(P._cn_supports_max_mode(merged["minimax-m2.7"]))
        self.assertFalse(P._cn_supports_max_mode(merged["qwen-3.7-plus"]))
        self.assertFalse(P._cn_supports_max_mode(merged["Doubao-Seed-2.1-Pro"]))
        self.assertTrue(P._cn_supports_max_mode({"max_mode": True, "context_window_tokens": {"dev": 350000, "max": 1000000}}))
        self.assertTrue(P._cn_supports_max_mode({"max_mode": True, "context_window_tokens": {"dev": 256000, "max": 1000000}}))
        self.assertTrue(P._cn_supports_max_mode({"max_mode": True}))
        self.assertFalse(P._cn_supports_max_mode({"max_mode": True, "context_window_tokens": {"dev": 200000, "max": 0}}))

    def test_v3_single_user_turn1_to_turn2_shares_exact_kv_cache_prefix_and_no_user_truncation(self):
        """Even single-user Turn 1 -> Turn 2 on v3 MUST share an exact byte-for-byte transcript prefix
        and MUST NOT truncate long user prompts (e.g. AGENTS.md + task instructions) at tool_cap=8000."""
        long_user = ("U" * 10500) + "\nEND_USER_MARKER_1223"
        t1_msgs = [{"role": "user", "content": long_user}]
        t2_msgs = list(t1_msgs) + [
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "exec_command", "arguments": '{"cmd":"ls"}'}},
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": "ok.txt"},
        ]
        b1, _, _, _ = V5.build_v3_agent_request(
            self.acc, {"model": "DeepSeek-V4.1-Flash-1214", "messages": t1_msgs},
            "deepseek-v4.1-flash-1214", session_key="t1-single-user-prefix",
            store=self.store, use_max_mode=True,
        )
        b2, _, _, _ = V5.build_v3_agent_request(
            self.acc, {"model": "DeepSeek-V4.1-Flash-1214", "messages": t2_msgs},
            "deepseek-v4.1-flash-1214", session_key="t1-single-user-prefix",
            store=self.store, use_max_mode=True,
        )
        ui1 = json.loads(b1["render_context"]["variables"])["user_input"]
        ui2 = json.loads(b2["render_context"]["variables"])["user_input"]
        self.assertTrue(ui1.startswith("## Conversation Transcript\n\nUser: "))
        self.assertIn("END_USER_MARKER_1223", ui1)
        self.assertIn("END_USER_MARKER_1223", ui2, "Long user prompt must NOT be truncated at tool_cap!")
        prefix1 = ui1.rsplit("\n\nRespond to the latest user message above.", 1)[0]
        self.assertTrue(
            ui2.startswith(prefix1),
            "Turn 2 tool prompt must start byte-for-byte with Turn 1 single-user transcript prefix!",
        )

    def test_v3_agent_tool_cap_and_max_mode_budget_prevent_premature_truncation_and_epoch_jump(self):
        """Max-mode v3 MUST give >=240KB epoch runway and >=20KB tool_cap with explicit truncation notice,
        preventing SKILL.md truncation loops and ~55K-token Epoch Jump amnesia."""
        self.assertGreaterEqual(V5.v3_context_max_chars(use_max_mode=True), 240000)
        self.assertEqual(V5.v3_context_max_chars(use_max_mode=False), 52000)
        self.assertGreaterEqual(V5.v3_tool_cap(use_max_mode=True), 20000)

        doc_15k = ("D" * 15000) + "\nEND_DOC_15K"
        doc_30k = ("E" * 30000) + "\nEND_DOC_30K"
        turns = [
            {"role": "user", "content": "ROOT_DOC_MARKER_1223: Build Excel calculator"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "exec_command", "arguments": '{"cmd":"cat SKILL.md"}'}},
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": doc_15k},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c2", "type": "function", "function": {"name": "exec_command", "arguments": '{"cmd":"cat BIG.md"}'}},
            ]},
            {"role": "tool", "tool_call_id": "c2", "content": doc_30k},
        ]
        b, _, _, _ = V5.build_v3_agent_request(
            self.acc, {"model": "DeepSeek-V4.1-Flash-1214", "messages": turns},
            "deepseek-v4.1-flash-1214", session_key="max-tool-cap-test",
            store=self.store, use_max_mode=True,
        )
        ui = json.loads(b["render_context"]["variables"])["user_input"]
        self.assertIn("END_DOC_15K", ui, "15KB doc must NOT be truncated in Max mode")
        self.assertIn("chars shown", ui, "30KB doc must carry explicit chars-shown truncation notice")

    def test_v3_agent_large_history_160kb_does_not_epoch_jump_in_max_mode(self):
        """A 160KB multi-turn Max-mode session must strictly append without triggering an Epoch Jump."""
        turns = [{"role": "user", "content": "ROOT_NO_JUMP_1223"}]
        for i in range(1, 12):
            turns.append({"role": "assistant", "content": "", "tool_calls": [
                {"id": f"c{i}", "type": "function", "function": {"name": "exec_command", "arguments": f'{{"cmd":"step {i}"}}'}},
            ]})
            turns.append({"role": "tool", "tool_call_id": f"c{i}", "content": f"STEP_{i}_" + ("X" * 14000)})
        b, _, _, _ = V5.build_v3_agent_request(
            self.acc, {"model": "DeepSeek-V4.1-Flash-1214", "messages": turns},
            "deepseek-v4.1-flash-1214", session_key="no-jump-160kb",
            store=self.store, use_max_mode=True,
        )
        ui = json.loads(b["render_context"]["variables"])["user_input"]
        self.assertIn("ROOT_NO_JUMP_1223", ui)
        self.assertIn("STEP_1_" + ("X" * 14000), ui, "Earliest 14KB tool output must NOT be evicted or truncated at 160KB in Max mode")
        self.assertNotIn("earlier history compacted", ui)

    def test_active_image_bypass_preserves_v3_epoch_anchor_for_followup_turn(self):
        """When an active-image turn (e.g. view_image) routes to v3/llm_utils_chat and calls
        invalidate_v5_session(), v3's epoch anchor MUST survive so the next text/tool turn resumes smoothly."""
        skey = "img-bypass-anchor-keep"
        cache_key = f"{self.acc.uid}::{skey}::deepseek-v4.1-flash-1214"
        V5._set_v3_epoch_anchor(cache_key, 3)
        V5.invalidate_v5_session(
            self.acc, "deepseek-v4.1-flash-1214", session_key=skey,
            payload={"model": "DeepSeek-V4.1-Flash-1214", "messages": [{"role": "user", "content": "check png"}]},
            store=self.store,
        )
        self.assertEqual(V5._get_v3_epoch_anchor(cache_key), 3)


if __name__ == "__main__":
    unittest.main()
