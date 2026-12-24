"""Button entity for on-demand snapshots."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import UBoxCameraCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the manual snapshot button."""
    coordinator: UBoxCameraCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([UBoxCaptureButton(coordinator)])


class UBoxCaptureButton(ButtonEntity):
    """Forces an immediate P4P snapshot (bypasses daylight-only guard)."""

    _attr_has_entity_name = True
    _attr_translation_key = "capture_snapshot"

    def __init__(self, coordinator: UBoxCameraCoordinator) -> None:
        self._coordinator = coordinator
        self._attr_unique_id = f"{coordinator.uid}_capture_snapshot"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.uid)},
            name=coordinator.camera_name,
            manufacturer="UBox / UBIA",
            model="4G P4P Camera",
        )

    async def async_press(self) -> None:
        await self._coordinator.async_capture_now(force=True)
