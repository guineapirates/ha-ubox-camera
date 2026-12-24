"""Data usage calculator and daylight/nighttime scheduling helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .const import (
    CAPTURE_MODE_DAYLIGHT_AND_NIGHT,
    CAPTURE_MODE_DAYLIGHT_ONLY,
    DAYS_PER_MONTH,
    DEFAULT_DAYLIGHT_HOURS,
    DEFAULT_KB_PER_REQUEST_HD,
    DEFAULT_KB_PER_REQUEST_SD,
    QUALITY_HD,
)


@dataclass(frozen=True, slots=True)
class DataEstimate:
    """Estimated cellular data consumption for a snapshot schedule."""

    kb_per_request: float
    daylight_hours: float
    daylight_requests_per_day: float
    night_requests_per_day: float
    total_requests_per_day: float
    mb_per_day: float
    mb_per_month: float


def default_kb_for_quality(quality: str) -> float:
    """Return calibrated default wire KB per snapshot for a quality tier."""
    return DEFAULT_KB_PER_REQUEST_HD if quality == QUALITY_HD else DEFAULT_KB_PER_REQUEST_SD


def estimate_daylight_hours_from_sun_attrs(attrs: dict[str, Any] | None) -> float:
    """Estimate current daylight duration in hours from Home Assistant sun.sun attrs."""
    if not attrs:
        return DEFAULT_DAYLIGHT_HOURS
    next_rising_s = attrs.get("next_rising")
    next_setting_s = attrs.get("next_setting")
    if not next_rising_s or not next_setting_s:
        return DEFAULT_DAYLIGHT_HOURS
    try:
        rising = datetime.fromisoformat(str(next_rising_s).replace("Z", "+00:00"))
        setting = datetime.fromisoformat(str(next_setting_s).replace("Z", "+00:00"))
    except ValueError:
        return DEFAULT_DAYLIGHT_HOURS

    # If currently daytime, next_setting < next_rising so daylight = 24h - (rising - setting).
    # If currently nighttime, next_rising < next_setting so daylight = setting - rising.
    if setting >= rising:
        hours = (setting - rising).total_seconds() / 3600.0
    else:
        night_hours = (rising - setting).total_seconds() / 3600.0
        hours = 24.0 - night_hours
    # Normalize if timestamps span > 24 h
    while hours < 0:
        hours += 24.0
    while hours > 24:
        hours -= 24.0
    return max(4.0, min(20.0, round(hours, 2)))


def calculate_monthly_data_mb(
    kb_per_request: float,
    capture_mode: str,
    daylight_interval_min: int,
    night_interval_min: int,
    daylight_hours: float = DEFAULT_DAYLIGHT_HOURS,
    days_per_month: float = DAYS_PER_MONTH,
) -> DataEstimate:
    """Calculate projected requests/day, MB/day, and MB/month for a schedule."""
    kb = max(1.0, float(kb_per_request))
    dl_hours = max(4.0, min(20.0, float(daylight_hours)))
    dl_min = max(1, int(daylight_interval_min))
    nt_min = max(1, int(night_interval_min))

    if dl_min >= 1440:
        day_reqs = 1.0
    else:
        day_reqs = max(1.0, (dl_hours * 60.0) / dl_min)

    if capture_mode == CAPTURE_MODE_DAYLIGHT_AND_NIGHT:
        night_hours = 24.0 - dl_hours
        if dl_min >= 1440 and nt_min >= 1440:
            night_reqs = 0.0
        else:
            night_reqs = max(0.0, (night_hours * 60.0) / nt_min)
    else:
        night_reqs = 0.0

    total_reqs = day_reqs + night_reqs
    mb_per_day = (total_reqs * kb) / 1024.0
    mb_per_month = mb_per_day * days_per_month

    return DataEstimate(
        kb_per_request=round(kb, 1),
        daylight_hours=round(dl_hours, 1),
        daylight_requests_per_day=round(day_reqs, 2),
        night_requests_per_day=round(night_reqs, 2),
        total_requests_per_day=round(total_reqs, 2),
        mb_per_day=round(mb_per_day, 2),
        mb_per_month=round(mb_per_month, 1),
    )


def is_daylight(
    sun_state: str | None,
    sun_elevation: float | None,
    elevation_offset: float = 0.0,
) -> bool:
    """Return True if sun is considered up for capture scheduling."""
    if sun_elevation is not None:
        try:
            return float(sun_elevation) >= float(elevation_offset)
        except (TypeError, ValueError):
            pass
    if sun_state is None:
        return True
    return sun_state == "above_horizon"


def is_capture_allowed(
    sun_state: str | None,
    sun_elevation: float | None,
    capture_mode: str,
    elevation_offset: float = 0.0,
) -> bool:
    """Return True if scheduled capture is allowed under current sun conditions."""
    if capture_mode == CAPTURE_MODE_DAYLIGHT_AND_NIGHT:
        return True
    return is_daylight(sun_state, sun_elevation, elevation_offset)


def current_interval_minutes(
    sun_state: str | None,
    sun_elevation: float | None,
    capture_mode: str,
    daylight_interval_min: int,
    night_interval_min: int,
    elevation_offset: float = 0.0,
) -> int:
    """Return the active capture interval in minutes for current sun conditions."""
    if capture_mode == CAPTURE_MODE_DAYLIGHT_ONLY:
        return max(1, int(daylight_interval_min))
    if is_daylight(sun_state, sun_elevation, elevation_offset):
        return max(1, int(daylight_interval_min))
    return max(1, int(night_interval_min))


def next_capture_delay(
    sun_state: str | None,
    sun_elevation: float | None,
    capture_mode: str,
    daylight_interval_min: int,
    night_interval_min: int,
    elevation_offset: float = 0.0,
) -> timedelta:
    """Return timedelta until the next scheduled capture check."""
    minutes = current_interval_minutes(
        sun_state,
        sun_elevation,
        capture_mode,
        daylight_interval_min,
        night_interval_min,
        elevation_offset,
    )
    return timedelta(minutes=minutes)
