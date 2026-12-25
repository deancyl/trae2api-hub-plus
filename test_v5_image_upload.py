import base64
import binascii
import io
import json
import os
import struct
import tempfile
import unittest
import zlib
from unittest import mock

import trae_accounts
import trae_proxy as P
import trae_v5_client as V5


def _make_png(w=16, h=12, rgb=(0, 255, 0)):
    def chunk(ctype, data):
        c = ctype + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _png_data_uri(w=16, h=12, rgb=(0, 255, 0)):
    return "data:image/png;base64," + base64.b64encode(_make_png(w, h, rgb)).decode("ascii")


def _make_gif(w=32, h=20):
    return b"GIF89a" + struct.pack("<HH", w, h) + b"\x00\x00\x00"


def _make_jpeg_sof0(w=64, h=48):
    # Minimal SOI + SOF0 segment with height/width
    sof0_body = struct.pack(">BHHB", 8, h, w, 3) + b"\x01\x11\x00" * 3
    return b"\xff\xd8\xff\xc0" + struct.pack(">H", len(sof0_body) + 2) + sof0_body + b"\xff\xd9"


class _FakeHttpResp:
    def __init__(self, body_bytes, status=200):
        self._buf = body_bytes
        self.status = status
        self.headers = {}

    def read(self, n=-1):
        return self._buf if n < 0 else self._buf[:n]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def close(self):
        pass


