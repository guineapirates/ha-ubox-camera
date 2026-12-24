"""Unit tests for monthly 4G data calculator and daylight/nighttime gating."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from custom_components.ubox_camera.const import (
    CAPTURE_MODE_DAYLIGHT_AND_NIGHT,
    CAPTURE_MODE_DAYLIGHT_ONLY,
    DEFAULT_KB_PER_REQUEST_HD,
    DEFAULT_KB_PER_REQUEST_SD,
)
from custom_components.ubox_camera.data_calc import (
    calculate_monthly_data_mb,
    current_interval_minutes,
    estimate_daylight_hours_from_sun_attrs,
    is_capture_allowed,
)


class TestDataCalc(unittest.TestCase):
    def test_daily_hd_vs_sd(self) -> None:
        hd = calculate_monthly_data_mb(
            DEFAULT_KB_PER_REQUEST_HD, CAPTURE_MODE_DAYLIGHT_ONLY, 1440, 1440, 12.0
        )
        sd = calculate_monthly_data_mb(
            DEFAULT_KB_PER_REQUEST_SD, CAPTURE_MODE_DAYLIGHT_ONLY, 1440, 1440, 12.0
        )
        self.assertEqual(hd.total_requests_per_day, 1.0)
        self.assertAlmostEqual(hd.mb_per_month, 5.5, delta=0.1)
        self.assertAlmostEqual(sd.mb_per_month, 1.5, delta=0.1)

    def test_scaling_hourly_daylight_vs_day_and_night(self) -> None:
        day_only = calculate_monthly_data_mb(185.0, CAPTURE_MODE_DAYLIGHT_ONLY, 60, 60, 12.0)
        both = calculate_monthly_data_mb(185.0, CAPTURE_MODE_DAYLIGHT_AND_NIGHT, 60, 60, 12.0)
        self.assertEqual(day_only.total_requests_per_day, 12.0)
        self.assertEqual(both.total_requests_per_day, 24.0)
        self.assertAlmostEqual(both.mb_per_month, day_only.mb_per_month * 2, delta=0.2)

    def test_15_min_daylight_plus_120_min_night(self) -> None:
        est = calculate_monthly_data_mb(185.0, CAPTURE_MODE_DAYLIGHT_AND_NIGHT, 15, 120, 10.0)
        self.assertEqual(est.daylight_requests_per_day, 40.0)
        self.assertEqual(est.night_requests_per_day, 7.0)
        self.assertEqual(est.total_requests_per_day, 47.0)

    def test_is_capture_allowed_with_elevation_offset(self) -> None:
        self.assertTrue(is_capture_allowed("above_horizon", 5.0, CAPTURE_MODE_DAYLIGHT_ONLY, 0.0))
        self.assertFalse(is_capture_allowed("below_horizon", -2.0, CAPTURE_MODE_DAYLIGHT_ONLY, 0.0))
        self.assertTrue(is_capture_allowed("below_horizon", -2.0, CAPTURE_MODE_DAYLIGHT_ONLY, -6.0))
        self.assertTrue(is_capture_allowed("below_horizon", -20.0, CAPTURE_MODE_DAYLIGHT_AND_NIGHT, 0.0))
        self.assertTrue(is_capture_allowed("above_horizon", None, CAPTURE_MODE_DAYLIGHT_ONLY, 0.0))
        self.assertFalse(is_capture_allowed("below_horizon", None, CAPTURE_MODE_DAYLIGHT_ONLY, 0.0))

    def test_current_interval_minutes(self) -> None:
        self.assertEqual(
            current_interval_minutes("below_horizon", -10.0, CAPTURE_MODE_DAYLIGHT_AND_NIGHT, 60, 360),
            360,
        )
        self.assertEqual(
            current_interval_minutes("above_horizon", 10.0, CAPTURE_MODE_DAYLIGHT_AND_NIGHT, 60, 360),
            60,
        )
        self.assertEqual(
            current_interval_minutes("below_horizon", -10.0, CAPTURE_MODE_DAYLIGHT_ONLY, 60, 360),
            60,
        )

    def test_estimate_daylight_hours_from_sun_attrs(self) -> None:
        # Nighttime: next_rising < next_setting (8.5 h day in winter)
        attrs_night = {
            "next_rising": "2026-12-24T07:00:00+00:00",
            "next_setting": "2026-12-24T15:30:00+00:00",
        }
        self.assertAlmostEqual(estimate_daylight_hours_from_sun_attrs(attrs_night), 8.5, delta=0.05)
        # Daytime: next_setting < next_rising (15.5 h night -> 8.5 h day)
        attrs_day = {
            "next_setting": "2026-12-24T15:30:00+00:00",
            "next_rising": "2026-12-25T07:00:00+00:00",
        }
        self.assertAlmostEqual(estimate_daylight_hours_from_sun_attrs(attrs_day), 8.5, delta=0.05)


if __name__ == "__main__":
    unittest.main()
