"""Coordinator managing scheduled P4P snapshots and 4G data tracking."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_track_point_in_time,
    async_track_state_change_event,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .cloud import UBoxCloudClient, UBoxCloudError
from .const import (
    CAPTURE_COOLDOWN_SEC,
    CAPTURE_MODE_DAYLIGHT_ONLY,
    CONF_ALARM_COOLDOWN_SEC,
    CONF_CAMERA_NAME,
    CONF_CAPTURE_MODE,
    CONF_CLOUD_POLL_INTERVAL_MIN,
    CONF_DAYLIGHT_INTERVAL_MIN,
    CONF_DEVICE_PWD,
    CONF_EMAIL,
    CONF_ENABLE_CLOUD_POLLING,
    CONF_MAX_RETRIES,
    CONF_NIGHT_INTERVAL_MIN,
    CONF_PASSWORD_HASH,
    CONF_STREAM_QUALITY,
    CONF_SUN_ELEVATION_OFFSET,
    CONF_UID,
    DEFAULT_ALARM_COOLDOWN_SEC,
    DEFAULT_CAPTURE_MODE,
    DEFAULT_CLOUD_POLL_INTERVAL_MIN,
    DEFAULT_DAYLIGHT_INTERVAL_MIN,
    DEFAULT_ENABLE_CLOUD_POLLING,
    DEFAULT_MAX_RETRIES,
    DEFAULT_NIGHT_INTERVAL_MIN,
    DEFAULT_STREAM_QUALITY,
    DEFAULT_SUN_ELEVATION_OFFSET,
    DOMAIN,
    EVENT_UBOX_ALARM,
    QUALITY_HD,
)
from .data_calc import (
    DataEstimate,
    calculate_monthly_data_mb,
    default_kb_for_quality,
    estimate_daylight_hours_from_sun_attrs,
    is_capture_allowed,
    next_capture_delay,
)
from .p4p import SnapshotResult, UBoxP4PError, async_capture_snapshot

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class UBoxState:
    """State snapshot exposed to Home Assistant entities."""

    jpeg_bytes: bytes | None = None
    width: int = 0
    height: int = 0
    codec: str | None = None
    stream_index: int | None = None
    last_wire_kb: float | None = None
    last_wire_tx_kb: float | None = None
    last_wire_rx_kb: float | None = None
    last_capture: datetime | None = None
    last_relay: str | None = None
    last_duration_sec: float | None = None
    last_error: str | None = None
    monthly_bytes_used: int = 0
    monthly_key: str = ""
    rolling_kb_hd: float = default_kb_for_quality("hd")
    rolling_kb_sd: float = default_kb_for_quality("sd")
    samples_hd: int = 0
    samples_sd: int = 0
    estimate: DataEstimate | None = None
    battery: int | None = None
    online_state: str | None = None
    is_online: bool | None = None
    last_alarm_id: str | None = None
    last_alarm_time: datetime | None = None
    last_alarm_type: str | None = None
    last_alarm_message: str | None = None
    last_alarm_image_url: str | None = None
    last_alarm_jpeg: bytes | None = None
    alarm_active: bool = False
    last_cloud_poll: datetime | None = None
    last_cloud_error: str | None = None


class UBoxCameraCoordinator(DataUpdateCoordinator[UBoxState]):
    """Coordinates P4P captures, sun-aware scheduling, and wire-data accounting."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=None,
        )
        self.entry = entry
        self.uid: str = entry.data[CONF_UID]
        self.device_pwd: str = entry.data[CONF_DEVICE_PWD]
        self.camera_name: str = entry.data.get(CONF_CAMERA_NAME, self.uid)
        self.email: str = str(entry.data.get(CONF_EMAIL) or "").strip()
        self.password_hash: str = str(entry.data.get(CONF_PASSWORD_HASH) or "").strip()

        self._lock = asyncio.Lock()
        self._cloud_lock = asyncio.Lock()
        self._cloud_client: UBoxCloudClient | None = None
        self._cloud_initialized = False
        self._last_attempt_monotonic = 0.0
        self._unsub_timer: CALLBACK_TYPE | None = None
        self._unsub_cloud_timer: CALLBACK_TYPE | None = None
        self._unsub_alarm_clear: CALLBACK_TYPE | None = None
        self._unsub_sun: CALLBACK_TYPE | None = None
        self._state = UBoxState(monthly_key=self._current_month_key())
        self._refresh_estimate()
        self.data = self._state

    @staticmethod
    def _current_month_key() -> str:
        now = dt_util.now()
        return f"{now.year:04d}-{now.month:02d}"

    def _opt(self, key: str, default: Any) -> Any:
        if key in self.entry.options:
            return self.entry.options[key]
        return self.entry.data.get(key, default)

    @property
    def stream_quality(self) -> str:
        return str(self._opt(CONF_STREAM_QUALITY, DEFAULT_STREAM_QUALITY))

    @property
    def capture_mode(self) -> str:
        return str(self._opt(CONF_CAPTURE_MODE, DEFAULT_CAPTURE_MODE))

    @property
    def daylight_interval_min(self) -> int:
        return int(self._opt(CONF_DAYLIGHT_INTERVAL_MIN, DEFAULT_DAYLIGHT_INTERVAL_MIN))

    @property
    def night_interval_min(self) -> int:
        return int(self._opt(CONF_NIGHT_INTERVAL_MIN, DEFAULT_NIGHT_INTERVAL_MIN))

    @property
    def sun_elevation_offset(self) -> float:
        return float(
            self._opt(CONF_SUN_ELEVATION_OFFSET, DEFAULT_SUN_ELEVATION_OFFSET)
        )

    @property
    def max_retries(self) -> int:
        return int(self._opt(CONF_MAX_RETRIES, DEFAULT_MAX_RETRIES))

    @property
    def has_cloud_auth(self) -> bool:
        return bool(self.email and self.password_hash)

    @property
    def enable_cloud_polling(self) -> bool:
        return bool(
            self._opt(CONF_ENABLE_CLOUD_POLLING, DEFAULT_ENABLE_CLOUD_POLLING)
        )

    @property
    def cloud_poll_interval_min(self) -> int:
        return max(
            1,
            int(
                self._opt(
                    CONF_CLOUD_POLL_INTERVAL_MIN, DEFAULT_CLOUD_POLL_INTERVAL_MIN
                )
            ),
        )

    @property
    def alarm_cooldown_sec(self) -> int:
        return max(
            30,
            int(self._opt(CONF_ALARM_COOLDOWN_SEC, DEFAULT_ALARM_COOLDOWN_SEC)),
        )

    def _sun_info(self) -> tuple[str | None, float | None, dict[str, Any] | None]:
        sun = self.hass.states.get("sun.sun")
        if sun is None:
            return None, None, None
        elev = sun.attributes.get("elevation")
        try:
            elev_f = float(elev) if elev is not None else None
        except (TypeError, ValueError):
            elev_f = None
        return sun.state, elev_f, dict(sun.attributes)

    def current_kb_basis(self, quality: str | None = None) -> float:
        q = quality or self.stream_quality
        return (
            self._state.rolling_kb_hd if q == QUALITY_HD else self._state.rolling_kb_sd
        )

    def compute_estimate(
        self,
        *,
        quality: str | None = None,
        capture_mode: str | None = None,
        daylight_interval_min: int | None = None,
        night_interval_min: int | None = None,
    ) -> DataEstimate:
        """Compute monthly MB estimate for current or candidate options."""
        _state, _elev, attrs = self._sun_info()
        daylight_hours = estimate_daylight_hours_from_sun_attrs(attrs)
        q = quality or self.stream_quality
        return calculate_monthly_data_mb(
            kb_per_request=self.current_kb_basis(q),
            capture_mode=capture_mode or self.capture_mode,
            daylight_interval_min=(
                daylight_interval_min
                if daylight_interval_min is not None
                else self.daylight_interval_min
            ),
            night_interval_min=(
                night_interval_min
                if night_interval_min is not None
                else self.night_interval_min
            ),
            daylight_hours=daylight_hours,
        )

    def _refresh_estimate(self) -> None:
        self._state.estimate = self.compute_estimate()

    def restore_monthly_bytes(self, total_bytes: int, month_key: str) -> None:
        """Restore persisted monthly data usage if still in the same calendar month."""
        cur = self._current_month_key()
        if month_key == cur and total_bytes > self._state.monthly_bytes_used:
            self._state.monthly_key = cur
            self._state.monthly_bytes_used = int(total_bytes)
            self.async_set_updated_data(self._state)

    def async_start_scheduling(self) -> None:
        """Begin sun-aware snapshot captures and optional cloud alarm polling."""
        self.async_stop_scheduling()
        self._unsub_sun = async_track_state_change_event(
            self.hass, ["sun.sun"], self._async_on_sun_change
        )
        # Schedule initial capture promptly (15 s after startup) if allowed.
        self._schedule_next(dt_util.utcnow() + timedelta(seconds=15))
        if self.has_cloud_auth and self.enable_cloud_polling:
            self._schedule_cloud_poll(dt_util.utcnow() + timedelta(seconds=5))

    def async_stop_scheduling(self) -> None:
        """Cancel pending timers and sun listeners."""
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None
        if self._unsub_cloud_timer is not None:
            self._unsub_cloud_timer()
            self._unsub_cloud_timer = None
        if self._unsub_alarm_clear is not None:
            self._unsub_alarm_clear()
            self._unsub_alarm_clear = None
        if self._unsub_sun is not None:
            self._unsub_sun()
            self._unsub_sun = None

    def async_handle_options_updated(self) -> None:
        """Recompute data estimate and reschedule immediately after options change."""
        self._refresh_estimate()
        self.async_set_updated_data(self._state)
        self._schedule_next_from_now()
        if self._unsub_cloud_timer is not None:
            self._unsub_cloud_timer()
            self._unsub_cloud_timer = None
        if self.has_cloud_auth and self.enable_cloud_polling:
            self._schedule_cloud_poll(
                dt_util.utcnow() + timedelta(seconds=5)
            )

    def _schedule_cloud_poll(self, when: datetime) -> None:
        if self._unsub_cloud_timer is not None:
            self._unsub_cloud_timer()
            self._unsub_cloud_timer = None
        self._unsub_cloud_timer = async_track_point_in_time(
            self.hass, self._async_cloud_poll_tick, when
        )

    def _schedule_alarm_clear(self, delay_sec: int) -> None:
        if self._unsub_alarm_clear is not None:
            self._unsub_alarm_clear()
            self._unsub_alarm_clear = None
        self._unsub_alarm_clear = async_track_point_in_time(
            self.hass,
            self._async_clear_alarm,
            dt_util.utcnow() + timedelta(seconds=max(1, delay_sec)),
        )

    async def _async_clear_alarm(self, _now: datetime) -> None:
        self._unsub_alarm_clear = None
        if self._state.alarm_active:
            self._state.alarm_active = False
            self.async_set_updated_data(self._state)

    async def _async_cloud_poll_tick(self, _now: datetime) -> None:
        self._unsub_cloud_timer = None
        if not (self.has_cloud_auth and self.enable_cloud_polling):
            return
        await self.async_poll_cloud()
        self._schedule_cloud_poll(
            dt_util.utcnow() + timedelta(minutes=self.cloud_poll_interval_min)
        )

    async def async_poll_cloud(self) -> None:
        """Poll UBIA cloud for battery, online state, and motion/alarm events (0 KB SIM data)."""
        if not self.has_cloud_auth or self._cloud_lock.locked():
            return
        async with self._cloud_lock:
            if self._cloud_client is None:
                self._cloud_client = UBoxCloudClient(
                    async_get_clientsession(self.hass),
                    self.email,
                    self.password_hash,
                )
            now_utc = dt_util.utcnow()
            try:
                dev = await self._cloud_client.async_get_device(self.uid)
                if dev is not None:
                    self._state.battery = dev.battery
                    self._state.online_state = dev.online_state
                    self._state.is_online = (
                        str(dev.online_state).lower() in ("2", "online")
                        if dev.online_state is not None
                        else None
                    )
                    if dev.device_pwd and dev.device_pwd != self.device_pwd:
                        self.device_pwd = dev.device_pwd

                events = await self._cloud_client.async_get_recent_events(self.uid)
                if events:
                    latest = events[0]
                    is_new = (
                        self._cloud_initialized
                        and latest.event_id != self._state.last_alarm_id
                        and (
                            self._state.last_alarm_time is None
                            or latest.event_time > self._state.last_alarm_time
                        )
                    )
                    if (
                        not self._cloud_initialized
                        or is_new
                        or latest.event_id != self._state.last_alarm_id
                    ):
                        self._state.last_alarm_id = latest.event_id
                        self._state.last_alarm_time = latest.event_time
                        self._state.last_alarm_type = latest.event_type
                        self._state.last_alarm_message = latest.event_message
                        self._state.last_alarm_image_url = latest.image_url
                        if latest.battery is not None and self._state.battery is None:
                            self._state.battery = latest.battery
                        if latest.image_url:
                            img = await self._cloud_client.async_download_image(
                                latest.image_url
                            )
                            if img:
                                self._state.last_alarm_jpeg = img

                    age_sec = (now_utc - latest.event_time).total_seconds()
                    if is_new:
                        self._state.alarm_active = True
                        self._schedule_alarm_clear(self.alarm_cooldown_sec)
                        self.hass.bus.async_fire(
                            EVENT_UBOX_ALARM,
                            {
                                "entry_id": self.entry.entry_id,
                                "camera_name": self.camera_name,
                                "uid": self.uid,
                                "event_id": latest.event_id,
                                "event_time": latest.event_time.isoformat(),
                                "event_type": latest.event_type,
                                "event_message": latest.event_message,
                                "ai_flag": latest.ai_flag,
                            },
                        )
                    elif not self._cloud_initialized:
                        if 0 <= age_sec < self.alarm_cooldown_sec:
                            self._state.alarm_active = True
                            self._schedule_alarm_clear(
                                int(self.alarm_cooldown_sec - age_sec)
                            )
                        else:
                            self._state.alarm_active = False
                    elif self._state.alarm_active and age_sec >= self.alarm_cooldown_sec:
                        self._state.alarm_active = False

                self._cloud_initialized = True
                self._state.last_cloud_poll = now_utc
                self._state.last_cloud_error = None
            except UBoxCloudError as err:
                _LOGGER.warning(
                    "UBIA cloud poll failed for %s: %s", self.camera_name, err
                )
                self._state.last_cloud_error = str(err)
            except Exception as err:  # pragma: no cover
                _LOGGER.exception(
                    "Unexpected UBIA cloud poll error for %s", self.camera_name
                )
                self._state.last_cloud_error = str(err)
            self.async_set_updated_data(self._state)

    def _schedule_next(self, when: datetime) -> None:
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None
        self._unsub_timer = async_track_point_in_time(
            self.hass, self._async_scheduled_tick, when
        )
        _LOGGER.debug(
            "Next UBox snapshot check for %s scheduled at %s",
            self.camera_name,
            when.isoformat(),
        )

    def _schedule_next_from_now(self) -> None:
        sun_state, sun_elev, _attrs = self._sun_info()
        delay = next_capture_delay(
            sun_state,
            sun_elev,
            self.capture_mode,
            self.daylight_interval_min,
            self.night_interval_min,
            self.sun_elevation_offset,
        )
        self._schedule_next(dt_util.utcnow() + delay)

    @callback
    def _async_on_sun_change(self, event: Event) -> None:
        """Trigger capture promptly when sunrise opens a daylight_only window."""
        if self.capture_mode != CAPTURE_MODE_DAYLIGHT_ONLY:
            return
        sun_state, sun_elev, _attrs = self._sun_info()
        if not is_capture_allowed(
            sun_state, sun_elev, self.capture_mode, self.sun_elevation_offset
        ):
            return
        last = self._state.last_capture
        if last is None or (
            dt_util.utcnow() - last >= timedelta(minutes=self.daylight_interval_min)
        ):
            self._schedule_next(dt_util.utcnow() + timedelta(seconds=10))

    async def _async_scheduled_tick(self, _now: datetime) -> None:
        self._unsub_timer = None
        sun_state, sun_elev, _attrs = self._sun_info()
        interval_min = self._current_interval_min(sun_state, sun_elev)
        last = self._state.last_capture
        recently_captured = (
            last is not None
            and (dt_util.utcnow() - last) < timedelta(minutes=interval_min)
        )
        if recently_captured:
            _LOGGER.debug(
                "Skipping scheduled UBox snapshot for %s (already captured within %d min)",
                self.camera_name,
                interval_min,
            )
        elif is_capture_allowed(
            sun_state, sun_elev, self.capture_mode, self.sun_elevation_offset
        ):
            await self.async_capture_now(force=False)
        else:
            _LOGGER.debug(
                "Skipping scheduled UBox snapshot for %s (outside daylight window)",
                self.camera_name,
            )
        self._schedule_next_from_now()

    def _current_interval_min(
        self, sun_state: str | None, sun_elev: float | None
    ) -> int:
        return int(
            next_capture_delay(
                sun_state,
                sun_elev,
                self.capture_mode,
                self.daylight_interval_min,
                self.night_interval_min,
                self.sun_elevation_offset,
            ).total_seconds()
            // 60
        )

    async def async_capture_now(
        self,
        *,
        quality_override: str | None = None,
        force: bool = True,
    ) -> SnapshotResult | None:
        """Capture one snapshot immediately while enforcing lock + cooldown."""
        if self._lock.locked():
            _LOGGER.debug("Capture already in progress for %s; skipping", self.camera_name)
            return None

        async with self._lock:
            now_m = time.monotonic()
            elapsed = now_m - self._last_attempt_monotonic
            if self._last_attempt_monotonic > 0 and elapsed < CAPTURE_COOLDOWN_SEC:
                wait = CAPTURE_COOLDOWN_SEC - elapsed
                if force:
                    await asyncio.sleep(wait)
                else:
                    return None

            self._last_attempt_monotonic = time.monotonic()
            quality = quality_override or self.stream_quality
            try:
                result = await async_capture_snapshot(
                    self.uid,
                    self.device_pwd,
                    quality=quality,
                    max_retries=self.max_retries,
                )
            except UBoxP4PError as err:
                _LOGGER.warning("UBox snapshot failed for %s: %s", self.camera_name, err)
                self._state.last_error = str(err)
                self._refresh_estimate()
                self.async_set_updated_data(self._state)
                return None

            cur_month = self._current_month_key()
            if self._state.monthly_key != cur_month:
                self._state.monthly_key = cur_month
                self._state.monthly_bytes_used = 0

            wire_kb = result.total_wire_bytes / 1024.0
            self._state.jpeg_bytes = result.jpeg_bytes
            self._state.width = result.width
            self._state.height = result.height
            self._state.codec = result.codec
            self._state.stream_index = result.stream_index
            self._state.last_wire_kb = round(wire_kb, 1)
            self._state.last_wire_tx_kb = round(result.wire_bytes_tx / 1024.0, 1)
            self._state.last_wire_rx_kb = round(result.wire_bytes_rx / 1024.0, 1)
            self._state.last_capture = dt_util.utcnow()
            self._state.last_relay = result.relay_used
            self._state.last_duration_sec = round(result.duration_sec, 2)
            self._state.last_error = None
            self._state.monthly_bytes_used += result.total_wire_bytes

            # Update rolling average for the actual resolution delivered
            if result.stream_index == 1:
                n = self._state.samples_hd + 1
                if n == 1:
                    self._state.rolling_kb_hd = wire_kb
                else:
                    self._state.rolling_kb_hd = (
                        self._state.rolling_kb_hd * 0.7 + wire_kb * 0.3
                    )
                self._state.samples_hd = n
            else:
                n = self._state.samples_sd + 1
                if n == 1:
                    self._state.rolling_kb_sd = wire_kb
                else:
                    self._state.rolling_kb_sd = (
                        self._state.rolling_kb_sd * 0.7 + wire_kb * 0.3
                    )
                self._state.samples_sd = n

            self._refresh_estimate()
            self.async_set_updated_data(self._state)
            _LOGGER.info(
                "Captured UBox snapshot for %s: %dx%d %s, %.1f KB wire via %s",
                self.camera_name,
                result.width,
                result.height,
                result.codec,
                wire_kb,
                result.relay_used,
            )
            return result
