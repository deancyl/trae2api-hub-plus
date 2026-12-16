#!/usr/bin/env python3
"""TDD regression suite for HTTP/1.1 request body framing, compression, and keep-alive hygiene.

Covers the root causes behind HTTP 400 `invalid JSON body` incidents (e.g. Codex
`enable_request_compression` sending Content-Encoding: zstd/gzip/deflate,
Transfer-Encoding: chunked, truncated bodies, invalid/conflicting Content-Length,
UTF-8 BOM, decompression bombs, and HTTP/1.1 keep-alive connection poisoning).
"""
import gzip
import http.client
import io
import json
import socket
import threading
import unittest
import zlib
from http.server import ThreadingHTTPServer
from unittest import mock

import trae_proxy as P

try:
    import zstandard as _zstandard
except Exception:
    _zstandard = None


def _zstd_compress(data: bytes, *, omit_content_size: bool = False) -> bytes:
    if _zstandard is None:
        raise unittest.SkipTest("zstandard not installed")
    if omit_content_size:
        cctx = _zstandard.ZstdCompressor(write_content_size=False)
        out = io.BytesIO()
        with cctx.stream_writer(out, closefd=False) as writer:
            writer.write(data)
        return out.getvalue()
    return _zstandard.ZstdCompressor().compress(data)


def _chunked_encode(chunks, *, ext="", trailers=None) -> bytes:
    parts = []
    for chunk in chunks:
        if not chunk:
            continue
        parts.append(("%x%s\r\n" % (len(chunk), ext)).encode("ascii"))
        parts.append(chunk)
        parts.append(b"\r\n")
    parts.append(b"0\r\n")
    if trailers:
        for k, v in trailers.items():
            parts.append(("%s: %s\r\n" % (k, v)).encode("ascii"))
    parts.append(b"\r\n")
    return b"".join(parts)


class _DummyHandler(P.Handler):
    """Minimal Handler subclass that echoes parsed payload on POST /v1/responses."""

    def log_message(self, fmt, *args):
        return

    def _authorized(self):
        return True

    def _handle_responses(self, payload):
        return self._json(200, {"ok": True, "echo": payload})


