"""The UBox 4G Camera (P4P) integration."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from .const import (
    ATTR_QUALITY,
    DOMAIN,
    QUALITY_HD,
    QUALITY_SD,
    SERVICE_CAPTURE_SNAPSHOT,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


PLATFORMS_LIST = [
    "camera",
    "sensor",
    "button",
    "binary_sensor",
    "image",
]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up UBox 4G Camera from a config entry."""
    import voluptuous as vol

    from homeassistant.const import Platform
    from homeassistant.core import ServiceCall

    from .coordinator import UBoxCameraCoordinator

    platforms: list[Platform] = [Platform(p) for p in PLATFORMS_LIST]
    service_capture_schema = vol.Schema(
        {
            vol.Optional(ATTR_QUALITY): vol.In([QUALITY_HD, QUALITY_SD]),
        }
    )

    hass.data.setdefault(DOMAIN, {})

    coordinator = UBoxCameraCoordinator(hass, entry)
    hass.data[DOMAIN][entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, platforms)
    coordinator.async_start_scheduling()

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    if not hass.services.has_service(DOMAIN, SERVICE_CAPTURE_SNAPSHOT):
        async def _async_handle_capture(call: ServiceCall) -> None:
            quality = call.data.get(ATTR_QUALITY)
            for coord in list(hass.data.get(DOMAIN, {}).values()):
                if isinstance(coord, UBoxCameraCoordinator):
                    await coord.async_capture_now(
                        quality_override=quality, force=True
                    )

        hass.services.async_register(
            DOMAIN,
            SERVICE_CAPTURE_SNAPSHOT,
            _async_handle_capture,
            schema=service_capture_schema,
        )

    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Handle options updates without dropping cached image or monthly totals."""
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is not None:
        coordinator.async_handle_options_updated()
    else:
        await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    from homeassistant.const import Platform

    platforms: list[Platform] = [Platform(p) for p in PLATFORMS_LIST]
    unload_ok = await hass.config_entries.async_unload_platforms(entry, platforms)
    if unload_ok:
        coordinator = hass.data[DOMAIN].pop(entry.entry_id, None)
        if coordinator is not None:
            coordinator.async_stop_scheduling()
        if not hass.data.get(DOMAIN):
            hass.services.async_remove(DOMAIN, SERVICE_CAPTURE_SNAPSHOT)
    return unload_ok