class TestV5ImageUploadAndNativeRouting(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.acc = trae_accounts.Account({
            "uid": "200000000000001",
            "realm": "cn",
            "token": "tok_unit_test",
            "enabled": True,
            "extra": {},
        }, directory=self.td.name)
        self.store = V5.V5SessionStore()
        if hasattr(V5, "clear_uploaded_image_cache"):
            V5.clear_uploaded_image_cache()

    def test_parse_image_dimensions_and_decode_data_uri(self):
        png = _make_png(32, 18)
        self.assertEqual(V5._parse_image_dimensions(png), (32, 18))
        self.assertEqual(V5._parse_image_dimensions(_make_gif(40, 22)), (40, 22))
        self.assertEqual(V5._parse_image_dimensions(_make_jpeg_sof0(100, 75)), (100, 75))
        self.assertEqual(V5._parse_image_dimensions(b"not-an-image"), (0, 0))

        uri = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        dec = V5._decode_data_uri_image(uri)
        self.assertEqual(dec, (png, "image/png", "png"))
        self.assertIsNone(V5._decode_data_uri_image("https://example.com/a.png"))
        self.assertIsNone(V5._decode_data_uri_image("data:image/png;base64,!!!"))

    def test_upload_image_resource_three_step_and_cache(self):
        png = _make_png(24, 16, (255, 0, 0))
        expected_crc = f"{binascii.crc32(png) & 0xFFFFFFFF:08x}"
        calls = []

        def fake_urlopen(req, timeout=None):
            url = req.full_url
            method = req.get_method()
            hdrs = {k.lower(): v for k, v in req.header_items()}
            calls.append((method, url, hdrs, req.data))
            if url.endswith("/api/ide/v1/get_resource_upload_url"):
                body = json.loads(req.data.decode("utf-8"))
                self.assertEqual(body["biz_type"], "image")
                self.assertEqual(body["scale_param"], {"width": 24, "height": 16})
                return _FakeHttpResp(json.dumps({
                    "session_key": "sess-123",
                    "upload_hosts": ["tos-upload.example.test"],
                    "store_infos": [{
                        "store_uri": "tos-cn-i-test/u/image/abc_24x16.trae",
                        "auth": "AUTH-TOKEN-1",
                        "override_resource_id": "tos-cn-i-test/override_24x16.trae",
                    }],
                }).encode("utf-8"))
            if method == "PUT" and url == "https://tos-upload.example.test/tos-cn-i-test/u/image/abc_24x16.trae":
                self.assertEqual(hdrs.get("content-crc32"), expected_crc)
                self.assertEqual(hdrs.get("authorization"), "AUTH-TOKEN-1")
                self.assertEqual(hdrs.get("content-type"), "image/png")
                self.assertEqual(req.data, png)
                return _FakeHttpResp(b'{"success":0}')
            if url.endswith("/api/ide/v1/commit_resource_upload_result"):
                body = json.loads(req.data.decode("utf-8"))
                self.assertEqual(body["session_key"], "sess-123")
                self.assertEqual(body["success_oids"], ["tos-cn-i-test/u/image/abc_24x16.trae"])
                return _FakeHttpResp(b"{}")
            raise AssertionError(f"unexpected call: {method} {url}")

        with mock.patch.object(V5.urllib.request, "urlopen", side_effect=fake_urlopen):
            id1 = V5.upload_image_resource(self.acc, png, content_type="image/png")
            id2 = V5.upload_image_resource(self.acc, png, content_type="image/png")

        self.assertEqual(id1, "tos-cn-i-test/override_24x16.trae")
        self.assertEqual(id2, id1)
        # Second call MUST hit SHA-256 cache (still only 3 HTTP calls total)
        self.assertEqual(len(calls), 3)

    def test_upload_active_turn_images_collects_tool_batch_and_dedups(self):
        png_a = _png_data_uri(16, 12, (255, 0, 0))
        png_b = _png_data_uri(16, 12, (0, 0, 255))
        payload = {
            "model": "DeepSeek-V4.1-Flash-1214",
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "old"}, {"type": "image_url", "image_url": {"url": _png_data_uri(8, 8, (1, 1, 1))}}]},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "view_image", "arguments": "{}"}},
                    {"id": "c2", "type": "function", "function": {"name": "view_image", "arguments": "{}"}},
                    {"id": "c3", "type": "function", "function": {"name": "view_image", "arguments": "{}"}},
                ]},
                {"role": "tool", "tool_call_id": "c1", "content": [{"type": "input_image", "image_url": png_a}]},
                {"role": "tool", "tool_call_id": "c2", "content": [{"type": "input_image", "image_url": png_a}]},  # duplicate
                {"role": "developer", "content": "<image_resize_notice>resized</image_resize_notice>"},
                {"role": "tool", "tool_call_id": "c3", "content": [{"type": "image_url", "image_url": {"url": png_b}}]},
            ],
        }
        uploaded = []

        def fake_upload(acc, raw_bytes, content_type="image/png", timeout=30):
            idx = len(uploaded) + 1
            uploaded.append((len(raw_bytes), content_type))
            return f"tos-id-{idx}"

        with mock.patch.object(V5, "upload_image_resource", side_effect=fake_upload):
            ids = V5.upload_active_turn_images(self.acc, payload)

        # Must collect ONLY active tool batch (ignoring historical user image) and dedup png_a
        self.assertEqual(ids, ["tos-id-1", "tos-id-2"])
        self.assertEqual(len(uploaded), 2)

    def test_build_v5_and_v3_agent_attach_image_ids_before_text(self):
        # Seed cached v5 session so we also verify tool_results forces fresh when active images exist
        skey = "img-attach-skey"
        cache_key = f"{self.acc.uid}::{skey}::deepseek-v4.1-flash"
        st = V5.V5SessionState(cache_key, "conv-old")
        st.context_id = "ctx-old"
        st.history_id_list = ["h1"]
        st.pending_tool_calls = {"c1": "mcp_codex_view_image"}
        st.turn_count = 2
        self.store.put(st)

        tool_payload = {
            "model": "DeepSeek-V4.1-Flash",
            "messages": [
                {"role": "user", "content": "check sheet"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "view_image", "arguments": "{}"}},
                ]},
                {"role": "tool", "tool_call_id": "c1", "content": [{"type": "input_image", "image_url": _png_data_uri()}]},
            ],
        }
        b_v5, _, _, m_v5 = V5.build_v5_request(
            self.acc, tool_payload, "deepseek-v4.1-flash",
            session_key=skey, store=self.store,
            active_image_ids=["tos-img-1", "tos-img-2"],
        )
        self.assertEqual(m_v5["mode"], "fresh")
        self.assertEqual(
            b_v5["input"]["user_message"]["messages"][:2],
            [{"type": "image", "image_id": "tos-img-1"}, {"type": "image", "image_id": "tos-img-2"}],
        )
        self.assertEqual(b_v5["input"]["user_message"]["messages"][2]["type"], "text")

        b_v3, _, _, m_v3 = V5.build_v3_agent_request(
            self.acc, tool_payload, "deepseek-v4.1-flash-1214",
            display_name="DeepSeek-V4.1-Flash-1214",
            session_key=skey, store=self.store,
            active_image_ids=["tos-img-1"],
        )
        self.assertEqual(m_v3["mode"], "fresh")
        self.assertEqual(b_v3["user_input"]["messages"][0], {"type": "image", "image_id": "tos-img-1"})
        self.assertEqual(b_v3["user_input"]["messages"][1]["type"], "text")
        self.assertIn("Conversation Transcript", json.loads(b_v3["render_context"]["variables"])["user_input"])

    def test_open_solo_upstream_routes_active_image_via_v3_agent_even_when_llm_utils_cooled(self):
        # Even when legacy v3/llm_utils_chat is in 4011 cooldown, uploading the image
        # and routing through v3/create_agent_task must succeed without touching fallback!
        self.acc.note_error("Trae 4011", code=4011, model="DeepSeek-V4.1-Flash-1214", cooldown=60, channel="v3_llm_utils")
        payload = {
            "model": "DeepSeek-V4.1-Flash-1214",
            "tools": [{"type": "function", "function": {"name": "exec_command", "parameters": {"type": "object"}}}],
            "messages": [
                {"role": "user", "content": "check sheet"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "view_image", "arguments": "{}"}},
                ]},
                {"role": "tool", "tool_call_id": "c1", "content": [{"type": "input_image", "image_url": _png_data_uri()}]},
            ],
        }
        sentinel = object()
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_IMAGE_UPLOAD": "1"}), \
             mock.patch.object(P, "_open_solo_chat", P._ORIG_OPEN_SOLO_CHAT), \
             mock.patch.object(P.urllib.request, "urlopen", P._ORIG_URLOPEN), \
             mock.patch.object(V5, "upload_active_turn_images", return_value=["tos-img-ok"]) as m_up, \
             mock.patch.object(V5, "open_v3_agent_chat", return_value=sentinel) as m_v3, \
             mock.patch.object(P, "_open_solo_chat_fallback", side_effect=AssertionError("must not touch legacy v3/llm_utils_chat")):
            resp = P._open_solo_upstream(self.acc, payload, "deepseek-v4.1-flash-1214", session_key="s-native-img")
        self.assertIs(resp, sentinel)
        m_up.assert_called_once()
        m_v3.assert_called_once()
        self.assertEqual(m_v3.call_args.kwargs.get("active_image_ids"), ["tos-img-ok"])

    def test_open_solo_upstream_falls_back_to_llm_utils_when_upload_fails(self):
        payload = {
            "model": "DeepSeek-V4.1-Flash-1214",
            "messages": [
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://example.com/ext.png"}}]},
            ],
        }
        fallback_resp = mock.MagicMock()
        with mock.patch.dict(os.environ, {"TRAE_V5_ENABLED": "1", "TRAE_V5_IMAGE_UPLOAD": "1"}), \
             mock.patch.object(P, "_open_solo_chat", P._ORIG_OPEN_SOLO_CHAT), \
             mock.patch.object(P.urllib.request, "urlopen", P._ORIG_URLOPEN), \
             mock.patch.object(V5, "upload_active_turn_images", side_effect=RuntimeError("upload failed")), \
             mock.patch.object(P, "_open_solo_chat_fallback", return_value=fallback_resp) as m_fb:
            resp = P._open_solo_upstream(self.acc, payload, "deepseek-v4.1-flash-1214", session_key="s-fb-img")
        self.assertIs(resp, fallback_resp)
        m_fb.assert_called_once()

    def test_can_upload_active_turn_images_matrix(self):
        data_uri_payload = {
            "messages": [
                {"role": "user", "content": [{"type": "input_image", "image_url": _png_data_uri()}]},
            ],
        }
        ext_url_payload = {
            "messages": [
                {"role": "user", "content": [{"type": "input_image", "image_url": "https://example.com/a.png"}]},
            ],
        }
        mixed_payload = {
            "messages": [
                {"role": "user", "content": [
                    {"type": "input_image", "image_url": _png_data_uri()},
                    {"type": "input_image", "image_url": "https://example.com/a.png"},
                ]},
            ],
        }
        text_only_payload = {"messages": [{"role": "user", "content": "hi"}]}
        with mock.patch.dict(os.environ, {"TRAE_V5_IMAGE_UPLOAD": "1"}):
            self.assertTrue(V5.can_upload_active_turn_images(data_uri_payload))
            self.assertFalse(V5.can_upload_active_turn_images(ext_url_payload))
            self.assertFalse(V5.can_upload_active_turn_images(mixed_payload))
            self.assertFalse(V5.can_upload_active_turn_images(text_only_payload))
        with mock.patch.dict(os.environ, {"TRAE_V5_IMAGE_UPLOAD": "0"}):
            self.assertFalse(V5.can_upload_active_turn_images(data_uri_payload))

    def test_data_uri_with_charset_and_anthropic_base64_image_shapes(self):
        b64 = _png_data_uri().split(",", 1)[1]
        charset_payload = {
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "DATA:image/png;charset=utf-8;BASE64," + b64}},
            ]}],
        }
        anthropic_payload = {
            "messages": [{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}},
            ]}],
        }
        raw_data_payload = {
            "messages": [{"role": "user", "content": [
                {"type": "image", "mime_type": "image/png", "data": b64},
            ]}],
        }
        with mock.patch.dict(os.environ, {"TRAE_V5_IMAGE_UPLOAD": "1"}):
            for label, p in (
                ("charset", charset_payload),
                ("anthropic", anthropic_payload),
                ("raw_data", raw_data_payload),
            ):
                self.assertTrue(V5.can_upload_active_turn_images(p), label)


if __name__ == "__main__":
    unittest.main()