class HttpBodyUnitTests(unittest.TestCase):
    """Direct unit tests on Handler._read_payload and _payload_or_error."""

    def _make_handler(self, body: bytes, headers: dict, *, path="/v1/responses"):
        h = P.Handler.__new__(P.Handler)
        h.command = "POST"
        h.path = path
        h.headers = dict(headers)
        h.rfile = io.BytesIO(body)
        h.close_connection = False
        return h

    def test_gzip_body_decompressed(self):
        raw = json.dumps({"model": "MiniMax-M4", "input": "hello"}).encode("utf-8")
        gz = gzip.compress(raw)
        h = self._make_handler(gz, {
            "Content-Length": str(len(gz)),
            "Content-Encoding": "gzip",
        })
        self.assertEqual(h._read_payload(), {"model": "MiniMax-M4", "input": "hello"})

    def test_deflate_zlib_and_raw_deflate_decompressed(self):
        raw = json.dumps({"model": "MiniMax-M4", "k": "v"}).encode("utf-8")
        # Standard zlib-wrapped deflate
        z1 = zlib.compress(raw)
        h1 = self._make_handler(z1, {
            "Content-Length": str(len(z1)),
            "Content-Encoding": "deflate",
        })
        self.assertEqual(h1._read_payload(), {"model": "MiniMax-M4", "k": "v"})

        # Raw deflate (no zlib header)
        co = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        z2 = co.compress(raw) + co.flush()
        h2 = self._make_handler(z2, {
            "Content-Length": str(len(z2)),
            "Content-Encoding": "deflate",
        })
        self.assertEqual(h2._read_payload(), {"model": "MiniMax-M4", "k": "v"})

    def test_zstd_streaming_frame_without_content_size_decompressed(self):
        raw = json.dumps({"model": "MiniMax-M4", "input": [{"role": "user", "content": "hi"}]}).encode("utf-8")
        zs = _zstd_compress(raw, omit_content_size=True)
        h = self._make_handler(zs, {
            "Content-Length": str(len(zs)),
            "Content-Encoding": "zstd",
        })
        parsed = h._read_payload()
        self.assertEqual(parsed["model"], "MiniMax-M4")
        self.assertEqual(parsed["input"][0]["content"], "hi")

    def test_chained_content_encodings_decoded_in_reverse_order(self):
        raw = json.dumps({"nested": True}).encode("utf-8")
        # Client applies deflate first, then gzip -> header "deflate, gzip"
        step1 = zlib.compress(raw)
        step2 = gzip.compress(step1)
        h = self._make_handler(step2, {
            "Content-Length": str(len(step2)),
            "Content-Encoding": "deflate, gzip",
        })
        self.assertEqual(h._read_payload(), {"nested": True})

    def test_utf8_bom_json_accepted(self):
        body = b"\xef\xbb\xbf" + json.dumps({"bom": "ok"}).encode("utf-8")
        h = self._make_handler(body, {"Content-Length": str(len(body))})
        self.assertEqual(h._read_payload(), {"bom": "ok"})

    def test_gzip_decompression_bomb_raises_body_too_large(self):
        # Highly compressible 64KB payload -> tiny gzip, exceeds 1KB limit
        raw = b'{"x":"' + (b"A" * 65536) + b'"}'
        gz = gzip.compress(raw)
        self.assertLess(len(gz), 512)
        h = self._make_handler(gz, {
            "Content-Length": str(len(gz)),
            "Content-Encoding": "gzip",
        })
        with self.assertRaises(P.BodyTooLarge):
            h._read_payload(max_bytes=1024)
        self.assertTrue(h.close_connection)

    def test_zstd_decompression_bomb_raises_body_too_large(self):
        raw = b'{"x":"' + (b"B" * 65536) + b'"}'
        zs = _zstd_compress(raw, omit_content_size=True)
        self.assertLess(len(zs), 512)
        h = self._make_handler(zs, {
            "Content-Length": str(len(zs)),
            "Content-Encoding": "zstd",
        })
        with self.assertRaises(P.BodyTooLarge):
            h._read_payload(max_bytes=1024)
        self.assertTrue(h.close_connection)

    def test_truncated_body_raises_bad_json_and_closes_connection(self):
        h = self._make_handler(b'{"partial":', {"Content-Length": "50"})
        with self.assertRaises(P.BadJSON) as ctx:
            h._read_payload()
        self.assertIn("truncated", str(ctx.exception).lower())
        self.assertTrue(h.close_connection)

    def test_invalid_content_length_rejected_not_silently_zero(self):
        for bad_cl in ("abc", "-1", "+10", "10, 20"):
            h = self._make_handler(b'{"a":1}', {"Content-Length": bad_cl})
            with self.assertRaises(P.BadJSON, msg=f"bad CL={bad_cl!r} should fail"):
                h._read_payload()
            self.assertTrue(h.close_connection)

    def test_chunked_body_with_ext_and_trailers(self):
        raw = json.dumps({"chunked": True, "n": 42}).encode("utf-8")
        wire = _chunked_encode([raw[:7], raw[7:15], raw[15:]], ext=";foo=bar", trailers={"X-Checksum": "ok"})
        h = self._make_handler(wire, {"Transfer-Encoding": "chunked"})
        self.assertEqual(h._read_payload(), {"chunked": True, "n": 42})

    def test_chunked_over_limit_raises_body_too_large(self):
        wire = _chunked_encode([b'{"a":"', b"x" * 200, b'"}'])
        h = self._make_handler(wire, {"Transfer-Encoding": "chunked"})
        with self.assertRaises(P.BodyTooLarge):
            h._read_payload(max_bytes=50)
        self.assertTrue(h.close_connection)

    def test_unsupported_content_encoding_raises_unsupported(self):
        h = self._make_handler(b"binary", {
            "Content-Length": "6",
            "Content-Encoding": "lz4",
        })
        with self.assertRaises(P.UnsupportedEncoding):
            h._read_payload()
        self.assertTrue(h.close_connection)

    def test_zstd_unavailable_raises_unsupported_not_bad_json(self):
        h = self._make_handler(b"\x28\xb5\x2f\xfd\x00\x00", {
            "Content-Length": "6",
            "Content-Encoding": "zstd",
        })
        with mock.patch.object(P, "_decompress_zstd", side_effect=P.UnsupportedEncoding("zstd", "unavailable")):
            with self.assertRaises(P.UnsupportedEncoding):
                h._read_payload()

    def test_malformed_chunked_missing_crlf_and_bad_hex(self):
        # Bad hex chunk size
        h1 = self._make_handler(b"ZZ\r\nabc\r\n0\r\n\r\n", {"Transfer-Encoding": "chunked"})
        with self.assertRaises(P.BadJSON):
            h1._read_payload()
        self.assertTrue(h1.close_connection)

        # Missing CRLF after chunk payload
        h2 = self._make_handler(b"3\r\nabcXX0\r\n\r\n", {"Transfer-Encoding": "chunked"})
        with self.assertRaises(P.BadJSON):
            h2._read_payload()
        self.assertTrue(h2.close_connection)

        # Unexpected EOF mid-chunked stream
        h3 = self._make_handler(b"5\r\nabc", {"Transfer-Encoding": "chunked"})
        with self.assertRaises(P.BadJSON):
            h3._read_payload()
        self.assertTrue(h3.close_connection)

    def test_duplicate_identical_content_length_accepted_conflicting_rejected(self):
        import email.message
        raw = b'{"ok":true}'
        msg_ok = email.message.Message()
        msg_ok.add_header("Content-Length", str(len(raw)))
        msg_ok.add_header("Content-Length", str(len(raw)))
        h_ok = P.Handler.__new__(P.Handler)
        h_ok.command = "POST"
        h_ok.path = "/v1/responses"
        h_ok.headers = msg_ok
        h_ok.rfile = io.BytesIO(raw)
        h_ok.close_connection = False
        self.assertEqual(h_ok._read_payload(), {"ok": True})

        msg_bad = email.message.Message()
        msg_bad.add_header("Content-Length", str(len(raw)))
        msg_bad.add_header("Content-Length", str(len(raw) + 1))
        h_bad = P.Handler.__new__(P.Handler)
        h_bad.command = "POST"
        h_bad.path = "/v1/responses"
        h_bad.headers = msg_bad
        h_bad.rfile = io.BytesIO(raw)
        h_bad.close_connection = False
        with self.assertRaises(P.BadJSON):
            h_bad._read_payload()
        self.assertTrue(h_bad.close_connection)

    def test_empty_and_whitespace_body_returns_empty_dict(self):
        h1 = self._make_handler(b"", {})
        self.assertEqual(h1._read_payload(), {})
        h2 = self._make_handler(b"   \r\n\t ", {"Content-Length": "7"})
        self.assertEqual(h2._read_payload(), {})

    def test_transfer_encoding_gzip_chunked_combined(self):
        raw = json.dumps({"te": "gzip+chunked"}).encode("utf-8")
        gz = gzip.compress(raw)
        wire = _chunked_encode([gz[:8], gz[8:]])
        h = self._make_handler(wire, {"Transfer-Encoding": "gzip, chunked"})
        self.assertEqual(h._read_payload(), {"te": "gzip+chunked"})

    def test_unsupported_transfer_encoding_rejected(self):
        h = self._make_handler(b"{}", {"Transfer-Encoding": "compress"})
        with self.assertRaises(P.UnsupportedEncoding):
            h._read_payload()
        self.assertTrue(h.close_connection)

    def test_allow_list_mode_with_gzip_list_payload(self):
        raw = json.dumps([{"uid": "u1"}, {"uid": "u2"}]).encode("utf-8")
        gz = gzip.compress(raw)
        h = self._make_handler(gz, {
            "Content-Length": str(len(gz)),
            "Content-Encoding": "gzip",
        }, path="/accounts/import")
        self.assertEqual(h._read_payload(allow_list=True), [{"uid": "u1"}, {"uid": "u2"}])

    def test_multi_member_gzip_decoded_completely(self):
        """RFC 1952 concatenated gzip members must not drop trailing members."""
        part1 = gzip.compress(b'{"multi":')
        part2 = gzip.compress(b'true,"count":2}')
        combined = part1 + part2
        h = self._make_handler(combined, {
            "Content-Length": str(len(combined)),
            "Content-Encoding": "gzip",
        })
        self.assertEqual(h._read_payload(), {"multi": True, "count": 2})

    def test_multi_member_gzip_bomb_enforces_cumulative_limit(self):
        part1 = gzip.compress(b'{"a":"' + b"x" * 700)
        part2 = gzip.compress(b"y" * 700 + b'"}')
        combined = part1 + part2
        h = self._make_handler(combined, {
            "Content-Length": str(len(combined)),
            "Content-Encoding": "gzip",
        })
        with self.assertRaises(P.BodyTooLarge):
            h._read_payload(max_bytes=1024)
        self.assertTrue(h.close_connection)

    def test_truncated_zstd_frame_raises_bad_json_not_empty_dict(self):
        raw = json.dumps({"model": "MiniMax-M4", "input": "hello" * 5}).encode("utf-8")
        zs = _zstd_compress(raw, omit_content_size=True)
        for cut in (1, 3):
            h = self._make_handler(zs[:-cut], {
                "Content-Length": str(len(zs) - cut),
                "Content-Encoding": "zstd",
            })
            with self.assertRaises(P.BadJSON, msg=f"truncated zstd (cut={cut}) must fail"):
                h._read_payload()
            self.assertTrue(h.close_connection)

    def test_valid_empty_zstd_frame_returns_empty_dict(self):
        zs = _zstd_compress(b"", omit_content_size=False)
        h = self._make_handler(zs, {
            "Content-Length": str(len(zs)),
            "Content-Encoding": "zstd",
        })
        self.assertEqual(h._read_payload(), {})

    def test_chunked_eof_after_zero_chunk_without_final_crlf_rejected(self):
        h = self._make_handler(b"2\r\n{}\r\n0\r\n", {"Transfer-Encoding": "chunked"})
        with self.assertRaises(P.BadJSON):
            h._read_payload()
        self.assertTrue(h.close_connection)

    def test_transfer_encoding_and_content_length_together_marks_close_connection(self):
        wire = _chunked_encode([b'{"ok":true}'])
        h = self._make_handler(wire, {
            "Transfer-Encoding": "chunked",
            "Content-Length": "999",
        })
        self.assertEqual(h._read_payload(), {"ok": True})
        self.assertTrue(h.close_connection)

    def test_memory_error_during_json_parse_returns_503_not_400(self):
        raw = b'{"model":"MiniMax-M4"}'
        h = self._make_handler(raw, {"Content-Length": str(len(raw))})
        recorded = []
        h._error = lambda code, msg, etype="invalid_request_error": recorded.append((code, msg, etype))
        with unittest.mock.patch.object(P.json, "loads", side_effect=MemoryError("oom")):
            res = h._payload_or_error()
        self.assertIsNone(res)
        self.assertTrue(h.close_connection)
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0][0], 503)
        self.assertEqual(recorded[0][2], "server_error")
        self.assertNotIn("invalid JSON", recorded[0][1])

    def test_memory_error_during_body_read_returns_503_not_400(self):
        h = self._make_handler(b"", {"Content-Length": "1024"})
        recorded = []
        h._error = lambda code, msg, etype="invalid_request_error": recorded.append((code, msg, etype))
        h.rfile = unittest.mock.MagicMock()
        h.rfile.read.side_effect = MemoryError("oom read")
        res = h._payload_or_error()
        self.assertIsNone(res)
        self.assertTrue(h.close_connection)
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0][0], 503)
        self.assertEqual(recorded[0][2], "server_error")

    def test_large_utf8_bom_emoji_payload_parses_via_low_memory_path(self):
        big_b64 = "A" * (1200 * 1024)
        payload = {"model": "MiniMax-M4", "note": "中文🎨✅", "img": big_b64}
        raw = b"\xef\xbb\xbf" + json.dumps(payload, ensure_ascii=False).encode("utf-8")
        h = self._make_handler(raw, {"Content-Length": str(len(raw))})
        parsed = h._read_payload()
        self.assertEqual(parsed["model"], "MiniMax-M4")
        self.assertEqual(parsed["note"], "中文🎨✅")
        self.assertEqual(len(parsed["img"]), len(big_b64))

    def test_large_invalid_json_payload_still_raises_bad_json(self):
        raw = b'{"img":"' + (b"A" * (1200 * 1024))
        h = self._make_handler(raw, {"Content-Length": str(len(raw))})
        with self.assertRaises(P.BadJSON):
            h._read_payload()
        self.assertTrue(h.close_connection)

    @unittest.skipIf(_zstandard is None, "zstandard not installed")
    def test_memory_error_during_zstd_decompress_returns_503_not_400(self):
        zs = _zstd_compress(b'{"ok":true}')
        h = self._make_handler(zs, {
            "Content-Length": str(len(zs)),
            "Content-Encoding": "zstd",
        })
        recorded = []
        h._error = lambda code, msg, etype="invalid_request_error": recorded.append((code, msg, etype))
        with unittest.mock.patch.object(_zstandard, "ZstdDecompressor", side_effect=MemoryError("oom zstd")):
            res = h._payload_or_error()
        self.assertIsNone(res)
        self.assertTrue(h.close_connection)
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0][0], 503)
        self.assertEqual(recorded[0][2], "server_error")

    def test_memory_error_during_post_handler_returns_503_not_crash(self):
        h = self._make_handler(b"{}", {"Content-Length": "2"})
        h.path = "/v1/responses"
        recorded = []
        h._error = lambda code, msg, etype="invalid_request_error": recorded.append((code, msg, etype))
        h._do_POST_inner = unittest.mock.MagicMock(side_effect=MemoryError("oom post"))
        h.do_POST()
        self.assertTrue(h.close_connection)
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0][0], 503)
        self.assertEqual(recorded[0][2], "server_error")

    def test_is_blank_bytes_fast_path(self):
        self.assertTrue(P._is_blank_bytes(b""))
        self.assertTrue(P._is_blank_bytes(bytearray(b"  \r\n\t ")))
        self.assertFalse(P._is_blank_bytes(bytearray(b'{"a":1}')))
        self.assertFalse(P._is_blank_bytes(bytearray(b'  {"a":1}  ')))


