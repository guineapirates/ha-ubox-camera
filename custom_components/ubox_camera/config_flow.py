"""Config flow and options flow with live 4G monthly data calculator."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .cloud import (
    CloudDevice,
    UBoxCloudAuthError,
    UBoxCloudError,
    async_fetch_devices,
    async_login_with_hashes,
    hash_password_candidates,
)
from .const import (
    AUTH_MODE_CLOUD,
    AUTH_MODE_MANUAL,
    CAPTURE_MODE_DAYLIGHT_AND_NIGHT,
    CAPTURE_MODE_DAYLIGHT_ONLY,
    CONF_ALARM_COOLDOWN_SEC,
    CONF_AUTH_MODE,
    CONF_CAMERA_NAME,
    CONF_CAPTURE_MODE,
    CONF_CLOUD_POLL_INTERVAL_MIN,
    CONF_DAYLIGHT_INTERVAL_MIN,
    CONF_DEVICE_PWD,
    CONF_EMAIL,
    CONF_ENABLE_CLOUD_POLLING,
    CONF_NIGHT_INTERVAL_MIN,
    CONF_PASSWORD,
    CONF_PASSWORD_HASH,
    CONF_STREAM_QUALITY,
    CONF_SUN_ELEVATION_OFFSET,
    CONF_UID,
    DEFAULT_ALARM_COOLDOWN_SEC,
    DEFAULT_CAPTURE_MODE,
    DEFAULT_CLOUD_POLL_INTERVAL_MIN,
    DEFAULT_DAYLIGHT_INTERVAL_MIN,
    DEFAULT_ENABLE_CLOUD_POLLING,
    DEFAULT_NIGHT_INTERVAL_MIN,
    DEFAULT_STREAM_QUALITY,
    DEFAULT_SUN_ELEVATION_OFFSET,
    DOMAIN,
    MAX_CLOUD_POLL_INTERVAL_MIN,
    MAX_INTERVAL_MIN,
    MIN_CLOUD_POLL_INTERVAL_MIN,
    MIN_DAYLIGHT_INTERVAL_MIN,
    MIN_NIGHT_INTERVAL_MIN,
    QUALITY_HD,
    QUALITY_SD,
)
from .data_calc import (
    calculate_monthly_data_mb,
    default_kb_for_quality,
    estimate_daylight_hours_from_sun_attrs,
)

_LOGGER = logging.getLogger(__name__)


def _quality_selector() -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=[QUALITY_HD, QUALITY_SD],
            translation_key="stream_quality",
            mode=SelectSelectorMode.DROPDOWN,
        )
    )


def _capture_mode_selector() -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=[CAPTURE_MODE_DAYLIGHT_ONLY, CAPTURE_MODE_DAYLIGHT_AND_NIGHT],
            translation_key="capture_mode",
            mode=SelectSelectorMode.DROPDOWN,
        )
    )


def _settings_schema(defaults: dict[str, Any], *, include_cloud: bool = False) -> vol.Schema:
    schema_dict: dict[Any, Any] = {
        vol.Required(
            CONF_STREAM_QUALITY,
            default=defaults.get(CONF_STREAM_QUALITY, DEFAULT_STREAM_QUALITY),
        ): _quality_selector(),
        vol.Required(
            CONF_CAPTURE_MODE,
            default=defaults.get(CONF_CAPTURE_MODE, DEFAULT_CAPTURE_MODE),
        ): _capture_mode_selector(),
        vol.Required(
            CONF_DAYLIGHT_INTERVAL_MIN,
            default=defaults.get(
                CONF_DAYLIGHT_INTERVAL_MIN, DEFAULT_DAYLIGHT_INTERVAL_MIN
            ),
        ): NumberSelector(
            NumberSelectorConfig(
                min=MIN_DAYLIGHT_INTERVAL_MIN,
                max=MAX_INTERVAL_MIN,
                step=5,
                unit_of_measurement="min",
                mode=NumberSelectorMode.BOX,
            )
        ),
        vol.Required(
            CONF_NIGHT_INTERVAL_MIN,
            default=defaults.get(
                CONF_NIGHT_INTERVAL_MIN, DEFAULT_NIGHT_INTERVAL_MIN
            ),
        ): NumberSelector(
            NumberSelectorConfig(
                min=MIN_NIGHT_INTERVAL_MIN,
                max=MAX_INTERVAL_MIN,
                step=15,
                unit_of_measurement="min",
                mode=NumberSelectorMode.BOX,
            )
        ),
        vol.Required(
            CONF_SUN_ELEVATION_OFFSET,
            default=defaults.get(
                CONF_SUN_ELEVATION_OFFSET, DEFAULT_SUN_ELEVATION_OFFSET
            ),
        ): NumberSelector(
            NumberSelectorConfig(
                min=-18,
                max=18,
                step=0.5,
                unit_of_measurement="°",
                mode=NumberSelectorMode.BOX,
            )
        ),
    }
    if include_cloud:
        schema_dict[
            vol.Required(
                CONF_ENABLE_CLOUD_POLLING,
                default=defaults.get(
                    CONF_ENABLE_CLOUD_POLLING, DEFAULT_ENABLE_CLOUD_POLLING
                ),
            )
        ] = bool
        schema_dict[
            vol.Required(
                CONF_CLOUD_POLL_INTERVAL_MIN,
                default=defaults.get(
                    CONF_CLOUD_POLL_INTERVAL_MIN, DEFAULT_CLOUD_POLL_INTERVAL_MIN
                ),
            )
        ] = NumberSelector(
            NumberSelectorConfig(
                min=MIN_CLOUD_POLL_INTERVAL_MIN,
                max=MAX_CLOUD_POLL_INTERVAL_MIN,
                step=1,
                unit_of_measurement="min",
                mode=NumberSelectorMode.BOX,
            )
        )
        schema_dict[
            vol.Required(
                CONF_ALARM_COOLDOWN_SEC,
                default=defaults.get(
                    CONF_ALARM_COOLDOWN_SEC, DEFAULT_ALARM_COOLDOWN_SEC
                ),
            )
        ] = NumberSelector(
            NumberSelectorConfig(
                min=30,
                max=3600,
                step=30,
                unit_of_measurement="s",
                mode=NumberSelectorMode.BOX,
            )
        )
    return vol.Schema(schema_dict)


def _sun_daylight_hours(hass) -> float:
    sun = hass.states.get("sun.sun")
    return estimate_daylight_hours_from_sun_attrs(
        dict(sun.attributes) if sun is not None else None
    )


class UBoxCameraConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle config flow for UBox 4G Camera (P4P)."""

    VERSION = 1

    def __init__(self) -> None:
        self._devices: list[CloudDevice] = []
        self._selected: dict[str, Any] = {}
        self._cloud_email: str = ""
        self._cloud_pwd_hash: str = ""

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return UBoxCameraOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user choose Cloud Auto-Discovery or Manual credentials."""
        return self.async_show_menu(
            step_id="user",
            menu_options=[AUTH_MODE_CLOUD, AUTH_MODE_MANUAL],
        )

    async def async_step_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Authenticate against portal.ubianet.com to discover cameras."""
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            password = user_input[CONF_PASSWORD]
            session = async_get_clientsession(self.hass)
            try:
                hashes = hash_password_candidates(password)
                token, uuid, matched_hash = await async_login_with_hashes(
                    session, email, hashes
                )
                devices = await async_fetch_devices(session, token, uuid)
            except UBoxCloudAuthError:
                errors["base"] = "invalid_auth"
            except UBoxCloudError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error during UBIA cloud login")
                errors["base"] = "unknown"
            else:
                if not devices:
                    errors["base"] = "no_devices"
                else:
                    self._devices = devices
                    self._cloud_email = email
                    self._cloud_pwd_hash = matched_hash
                    if len(devices) == 1:
                        dev = devices[0]
                        self._selected = {
                            CONF_AUTH_MODE: AUTH_MODE_CLOUD,
                            CONF_EMAIL: email,
                            CONF_PASSWORD_HASH: matched_hash,
                            CONF_CAMERA_NAME: dev.name,
                            CONF_UID: dev.uid,
                            CONF_DEVICE_PWD: dev.device_pwd,
                        }
                        return await self.async_step_settings()
                    return await self.async_step_pick_device()

        return self.async_show_form(
            step_id="cloud",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_EMAIL): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
        )

    async def async_step_pick_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select one camera from the discovered UBIA device list."""
        if user_input is not None:
            uid = user_input[CONF_UID]
            dev = next(d for d in self._devices if d.uid == uid)
            self._selected = {
                CONF_AUTH_MODE: AUTH_MODE_CLOUD,
                CONF_EMAIL: self._cloud_email,
                CONF_PASSWORD_HASH: self._cloud_pwd_hash,
                CONF_CAMERA_NAME: dev.name,
                CONF_UID: dev.uid,
                CONF_DEVICE_PWD: dev.device_pwd,
            }
            return await self.async_step_settings()

        options = {
            d.uid: f"{d.name} ({d.uid})"
            + (f" — {d.battery}%" if d.battery is not None else "")
            for d in self._devices
        }
        return self.async_show_form(
            step_id="pick_device",
            data_schema=vol.Schema({vol.Required(CONF_UID): vol.In(options)}),
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Enter camera UID and 16-char device_pwd manually."""
        errors: dict[str, str] = {}
        if user_input is not None:
            uid = user_input[CONF_UID].strip().upper()
            pwd = user_input[CONF_DEVICE_PWD].strip()
            name = user_input[CONF_CAMERA_NAME].strip() or uid
            if len(uid) < 16 or len(uid) > 20:
                errors[CONF_UID] = "invalid_uid"
            elif len(pwd) != 16:
                errors[CONF_DEVICE_PWD] = "invalid_device_pwd"
            else:
                self._selected = {
                    CONF_AUTH_MODE: AUTH_MODE_MANUAL,
                    CONF_CAMERA_NAME: name,
                    CONF_UID: uid,
                    CONF_DEVICE_PWD: pwd,
                }
                return await self.async_step_settings()

        return self.async_show_form(
            step_id="manual",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CAMERA_NAME): str,
                    vol.Required(CONF_UID): str,
                    vol.Required(CONF_DEVICE_PWD): str,
                }
            ),
            errors=errors,
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure quality, daylight/nighttime mode, and intervals."""
        uid = self._selected[CONF_UID]
        await self.async_set_unique_id(uid)
        self._abort_if_unique_id_configured()
        include_cloud = bool(
            self._selected.get(CONF_EMAIL) and self._selected.get(CONF_PASSWORD_HASH)
        )

        if user_input is not None:
            options = {
                CONF_STREAM_QUALITY: user_input[CONF_STREAM_QUALITY],
                CONF_CAPTURE_MODE: user_input[CONF_CAPTURE_MODE],
                CONF_DAYLIGHT_INTERVAL_MIN: int(user_input[CONF_DAYLIGHT_INTERVAL_MIN]),
                CONF_NIGHT_INTERVAL_MIN: int(user_input[CONF_NIGHT_INTERVAL_MIN]),
                CONF_SUN_ELEVATION_OFFSET: float(user_input[CONF_SUN_ELEVATION_OFFSET]),
            }
            if include_cloud:
                options[CONF_ENABLE_CLOUD_POLLING] = bool(
                    user_input.get(CONF_ENABLE_CLOUD_POLLING, DEFAULT_ENABLE_CLOUD_POLLING)
                )
                options[CONF_CLOUD_POLL_INTERVAL_MIN] = int(
                    user_input.get(
                        CONF_CLOUD_POLL_INTERVAL_MIN, DEFAULT_CLOUD_POLL_INTERVAL_MIN
                    )
                )
                options[CONF_ALARM_COOLDOWN_SEC] = int(
                    user_input.get(CONF_ALARM_COOLDOWN_SEC, DEFAULT_ALARM_COOLDOWN_SEC)
                )
            return self.async_create_entry(
                title=self._selected[CONF_CAMERA_NAME],
                data=self._selected,
                options=options,
            )

        dl_hours = _sun_daylight_hours(self.hass)
        est = calculate_monthly_data_mb(
            kb_per_request=default_kb_for_quality(DEFAULT_STREAM_QUALITY),
            capture_mode=DEFAULT_CAPTURE_MODE,
            daylight_interval_min=DEFAULT_DAYLIGHT_INTERVAL_MIN,
            night_interval_min=DEFAULT_NIGHT_INTERVAL_MIN,
            daylight_hours=dl_hours,
        )
        return self.async_show_form(
            step_id="settings",
            data_schema=_settings_schema({}, include_cloud=include_cloud),
            description_placeholders={
                "kb_per_request": f"{est.kb_per_request:.0f}",
                "daylight_hours": f"{est.daylight_hours:.1f}",
                "est_requests_per_day": f"{est.total_requests_per_day:.1f}",
                "est_mb_per_month": f"{est.mb_per_month:.1f}",
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow updating UBox cloud login (enables alarms/battery) or device password."""
        errors: dict[str, str] = {}
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            password = user_input[CONF_PASSWORD]
            session = async_get_clientsession(self.hass)
            try:
                hashes = hash_password_candidates(password)
                token, uuid, matched_hash = await async_login_with_hashes(
                    session, email, hashes
                )
                devices = await async_fetch_devices(session, token, uuid)
            except UBoxCloudAuthError:
                errors["base"] = "invalid_auth"
            except UBoxCloudError:
                errors["base"] = "cannot_connect"
            else:
                uid = entry.data[CONF_UID]
                dev = next((d for d in devices if d.uid == uid), None)
                new_data = dict(entry.data)
                new_data[CONF_AUTH_MODE] = AUTH_MODE_CLOUD
                new_data[CONF_EMAIL] = email
                new_data[CONF_PASSWORD_HASH] = matched_hash
                if dev is not None:
                    new_data[CONF_DEVICE_PWD] = dev.device_pwd
                return self.async_update_reload_and_abort(
                    entry, data=new_data
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_EMAIL, default=entry.data.get(CONF_EMAIL, "")
                    ): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
        )


