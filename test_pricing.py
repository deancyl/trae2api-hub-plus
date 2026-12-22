# -*- coding: utf-8 -*-
"""Phase 1 (P0) RMB/CNY equivalent pricing end-to-end tests.

All filesystem mutations happen inside TemporaryDirectory(); the real
usage/usage.jsonl and catalog files are never modified.
"""
import hashlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import trae_pricing
import trae_proxy as P


class _TempUsageMixin:
    def make_usage_dir(self):
        tmp = tempfile.mkdtemp(prefix="trae-pricing-test-")
        self.addCleanup(shutil.rmtree, tmp, True)
        return tmp

    def write_overrides(self, usage_dir, payload, bom=False):
        path = os.path.join(usage_dir, "pricing-overrides.json")
        enc = "utf-8-sig" if bom else "utf-8"
        raw = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        with open(path, "w", encoding=enc) as fh:
            fh.write(raw)
        return path


class TestUsdCnyPriority(unittest.TestCase, _TempUsageMixin):
    def test_priority_env_over_override_over_snapshot_over_default(self):
        udir = self.make_usage_dir()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TRAE_USD_CNY", None)
            # Without override, uses pricing/trae_pricing.json meta.usd_cny (7.1)
            self.assertAlmostEqual(trae_pricing.get_usd_cny(udir), 7.1)

            # Override _meta.usd_cny wins over snapshot meta
            self.write_overrides(udir, {"_meta": {"usd_cny": 7.25}})
            self.assertAlmostEqual(trae_pricing.get_usd_cny(udir), 7.25)

            # Env var TRAE_USD_CNY wins over override _meta.usd_cny
            os.environ["TRAE_USD_CNY"] = "7.35"
            self.assertAlmostEqual(trae_pricing.get_usd_cny(udir), 7.35)

            # Invalid / non-positive env var is ignored
            os.environ["TRAE_USD_CNY"] = "bad"
            self.assertAlmostEqual(trae_pricing.get_usd_cny(udir), 7.25)
            os.environ["TRAE_USD_CNY"] = "-1"
            self.assertAlmostEqual(trae_pricing.get_usd_cny(udir), 7.25)
            os.environ["TRAE_USD_CNY"] = "0"
            self.assertAlmostEqual(trae_pricing.get_usd_cny(udir), 7.25)

    def test_snapshot_missing_falls_back_to_default_7_1(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TRAE_USD_CNY", None)
            with patch.object(trae_pricing, "_load_snapshot",
                              return_value={"meta": {}, "models": {}}):
                self.assertAlmostEqual(trae_pricing.get_usd_cny(None), 7.1)


class TestPricingCore(unittest.TestCase, _TempUsageMixin):
    def test_tiered_bands_and_token_clamping(self):
        udir = self.make_usage_dir()
        # gemini-2.5-pro-latest:
        #   flat: hit=0.125, miss=1.25, out=10.0 (USD/1M)
        #   band >= 200000: hit=0.25, miss=2.5, out=15.0 (USD/1M)
        low = trae_pricing.compute_row({
            "model": "gemini-2.5-pro-latest",
            "prompt_tokens": 199999,
            "cached_tokens": 0,
            "completion_tokens": 1000,
        }, usage_dir=udir)
        self.assertTrue(low["priced"])
        self.assertIsNone(low["band"])
        expected_low_usd = (199999 * 1.25 + 1000 * 10.0) / 1e6
        self.assertAlmostEqual(low["usd"], expected_low_usd, places=7)
        self.assertAlmostEqual(low["cny"], expected_low_usd * 7.1, places=7)
        self.assertEqual(low["currency"], "CNY")
        self.assertEqual(low["or_id"], "google/gemini-2.5-pro")

        high = trae_pricing.compute_row({
            "model": "gemini-2.5-pro-latest",
            "prompt_tokens": 200000,
            "cached_tokens": 50000,
            "completion_tokens": 10000,
        }, usage_dir=udir)
        self.assertTrue(high["priced"])
        self.assertEqual(high["band"], 200000)
        expected_high_usd = (150000 * 2.5 + 50000 * 0.25 + 10000 * 15.0) / 1e6
        self.assertAlmostEqual(high["usd"], expected_high_usd, places=7)
        self.assertAlmostEqual(high["cny"], expected_high_usd * 7.1, places=7)

        # cached_tokens > prompt_tokens is clamped to prompt_tokens; negatives clamped to 0
        clamped = trae_pricing.compute_row({
            "model": "gemini-2.5-pro-latest",
            "prompt_tokens": 1000,
            "cached_tokens": 9999,
            "completion_tokens": -50,
        }, usage_dir=udir)
        self.assertTrue(clamped["priced"])
        self.assertAlmostEqual(clamped["usd"], (1000 * 0.125) / 1e6, places=9)

    def test_cny_and_usd_overrides_and_meta_skip_and_bom(self):
        udir = self.make_usage_dir()
        self.write_overrides(udir, {
            "_meta": {"usd_cny": 7.0, "note": "official CN prices"},
            "MiniMax-M4": {
                "currency": "CNY",
                "in": 2.0,
                "cached": 0.5,
                "out": 8.0,
                "note": "官方人民币价",
            },
            "Custom-USD-Model": {
                "currency": "USD",
                "in": 1.0,
                "cached": 0.2,
                "out": 4.0,
            },
            "Bare-List-Model": [3.0, 0.5, 9.0],
            "Bare-Dict-Model": {"in": 4.0, "cached": 1.0, "out": 12.0},
            "deepseek-v4.1-flash": {
                "currency": "CNY",
                "flat": {
                    "input_cache_miss": 1.0,
                    "input_cache_hit": 0.1,
                    "output": 4.0,
                },
                "bands": [
                    {
                        "min_prompt_tokens": 100000,
                        "flat": {
                            "input_cache_miss": 2.0,
                            "input_cache_hit": 0.2,
                            "output": 6.0,
                        },
                    }
                ],
                "note": "override beats openrouter",
            },
        }, bom=True)

        # _meta must not appear as a model entry
        self.assertIsNone(trae_pricing.entry_for("_meta", usage_dir=udir))
        ov = trae_pricing.load_overrides(udir)
        self.assertNotIn("_meta", ov)
        # load_overrides() returns legacy USD tuples consistent with cost_of()
        self.assertAlmostEqual(ov["bare-list-model"][0], 3.0 / 7.0, places=7)
        self.assertAlmostEqual(ov["bare-list-model"][1], 0.5 / 7.0, places=7)
        self.assertAlmostEqual(ov["bare-list-model"][2], 9.0 / 7.0, places=7)
        self.assertAlmostEqual(
            trae_pricing.cost_of("MiniMax-M4", prompt_tokens=1000000, cached_tokens=200000,
                                 completion_tokens=500000, overrides=ov),
            trae_pricing.cost_of("MiniMax-M4", prompt_tokens=1000000, cached_tokens=200000,
                                 completion_tokens=500000, usage_dir=udir),
            places=7,
        )

        # CNY override: direct CNY, USD = CNY / 7.0
        mm = trae_pricing.compute_row({
            "model": "MiniMax-M4",
            "prompt_tokens": 1000000,
            "cached_tokens": 200000,
            "completion_tokens": 500000,
        }, usage_dir=udir)
        self.assertTrue(mm["priced"])
        self.assertEqual(mm["source"], "override")
        expected_mm_cny = (800000 * 2.0 + 200000 * 0.5 + 500000 * 8.0) / 1e6
        self.assertAlmostEqual(mm["cny"], expected_mm_cny, places=7)
        self.assertAlmostEqual(mm["usd"], expected_mm_cny / 7.0, places=7)

        # USD override: direct USD, CNY = USD * 7.0
        cu = trae_pricing.compute_row({
            "model": "Custom-USD-Model",
            "prompt_tokens": 1000000,
            "cached_tokens": 0,
            "completion_tokens": 1000000,
        }, usage_dir=udir)
        self.assertAlmostEqual(cu["usd"], 5.0, places=7)
        self.assertAlmostEqual(cu["cny"], 35.0, places=7)

        # Bare list and bare dict default to CNY
        bl = trae_pricing.compute_row({
            "model": "Bare-List-Model",
            "prompt_tokens": 1000000,
            "cached_tokens": 0,
            "completion_tokens": 0,
        }, usage_dir=udir)
        self.assertAlmostEqual(bl["cny"], 3.0, places=7)
        self.assertAlmostEqual(bl["usd"], 3.0 / 7.0, places=7)

        bd = trae_pricing.compute_row({
            "model": "Bare-Dict-Model",
            "prompt_tokens": 1000000,
            "cached_tokens": 0,
            "completion_tokens": 0,
        }, usage_dir=udir)
        self.assertAlmostEqual(bd["cny"], 4.0, places=7)

        # Override beats OpenRouter snapshot and honors override bands
        ds = trae_pricing.compute_row({
            "model": "DeepSeek-V4.1-Flash",
            "prompt_tokens": 150000,
            "cached_tokens": 50000,
            "completion_tokens": 100000,
        }, usage_dir=udir)
        self.assertEqual(ds["source"], "override")
        self.assertEqual(ds["band"], 100000)
        expected_ds_cny = (100000 * 2.0 + 50000 * 0.2 + 100000 * 6.0) / 1e6
        self.assertAlmostEqual(ds["cny"], expected_ds_cny, places=7)

    def test_corrupted_overrides_backed_up_and_no_crash(self):
        udir = self.make_usage_dir()
        bad_raw = "{not valid json!!!"
        path = self.write_overrides(udir, bad_raw)
        backup = path + ".corrupted"

        ov = trae_pricing.load_overrides(udir)
        self.assertEqual(ov, {})
        self.assertTrue(os.path.isfile(backup))
        with open(backup, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), bad_raw)
        # Original file must still exist intact (never silently overwritten)
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), bad_raw)
        # Still falls back to snapshot pricing cleanly
        entry = trae_pricing.entry_for("deepseek-v4.1-flash", usage_dir=udir)
        self.assertIsNotNone(entry)
        self.assertEqual(entry["source"], "openrouter")

    def test_safe_aliases_and_unknown_models_never_guessed(self):
        udir = self.make_usage_dir()
        expected_known = {
            "DeepSeek-V4.1-Flash": "deepseek/deepseek-v4.1-flash",
            "DeepSeek-V4.1-Flash-1214": "deepseek/deepseek-v4.1-flash",
            "Step-5": "stepfun/step-5-preview",
            "Seed-Code": "bytedance-seed/seed-2.0-code",
            "Doubao-Seed-2.0-Code": "bytedance-seed/seed-2.0-code",
            "GLM-5.3": "z-ai/glm-5.3",
            "Qwen3.8-Flash": "qwen/qwen3.8-flash",
            "DeepSeek-V4-Flash": "deepseek/deepseek-v4-flash",
            "DeepSeek-V4-Pro": "deepseek/deepseek-v4-pro",
        }
        for name, expected_or in expected_known.items():
            with self.subTest(known=name):
                entry = trae_pricing.entry_for(name, usage_dir=udir)
                self.assertIsNotNone(entry, name)
                self.assertEqual(entry["currency"], "CNY")
                self.assertEqual(entry["or_id"], expected_or)
                self.assertTrue(entry["priced"])
                self.assertGreater(entry["input_cache_miss_cny"], 0)
                self.assertAlmostEqual(
                    entry["input_cache_miss_cny"],
                    entry["input_cache_miss"] * entry["usd_cny"],
                    places=6,
                )

        # Dated alias should be marked exact=False
        dated = trae_pricing.entry_for("DeepSeek-V4.1-Flash-1214", usage_dir=udir)
        self.assertFalse(dated["exact"])

        unknowns = [
            "", "   ", None,
            "minimax-m4", "MiniMax-M4", "MiniMax-M4-Highspeed",
            "Kuka-T", "glm-5.4", "GLM-5.4",
            "kimi-k3.1-pro", "qwen4-max", "auto",
            "__probe_nonexistent__", "gpt-6-luna",
        ]
        for name in unknowns:
            with self.subTest(unknown=name):
                self.assertIsNone(trae_pricing.entry_for(name, usage_dir=udir))
                row = trae_pricing.compute_row(
                    {"model": name, "prompt_tokens": 10000, "completion_tokens": 1000},
                    usage_dir=udir,
                )
                self.assertFalse(row["priced"])
                self.assertEqual(row["cny"], 0.0)
                self.assertEqual(row["usd"], 0.0)

    def test_summary_for_models_contract(self):
        udir = self.make_usage_dir()
        self.write_overrides(udir, {"MiniMax-M4": {"currency": "CNY", "in": 2.0, "cached": 0.5, "out": 8.0}})
        summary = trae_pricing.summary_for_models(
            ["DeepSeek-V4.1-Flash", "MiniMax-M4", "Kuka-T", "glm-5.4", "DeepSeek-V4.1-Flash"],
            usage_dir=udir,
        )
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["currency"], "CNY")
        self.assertIn("usd_cny", summary)
        self.assertIn("meta", summary)
        self.assertIn("table", summary)
        self.assertIn("overrides", summary)
        self.assertIn("unpriced", summary)
        self.assertIn("prices", summary)
        self.assertIn("DeepSeek-V4.1-Flash", summary["table"])
        self.assertIn("MiniMax-M4", summary["table"])
        self.assertEqual(summary["unpriced"], ["Kuka-T", "glm-5.4"])
        self.assertEqual(summary["table"]["MiniMax-M4"]["input_cache_miss_cny"], 2.0)

    def test_backward_compat_price_for_cost_of_table(self):
        self.assertEqual(trae_pricing.price_for("dfmodel"), (0.28, 0.028, 0.42))
        self.assertEqual(
            trae_pricing.price_for("custom-x", overrides={"custom-x": (1.0, 0.2, 3.0)}),
            (1.0, 0.2, 3.0),
        )
        # Mixed-case caller overrides dict should still match
        self.assertEqual(
            trae_pricing.price_for("Custom-Mixed", overrides={"Custom-Mixed": (1.5, 0.3, 4.5)}),
            (1.5, 0.3, 4.5),
        )
        cost = trae_pricing.cost_of("dfmodel", prompt_tokens=1000000, cached_tokens=0, completion_tokens=1000000)
        self.assertAlmostEqual(cost, 0.70, places=6)
        self.assertIsNone(trae_pricing.cost_of("Kuka-T", prompt_tokens=1000))
        tbl = trae_pricing.table()
        self.assertIn("deepseek-v4.1-flash", tbl)
        self.assertIn("dfmodel", tbl)

    def test_malformed_overrides_and_nonfinite_tokens_rejected(self):
        udir = self.make_usage_dir()
        self.write_overrides(udir, {
            "_meta": {"usd_cny": True},  # bool MUST NOT become rate=1.0
            "Bad-Str": {"currency": "CNY", "in": "bad", "cached": "x", "out": "y"},
            "Bad-Neg": {"currency": "CNY", "in": -5, "cached": -1, "out": -2},
            "Bad-Bool": {"currency": "CNY", "in": True, "cached": False, "out": True},
            "Bad-List": ["bad", -1, None],
            "Bad-NaN": {"currency": "CNY", "in": "NaN", "cached": "inf", "out": "-inf"},
            "Bad-Null": {"currency": "CNY", "in": None, "cached": None, "out": None},
            "Bad-Band": {
                "currency": "CNY",
                "flat": {"in": 2.0, "cached": 0.5, "out": 4.0},
                "bands": [
                    {"min_prompt_tokens": 200000, "flat": {"in": "bad", "cached": 0, "out": 0}},
                    {"min_prompt_tokens": 100000, "flat": {"in": 3.0, "cached": 0.6, "out": 6.0}},
                ],
            },
        })
        # bool _meta.usd_cny ignored -> falls back to snapshot 7.1
        self.assertAlmostEqual(trae_pricing.get_usd_cny(udir), 7.1)
        for bad_name in ("Bad-Str", "Bad-Neg", "Bad-Bool", "Bad-List", "Bad-NaN", "Bad-Null"):
            with self.subTest(bad_override=bad_name):
                self.assertIsNone(trae_pricing.entry_for(bad_name, usage_dir=udir))
                row = trae_pricing.compute_row(
                    {"model": bad_name, "prompt_tokens": 1000, "completion_tokens": 1000},
                    usage_dir=udir,
                )
                self.assertFalse(row["priced"])

        # Invalid band dropped; valid unsorted band at 100k still applies even at 250k
        bb = trae_pricing.compute_row(
            {"model": "Bad-Band", "prompt_tokens": 250000, "cached_tokens": 0, "completion_tokens": 0},
            usage_dir=udir,
        )
        self.assertTrue(bb["priced"])
        self.assertEqual(bb["band"], 100000)
        self.assertAlmostEqual(bb["cny"], 0.75, places=6)

        # Non-finite / bool token counts must not raise OverflowError or coerce True->1
        inf_row = trae_pricing.compute_row(
            {"model": "deepseek-v4.1-flash", "prompt_tokens": float("inf"), "cached_tokens": True, "completion_tokens": True},
            usage_dir=udir,
        )
        self.assertTrue(inf_row["priced"])
        self.assertEqual(inf_row["cny"], 0.0)

    def test_concurrent_corrupted_backup_no_race_and_cached(self):
        udir = self.make_usage_dir()
        bad_raw = "{corrupted concurrently!!!"
        path = self.write_overrides(udir, bad_raw)
        backup = path + ".corrupted"
        errors = []
        barrier = threading.Barrier(6)

        def worker():
            try:
                barrier.wait(timeout=5)
                res = trae_pricing.load_overrides(udir)
                if res != {}:
                    errors.append(("unexpected", res))
            except Exception as exc:
                errors.append(("exc", exc))

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertTrue(os.path.isfile(backup))
        with open(backup, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), bad_raw)
        # Subsequent call on unchanged corrupted file should not rewrite backup
        old_mtime_ns = os.stat(backup).st_mtime_ns
        time.sleep(0.02)
        self.assertEqual(trae_pricing.load_overrides(udir), {})
        self.assertEqual(os.stat(backup).st_mtime_ns, old_mtime_ns)

    def test_override_mtime_reload(self):
        udir = self.make_usage_dir()
        path = self.write_overrides(udir, {"Temp-Model": {"currency": "CNY", "in": 1.0, "cached": 0.1, "out": 2.0}})
        self.assertAlmostEqual(trae_pricing.entry_for("Temp-Model", udir)["input_cache_miss_cny"], 1.0)
        time.sleep(0.02)
        self.write_overrides(udir, {"Temp-Model": {"currency": "CNY", "in": 5.5, "cached": 0.5, "out": 10.0}})
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        self.assertAlmostEqual(trae_pricing.entry_for("Temp-Model", udir)["input_cache_miss_cny"], 5.5)


