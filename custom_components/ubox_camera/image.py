"""Image platform serving the latest cloud alarm thumbnail (0 KB 4G data)."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import UBoxCameraCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up latest alarm thumbnail entity when cloud credentials are configured."""
    coordinator: UBoxCameraCoordinator = hass.data[DOMAIN][entry.entry_id]
    if not coordinator.has_cloud_auth:
        return
    async_add_entities([UBoxLastAlarmImageEntity(hass, coordinator)])


class UBoxLastAlarmImageEntity(CoordinatorEntity[UBoxCameraCoordinator], ImageEntity):
    """Displays the thumbnail of the most recent cloud alarm/motion event."""

    _attr_has_entity_name = True
    _attr_translation_key = "last_alarm_image"
    _attr_content_type = "image/jpeg"

    def __init__(
        self, hass: HomeAssistant, coordinator: UBoxCameraCoordinator
    ) -> None:
        CoordinatorEntity.__init__(self, coordinator)
        ImageEntity.__init__(self, hass)
        self._attr_unique_id = f"{coordinator.uid}_last_alarm_image"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.uid)},
            name=coordinator.camera_name,
            manufacturer="UBox / UBIA",
            model="4G P4P Camera",
        )

    @property
    def image_last_updated(self) -> datetime | None:
        return self.coordinator.data.last_alarm_time

    async def async_image(self) -> bytes | None:
        return self.coordinator.data.last_alarm_jpeg
