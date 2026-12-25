# -*- coding: utf-8 -*-
"""TDD tests for Phase 3: Trae CN client meta unification & zero-network hot reload."""

import builtins
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

import _refresh_catalog as RC
import trae_accounts
import trae_client
import trae_fingerprint
import trae_proxy
import trae_v5_client


def _write_product_json(path, app_version="3.4.38", date_str="2026-12-16T00:00:00.000Z", mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(
            {
                "appVersion": app_version,
                "version": "1.100.0",
                "date": date_str,
                "quality": "stable",
            },
            fh,
        )
    if mtime is not None:
        os.utime(path, (mtime, mtime))


class _DummyAccount(object):
    def __init__(self, uid="10001", token="tok_test_123"):
        self.uid = uid
        self.token = token
        self.extra = {}


class TestCnMetaRefresh(unittest.TestCase):
    def setUp(self):
        self._env_keys = (
            "TRAE_CN_IDE_VERSION",
            "TRAE_CN_VERSION_CODE",
            "TRAE_CN_USER_AGENT",
        )
        self._orig_env = {k: os.environ.get(k) for k in self._env_keys}
        for k in self._env_keys:
            os.environ.pop(k, None)
        self._orig_client_cn = dict(trae_client.REALMS["cn"])
        self._orig_accounts_cn = dict(trae_accounts.REALMS["cn"])
        self._orig_proxy_cn = dict(trae_proxy.TRAE_REALMS["cn"])
        self._orig_last_prod = dict(trae_client._CN_LAST_PROD)
        self._orig_meta_state = (
            {
                "sig": trae_client._CN_META_STATE["sig"],
                "env_sig": trae_client._CN_META_STATE["env_sig"],
                "meta": dict(trae_client._CN_META_STATE["meta"]),
            }
            if trae_client._CN_META_STATE is not None else None
        )

    def tearDown(self):
        for k, v in self._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        trae_client.REALMS["cn"].update(self._orig_client_cn)
        trae_accounts.REALMS["cn"].update(self._orig_accounts_cn)
        trae_proxy.TRAE_REALMS["cn"].update(self._orig_proxy_cn)
        with trae_client._CN_META_LOCK:
            trae_client._CN_LAST_PROD.clear()
            trae_client._CN_LAST_PROD.update(self._orig_last_prod)
            trae_client._CN_META_STATE = self._orig_meta_state
        if hasattr(trae_client, "refresh_cn_client_meta"):
            trae_client.refresh_cn_client_meta(force=True)

    def test_defaults_aligned_without_stale_versions(self):
        self.assertEqual(trae_client.IDE_VERSION_CODE, "20261216")
        self.assertNotEqual(trae_accounts.REALMS["cn"]["ua"], "Trae CN/3.4.3")
        self.assertNotEqual(trae_accounts.REALMS["cn"]["version_code"], "20260212")
        self.assertNotEqual(trae_accounts.REALMS["intl"]["version_code"], "20260212")
        self.assertNotEqual(trae_proxy.TRAE_REALMS["cn"]["ua"], "Trae CN/3.4.3")
        self.assertNotEqual(trae_proxy.TRAE_REALMS["cn"]["version_code"], "20260212")
        self.assertNotEqual(trae_proxy.TRAE_REALMS["intl"]["version_code"], "20260212")

        # Fallback path inside trae_proxy.trae_auth_headers must not emit 20260212
        orig_cfg = dict(trae_proxy.TRAE_REALMS["cn"])
        try:
            trae_proxy.TRAE_REALMS["cn"]["version_code"] = ""
            with mock.patch.object(trae_proxy, "_trae_client", None):
                hdrs = trae_proxy.trae_auth_headers(_DummyAccount(), "cn")
            self.assertEqual(hdrs["x-ide-version-code"], "20261216")
        finally:
            trae_proxy.TRAE_REALMS["cn"].update(orig_cfg)

    def test_product_json_candidates_and_path_helpers(self):
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = os.path.join(tmp, "Trae CN")
            prod = os.path.join(install_dir, "resources", "app", "product.json")
            cands = trae_client.cn_product_json_candidates(install_dir=install_dir)
            self.assertIn(prod, cands)
            self.assertEqual(cands[0], prod)
            with mock.patch.dict(
                os.environ,
                {"LOCALAPPDATA": "", "ProgramFiles": "", "ProgramFiles(x86)": ""},
            ):
                self.assertEqual(trae_client.cn_product_json_path(install_dir=install_dir), "")
                _write_product_json(prod, "3.4.40", "2026-12-20T00:00:00.000Z")
                self.assertEqual(trae_client.cn_product_json_path(install_dir=install_dir), prod)
            # Explicit install_dir product.json wins even when global env paths exist
            self.assertEqual(trae_client.cn_product_json_path(install_dir=install_dir), prod)

    def test_missing_product_json_does_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "does_not_exist", "product.json")
            res = trae_client.refresh_cn_client_meta(force=True, product_path=missing)
            self.assertIsInstance(res, dict)
            self.assertFalse(res["changed"])
            self.assertTrue(res["ide_version"])
            self.assertTrue(res["version_code"])
            self.assertTrue(res["ua"])

    def test_hot_reload_updates_realms_and_v3_v5_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            prod = os.path.join(tmp, "resources", "app", "product.json")
            base_t = time.time() - 60
            _write_product_json(prod, "3.4.38", "2026-12-16T00:00:00.000Z", mtime=base_t)

            with mock.patch.object(trae_client, "cn_product_json_path", return_value=prod):
                res1 = trae_proxy._detect_trae_cn_client_meta()
                self.assertEqual(res1["ide_version"], "3.4.38")
                self.assertEqual(res1["version_code"], "20261216")
                self.assertEqual(res1["ua"], "Trae CN/3.4.38")

                # Upgrade product.json in place with same byte length version bump and newer mtime
                _write_product_json(prod, "3.4.42", "2026-12-22T08:00:00.000Z", mtime=base_t + 10)
                res2 = trae_proxy._detect_trae_cn_client_meta()
                self.assertTrue(res2["changed"])
                self.assertEqual(res2["ide_version"], "3.4.42")
                self.assertEqual(res2["version_code"], "20261222")
                self.assertEqual(res2["ua"], "Trae CN/3.4.42")
                self.assertEqual(res2["path"], prod)
                self.assertEqual(res2["source"], "product.json")

                # All three realm dicts synced
                self.assertEqual(trae_client.REALMS["cn"]["ua"], "Trae CN/3.4.42")
                self.assertEqual(trae_client.REALMS["cn"]["version_code"], "20261222")
                self.assertEqual(trae_accounts.REALMS["cn"]["ua"], "Trae CN/3.4.42")
                self.assertEqual(trae_accounts.REALMS["cn"]["version_code"], "20261222")
                self.assertEqual(trae_proxy.TRAE_REALMS["cn"]["ua"], "Trae CN/3.4.42")
                self.assertEqual(trae_proxy.TRAE_REALMS["cn"]["version_code"], "20261222")

                # v5 and v3 headers reflect hot-reloaded meta
                acct = _DummyAccount()
                v5_hdrs = trae_v5_client.build_v5_headers(acct, client_meta=res2)
                self.assertEqual(v5_hdrs["User-Agent"], "Trae CN/3.4.42")
                self.assertEqual(v5_hdrs["X-Ide-Version"], "3.4.42")
                self.assertEqual(v5_hdrs["X-Ide-Version-Code"], "20261222")
                v3_hdrs = trae_v5_client.build_v3_agent_headers(acct, client_meta=res2)
                self.assertEqual(v3_hdrs["X-Ide-Version"], "3.4.42")
                self.assertEqual(v3_hdrs["X-Ide-Version-Code"], "20261222")

                # IDE auth_headers reflects REALMS["cn"]
                auth_hdrs = trae_client.auth_headers({"uid": "10001", "token": "tok_abc"}, "cn")
                self.assertEqual(auth_hdrs["User-Agent"], "Trae CN/3.4.42")
                self.assertEqual(auth_hdrs["x-ide-version-code"], "20261222")

    def test_unchanged_signature_skips_reread(self):
        with tempfile.TemporaryDirectory() as tmp:
            prod = os.path.join(tmp, "resources", "app", "product.json")
            _write_product_json(prod, "3.4.50", "2026-12-28T00:00:00.000Z", mtime=time.time() - 5)

            res1 = trae_client.refresh_cn_client_meta(force=True, product_path=prod)
            self.assertEqual(res1["ide_version"], "3.4.50")

            real_open = builtins.open
            with mock.patch("builtins.open", wraps=real_open) as spy_open:
                res2 = trae_client.refresh_cn_client_meta(product_path=prod)
                self.assertFalse(res2["changed"])
                self.assertEqual(res2["ide_version"], "3.4.50")
                for call in spy_open.call_args_list:
                    self.assertNotEqual(call.args[0], prod, "Unchanged product.json must not be re-read")

    def test_corrupted_product_json_keeps_last_valid_meta(self):
        with tempfile.TemporaryDirectory() as tmp:
            prod = os.path.join(tmp, "resources", "app", "product.json")
            base_t = time.time() - 30
            _write_product_json(prod, "3.4.55", "2026-12-29T00:00:00.000Z", mtime=base_t)
            good = trae_client.refresh_cn_client_meta(force=True, product_path=prod)
            self.assertEqual(good["ide_version"], "3.4.55")
            self.assertEqual(good["version_code"], "20261229")

            # Corrupt the file with newer mtime
            with open(prod, "w", encoding="utf-8") as fh:
                fh.write("{not valid json")
            os.utime(prod, (base_t + 10, base_t + 10))

            after = trae_client.refresh_cn_client_meta(product_path=prod)
            self.assertFalse(after["changed"])
            self.assertEqual(after["ide_version"], "3.4.55")
            self.assertEqual(after["version_code"], "20261229")
            self.assertEqual(after["ua"], "Trae CN/3.4.55")
            self.assertEqual(trae_client.REALMS["cn"]["ua"], "Trae CN/3.4.55")
            self.assertEqual(trae_client.REALMS["cn"]["version_code"], "20261229")

    def test_env_overrides_take_precedence_and_restore_on_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            prod = os.path.join(tmp, "resources", "app", "product.json")
            _write_product_json(prod, "3.4.60", "2026-12-30T00:00:00.000Z", mtime=time.time() - 10)
            trae_client.refresh_cn_client_meta(force=True, product_path=prod)

            with mock.patch.dict(
                os.environ,
                {
                    "TRAE_CN_IDE_VERSION": "9.9.1",
                    "TRAE_CN_VERSION_CODE": "20990101",
                    "TRAE_CN_USER_AGENT": "CustomCN/9.9.1",
                },
            ):
                res = trae_client.refresh_cn_client_meta(product_path=prod)
                self.assertTrue(res["changed"])
                self.assertEqual(res["ide_version"], "9.9.1")
                self.assertEqual(res["version_code"], "20990101")
                self.assertEqual(res["ua"], "CustomCN/9.9.1")
                self.assertEqual(res["source"], "env")
                self.assertEqual(trae_client.REALMS["cn"]["ua"], "CustomCN/9.9.1")
                self.assertEqual(trae_client.REALMS["cn"]["version_code"], "20990101")

                # Partial override: product.json still supplies version_code if env unset
                os.environ.pop("TRAE_CN_VERSION_CODE", None)
                os.environ.pop("TRAE_CN_USER_AGENT", None)
                res_partial = trae_client.refresh_cn_client_meta(product_path=prod)
                self.assertEqual(res_partial["ide_version"], "9.9.1")
                self.assertEqual(res_partial["version_code"], "20261230")
                self.assertEqual(res_partial["ua"], "Trae CN/9.9.1")

            # After clearing env vars, product.json values are restored cleanly
            restored = trae_client.refresh_cn_client_meta(product_path=prod)
            self.assertTrue(restored["changed"])
            self.assertEqual(restored["ide_version"], "3.4.60")
            self.assertEqual(restored["version_code"], "20261230")
            self.assertEqual(restored["ua"], "Trae CN/3.4.60")

    def test_fingerprint_reuses_trae_client_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_prod = os.path.join(tmp, "custom_product.json")
            _write_product_json(fake_prod, "3.7.7", "2027-01-02T00:00:00.000Z")
            with mock.patch.object(
                trae_client, "cn_product_json_candidates", return_value=[fake_prod]
            ) as spy_cands:
                ident = trae_fingerprint.read_local_trae_identity(install_dir=tmp)
            spy_cands.assert_called_once_with(install_dir=tmp)
            self.assertEqual(ident["app_version"], "3.7.7")
            self.assertEqual(ident["build_time"], "2027-01-02T00:00:00.000Z")

    def test_autosync_watcher_invokes_hot_reload_and_logs_on_change(self):
        watcher = trae_proxy._CatalogAutoSyncWatcher(interval=60.0)
        changed_meta = {
            "changed": True,
            "ide_version": "3.4.99",
            "version_code": "20261231",
            "ua": "Trae CN/3.4.99",
            "path": "fake/product.json",
            "source": "product.json",
        }
        unchanged_meta = dict(changed_meta, changed=False)

        with mock.patch.object(RC, "register_realm_paths"), \
             mock.patch.object(RC, "state_db", return_value=""), \
             mock.patch.object(trae_client, "refresh_cn_client_meta", return_value=changed_meta) as spy_meta, \
             mock.patch.object(trae_proxy, "log") as spy_log:
            watcher._sync_once(force_codex=False)
            spy_meta.assert_called_once()
            self.assertEqual(trae_proxy.TRAE_REALMS["cn"]["ua"], "Trae CN/3.4.99")
            self.assertEqual(trae_proxy.TRAE_REALMS["cn"]["version_code"], "20261231")
            info_msgs = [
                c.args[0]
                for c in spy_log.call_args_list
                if c.args and "3.4.99" in str(c.args[0])
            ]
            self.assertTrue(info_msgs, "Expected concise INFO log when CN meta changes")

        with mock.patch.object(RC, "register_realm_paths"), \
             mock.patch.object(RC, "state_db", return_value=""), \
             mock.patch.object(trae_client, "refresh_cn_client_meta", return_value=unchanged_meta) as spy_meta2, \
             mock.patch.object(trae_proxy, "log") as spy_log2:
            watcher._sync_once(force_codex=False)
            spy_meta2.assert_called_once()
            info_msgs2 = [
                c.args[0]
                for c in spy_log2.call_args_list
                if c.args and "3.4.99" in str(c.args[0])
            ]
            self.assertEqual(info_msgs2, [], "Must not log when changed=False")

    def test_partial_field_removal_does_not_mix_stale_version_and_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1 = os.path.join(tmp, "a", "product.json")
            p2 = os.path.join(tmp, "b", "product.json")
            base_t = time.time() - 60
            _write_product_json(p1, "3.4.50", "2026-12-20T00:00:00.000Z", mtime=base_t)
            r1 = trae_client.refresh_cn_client_meta(force=True, product_path=p1)
            self.assertEqual(r1["ide_version"], "3.4.50")
            self.assertEqual(r1["version_code"], "20261220")

            # Upgraded product.json with appVersion only must not keep old date code
            with open(p1, "w", encoding="utf-8") as fh:
                json.dump({"appVersion": "3.5.0"}, fh)
            os.utime(p1, (base_t + 10, base_t + 10))
            r2 = trae_client.refresh_cn_client_meta(product_path=p1)
            self.assertTrue(r2["changed"])
            self.assertEqual(r2["ide_version"], "3.5.0")
            self.assertEqual(r2["version_code"], trae_client.IDE_VERSION_CODE)

            # Switching product_path to a file with only date must not keep previous appVersion
            os.makedirs(os.path.dirname(p2), exist_ok=True)
            with open(p2, "w", encoding="utf-8") as fh:
                json.dump({"date": "2027-01-05T00:00:00.000Z"}, fh)
            os.utime(p2, (base_t + 20, base_t + 20))
            r3 = trae_client.refresh_cn_client_meta(product_path=p2)
            self.assertTrue(r3["changed"])
            self.assertEqual(r3["ide_version"], trae_client.DEFAULT_CN_IDE_VERSION)
            self.assertEqual(r3["version_code"], "20270105")
            self.assertEqual(r3["ua"], "Trae CN/%s" % trae_client.DEFAULT_CN_IDE_VERSION)
            self.assertEqual(r3["path"], p2)

    def test_empty_product_json_keeps_last_valid_meta_and_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1 = os.path.join(tmp, "a", "product.json")
            p2 = os.path.join(tmp, "b", "product.json")
            base_t = time.time() - 60
            _write_product_json(p1, "3.4.55", "2026-12-29T00:00:00.000Z", mtime=base_t)
            trae_client.refresh_cn_client_meta(force=True, product_path=p1)

            os.makedirs(os.path.dirname(p2), exist_ok=True)
            with open(p2, "w", encoding="utf-8") as fh:
                json.dump({}, fh)
            os.utime(p2, (base_t + 10, base_t + 10))
            after = trae_client.refresh_cn_client_meta(product_path=p2)
            self.assertFalse(after["changed"])
            self.assertEqual(after["ide_version"], "3.4.55")
            self.assertEqual(after["version_code"], "20261229")
            self.assertEqual(after["path"], p1)

    def test_date_with_leading_whitespace_is_parsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            prod = os.path.join(tmp, "resources", "app", "product.json")
            _write_product_json(prod, "3.4.61", "  2026-12-25T00:00:00.000Z", mtime=time.time() - 5)
            res = trae_client.refresh_cn_client_meta(force=True, product_path=prod)
            self.assertEqual(res["ide_version"], "3.4.61")
            self.assertEqual(res["version_code"], "20261225")

    def test_concurrent_refresh_keeps_realms_synchronized(self):
        with tempfile.TemporaryDirectory() as tmp:
            prod = os.path.join(tmp, "resources", "app", "product.json")
            base_t = time.time() - 100
            _write_product_json(prod, "3.4.70", "2027-01-10T00:00:00.000Z", mtime=base_t)
            trae_client.refresh_cn_client_meta(force=True, product_path=prod)
            errors = []

            def worker(idx):
                try:
                    for i in range(30):
                        if idx == 0 and i % 3 == 0:
                            ver = "3.4.%d" % (70 + i)
                            code_day = "%02d" % (10 + (i % 15))
                            _write_product_json(prod, ver, "2027-01-%sT00:00:00.000Z" % code_day, mtime=base_t + 1 + i)
                        meta = trae_proxy._detect_trae_cn_client_meta(product_path=prod)
                        self.assertTrue(meta["ua"])
                        self.assertTrue(meta["version_code"])
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(k,)) for k in range(6)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            self.assertEqual(errors, [])
            trae_proxy._detect_trae_cn_client_meta(product_path=prod)
            self.assertEqual(trae_proxy.TRAE_REALMS["cn"]["ua"], trae_client.REALMS["cn"]["ua"])
            self.assertEqual(trae_proxy.TRAE_REALMS["cn"]["version_code"], trae_client.REALMS["cn"]["version_code"])

    def test_sync_cn_realm_meta_cannot_roll_back_under_interleaving(self):
        """Regression: older refresh result must not overwrite newer TRAE_REALMS['cn']."""
        meta_v1 = {
            "changed": True,
            "ide_version": "3.4.1",
            "version_code": "20261201",
            "ua": "Trae CN/3.4.1",
            "path": "a",
            "source": "product.json",
        }
        meta_v2 = {
            "changed": True,
            "ide_version": "3.4.9",
            "version_code": "20261209",
            "ua": "Trae CN/3.4.9",
            "path": "a",
            "source": "product.json",
        }
        entered_v1 = threading.Event()
        release_v1 = threading.Event()
        t2_done = threading.Event()
        call_idx = {"n": 0}
        idx_lock = threading.Lock()

        def fake_refresh(force=False, product_path=None):
            with idx_lock:
                call_idx["n"] += 1
                n = call_idx["n"]
            if n == 1:
                entered_v1.set()
                release_v1.wait(timeout=2.0)
                return dict(meta_v1)
            return dict(meta_v2)

        with mock.patch.object(trae_client, "refresh_cn_client_meta", side_effect=fake_refresh):
            t1 = threading.Thread(target=trae_proxy._detect_trae_cn_client_meta)
            t2 = threading.Thread(target=lambda: (trae_proxy._detect_trae_cn_client_meta(), t2_done.set()))
            t1.start()
            self.assertTrue(entered_v1.wait(timeout=2.0))
            t2.start()
            # If _detect_trae_cn_client_meta serializes refresh+sync, t2 waits for t1
            time.sleep(0.05)
            self.assertFalse(t2_done.is_set(), "refresh+sync must be serialized to prevent stale rollback")
            release_v1.set()
            t1.join(timeout=2.0)
            t2.join(timeout=2.0)
        self.assertEqual(trae_proxy.TRAE_REALMS["cn"]["ua"], "Trae CN/3.4.9")
        self.assertEqual(trae_proxy.TRAE_REALMS["cn"]["version_code"], "20261209")

    def test_accounts_realm_cn_matches_client_realm_on_import(self):
        self.assertEqual(
            trae_accounts.REALMS["cn"]["version_code"],
            trae_client.REALMS["cn"]["version_code"],
        )
        self.assertEqual(
            trae_accounts.REALMS["cn"]["ua"],
            trae_client.REALMS["cn"]["ua"],
        )


if __name__ == "__main__":
    unittest.main()
