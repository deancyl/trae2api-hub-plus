# -*- coding: utf-8 -*-
"""v1.14.1: empty-content (moderation / silent drop) must never cool the account.

Root cause (codex thread 01a27938): one empty v5 stream put the only CN account
into a 15s model cooldown (> ERROR_COOLDOWN_WAIT_MAX=10s), so the in-stream
reopen and every concurrent session got "503 no usable account" instead of the
real reason. Run: python -m unittest test_issue_empty_cooldown
"""
import os
import tempfile
import time
import unittest
from unittest import mock

import trae_accounts as A
import trae_proxy as P
import trae_v5_client as V


class _Resp(object):
    def __init__(self, lines):
        self._lines = [l.encode("utf-8") for l in lines]

    def __iter__(self):
        return iter(self._lines)


def _remain(acc, model):
    now = time.time()
    return max(acc.model_cooldowns.get(model, 0) - now, acc.cooldown_until - now, 0)


def _acct(td):
    return A.Account(
        {"uid": "u-empty", "token": "t", "realm": "cn"},
        path=os.path.join(td, "u-empty.json"),
        directory=td,
    )


class EmptyContentCooldownTests(unittest.TestCase):
    MODEL = "DeepSeek-V4.1-Flash"

    def test_empty_content_does_not_cool_account(self):
        with tempfile.TemporaryDirectory() as td:
            acc = _acct(td)
            exc = P.UpstreamStatus(502, "v5/generate returned empty content")
            with mock.patch.object(P, "_realm_ready_total", return_value=1):
                P._handle_envelope_account_cooldown(acc, exc, model=self.MODEL)
            self.assertFalse(acc.in_cooldown())
            self.assertLessEqual(acc.model_cooldowns.get(self.MODEL, 0), time.time())
            self.assertTrue(acc.ready(model=self.MODEL))

    def test_v3_and_solo_empty_variants_also_exempt(self):
        for detail in ("v3/create_agent_task returned empty content",
                       "solo returned empty content",
                       "v5/generate returned empty content (events: x; finish=content_filter)"):
            with tempfile.TemporaryDirectory() as td:
                acc = _acct(td)
                with mock.patch.object(P, "_realm_ready_total", return_value=3):
                    P._handle_envelope_account_cooldown(
                        acc, P.UpstreamStatus(502, detail), model=self.MODEL)
                self.assertTrue(acc.ready(model=self.MODEL), detail)

    def test_generic_envelope_error_single_account_short_cooldown(self):
        with tempfile.TemporaryDirectory() as td:
            acc = _acct(td)
            exc = P.UpstreamStatus(502, "v5 error 5000: internal")
            with mock.patch.object(P, "_realm_ready_total", return_value=1):
                P._handle_envelope_account_cooldown(acc, exc, model=self.MODEL)
            remain = _remain(acc, self.MODEL)
            self.assertGreater(remain, 0)
            # must stay within the auto-wait budget so the reopen can wait it out
            self.assertLessEqual(remain, P.ERROR_COOLDOWN_WAIT_MAX)
            # model-scoped only: other models on the same account stay usable
            self.assertFalse(acc.in_cooldown())
            self.assertTrue(acc.ready(model="GLM-5.4"))

    def test_generic_envelope_error_multi_account_keeps_15s(self):
        with tempfile.TemporaryDirectory() as td:
            acc = _acct(td)
            with mock.patch.object(P, "_realm_ready_total", return_value=3):
                P._handle_envelope_account_cooldown(
                    acc, P.UpstreamStatus(502, "v5 error 5000: internal"), model=self.MODEL)
            self.assertGreater(_remain(acc, self.MODEL), 10)
            self.assertFalse(acc.in_cooldown())

    def test_empty_content_retried_at_most_once(self):
        exc = P.UpstreamStatus(502, "v5/generate returned empty content")
        self.assertTrue(P.should_retry_envelope(exc, False, 0))
        self.assertFalse(P.should_retry_envelope(exc, False, 1))

    def test_friendly_message_is_clear(self):
        msg, etype = P.friendly_upstream_error(502, "v5/generate returned empty content")
        self.assertEqual(etype, "upstream_empty_response")
        self.assertIn("空内容", msg)
        self.assertIn("未被冷却", msg)
        self.assertNotIn("no usable account", msg)

    def test_v5_parser_reports_events_and_finish(self):
        lines = [
            "event: context_config", 'data: {"context_id": "c1"}',
            "event: request_completion", 'data: {"finish_reason": "content_filter"}',
        ]
        with self.assertRaises(P.UpstreamStatus) as cm:
            list(V.iter_v5_deltas(_Resp(lines), upstream_error_cls=P.UpstreamStatus))
        d = cm.exception.detail
        self.assertIn("returned empty content", d)
        self.assertIn("content_filter", d)
        self.assertIn("context_config", d)

    def test_v3_parser_reports_events(self):
        lines = ["event: task_created", 'data: {"agent_run_id": "r1"}', "data: [DONE]"]
        with self.assertRaises(P.UpstreamStatus) as cm:
            list(V.iter_v3_agent_deltas(_Resp(lines), upstream_error_cls=P.UpstreamStatus))
        self.assertIn("returned empty content", cm.exception.detail)
        self.assertIn("task_created", cm.exception.detail)


    def test_account_with_path_only_never_leaks_to_real_accounts_dir(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "u-path-only.json")
            acc = A.Account({"uid": "u-path-only", "token": "t", "realm": "cn"}, path=p)
            acc.note_error("test transient", code=502, model=self.MODEL, cooldown=3)
            self.assertTrue(os.path.exists(p))
            leaked = os.path.join(A.accounts_dir(), "u-path-only.json")
            self.assertFalse(os.path.exists(leaked))


if __name__ == "__main__":
    unittest.main()
