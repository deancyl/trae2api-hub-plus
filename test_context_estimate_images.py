import os
import tempfile
import unittest
from unittest import mock

import trae_proxy as P
import trae_v5_client as V5


def _fake_b64_png(length=400_000):
    return "data:image/png;base64," + ("A" * length)


class TestContextEstimateImages(unittest.TestCase):
    def test_estimate_context_tokens_strips_inline_data_uri_images(self):
        # Mirror 01a2a1f1: 4 large base64 PNG view_image outputs (~2.6M chars total)
        imgs = [_fake_b64_png(n) for n in (295_648, 245_372, 1_559_908, 532_140)]
        payload = {
            "messages": [
                {"role": "user", "content": "请检查这 4 张 Excel 截图"},
                *[
                    {
                        "role": "tool",
                        "tool_call_id": f"call_{i}",
                        "content": [{"type": "image_url", "image_url": {"url": url}}],
                    }
                    for i, url in enumerate(imgs)
                ],
            ]
        }
        est = P.estimate_context_tokens(payload)
        # 4 images at a fixed vision estimate (~1600 each = 6400) + tiny text
        # MUST be far below the bogus ~790K tokens produced by len(base64) * 0.3
        self.assertLess(est, 20_000, f"expected image base64 not counted as text tokens, got {est}")
        self.assertGreater(est, 4_000, f"expected each image to still contribute a small vision estimate, got {est}")

    def test_estimate_context_tokens_strips_anthropic_base64_image_block(self):
        payload = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "describe this image"},
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": "B" * 1_000_000,
                            },
                        },
                    ],
                }
            ]
        }
        est = P.estimate_context_tokens(payload)
        self.assertLess(est, 10_000, f"expected Anthropic base64 image stripped, got {est}")
        self.assertGreater(est, 1_000, f"expected fixed vision estimate retained, got {est}")

    def test_estimate_context_tokens_strips_embedded_data_uri_inside_string(self):
        payload = {
            "messages": [
                {
                    "role": "tool",
                    "tool_call_id": "call_s",
                    "content": "prefix " + _fake_b64_png(500_000) + " suffix",
                }
            ]
        }
        est = P.estimate_context_tokens(payload)
        self.assertLess(est, 10_000, f"expected embedded data URI stripped, got {est}")
        self.assertGreater(est, 1_000)

    def test_estimate_context_tokens_does_not_mutate_input_and_preserves_text(self):
        url = _fake_b64_png(1000)
        payload = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "你好世界" * 10},
                        {"type": "image_url", "image_url": {"url": url}},
                    ],
                }
            ]
        }
        _ = P.estimate_context_tokens(payload)
        self.assertEqual(payload["messages"][0]["content"][1]["image_url"]["url"], url)

        text_only = {"messages": [{"role": "user", "content": "x" * 4096}]}
        est_text = P.estimate_context_tokens(text_only)
        self.assertGreater(est_text, 1000)

    def test_enforce_model_context_allows_four_large_pngs_under_1m(self):
        imgs = [_fake_b64_png(n) for n in (295_648, 245_372, 1_559_908, 532_140)]
        payload = {
            "model": "deepseek-v4.1-flash-1214",
            "messages": [
                {"role": "system", "content": "You are a helpful assistant."},
                {"role": "user", "content": "请检查最新生成的退休年龄测算表"},
                {"role": "assistant", "content": "x" * 1_060_000},
                *[
                    {
                        "role": "tool",
                        "tool_call_id": f"call_{i}",
                        "content": [{"type": "input_image", "image_url": url}],
                    }
                    for i, url in enumerate(imgs)
                ],
            ],
        }
        with mock.patch.object(
            P.trae_settings, "model_context_tokens", return_value=1_000_000
        ):
            # Must not raise UpstreamStatus(400) even with ~1M chars text + 4 large PNGs
            P.enforce_model_context(payload, "deepseek-v4.1-flash-1214", "cn")

    def test_estimate_context_tokens_only_counts_fixed_image_budget_with_history(self):
        # Verify genuine long text still triggers budget while large base64 PNGs
        # do not turn an otherwise in-budget payload into an over-budget 400.
        imgs = [_fake_b64_png(n) for n in (295_648, 245_372, 1_559_908, 532_140)]
        msgs = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "请检查这 4 张 Excel 截图"},
            {"role": "assistant", "content": "a" * 300_000},
            *[
                {
                    "role": "tool",
                    "tool_call_id": f"call_{i}",
                    "content": [{"type": "image_url", "image_url": {"url": url}}],
                }
                for i, url in enumerate(imgs)
            ],
        ]
        # 300K ASCII chars * 0.3 ≈ 90K + 4 * 1600 = 6.4K -> ~96.4K (< 116K)
        with mock.patch.object(
            P.trae_settings, "model_context_tokens", return_value=116_000
        ):
            P.enforce_model_context({"model": "deepseek-v4.1-flash-1214", "messages": msgs}, "deepseek-v4.1-flash-1214", "cn")

        # Real text over budget (e.g. 500K chars * 0.3 ≈ 150K > 116K) MUST still raise 400
        msgs[2]["content"] = "a" * 500_000
        with mock.patch.object(
            P.trae_settings, "model_context_tokens", return_value=116_000
        ):
            with self.assertRaises(P.UpstreamStatus) as ctx:
                P.enforce_model_context({"model": "deepseek-v4.1-flash-1214", "messages": msgs}, "deepseek-v4.1-flash-1214", "cn")
            self.assertEqual(ctx.exception.status, 400)


if __name__ == "__main__":
    unittest.main()