class HttpBodyServerIntegrationTests(unittest.TestCase):
    """End-to-end tests against a real ThreadingHTTPServer on loopback."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _DummyHandler)
        cls.port = cls.server.server_port
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def test_http11_zstd_and_gzip_keepalive_sequence(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            # 1) gzip request
            p1 = json.dumps({"seq": 1, "model": "MiniMax-M4"}).encode("utf-8")
            gz1 = gzip.compress(p1)
            conn.request("POST", "/v1/responses", body=gz1, headers={
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
                "Content-Length": str(len(gz1)),
            })
            r1 = conn.getresponse()
            d1 = json.loads(r1.read().decode("utf-8"))
            self.assertEqual(r1.status, 200)
            self.assertEqual(d1["echo"]["seq"], 1)

            # 2) zstd request on SAME keep-alive connection
            if _zstandard is not None:
                p2 = json.dumps({"seq": 2, "model": "MiniMax-M4"}).encode("utf-8")
                zs2 = _zstd_compress(p2, omit_content_size=True)
                conn.request("POST", "/v1/responses", body=zs2, headers={
                    "Content-Type": "application/json",
                    "Content-Encoding": "zstd",
                    "Content-Length": str(len(zs2)),
                })
                r2 = conn.getresponse()
                d2 = json.loads(r2.read().decode("utf-8"))
                self.assertEqual(r2.status, 200)
                self.assertEqual(d2["echo"]["seq"], 2)
        finally:
            conn.close()

    def test_http11_chunked_followed_by_plain_on_same_keepalive_socket(self):
        """Chunked request with trailers must leave keep-alive stream aligned for next request."""
        p1 = json.dumps({"seq": "chunked-1"}).encode("utf-8")
        p2 = json.dumps({"seq": "plain-2"}).encode("utf-8")
        wire1 = _chunked_encode([p1[:6], p1[6:]], trailers={"X-End": "1"})
        req1 = (
            b"POST /v1/responses HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Content-Type: application/json\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"\r\n"
        ) + wire1
        req2 = (
            b"POST /v1/responses HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: " + str(len(p2)).encode("ascii") + b"\r\n"
            b"Connection: close\r\n"
            b"\r\n"
        ) + p2

        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(req1)
            resp1 = http.client.HTTPResponse(sock)
            resp1.begin()
            body1 = json.loads(resp1.read().decode("utf-8"))
            self.assertEqual(resp1.status, 200)
            self.assertEqual(body1["echo"]["seq"], "chunked-1")

            # Send second request on the SAME TCP connection
            sock.sendall(req2)
            resp2 = http.client.HTTPResponse(sock)
            resp2.begin()
            body2 = json.loads(resp2.read().decode("utf-8"))
            self.assertEqual(resp2.status, 200)
            self.assertEqual(body2["echo"]["seq"], "plain-2")

    def test_chunked_plus_gzip_combined(self):
        p = json.dumps({"combo": "chunked+gzip"}).encode("utf-8")
        gz = gzip.compress(p)
        wire = _chunked_encode([gz[:10], gz[10:]])
        req = (
            b"POST /v1/responses HTTP/1.1\r\n"
            b"Host: 127.0.0.1\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Encoding: gzip\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"Connection: close\r\n"
            b"\r\n"
        ) + wire
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(req)
            resp = http.client.HTTPResponse(sock)
            resp.begin()
            body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 200)
            self.assertEqual(body["echo"]["combo"], "chunked+gzip")

    def test_unsupported_encoding_returns_415_and_connection_close(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/v1/responses", body=b"abc", headers={
                "Content-Type": "application/json",
                "Content-Encoding": "unknown-codec",
                "Content-Length": "3",
            })
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 415)
            self.assertEqual(resp.getheader("Connection"), "close")
            self.assertIn("unknown-codec", body["error"]["message"])
        finally:
            conn.close()

    def test_early_return_post_with_unread_body_sets_connection_close(self):
        """A POST to a 404 route with a body must close connection so unread bytes cannot poison keep-alive."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            payload = b'{"secret":"never-read"}'
            conn.request("POST", "/v1/does-not-exist", body=payload, headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(payload)),
            })
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 404)
            self.assertEqual((resp.getheader("Connection") or "").lower(), "close")
        finally:
            conn.close()

    def test_bad_json_logs_diagnostic_without_leaking_secret_body(self):
        logged = []
        with mock.patch.object(P, "log", side_effect=lambda msg, **kw: logged.append(str(msg))):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:
                bad = b'{"secret_token":"sk-SUPER-SECRET-999", broken'
                conn.request("POST", "/v1/responses", body=bad, headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer sk-HEADER-SECRET-888",
                    "Content-Length": str(len(bad)),
                })
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 400)
                self.assertEqual((resp.getheader("Connection") or "").lower(), "close")
            finally:
                conn.close()
        joined = "\n".join(logged)
        self.assertIn("400", joined)
        self.assertIn("/v1/responses", joined)
        self.assertNotIn("sk-SUPER-SECRET-999", joined)
        self.assertNotIn("sk-HEADER-SECRET-888", joined)

    def test_models_refresh_invalid_json_sends_single_400_response(self):
        """POST /models/refresh with bad JSON must NOT send a second HTTP 200 response."""
        with mock.patch.object(_DummyHandler, "_panel_ok", return_value=True):
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
                sock.sendall(
                    b"POST /models/refresh HTTP/1.1\r\n"
                    b"Host: 127.0.0.1\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Content-Length: 4\r\n"
                    b"Connection: close\r\n"
                    b"\r\n"
                    b"{bad"
                )
                chunks = []
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    chunks.append(chunk)
        raw_resp = b"".join(chunks)
        self.assertEqual(raw_resp.count(b"HTTP/1.1 "), 1, f"duplicate HTTP response: {raw_resp[:300]!r}")
        self.assertTrue(raw_resp.startswith(b"HTTP/1.1 400 "))


if __name__ == "__main__":
    unittest.main()
