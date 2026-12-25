import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trae_accounts
import trae_proxy as P
import trae_v5_client as V5


class _DummyResp:
    def __init__(self, lines, channel=None, engine="v3"):
        self._buf = list(lines)
        self.status = 200
        self.headers = {}
        self._trae_channel = channel
        self._trae_engine = engine
        self.closed = False

    def __iter__(self):
        return iter(self._buf)

    def readline(self):
        return self._buf.pop(0) if self._buf else b""

    def read(self, n=-1):
        return b"".join(self._buf)

    def close(self):
        self.closed = True


class _CaptureHandler(P.Handler):
    def __init__(self, path="/v1/responses"):
        self.path = path
        self.headers = {}
        self.sent_status = None
        self.sent_headers = {}
        self.wfile = io.BytesIO()
        self.close_connection = False
        self._body_consumed = True

    def send_response(self, code, message=None):
        self.sent_status = code

    def send_header(self, k, v):
        self.sent_headers[k] = v

    def end_headers(self):
        pass

    def _key_id_for_usage(self):
        return "test-key"


class TestChannelCooldownAndRetryAfter(unittest.TestCase):
    def _make_account(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return trae_accounts.Account({
            "uid": "100000000000001",
            "realm": "cn",
            "token": "tok_test",
            "enabled": True,
            "extra": {},
        }, directory=td.name)

    def test_v3_llm_utils_4011_does_not_cool_bare_model_or_text_channel(self):
        acc = self._make_account()
        exc = P.ProviderRateLimit(channel="v3_llm_utils")
        P._note_provider_terminal(acc, exc, "DeepSeek-V4.1-Flash-1214", channel="v3_llm_utils")

        self.assertTrue(acc.is_channel_cooled("DeepSeek-V4.1-Flash-1214", "v3_llm_utils"))
        self.assertFalse(acc.is_channel_cooled("DeepSeek-V4.1-Flash-1214", "v3_agent"))
        self.assertFalse(acc.model_cooling("DeepSeek-V4.1-Flash-1214"))
        self.assertEqual(acc.model_cooldowns.get("DeepSeek-V4.1-Flash-1214", 0), 0)
        self.assertTrue(acc.ready(model="DeepSeek-V4.1-Flash-1214"))

    def test_4011_terminal_provider_error_includes_retry_after_header(self):
        h = _CaptureHandler("/v1/responses")
        exc = P.ProviderRateLimit(channel="v3_llm_utils", retry_after=42)
        with mock.patch.object(P, "record_error") as rec_err:
            h._terminal_provider_error(exc, "DeepSeek-V4.1-Flash-1214", time.time() - 0.5)
        self.assertEqual(h.sent_status, 429)
        self.assertEqual(h.sent_headers.get("Retry-After"), "42")
        body = json.loads(h.wfile.getvalue().decode("utf-8"))
        self.assertEqual(body["error"]["code"], 4011)
        self.assertEqual(body["error"]["retry_after"], 42)
        self.assertIn("v3/llm_utils_chat", body["error"]["message"])
        rec_err.assert_called_once()
        self.assertEqual(rec_err.call_args.kwargs.get("engine"), "v3_llm_utils")
        self.assertEqual(rec_err.call_args.kwargs.get("provider_code"), 4011)

    def test_record_error_writes_optional_diagnostic_fields_without_breaking_legacy(self):
        with tempfile.TemporaryDirectory() as td:
            log_path = os.path.join(td, "usage.jsonl")
            sum_path = os.path.join(td, "summary.json")
            with mock.patch.object(P, "USAGE_DIR", td), \
                 mock.patch.object(P, "USAGE_LOG", log_path), \
                 mock.patch.object(P, "USAGE_SUMMARY", sum_path):
                row_legacy = P.record_error("DeepSeek-V4.1-Flash-1214", 502, "boom", elapsed_ms=10)
                row_rich = P.record_error(
                    "DeepSeek-V4.1-Flash-1214",
                    429,
                    "Trae 4011",
                    elapsed_ms=850,
                    engine="v3_llm_utils",
                    provider_code=4011,
                    has_images=True,
                    image_bytes=313426,
                    account="100000000000001",
                )
            self.assertNotIn("engine", row_legacy)
            self.assertNotIn("provider_code", row_legacy)
            self.assertNotIn("has_images", row_legacy)
            self.assertEqual(row_rich["engine"], "v3_llm_utils")
            self.assertEqual(row_rich["provider_code"], 4011)
            self.assertTrue(row_rich["has_images"])
            self.assertEqual(row_rich["image_bytes"], 313426)

    def test_active_image_4011_does_not_invalidate_v5_session_before_content(self):
        acc = self._make_account()
        img_payload = {
            "model": "DeepSeek-V4.1-Flash-1214",
            "messages": [
                {"role": "user", "content": [
                    {"type": "text", "text": "check image"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                ]}
            ],
        }
        err_resp = _DummyResp([
            b"event:error\n",
            b'data:{"code":4011,"message":"rate limit"}\n\n',
            b"event:done\n",
            b'data:{"finish_reason":"stop"}\n\n',
        ])
        with mock.patch.dict(os.environ, {"TRAE_V5_IMAGE_UPLOAD": "0"}), \
             mock.patch.object(P, "_open_solo_chat", P._ORIG_OPEN_SOLO_CHAT), \
             mock.patch.object(P.urllib.request, "urlopen", P._ORIG_URLOPEN), \
             mock.patch.object(P, "_open_solo_chat_fallback", return_value=err_resp), \
             mock.patch.object(V5, "invalidate_v5_session") as inv_mock:
            resp = P._open_solo_upstream(acc, img_payload, "deepseek-v4.1-flash-1214", session_key="s-img-4011")
            self.assertEqual(getattr(resp, "_trae_channel", None), "v3_llm_utils")
            inv_mock.assert_not_called()
            with self.assertRaises(P.ProviderRateLimit) as cm:
                list(P.iter_inner_sse(resp, holder={"solo_model": "deepseek-v4.1-flash-1214"}))
            self.assertEqual(getattr(cm.exception, "channel", None), "v3_llm_utils")
            inv_mock.assert_not_called()

    def test_active_image_success_content_invokes_deferred_invalidation_once(self):
        acc = self._make_account()
        img_payload = {
            "model": "DeepSeek-V4.1-Flash-1214",
            "messages": [
                {"role": "user", "content": [
                    {"type": "text", "text": "check image"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                ]}
            ],
        }
        ok_resp = _DummyResp([
            b'data:{"response":"red"}\n\n',
            b'data:{"response":" square","finish_reason":"stop"}\n\n',
            b"data:[DONE]\n\n",
        ])
        with mock.patch.dict(os.environ, {"TRAE_V5_IMAGE_UPLOAD": "0"}), \
             mock.patch.object(P, "_open_solo_chat", P._ORIG_OPEN_SOLO_CHAT), \
             mock.patch.object(P.urllib.request, "urlopen", P._ORIG_URLOPEN), \
             mock.patch.object(P, "_open_solo_chat_fallback", return_value=ok_resp), \
             mock.patch.object(V5, "invalidate_v5_session") as inv_mock:
            resp = P._open_solo_upstream(acc, img_payload, "deepseek-v4.1-flash-1214", session_key="s-img-ok")
            inv_mock.assert_not_called()
            frames = list(P.iter_inner_sse(resp, holder={"solo_model": "deepseek-v4.1-flash-1214"}))
            self.assertTrue(frames)
            inv_mock.assert_called_once()

    def test_active_image_short_circuits_when_v3_llm_utils_channel_cooled(self):
        acc = self._make_account()
        acc.note_error("Trae 4011", code=4011, model="DeepSeek-V4.1-Flash-1214", cooldown=45, channel="v3_llm_utils")
        img_payload = {
            "model": "DeepSeek-V4.1-Flash-1214",
            "messages": [
                {"role": "user", "content": [
                    {"type": "text", "text": "check image"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                ]}
            ],
        }
        with mock.patch.dict(os.environ, {"TRAE_V5_IMAGE_UPLOAD": "0"}), \
             mock.patch.object(P, "_open_solo_chat", P._ORIG_OPEN_SOLO_CHAT), \
             mock.patch.object(P.urllib.request, "urlopen", P._ORIG_URLOPEN), \
             mock.patch.object(P, "_open_solo_chat_fallback") as fb_mock:
            with self.assertRaises(P.ProviderRateLimit) as cm:
                P._open_solo_upstream(acc, img_payload, "deepseek-v4.1-flash-1214", session_key="s-img-cool")
            fb_mock.assert_not_called()
            self.assertEqual(getattr(cm.exception, "channel", None), "v3_llm_utils")
            self.assertGreaterEqual(getattr(cm.exception, "retry_after", 0), 1)


if __name__ == "__main__":
    unittest.main()
