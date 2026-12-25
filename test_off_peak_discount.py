# -*- coding: utf-8 -*-
"""Regression tests for CN activity_discount.data.off_peak parsing."""

import datetime
import unittest

import trae_proxy as P


def _ts_shanghai(year, month, day, hour, minute):
    tz = datetime.timezone(datetime.timedelta(hours=8))
    return datetime.datetime(year, month, day, hour, minute, tzinfo=tz).timestamp()


class TestOffPeakDiscountParsing(unittest.TestCase):
    def test_cn_nightly_off_peak_windows_22_08(self):
        meta = {
            "display_name": "DeepSeek-V4-Pro",
            "consumption_rate": 0.72,
            "features": {
                "activity_discount": {
                    "enable": True,
                    "subKey": "off_peak_discount",
                    "data": {
                        "current": {
                            "discount_type": "none",
                            "before_consumption_rate": 0.72,
                            "consumption_rate": 0.72,
                            "discount": 100,
                        },
                        "off_peak": {
                            "before_consumption_rate": 0.72,
                            "after_consumption_rate": 0.36,
                            "discount": 50,
                            "time_windows": [
                                {"weekdays": [1, 2, 3, 4, 5, 6, 7], "start_minute": 0, "end_minute": 480},
                                {"weekdays": [1, 2, 3, 4, 5, 6, 7], "start_minute": 1320, "end_minute": 1440},
                            ],
                        },
                    },
                }
            },
        }
        item = P.model_entry("DeepSeek-V4-Pro-Official", meta, realm="cn")
        self.assertEqual(item["price_factor_peak"], 0.72)
        self.assertEqual(item["price_factor_valley"], 0.36)
        self.assertEqual(item["price_factor"], 0.72)
        self.assertEqual(item["off_peak_window"], "22:00-08:00")
        op = item["off_peak"]
        self.assertTrue(op["active"])
        self.assertEqual(op["window_start"], "22:00")
        self.assertEqual(op["window_end"], "08:00")
        self.assertEqual(op["discount_factor"], 0.5)
        self.assertEqual(op["timezone"], "Asia/Shanghai")
        self.assertEqual(len(op["time_windows"]), 2)
        self.assertIn("22:00-08:00", op["description"])

        self.assertTrue(P.off_peak_active_now_windows(op["time_windows"], "Asia/Shanghai", now=_ts_shanghai(2026, 12, 23, 23, 0)))
        self.assertTrue(P.off_peak_active_now_windows(op["time_windows"], "Asia/Shanghai", now=_ts_shanghai(2026, 12, 23, 7, 59)))
        self.assertFalse(P.off_peak_active_now_windows(op["time_windows"], "Asia/Shanghai", now=_ts_shanghai(2026, 12, 23, 10, 0)))

    def test_cn_multi_window_weekday_and_weekend_off_peak(self):
        meta = {
            "display_name": "DeepSeek-V4.1-Flash-1214",
            "consumption_rate": 0.06,
            "features": {
                "activity_discount": {
                    "enable": True,
                    "subKey": "off_peak_member_discount_18_9",
                    "data": {
                        "current": {
                            "discount_type": "off_peak",
                            "before_consumption_rate": 0.12,
                            "consumption_rate": 0.06,
                            "discount": 50,
                        },
                        "off_peak": {
                            "before_consumption_rate": 0.12,
                            "after_consumption_rate": 0.06,
                            "discount": 50,
                            "time_windows": [
                                {"weekdays": [1, 2, 3, 4, 5], "start_minute": 0, "end_minute": 540},
                                {"weekdays": [1, 2, 3, 4, 5], "start_minute": 720, "end_minute": 840},
                                {"weekdays": [1, 2, 3, 4, 5], "start_minute": 1080, "end_minute": 1440},
                                {"weekdays": [6, 7], "start_minute": 0, "end_minute": 1440},
                            ],
                            "time_zone": "Asia/Shanghai",
                        },
                    },
                }
            },
        }
        item = P.model_entry("deepseek-v4.1-flash-1214", meta, realm="cn")
        self.assertEqual(item["price_factor_peak"], 0.12)
        self.assertEqual(item["price_factor_valley"], 0.06)
        self.assertEqual(item["off_peak_window"], "18:00-09:00")
        op = item["off_peak"]
        self.assertTrue(op["active"])
        self.assertEqual(op["window_start"], "18:00")
        self.assertEqual(op["window_end"], "09:00")
        self.assertEqual(op["discount_factor"], 0.5)
        self.assertIn("12:00-14:00", op["description"])
        self.assertIn("周末全天", op["description"])

        # 2026-12-23 is Wednesday (weekday=3), 2026-12-26 is Saturday (weekday=6)
        tw = op["time_windows"]
        self.assertTrue(P.off_peak_active_now_windows(tw, "Asia/Shanghai", now=_ts_shanghai(2026, 12, 23, 8, 30)))
        self.assertFalse(P.off_peak_active_now_windows(tw, "Asia/Shanghai", now=_ts_shanghai(2026, 12, 23, 10, 0)))
        self.assertTrue(P.off_peak_active_now_windows(tw, "Asia/Shanghai", now=_ts_shanghai(2026, 12, 23, 12, 30)))
        self.assertFalse(P.off_peak_active_now_windows(tw, "Asia/Shanghai", now=_ts_shanghai(2026, 12, 23, 15, 0)))
        self.assertTrue(P.off_peak_active_now_windows(tw, "Asia/Shanghai", now=_ts_shanghai(2026, 12, 23, 18, 30)))
        self.assertTrue(P.off_peak_active_now_windows(tw, "Asia/Shanghai", now=_ts_shanghai(2026, 12, 26, 15, 0)))

    def test_cn_member_only_discount_does_not_emit_off_peak(self):
        meta = {
            "display_name": "Seed-2.2-Turbo",
            "consumption_rate": 0.05,
            "features": {
                "activity_discount": {
                    "enable": True,
                    "subKey": "subsidy_member_discount_v2",
                    "data": {
                        "current": {
                            "discount_type": "member",
                            "before_consumption_rate": 0.22,
                            "consumption_rate": 0.05,
                            "discount": 25,
                        },
                        "member": {"before_consumption_rate": 0.22, "after_consumption_rate": 0.05, "discount": 25},
                        "subsidy": {"before_consumption_rate": 0.22, "after_consumption_rate": 0.11, "discount": 50},
                    },
                }
            },
        }
        item = P.model_entry("doubao-seed-2.2-turbo", meta, realm="cn")
        self.assertEqual(item["price_factor_peak"], 0.22)
        self.assertEqual(item["price_factor_valley"], 0.05)
        self.assertNotIn("off_peak", item)
        self.assertNotIn("off_peak_window", item)

    def test_legacy_promotion_shape_remains_compatible(self):
        meta = {
            "display_name": "Promo-Model",
            "price_factor": 0.5,
            "promotion": {
                "active": True,
                "window_start": "22:00",
                "window_end": "08:00",
                "timezone": "Asia/Shanghai",
                "before_promotion_price_factor": 1.0,
                "discount_factor": 0.5,
                "badge": {"zh": "夜间5折"},
                "description": {"zh": "夜间半价"},
            },
        }
        item = P.model_entry("promo-model", meta, realm="intl")
        self.assertEqual(item["price_factor_peak"], 1.0)
        self.assertEqual(item["price_factor_valley"], 0.5)
        self.assertEqual(item["off_peak"]["window_start"], "22:00")
        self.assertEqual(item["off_peak"]["window_end"], "08:00")
        self.assertEqual(item["off_peak"]["badge"], "夜间5折")


if __name__ == "__main__":
    unittest.main()