class UBoxCameraOptionsFlow(OptionsFlow):
    """Two-step options flow displaying recalculated monthly MB before saving."""

    def __init__(self) -> None:
        self._pending: dict[str, Any] = {}

    def _has_cloud_auth(self) -> bool:
        return bool(
            self.config_entry.data.get(CONF_EMAIL)
            and self.config_entry.data.get(CONF_PASSWORD_HASH)
        )

    def _current_defaults(self) -> dict[str, Any]:
        return {
            CONF_STREAM_QUALITY: self.config_entry.options.get(
                CONF_STREAM_QUALITY, DEFAULT_STREAM_QUALITY
            ),
            CONF_CAPTURE_MODE: self.config_entry.options.get(
                CONF_CAPTURE_MODE, DEFAULT_CAPTURE_MODE
            ),
            CONF_DAYLIGHT_INTERVAL_MIN: self.config_entry.options.get(
                CONF_DAYLIGHT_INTERVAL_MIN, DEFAULT_DAYLIGHT_INTERVAL_MIN
            ),
            CONF_NIGHT_INTERVAL_MIN: self.config_entry.options.get(
                CONF_NIGHT_INTERVAL_MIN, DEFAULT_NIGHT_INTERVAL_MIN
            ),
            CONF_SUN_ELEVATION_OFFSET: self.config_entry.options.get(
                CONF_SUN_ELEVATION_OFFSET, DEFAULT_SUN_ELEVATION_OFFSET
            ),
            CONF_ENABLE_CLOUD_POLLING: self.config_entry.options.get(
                CONF_ENABLE_CLOUD_POLLING, DEFAULT_ENABLE_CLOUD_POLLING
            ),
            CONF_CLOUD_POLL_INTERVAL_MIN: self.config_entry.options.get(
                CONF_CLOUD_POLL_INTERVAL_MIN, DEFAULT_CLOUD_POLL_INTERVAL_MIN
            ),
            CONF_ALARM_COOLDOWN_SEC: self.config_entry.options.get(
                CONF_ALARM_COOLDOWN_SEC, DEFAULT_ALARM_COOLDOWN_SEC
            ),
        }

    def _estimate_for(self, cfg: dict[str, Any]):
        coord = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        if coord is not None:
            return coord.compute_estimate(
                quality=cfg[CONF_STREAM_QUALITY],
                capture_mode=cfg[CONF_CAPTURE_MODE],
                daylight_interval_min=int(cfg[CONF_DAYLIGHT_INTERVAL_MIN]),
                night_interval_min=int(cfg[CONF_NIGHT_INTERVAL_MIN]),
            )
        return calculate_monthly_data_mb(
            kb_per_request=default_kb_for_quality(cfg[CONF_STREAM_QUALITY]),
            capture_mode=cfg[CONF_CAPTURE_MODE],
            daylight_interval_min=int(cfg[CONF_DAYLIGHT_INTERVAL_MIN]),
            night_interval_min=int(cfg[CONF_NIGHT_INTERVAL_MIN]),
            daylight_hours=_sun_daylight_hours(self.hass),
        )

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: edit quality, daylight/nighttime mode, and intervals."""
        if user_input is not None:
            self._pending = {
                CONF_STREAM_QUALITY: user_input[CONF_STREAM_QUALITY],
                CONF_CAPTURE_MODE: user_input[CONF_CAPTURE_MODE],
                CONF_DAYLIGHT_INTERVAL_MIN: int(user_input[CONF_DAYLIGHT_INTERVAL_MIN]),
                CONF_NIGHT_INTERVAL_MIN: int(user_input[CONF_NIGHT_INTERVAL_MIN]),
                CONF_SUN_ELEVATION_OFFSET: float(user_input[CONF_SUN_ELEVATION_OFFSET]),
            }
            if self._has_cloud_auth():
                self._pending[CONF_ENABLE_CLOUD_POLLING] = bool(
                    user_input.get(CONF_ENABLE_CLOUD_POLLING, DEFAULT_ENABLE_CLOUD_POLLING)
                )
                self._pending[CONF_CLOUD_POLL_INTERVAL_MIN] = int(
                    user_input.get(
                        CONF_CLOUD_POLL_INTERVAL_MIN, DEFAULT_CLOUD_POLL_INTERVAL_MIN
                    )
                )
                self._pending[CONF_ALARM_COOLDOWN_SEC] = int(
                    user_input.get(CONF_ALARM_COOLDOWN_SEC, DEFAULT_ALARM_COOLDOWN_SEC)
                )
            return await self.async_step_confirm()

        defaults = self._pending or self._current_defaults()
        est = self._estimate_for(defaults)
        return self.async_show_form(
            step_id="init",
            data_schema=_settings_schema(defaults, include_cloud=self._has_cloud_auth()),
            description_placeholders={
                "kb_per_request": f"{est.kb_per_request:.1f}",
                "daylight_hours": f"{est.daylight_hours:.1f}",
                "est_requests_per_day": f"{est.total_requests_per_day:.1f}",
                "est_mb_per_month": f"{est.mb_per_month:.1f}",
            },
        )

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: show exact recalculated monthly 4G data before saving."""
        if user_input is not None:
            if user_input.get("save_changes", True):
                return self.async_create_entry(title="", data=self._pending)
            return await self.async_step_init()

        est = self._estimate_for(self._pending)
        q_label = "HD (2304×1296)" if self._pending[CONF_STREAM_QUALITY] == QUALITY_HD else "SD (640×360)"
        mode_label = (
            "Daylight only"
            if self._pending[CONF_CAPTURE_MODE] == CAPTURE_MODE_DAYLIGHT_ONLY
            else "Daylight + Nighttime"
        )
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema(
                {vol.Required("save_changes", default=True): bool}
            ),
            description_placeholders={
                "quality_label": q_label,
                "capture_mode_label": mode_label,
                "daylight_interval_min": str(self._pending[CONF_DAYLIGHT_INTERVAL_MIN]),
                "night_interval_min": str(self._pending[CONF_NIGHT_INTERVAL_MIN]),
                "daylight_hours": f"{est.daylight_hours:.1f}",
                "kb_per_request": f"{est.kb_per_request:.1f}",
                "day_reqs": f"{est.daylight_requests_per_day:.1f}",
                "night_reqs": f"{est.night_requests_per_day:.1f}",
                "total_reqs": f"{est.total_requests_per_day:.1f}",
                "mb_per_day": f"{est.mb_per_day:.2f}",
                "mb_per_month": f"{est.mb_per_month:.1f}",
            },
        )