class TestProxyAndAggregation(unittest.TestCase, _TempUsageMixin):
    def setUp(self):
        self.tmp = self.make_usage_dir()
        self.log_path = os.path.join(self.tmp, "usage.jsonl")
        self.summary_path = os.path.join(self.tmp, "usage-summary.json")
        self.orig = (P.USAGE_DIR, P.USAGE_LOG, P.USAGE_SUMMARY, P._usage, P.POOL)
        P.USAGE_DIR = self.tmp
        P.USAGE_LOG = self.log_path
        P.USAGE_SUMMARY = self.summary_path
        P._usage = P._empty_stats()
        P.POOL = None
        with P._snap_lock:
            P._snap_cache.clear()
        with P._USAGE_DEDUPE_LOCK:
            P._USAGE_DEDUPE_SEEN.clear()

    def tearDown(self):
        P.USAGE_DIR, P.USAGE_LOG, P.USAGE_SUMMARY, P._usage, P.POOL = self.orig
        with P._snap_lock:
            P._snap_cache.clear()

    def test_record_usage_writes_cny_and_usd_and_warns_on_error(self):
        self.write_overrides(self.tmp, {"_meta": {"usd_cny": 7.0}})
        P.record_usage("gemini-2.5-pro-latest", {
            "prompt_tokens": 250000,
            "completion_tokens": 10000,
            "total_tokens": 260000,
            "prompt_tokens_details": {"cached_tokens": 50000},
        }, stream=True, elapsed_ms=100, realm="intl")

        with open(self.log_path, encoding="utf-8") as fh:
            row = json.loads(fh.readline())
        expected_usd = (200000 * 2.5 + 50000 * 0.25 + 10000 * 15.0) / 1e6
        self.assertTrue(row["priced"])
        self.assertEqual(row["price_or_id"], "google/gemini-2.5-pro")
        self.assertEqual(row["price_band"], 200000)
        self.assertAlmostEqual(row["cost_usd"], expected_usd, places=7)
        self.assertAlmostEqual(row["cost_cny"], expected_usd * 7.0, places=7)

        # Exception path logs WARN instead of silently swallowing
        warns = []
        with patch.object(trae_pricing, "compute_row", side_effect=RuntimeError("boom")), \
             patch.object(P, "log", side_effect=lambda msg, **kw: warns.append((msg, kw))):
            P.record_usage("DeepSeek-V4.1-Flash", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                           stream=False, elapsed_ms=50, realm="cn")
        self.assertTrue(any(kw.get("level") == "WARN" and "boom" in msg for msg, kw in warns), warns)

    def test_model_entry_exposes_cny_primary_and_usd_ref(self):
        self.write_overrides(self.tmp, {"_meta": {"usd_cny": 7.2}})
        item = P.model_entry("deepseek-v4.1-flash", {"display_name": "DeepSeek-V4.1-Flash"}, realm="cn")
        self.assertIn("price", item)
        price = item["price"]
        self.assertEqual(price["currency"], "CNY")
        self.assertEqual(price["source_currency"], "USD")
        self.assertAlmostEqual(price["usd_cny"], 7.2)
        self.assertAlmostEqual(price["input_cache_miss_cny"], price["input_cache_miss"] * 7.2, places=6)
        self.assertIn("output_cny", price)
        self.assertIn("input_cache_hit_cny", price)
        self.assertEqual(price["or_id"], "deepseek/deepseek-v4.1-flash")

        # Tiered model should expose bands in model_entry()
        tiered = P.model_entry("gemini-2.5-pro-latest", {"display_name": "Gemini-2.5-Pro"}, realm="intl")
        self.assertIn("bands", tiered["price"])
        self.assertTrue(len(tiered["price"]["bands"]) >= 1)
        self.assertEqual(tiered["price"]["bands"][0]["min_prompt_tokens"], 200000)

    def test_readonly_historical_recomputation_leaves_jsonl_unchanged(self):
        now = time.time()
        rows = [
            {
                "at": now - 60,
                "iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - 60)),
                "model": "DeepSeek-V4.1-Flash",
                "realm": "cn",
                "prompt_tokens": 1000000,
                "cached_tokens": 0,
                "completion_tokens": 1000000,
                "total_tokens": 2000000,
                "cost_usd": 0.0,
                "cost_cny": 0.0,
                "priced": False,
            },
            {
                "at": now - 30,
                "iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - 30)),
                "model": "Kuka-T",
                "realm": "cn",
                "prompt_tokens": 500000,
                "cached_tokens": 0,
                "completion_tokens": 500000,
                "total_tokens": 1000000,
                "cost_usd": 0.0,
                "cost_cny": 0.0,
                "priced": False,
            },
            {
                "at": now - 10,
                "iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - 10)),
                "model": "DeepSeek-V4.1-Flash",
                "realm": "cn",
                "error": "upstream 502",
                "prompt_tokens": 100000,
                "completion_tokens": 100000,
                "total_tokens": 200000,
                "cost_usd": 0.0,
                "cost_cny": 0.0,
                "priced": False,
            },
        ]
        with open(self.log_path, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")
        with open(self.log_path, "rb") as fh:
            before_sha = hashlib.sha256(fh.read()).hexdigest()

        expected_usd = (0.04 + 0.144)
        expected_cny = expected_usd * 7.1

        snap = P.usage_snapshot(realm="cn", ttl=0)
        self.assertTrue(snap.get("cost_recomputed"))
        self.assertAlmostEqual(snap["cost_usd"], expected_usd, places=6)
        self.assertAlmostEqual(snap["cost_cny"], expected_cny, places=6)

        daily = P.usage_daily(days=2, group="model", realm="cn", ttl=0)
        self.assertTrue(daily.get("cost_recomputed"))
        self.assertTrue(daily["totals"].get("cost_recomputed"))
        self.assertAlmostEqual(daily["totals"]["cost_cny"], expected_cny, places=6)

        analytics = P.compute_usage_analytics(range="all")
        self.assertTrue(analytics.get("cost_recomputed"))
        self.assertTrue(analytics["summary"]["all_time"].get("cost_recomputed"))
        self.assertEqual(analytics["summary"]["all_time"]["priced_rows"], 1)
        self.assertAlmostEqual(analytics["summary"]["all_time"]["cost_cny"], round(expected_cny, 4), places=4)

        with open(self.log_path, "rb") as fh:
            after_sha = hashlib.sha256(fh.read()).hexdigest()
        self.assertEqual(before_sha, after_sha, "usage.jsonl MUST NOT be mutated")

    def test_get_pricing_auth_and_contract(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()

        server = P.ThreadingHTTPServer(("127.0.0.1", port), P.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        # Without auth -> 401
        with patch.object(P.Handler, "_panel_ok", return_value=False):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/pricing")
            resp = conn.getresponse()
            resp.read()
            conn.close()
            self.assertEqual(resp.status, 401)

        # With auth -> 200 and full CNY summary contract
        with patch.object(P.Handler, "_panel_ok", return_value=True), \
             patch.object(P, "fetch_models_merged", return_value=[
                 ("deepseek-v4.1-flash", {"display_name": "DeepSeek-V4.1-Flash"}, "cn"),
                 ("Kuka-T", {"display_name": "Coze-2.2-Turbo"}, "cn"),
             ]):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/pricing")
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(resp.status, 200)
            self.assertTrue(body.get("ok"))
            self.assertEqual(body.get("currency"), "CNY")
            self.assertIn("usd_cny", body)
            self.assertIn("table", body)
            self.assertIn("unpriced", body)
            self.assertIn("prices", body)
            self.assertIn("deepseek-v4.1-flash", body["table"])
            self.assertIn("Kuka-T", body["unpriced"])


class TestFrontendAndScriptSanity(unittest.TestCase):
    def test_dashboard_and_i18n_and_refresh_script(self):
        with open(os.path.join(HERE, "dashboard.html"), encoding="utf-8-sig") as fh:
            html = fh.read()
        self.assertIn("function _cny(", html)
        self.assertIn("usage.cost_cny", html)
        self.assertIn("_cny(", html)
        self.assertIn("非 Trae 官方账单", html)

        with open(os.path.join(HERE, "dashboard-v3.js"), encoding="utf-8-sig") as fh:
            js = fh.read()
        self.assertIn("s.cost_cny", js)
        self.assertIn("CNY (¥)", js)
        self.assertNotIn("num(s.cost_usd)", js)

        with open(os.path.join(HERE, "i18n", "en.json"), encoding="utf-8-sig") as fh:
            i18n = json.load(fh)
        self.assertIn("CNY", json.dumps(i18n))

        with open(os.path.join(HERE, "trae_stats.py"), encoding="utf-8-sig") as fh:
            stats_src = fh.read()
        self.assertNotIn("import trae_pricing", stats_src)

        proc = subprocess.run(
            [sys.executable, os.path.join(HERE, "_refresh_pricing.py"), "--help"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--usd-cny", proc.stdout)

        # Verify actual dashboard i18n engine translates all pricing strings cleanly to English
        node_bin = shutil.which("node")
        if node_bin:
            script = (
                "const fs=require('fs');"
                "const html=fs.readFileSync('dashboard.html','utf8');"
                "const i18n=JSON.parse(fs.readFileSync('i18n/en.json','utf8'));"
                "const m=html.match(/\\/\\* BEGIN-PURE-I18N-CORE[\\s\\S]*?END-PURE-I18N-CORE \\*\\//);"
                "eval(m[0]);load(i18n);"
                "const samples=["
                "'API 等价花费（参考估算，非官方账单）',"
                "'汇率 7.10',"
                "'15 个模型未定价 · 见',"
                "'全部模型已定价 · 非 Trae 官方账单',"
                "'按人民币等效单价（官方覆盖价优先，否则按 OpenRouter 公开价 × 参考汇率折算），仅作参考估算，非 Trae 官方账单',"
                "'参考估算 · CNY (¥) · 非 Trae 官方账单'"
                "];"
                "const out=samples.map(s=>({s,tr:t(s)}));"
                "console.log(JSON.stringify(out));"
            )
            res = subprocess.run(
                [node_bin, "-e", script],
                cwd=HERE, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            pairs = json.loads(res.stdout)
            for item in pairs:
                with self.subTest(i18n_src=item["s"]):
                    self.assertNotRegex(item["tr"], r"[\u4e00-\u9fff]", item)
            # Ensure dashboard.html isolates rateTag into its own span so i18n never concatenates it
            self.assertIn("<span>", html.split("const rateNote")[1].split("insGrants")[0])


if __name__ == "__main__":
    unittest.main()
