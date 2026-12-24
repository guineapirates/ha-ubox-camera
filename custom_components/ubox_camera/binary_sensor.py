"""Binary sensors for cloud-polled motion alarms and online connectivity."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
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
    """Set up cloud-backed binary sensors when cloud credentials are configured."""
    coordinator: UBoxCameraCoordinator = hass.data[DOMAIN][entry.entry_id]
    if not coordinator.has_cloud_auth:
        return
    async_add_entities(
        [
            UBoxMotionAlarmBinarySensor(coordinator),
            UBoxOnlineBinarySensor(coordinator),
        ]
    )


class _UBoxBaseBinarySensor(
    CoordinatorEntity[UBoxCameraCoordinator], BinarySensorEntity
):
    _attr_has_entity_name = True

    def __init__(self, coordinator: UBoxCameraCoordinator, suffix: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.uid}_{suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.uid)},
            name=coordinator.camera_name,
            manufacturer="UBox / UBIA",
            model="4G P4P Camera",
        )


class UBoxMotionAlarmBinarySensor(_UBoxBaseBinarySensor):
    """Motion/alarm indicator backed by UBIA cloud event polling (0 KB 4G data)."""

    _attr_translation_key = "motion_alarm"
    _attr_device_class = BinarySensorDeviceClass.MOTION

    def __init__(self, coordinator: UBoxCameraCoordinator) -> None:
        super().__init__(coordinator, "motion_alarm")

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.data.alarm_active)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.coordinator.data
        return {
            "last_alarm_id": st.last_alarm_id,
            "last_alarm_time": (
                st.last_alarm_time.isoformat() if st.last_alarm_time else None
            ),
            "event_type": st.last_alarm_type,
            "event_message": st.last_alarm_message,
            "last_cloud_poll": (
                st.last_cloud_poll.isoformat() if st.last_cloud_poll else None
            ),
            "last_cloud_error": st.last_cloud_error,
        }


class UBoxOnlineBinarySensor(_UBoxBaseBinarySensor):
    """Online status reported by UBIA cloud device_list."""

    _attr_translation_key = "online"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: UBoxCameraCoordinator) -> None:
        super().__init__(coordinator, "online")

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.is_online

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"online_state_raw": self.coordinator.data.online_state}
