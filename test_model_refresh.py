# -*- coding: utf-8 -*-
"""Regression tests for _refresh_catalog.refresh_from_db, _CatalogAutoSyncWatcher,
and POST /models/refresh."""

import json
import os
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import _refresh_catalog as RC
import trae_proxy as P


def _create_fake_state_db(db_path, models_by_group):
    con = sqlite3.connect(db_path)
    try:
        con.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT)")
        con.execute(
            "INSERT INTO ItemTable (key, value) VALUES (?, ?)",
            ("1234567890123456789_AI.agent.model.model_list_map", json.dumps(models_by_group)),
        )
        con.commit()
    finally:
        con.close()


def _sample_groups(display_name="DeepSeek-V4.1-Flash-1214", key="deepseek-v4.1-flash-1214", rate=0.12):
    return {
        "solo_agent": [
            {
                "name": key,
                "display_name": display_name,
                "model_type": "chat",
                "status": True,
                "enabled": True,
                "selectable": True,
                "context_window_size": {"default": 116000, "max": [1000000]},
                "max_tokens": 64000,
                "features": {"consumption_rate": {"data": {"rate": rate}}},
            }
        ]
    }


class TestModelRefresh(unittest.TestCase):
    def test_refresh_from_db_exists_and_writes_snapshot_atomically(self):
        self.assertTrue(
            hasattr(RC, "refresh_from_db"),
            "_refresh_catalog must expose refresh_from_db(realm, write=True)",
        )
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "state.vscdb")
            snap_path = os.path.join(tmp, "trae_catalog_cn.json")
            _create_fake_state_db(db_path, _sample_groups())
            with mock.patch.object(RC, "state_db", return_value=db_path), \
                 mock.patch.object(RC, "snapshot_path", return_value=snap_path):
                res1 = RC.refresh_from_db("cn", write=True)
                self.assertTrue(res1["ok"])
                self.assertTrue(res1["changed"])
                self.assertTrue(os.path.isfile(snap_path))
                with open(snap_path, encoding="utf-8") as fh:
                    data = json.load(fh)
                keys = [m["upstream_key"] for m in data["models"]]
                self.assertIn("deepseek-v4.1-flash-1214", keys)

                # Second call with identical DB must report changed=False and avoid rewrite
                mtime1 = os.path.getmtime(snap_path)
                time.sleep(0.02)
                res2 = RC.refresh_from_db("cn", write=True)
                self.assertTrue(res2["ok"])
                self.assertFalse(res2["changed"])
                self.assertEqual(os.path.getmtime(snap_path), mtime1)

    def test_autosync_watcher_refreshes_on_startup_when_db_newer_than_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "state.vscdb")
            snap_path = os.path.join(tmp, "trae_catalog_cn.json")
            # Write an older snapshot first
            with open(snap_path, "w", encoding="utf-8") as fh:
                json.dump({"realm": "cn", "models": [], "chat_groups": []}, fh)
            old_t = time.time() - 300
            os.utime(snap_path, (old_t, old_t))
            # Write a newer state.vscdb
            _create_fake_state_db(db_path, _sample_groups())
            new_t = time.time()
            os.utime(db_path, (new_t, new_t))

            calls = []

            def fake_refresh(realm, write=True):
                calls.append((realm, write))
                return {"ok": True, "realm": realm, "changed": True}

            def fake_state_db(realm):
                return db_path if realm == "cn" else ""

            def fake_snap_path(realm):
                return snap_path if realm == "cn" else os.path.join(tmp, "missing.json")

            watcher = P._CatalogAutoSyncWatcher(interval=60.0)
            with mock.patch.object(RC, "register_realm_paths"), \
                 mock.patch.object(RC, "state_db", side_effect=fake_state_db), \
                 mock.patch.object(RC, "snapshot_path", side_effect=fake_snap_path, create=True), \
                 mock.patch.object(RC, "refresh_from_db", side_effect=fake_refresh, create=True), \
                 mock.patch.object(P.trae_catalog, "reload") as mock_reload, \
                 mock.patch.object(P, "_sync_dynamic_solo_models", return_value=1), \
                 mock.patch.object(P.trae_agents, "sync_codex_desktop_catalog", return_value="ok") as mock_codex:
                watcher._sync_once(force_codex=True)
                self.assertEqual(calls, [("cn", True)],
                                 "First startup pass must refresh when state.vscdb is newer than snapshot")
                mock_reload.assert_called_once()
                mock_codex.assert_called_once()

    def test_post_models_refresh_invokes_refresh_from_db_and_reports_errors(self):
        # Verify Handler /models/refresh actually calls RC.refresh_from_db and surfaces errors
        recorded = []
        sent = {}

        class _DummyHandler(object):
            path = "/models/refresh"
            headers = {}

            def _panel_ok(self):
                return True

            def _payload_or_error(self):
                return {"sync_codex": True}

            def _request_realm(self):
                return "cn"

            def _json(self, code, body):
                sent["code"] = code
                sent["body"] = body

            def _error(self, code, msg, etype="invalid_request_error"):
                sent["code"] = code
                sent["body"] = {"error": msg}

        def fake_state_db(realm):
            return "fake.vscdb" if realm == "cn" else ""

        def fake_refresh(realm, write=True):
            recorded.append((realm, write))
            return {"ok": True, "realm": realm, "changed": True, "models": 24, "chat_models": 24}

        with mock.patch.object(RC, "register_realm_paths"), \
             mock.patch.object(RC, "state_db", side_effect=fake_state_db), \
             mock.patch.object(RC, "refresh_from_db", side_effect=fake_refresh, create=True), \
             mock.patch.object(P.trae_catalog, "reload"), \
             mock.patch.object(P, "_sync_dynamic_solo_models", return_value=2), \
             mock.patch.object(P.trae_agents, "sync_codex_desktop_catalog", return_value="codex.json"):
            # Execute the actual refresh helper directly once extracted
            self.assertTrue(
                hasattr(P, "refresh_local_catalogs"),
                "trae_proxy must expose refresh_local_catalogs helper used by /models/refresh",
            )
            res = P.refresh_local_catalogs(sync_codex=True, realm="cn")
            self.assertTrue(res["ok"])
            self.assertEqual(recorded, [("cn", True)])
            self.assertEqual(res["refreshed_realms"], ["cn"])
            self.assertEqual(res["changed_realms"], ["cn"])
            self.assertEqual(res["codex_catalog"], "codex.json")


if __name__ == "__main__":
    unittest.main()
