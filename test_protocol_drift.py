# -*- coding: utf-8 -*-
"""Phase 4 TDD tests: remote catalog drift detection, protocol drift inspection,
GET /diagnostics/drift auth, GET /models/discovery enrichment, and catalog_only isolation."""

import hashlib
import http.client
import json
import math
import os
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

import trae_catalog
import trae_proxy as P
import trae_stats
import trae_tasks


def _write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _sha256_file(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class TestProtocolDrift(unittest.TestCase):
    def test_missing_usage_file_returns_clean_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = trae_stats.compute_protocol_drift(usage_dir=tmp, window_hours=24, max_rows=1000, ttl=0)
            self.assertTrue(res["ok"])
            self.assertEqual(res["scanned_rows"], 0)
            self.assertFalse(res["drift_detected"])
            self.assertEqual(res["alerts"], [])
            self.assertFalse(res["content_moderation"]["is_protocol_drift"])
            self.assertEqual(res["content_moderation"]["count"], 0)
            self.assertEqual(res["cache_zero_streaks"], {})

    def test_excludes_no_usable_account_and_429_busy(self):
        now = 1770000000.0
        rows = [
            {"at": now - 60, "model": "deepseek-v4.1-flash", "error": True, "status": 503,
             "message": "no usable account for realm 'cn': all are disabled, cooling down"},
            {"at": now - 50, "model": "deepseek-v4.1-flash", "error": True, "status": 429,
             "message": "Too Many Requests: account busy"},
            {"at": now - 40, "model": "deepseek-v4.1-flash", "error": True, "status": 429,
             "message": "rate_limit_exceeded"},
            {"at": now - 30, "model": "deepseek-v4.1-flash", "error": True, "status": 503,
             "message": "no usable account (pool empty)"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            _write_jsonl(os.path.join(tmp, "usage.jsonl"), rows)
            res = trae_stats.compute_protocol_drift(usage_dir=tmp, window_hours=24, max_rows=100, now=now, ttl=0)
            self.assertTrue(res["ok"])
            self.assertFalse(res["drift_detected"])
            self.assertEqual(res["alerts"], [])
            self.assertEqual(res["excluded_noise"]["no_usable_account"], 2)
            self.assertEqual(res["excluded_noise"]["rate_limit_429"], 2)
            self.assertEqual(res["buckets"]["param_or_model_errors"]["count"], 0)
            self.assertEqual(res["buckets"]["upstream_502_or_tool"]["count"], 0)

    def test_separates_979_content_moderation_from_protocol_drift(self):
        now = 1770000000.0
        rows = [
            {"at": now - 100, "model": "deepseek-v4.1-flash", "error": True, "status": 400,
             "engine": "v3", "message": "upstream code=979 input sensitive content"},
            {"at": now - 90, "model": "deepseek-v4.1-flash", "error": True, "status": 400,
             "engine": "v5", "message": "content_policy_rejected: blocked"},
            {"at": now - 80, "model": "glm-5.3", "error": True, "status": 400,
             "engine": "solo", "message": "DataInspectionFailed: content_filter"},
            {"at": now - 70, "model": "glm-5.3", "error": True, "status": 502,
             "engine": "v3", "message": "upstream 502 Bad Gateway req_id=979"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            _write_jsonl(os.path.join(tmp, "usage.jsonl"), rows)
            res = trae_stats.compute_protocol_drift(usage_dir=tmp, window_hours=24, max_rows=100, now=now, ttl=0)
            self.assertTrue(res["ok"])
            cm = res["content_moderation"]
            self.assertFalse(cm["is_protocol_drift"])
            self.assertEqual(cm["count"], 3)
            self.assertEqual(cm["by_engine"].get("v3"), 1)
            self.assertEqual(cm["by_engine"].get("v5"), 1)
            self.assertEqual(cm["by_engine"].get("solo"), 1)
            self.assertEqual(res["buckets"]["param_or_model_errors"]["count"], 0)
            self.assertEqual(res["buckets"]["upstream_502_or_tool"]["count"], 1)
            self.assertFalse(res["drift_detected"], "single 502 with req_id=979 stays below spike threshold and is not moderation")

    def test_only_979_content_moderation_does_not_set_drift_detected(self):
        now = 1770000000.0
        rows = [
            {"at": now - 10, "model": "m1", "error": True, "status": 400,
             "message": "upstream code=979 input sensitive content"},
            {"at": now - 5, "model": "m1", "error": True, "status": 979,
             "message": "blocked"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            _write_jsonl(os.path.join(tmp, "usage.jsonl"), rows)
            res = trae_stats.compute_protocol_drift(usage_dir=tmp, window_hours=24, max_rows=100, now=now, ttl=0)
            self.assertFalse(res["drift_detected"])
            self.assertEqual(res["alerts"], [])
            self.assertEqual(res["content_moderation"]["count"], 2)

    def test_detects_protocol_buckets_and_engine_breakdown(self):
        now = 1770000000.0
        rows = [
            {"at": now - 120, "model": "deepseek-v4.1-flash", "error": True, "status": 400,
             "engine": "v5", "message": "error code 4000105: missing history count exceeded"},
            {"at": now - 110, "model": "glm-5.3", "error": True, "status": 400,
             "engine": "v3", "message": "4001 invalid param: unknown field foo"},
            {"at": now - 100, "model": "unknown-m", "error": True, "status": 400,
             "engine": "v3", "message": "code 4023 model_unknown"},
            {"at": now - 90, "model": "deepseek-v4.1-flash", "error": True, "status": 502,
             "engine": "v5", "message": "upstream 502 Bad Gateway TLB"},
            {"at": now - 80, "model": "deepseek-v4.1-flash", "error": True, "status": 500,
             "engine": "solo", "message": "4027 tool call failed"},
            {"at": now - 70, "model": "deepseek-v4.1-flash", "error": True, "status": 502,
             "engine": "v5", "message": "chat stream returned empty content (reasoning only; finish=stop)"},
            {"at": now - 60, "model": "deepseek-v4.1-flash", "error": True, "status": 502,
             "engine": "v5", "message": "solo returned empty content"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            _write_jsonl(os.path.join(tmp, "usage.jsonl"), rows)
            res = trae_stats.compute_protocol_drift(usage_dir=tmp, window_hours=24, max_rows=100, now=now, ttl=0)
            self.assertTrue(res["ok"])
            self.assertTrue(res["drift_detected"])
            b = res["buckets"]
            self.assertEqual(b["history_errors"]["count"], 1)
            self.assertEqual(b["history_errors"]["by_engine"]["v5"], 1)
            self.assertEqual(b["param_or_model_errors"]["count"], 2)
            self.assertEqual(b["param_or_model_errors"]["by_engine"]["v3"], 2)
            self.assertEqual(b["upstream_502_or_tool"]["count"], 2)
            self.assertEqual(b["upstream_502_or_tool"]["by_model"]["deepseek-v4.1-flash"], 2)
            self.assertEqual(b["empty_stream"]["count"], 2)
            self.assertIn("v5", res["engines"])
            self.assertIn("v3", res["engines"])
            self.assertIn("solo", res["engines"])
            alert_keys = {a["bucket"] for a in res["alerts"]}
            self.assertIn("history_errors", alert_keys)
            self.assertIn("param_or_model_errors", alert_keys)
            self.assertIn("empty_stream", alert_keys)
            self.assertIn("upstream_502_or_tool", alert_keys)

    def test_cache_zero_streak_strict_conditions(self):
        now = 1770000000.0
        rows = []
        # Model A: 10 consecutive cached_reported=True, prompt>=10000, cached=0 -> FLAGGED
        for i in range(10):
            rows.append({
                "at": now - 500 + i, "model": "model-a", "engine": "v5",
                "prompt_tokens": 20000, "cached_tokens": 0, "cached_reported": True,
            })
        # Model B: 10 zero rows followed by 1 cache hit -> NOT flagged (current streak = 0)
        for i in range(10):
            rows.append({
                "at": now - 400 + i, "model": "model-b", "engine": "v5",
                "prompt_tokens": 20000, "cached_tokens": 0, "cached_reported": True,
            })
        rows.append({
            "at": now - 380, "model": "model-b", "engine": "v5",
            "prompt_tokens": 20000, "cached_tokens": 4096, "cached_reported": True,
        })
        # Model C: 12 rows with cached_reported=False -> NOT flagged
        for i in range(12):
            rows.append({
                "at": now - 300 + i, "model": "model-c", "engine": "v5",
                "prompt_tokens": 50000, "cached_tokens": 0, "cached_reported": False,
            })
        # Model D: 12 rows with prompt_tokens < 10000 -> NOT flagged
        for i in range(12):
            rows.append({
                "at": now - 200 + i, "model": "model-d", "engine": "v5",
                "prompt_tokens": 9999, "cached_tokens": 0, "cached_reported": True,
            })
        # Model E: 9 rows with cached_reported=True, prompt>=10000, cached=0 -> NOT flagged (<10)
        for i in range(9):
            rows.append({
                "at": now - 100 + i, "model": "model-e", "engine": "v5",
                "prompt_tokens": 15000, "cached_tokens": 0, "cached_reported": True,
            })
        # Model F: 12 rows with cached_reported missing (None) -> NOT flagged
        for i in range(12):
            rows.append({
                "at": now - 50 + i, "model": "model-f", "engine": "v3",
                "prompt_tokens": 15000, "cached_tokens": 0,
            })

        with tempfile.TemporaryDirectory() as tmp:
            _write_jsonl(os.path.join(tmp, "usage.jsonl"), rows)
            res = trae_stats.compute_protocol_drift(usage_dir=tmp, window_hours=24, max_rows=1000, now=now, ttl=0)
            self.assertTrue(res["drift_detected"])
            streaks = res["cache_zero_streaks"]
            self.assertTrue(streaks["model-a"]["flagged"])
            self.assertEqual(streaks["model-a"]["current_streak"], 10)
            self.assertFalse(streaks["model-b"]["flagged"])
            self.assertEqual(streaks["model-b"]["current_streak"], 0)
            self.assertEqual(streaks["model-b"]["max_streak"], 10)
            self.assertNotIn("model-c", streaks)
            self.assertNotIn("model-d", streaks)
            self.assertFalse(streaks["model-e"]["flagged"])
            self.assertEqual(streaks["model-e"]["current_streak"], 9)
            self.assertNotIn("model-f", streaks)
            streak_alerts = [a for a in res["alerts"] if a["bucket"] == "cache_zero_streak"]
            self.assertEqual(len(streak_alerts), 1)
            self.assertIn("model-a", streak_alerts[0]["message"])

    def test_window_hours_max_rows_and_readonly_usage_file(self):
        now = 1770000000.0
        rows = [
            # Too old (outside 2h window)
            {"at": now - 3 * 3600, "model": "m1", "error": True, "status": 400, "message": "4000105 old"},
            # Inside 2h window, will be cut off by max_rows=2
            {"at": now - 100, "model": "m1", "error": True, "status": 400, "message": "4001 dropped"},
            # Inside last 2 rows
            {"at": now - 20, "model": "m1", "prompt_tokens": 100, "cached_tokens": 0, "cached_reported": False},
            {"at": now - 10, "model": "m1", "prompt_tokens": 100, "cached_tokens": 0, "cached_reported": False},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "usage.jsonl")
            _write_jsonl(path, rows)
            before_hash = _sha256_file(path)
            res = trae_stats.compute_protocol_drift(usage_dir=tmp, window_hours=2, max_rows=2, now=now, ttl=0)
            after_hash = _sha256_file(path)
            self.assertEqual(before_hash, after_hash, "usage.jsonl must remain untouched")
            self.assertEqual(res["scanned_rows"], 2)
            self.assertFalse(res["drift_detected"])

    def test_cache_invalidates_when_usage_log_changes(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "usage.jsonl")
            _write_jsonl(path, [{"at": now - 5, "model": "m1", "prompt_tokens": 100}])
            r1 = trae_stats.compute_protocol_drift(usage_dir=tmp, window_hours=24, max_rows=100, ttl=60)
            self.assertFalse(r1["drift_detected"])
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "at": time.time(), "model": "m1", "error": True, "status": 400,
                    "message": "4000105 missing history",
                }) + "\n")
            r2 = trae_stats.compute_protocol_drift(usage_dir=tmp, window_hours=24, max_rows=100, ttl=60)
            self.assertTrue(r2["drift_detected"])

    def test_gateway_502_wrapper_4027_and_truncated_moderation(self):
        now = 1770000000.0
        rows = [
            # Gateway wraps unrelated upstream app errors with HTTP status 502
            {"at": now - 90, "model": "MiniMax-M4", "error": True, "status": 502,
             "message": "v5 error 4000013: reasoning content loop detected"},
            {"at": now - 80, "model": "MiniMax-M4", "error": True, "status": 502,
             "message": "v5 error 5300001: tool source already answered"},
            {"at": now - 70, "model": "MiniMax-M4", "error": True, "status": 502,
             "message": "v3 agent error 4031: v3 agent error"},
            # Real 4027 containing inner JSON "invalid params" must NOT double-count in param_or_model_errors
            {"at": now - 60, "model": "MiniMax-M4", "error": True, "status": 502,
             "message": 'solo error 4027: tool call failed: {"type":"error","error":{"type":"bad_request_error","message":"invalid params, tool call result does not follow tool call (2013)"}}'},
            # Real 502 / TLB
            {"at": now - 50, "model": "Kuka-T", "error": True, "status": 502,
             "message": "v5 Kuka-T HTTP 502: <html><title>502 Bad Gateway</title><center>TLB</center></html>"},
            # Truncated input_sensitive_content finish reason must go to content_moderation, not empty_stream
            {"at": now - 40, "model": "DeepSeek-V4.1-Flash", "error": True, "status": 502,
             "message": "v5/generate returned empty content (events: context_config,request_completion; finish=input_sens"},
            # Real 502 wrapped with req_id=502 should NOT match
            {"at": now - 30, "model": "m1", "error": True, "status": 500,
             "message": "internal error req_id=502"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            _write_jsonl(os.path.join(tmp, "usage.jsonl"), rows)
            res = trae_stats.compute_protocol_drift(usage_dir=tmp, window_hours=24, max_rows=100, now=now, ttl=0)
            self.assertEqual(res["buckets"]["param_or_model_errors"]["count"], 0,
                             "4027 embedded invalid params must not double-count into param_or_model_errors")
            self.assertEqual(res["buckets"]["upstream_502_or_tool"]["count"], 2,
                             "only real 4027 + 502/TLB should count, not 4000013/5300001/4031/req_id=502")
            self.assertEqual(res["buckets"]["upstream_502_or_tool"]["tool_4027_count"], 1)
            self.assertEqual(res["buckets"]["empty_stream"]["count"], 0,
                             "truncated finish=input_sens must be classified as content_moderation")
            self.assertEqual(res["content_moderation"]["count"], 1)

    def test_non_finite_window_and_max_rows_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            for wh in ("nan", "inf", "-inf", -5):
                res = trae_stats.compute_protocol_drift(usage_dir=tmp, window_hours=wh, max_rows=0, ttl=0)
                self.assertTrue(res["ok"])
                self.assertTrue(math.isfinite(res["window_hours"]))
                self.assertGreaterEqual(res["window_hours"], 0.1)


class TestCatalogDriftRefresh(unittest.TestCase):
    def _make_account(self, realm="cn"):
        return types.SimpleNamespace(
            realm=realm,
            uid="SECRET-UID-999999",
            email="secret@example.com",
            access_token="eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.SECRETTOKENPAYLOAD.SIGNATURESECRET12345",
            cookies="sessionid=SECRETCOOKIE987654321",
            name="acct-1",
        )

    def test_load_catalog_drift_missing_or_corrupted(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(trae_tasks.load_catalog_drift(tmp), {})
            bad = os.path.join(tmp, "catalog_drift.json")
            with open(bad, "w", encoding="utf-8") as fh:
                fh.write("{corrupted json")
            self.assertEqual(trae_tasks.load_catalog_drift(tmp), {})

    def test_poll_hours_zero_disables_remote_polling(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_client = types.SimpleNamespace(
                fetch_model_list=mock.Mock(return_value=[]),
                fetch_remote_models=mock.Mock(return_value=[]),
            )
            with mock.patch.dict(os.environ, {"TRAE_PROXY_USAGE_DIR": tmp, "TRAE_REMOTE_CATALOG_POLL_HOURS": "0"}), \
                 mock.patch.object(trae_tasks, "_client_module", return_value=fake_client):
                trae_tasks.task_catalog_refresh(accounts=[self._make_account("cn")], trigger="test", force=True)
            fake_client.fetch_remote_models.assert_not_called()
            self.assertFalse(os.path.exists(os.path.join(tmp, "catalog_drift.json")))

    def test_skips_intl_realm_for_remote_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_client = types.SimpleNamespace(
                fetch_model_list=mock.Mock(side_effect=RuntimeError("403")),
                fetch_remote_models=mock.Mock(return_value=[]),
            )
            with mock.patch.dict(os.environ, {"TRAE_PROXY_USAGE_DIR": tmp, "TRAE_REMOTE_CATALOG_POLL_HOURS": "12"}), \
                 mock.patch.object(trae_tasks, "_client_module", return_value=fake_client):
                trae_tasks.task_catalog_refresh(accounts=[self._make_account("intl")], trigger="test", force=True)
            fake_client.fetch_remote_models.assert_not_called()

    def test_respects_poll_interval_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            drift_path = os.path.join(tmp, "catalog_drift.json")
            with open(drift_path, "w", encoding="utf-8") as fh:
                json.dump({"realm": "cn", "fetched_at": time.time() - 60, "added": [], "removed": [], "rate_changed": []}, fh)
            fake_client = types.SimpleNamespace(
                fetch_model_list=mock.Mock(return_value=[]),
                fetch_remote_models=mock.Mock(return_value=[]),
            )
            with mock.patch.dict(os.environ, {"TRAE_PROXY_USAGE_DIR": tmp, "TRAE_REMOTE_CATALOG_POLL_HOURS": "12"}), \
                 mock.patch.object(trae_tasks, "_client_module", return_value=fake_client):
                trae_tasks.task_catalog_refresh(accounts=[self._make_account("cn")], trigger="scheduler")
                fake_client.fetch_remote_models.assert_not_called()
                trae_tasks.task_catalog_refresh(accounts=[self._make_account("cn")], trigger="manual", force=True)
                fake_client.fetch_remote_models.assert_called_once()

    def test_detects_added_removed_rate_changed_no_secrets_and_catalog_only_isolated(self):
        snap_models = [
            {"upstream_key": "shared-model", "display_name": "Shared-Model", "consumption_rate": 0.06, "chat": True, "available": True},
            {"upstream_key": "old-model-y", "display_name": "Old-Model-Y", "consumption_rate": 1.0, "chat": True, "available": True},
        ]
        remote_models = [
            {"name": "shared-model", "display_name": "Shared-Model", "features": {"consumption_rate": {"data": {"rate": 0.12}}}},
            {"name": "new-model-x", "display_name": "New-Model-X", "features": {"consumption_rate": {"data": {"rate": 0.5}}}},
        ]
        fake_client = types.SimpleNamespace(
            fetch_model_list=mock.Mock(return_value=[]),
            fetch_remote_models=mock.Mock(return_value=remote_models),
        )
        fake_catalog = types.SimpleNamespace(
            models_for_realm=mock.Mock(return_value=snap_models),
            snapshot_source=mock.Mock(return_value="test_snap"),
        )
        snap_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trae_catalog_cn.json")
        before_snap_hash = _sha256_file(snap_file)
        acct = self._make_account("cn")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"TRAE_PROXY_USAGE_DIR": tmp, "TRAE_REMOTE_CATALOG_POLL_HOURS": "12"}), \
                 mock.patch.object(trae_tasks, "_client_module", return_value=fake_client), \
                 mock.patch.object(trae_tasks, "_catalog_module", return_value=fake_catalog):
                res = trae_tasks.task_catalog_refresh(accounts=[acct], trigger="test", force=True)
            self.assertTrue(res["ok"])
            drift_path = os.path.join(tmp, "catalog_drift.json")
            self.assertTrue(os.path.isfile(drift_path))
            self.assertFalse(os.path.exists(drift_path + ".tmp"))
            with open(drift_path, encoding="utf-8") as fh:
                raw_text = fh.read()
            drift = json.loads(raw_text)
            self.assertEqual(drift["realm"], "cn")
            self.assertEqual(drift["added"], ["new-model-x"])
            self.assertEqual(drift["removed"], ["old-model-y"])
            self.assertEqual(len(drift["rate_changed"]), 1)
            self.assertEqual(drift["rate_changed"][0]["key"], "shared-model")
            self.assertEqual(drift["rate_changed"][0]["old"], 0.06)
            self.assertEqual(drift["rate_changed"][0]["new"], 0.12)
            self.assertEqual(drift["error"], "")
            self.assertIsInstance(drift["fetched_at"], (int, float))
            # Secret hygiene
            for secret in (acct.access_token, acct.cookies, acct.uid, acct.email):
                self.assertNotIn(secret, raw_text)
            # Snapshot untouched
            self.assertEqual(before_snap_hash, _sha256_file(snap_file))
            # Remote-only model never enters live catalog inference aliases
            self.assertIsNone(trae_catalog._entry_by_key("cn", "new-model-x"))
            self.assertNotEqual(trae_catalog.model_entry("new-model-x", realm="cn").get("available"), True)

    def test_remote_error_scrubs_secrets(self):
        jwt_head = "eyJhbGciOiJIUzI1NiJ9"
        jwt_body = "SuperSecretPayloadValue1234567890"
        jwt_sig = "SigValue987654321"
        secret_tok = "%s.%s.%s" % (jwt_head, jwt_body, jwt_sig)
        fake_client = types.SimpleNamespace(
            fetch_model_list=mock.Mock(return_value=[]),
            fetch_remote_models=mock.Mock(side_effect=RuntimeError("boom token=" + secret_tok)),
        )
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"TRAE_PROXY_USAGE_DIR": tmp, "TRAE_REMOTE_CATALOG_POLL_HOURS": "12"}), \
                 mock.patch.object(trae_tasks, "_client_module", return_value=fake_client):
                trae_tasks.task_catalog_refresh(accounts=[self._make_account("cn")], trigger="test", force=True)
            drift = trae_tasks.load_catalog_drift(tmp)
            self.assertTrue(drift.get("error"))
            dumped = json.dumps(drift)
            for part in (secret_tok, jwt_head, jwt_body, jwt_sig):
                self.assertNotIn(part, dumped)

    def test_remote_error_preserves_fetched_at_and_tracks_last_attempt_at(self):
        old_ts = time.time() - 24 * 3600
        with tempfile.TemporaryDirectory() as tmp:
            drift_path = os.path.join(tmp, "catalog_drift.json")
            with open(drift_path, "w", encoding="utf-8") as fh:
                json.dump({
                    "realm": "cn", "source": "fetch_remote_models", "fetched_at": old_ts,
                    "added": ["prev-new"], "removed": [], "rate_changed": [], "remote_count": 5,
                }, fh)
            fake_client = types.SimpleNamespace(
                fetch_model_list=mock.Mock(return_value=[]),
                fetch_remote_models=mock.Mock(side_effect=RuntimeError("upstream 500")),
            )
            with mock.patch.dict(os.environ, {"TRAE_PROXY_USAGE_DIR": tmp, "TRAE_REMOTE_CATALOG_POLL_HOURS": "12"}), \
                 mock.patch.object(trae_tasks, "_client_module", return_value=fake_client):
                trae_tasks.task_catalog_refresh(accounts=[self._make_account("cn")], trigger="scheduler")
                drift = trae_tasks.load_catalog_drift(tmp)
                self.assertEqual(drift["fetched_at"], old_ts)
                self.assertIsInstance(drift.get("last_attempt_at"), (int, float))
                self.assertGreater(drift["last_attempt_at"], old_ts)
                self.assertEqual(drift["added"], ["prev-new"])
                # Subsequent non-force call must respect last_attempt_at cooldown
                fake_client.fetch_remote_models.reset_mock()
                trae_tasks.task_catalog_refresh(accounts=[self._make_account("cn")], trigger="scheduler")
                fake_client.fetch_remote_models.assert_not_called()

    def test_remote_error_with_no_prior_success_leaves_fetched_at_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_client = types.SimpleNamespace(
                fetch_model_list=mock.Mock(return_value=[]),
                fetch_remote_models=mock.Mock(side_effect=RuntimeError("upstream timeout")),
            )
            with mock.patch.dict(os.environ, {"TRAE_PROXY_USAGE_DIR": tmp, "TRAE_REMOTE_CATALOG_POLL_HOURS": "12"}), \
                 mock.patch.object(trae_tasks, "_client_module", return_value=fake_client):
                trae_tasks.task_catalog_refresh(accounts=[self._make_account("cn")], trigger="scheduler")
            drift = trae_tasks.load_catalog_drift(tmp)
            self.assertIsNone(drift.get("fetched_at"))
            self.assertIsInstance(drift.get("last_attempt_at"), (int, float))

    def test_remote_poll_skips_diff_when_snapshot_unavailable(self):
        fake_client = types.SimpleNamespace(
            fetch_model_list=mock.Mock(return_value=[]),
            fetch_remote_models=mock.Mock(return_value=[{"name": "existing-model"}]),
        )
        fake_catalog = types.SimpleNamespace(
            models_for_realm=mock.Mock(side_effect=RuntimeError("snapshot read error")),
            snapshot_source=mock.Mock(return_value="broken"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"TRAE_PROXY_USAGE_DIR": tmp, "TRAE_REMOTE_CATALOG_POLL_HOURS": "12"}), \
                 mock.patch.object(trae_tasks, "_client_module", return_value=fake_client), \
                 mock.patch.object(trae_tasks, "_catalog_module", return_value=fake_catalog):
                trae_tasks.task_catalog_refresh(accounts=[self._make_account("cn")], trigger="test", force=True)
            drift = trae_tasks.load_catalog_drift(tmp)
            self.assertEqual(drift.get("added"), [])
            self.assertTrue(drift.get("error"))

    def test_remote_poll_hours_nan_uses_default_interval(self):
        with mock.patch.dict(os.environ, {"TRAE_REMOTE_CATALOG_POLL_HOURS": "nan"}):
            self.assertEqual(trae_tasks._remote_poll_interval_seconds(), 12.0 * 3600.0)
        with mock.patch.dict(os.environ, {"TRAE_REMOTE_CATALOG_POLL_HOURS": "inf"}):
            self.assertEqual(trae_tasks._remote_poll_interval_seconds(), 12.0 * 3600.0)

    def test_catalog_only_remote_model_isolated_in_merge_dynamic(self):
        merged = trae_catalog._merge_dynamic(
            "cn",
            [{"name": "brand-new-unverified-model", "display_name": "BrandNew", "status": True, "selectable": True}],
            "live",
        )
        entry = next(e for e in merged if e["upstream_key"] == "brand-new-unverified-model")
        self.assertTrue(entry["catalog_only"])
        self.assertFalse(entry["available"])


class TestDriftHttpEndpoints(unittest.TestCase):
    def test_diagnostics_drift_auth_and_discovery_enrichment(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            _write_jsonl(os.path.join(tmp, "usage.jsonl"), [
                {"at": now - 10, "model": "m1", "error": True, "status": 400, "engine": "v3",
                 "message": "979 input sensitive content"},
            ])
            drift_doc = {
                "realm": "cn",
                "source": "fetch_remote_models",
                "fetched_at": now - 30,
                "added": ["remote-new-1"],
                "removed": ["snap-old-1"],
                "rate_changed": [{"key": "m1", "display_name": "M1", "old": 0.1, "new": 0.2}],
                "error": "",
            }
            with open(os.path.join(tmp, "catalog_drift.json"), "w", encoding="utf-8") as fh:
                json.dump(drift_doc, fh)

            server = P.ThreadingHTTPServer(("127.0.0.1", 0), P.Handler)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            old_usage_dir = P.USAGE_DIR
            old_usage_log = P.USAGE_LOG
            old_stats_dir = trae_stats.USAGE_DIR
            old_stats_log = trae_stats.USAGE_LOG
            try:
                P.USAGE_DIR = tmp
                P.USAGE_LOG = os.path.join(tmp, "usage.jsonl")
                trae_stats.configure(usage_dir=tmp, log_path=P.USAGE_LOG)
                with mock.patch.object(P.PANEL, "valid", side_effect=lambda tok: tok == "good-panel-tok"), \
                     mock.patch.object(P, "_tray_token_ok", return_value=False), \
                     mock.patch.object(P, "API_KEY", ""):
                    # 1. Unauthenticated GET /diagnostics/drift -> 401
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn.request("GET", "/diagnostics/drift")
                    resp = conn.getresponse()
                    resp.read()
                    conn.close()
                    self.assertEqual(resp.status, 401)

                    # 2. Authenticated GET /diagnostics/drift -> 200
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn.request("GET", "/diagnostics/drift?window_hours=24&max_rows=500",
                                 headers={"X-Panel-Token": "good-panel-tok"})
                    resp = conn.getresponse()
                    body = json.loads(resp.read().decode("utf-8"))
                    conn.close()
                    self.assertEqual(resp.status, 200)
                    self.assertTrue(body["ok"])
                    self.assertFalse(body["drift_detected"])
                    self.assertEqual(body["content_moderation"]["count"], 1)
                    self.assertEqual(body["catalog_drift"]["added"], ["remote-new-1"])
                    self.assertEqual(body["catalog_drift"]["removed"], ["snap-old-1"])
                    self.assertEqual(len(body["catalog_drift"]["rate_changed"]), 1)

                    # 3. GET /models/discovery enriched with catalog_drift.json
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn.request("GET", "/models/discovery",
                                 headers={"X-Panel-Token": "good-panel-tok"})
                    resp = conn.getresponse()
                    disc = json.loads(resp.read().decode("utf-8"))
                    conn.close()
                    self.assertEqual(resp.status, 200)
                    cn = disc["realms"]["cn"]
                    self.assertEqual(cn["added"], ["remote-new-1"])
                    self.assertEqual(cn["removed"], ["snap-old-1"])
                    self.assertEqual(len(cn["rate_changed"]), 1)
                    self.assertIsInstance(cn["fetched_at"], (int, float))

                    # 4. Cached protocol drift report must not be mutated with catalog_drift
                    cached = trae_stats.compute_protocol_drift(usage_dir=tmp, window_hours=24, max_rows=500, ttl=60)
                    self.assertNotIn("catalog_drift", cached)
            finally:
                P.USAGE_DIR = old_usage_dir
                P.USAGE_LOG = old_usage_log
                trae_stats.configure(usage_dir=old_stats_dir, log_path=old_stats_log)
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
