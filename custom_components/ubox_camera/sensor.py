"""Sensors for wire-data accounting, monthly projection, and snapshot metadata."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EntityCategory,
    PERCENTAGE,
    UnitOfInformation,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import UBoxCameraCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up UBox camera sensors."""
    coordinator: UBoxCameraCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = [
        UBoxLastRequestDataSensor(coordinator),
        UBoxEstimatedMonthlyDataSensor(coordinator),
        UBoxMonthlyDataUsedSensor(coordinator),
        UBoxResolutionSensor(coordinator),
        UBoxLastSnapshotSensor(coordinator),
    ]
    if coordinator.has_cloud_auth:
        entities.extend(
            [
                UBoxBatterySensor(coordinator),
                UBoxLastAlarmTimeSensor(coordinator),
            ]
        )
    async_add_entities(entities)


class _UBoxBaseSensor(CoordinatorEntity[UBoxCameraCoordinator], SensorEntity):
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


class UBoxLastRequestDataSensor(_UBoxBaseSensor):
    """Exact wire data (TX + RX + UDP/IP headers) of the last snapshot request."""

    _attr_translation_key = "last_request_data"
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfInformation.KILOBYTES
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: UBoxCameraCoordinator) -> None:
        super().__init__(coordinator, "last_request_kb")

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.last_wire_kb

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.coordinator.data
        return {
            "tx_kb": st.last_wire_tx_kb,
            "rx_kb": st.last_wire_rx_kb,
            "duration_sec": st.last_duration_sec,
            "relay_used": st.last_relay,
        }


class UBoxEstimatedMonthlyDataSensor(_UBoxBaseSensor):
    """Projected monthly 4G data based on current scaling, mode, and quality."""

    _attr_translation_key = "estimated_monthly_data"
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfInformation.MEGABYTES
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: UBoxCameraCoordinator) -> None:
        super().__init__(coordinator, "estimated_monthly_mb")

    @property
    def native_value(self) -> float | None:
        est = self.coordinator.data.estimate
        return est.mb_per_month if est else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        est = self.coordinator.data.estimate
        if est is None:
            return {}
        return {
            "kb_per_request_basis": est.kb_per_request,
            "daylight_hours": est.daylight_hours,
            "daylight_requests_per_day": est.daylight_requests_per_day,
            "night_requests_per_day": est.night_requests_per_day,
            "total_requests_per_day": est.total_requests_per_day,
            "mb_per_day": est.mb_per_day,
            "capture_mode": self.coordinator.capture_mode,
            "stream_quality": self.coordinator.stream_quality,
        }


class UBoxMonthlyDataUsedSensor(_UBoxBaseSensor, RestoreEntity):
    """Cumulative wire data used in the current calendar month (persisted)."""

    _attr_translation_key = "monthly_data_used"
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfInformation.MEGABYTES
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: UBoxCameraCoordinator) -> None:
        super().__init__(coordinator, "monthly_data_used_mb")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is None or last.state in (None, "unknown", "unavailable"):
            return
        month_key = str(last.attributes.get("month_key") or "")
        raw_bytes = last.attributes.get("bytes_used")
        if raw_bytes is not None:
            try:
                self.coordinator.restore_monthly_bytes(int(raw_bytes), month_key)
                return
            except (TypeError, ValueError):
                pass
        try:
            mb = float(last.state)
            self.coordinator.restore_monthly_bytes(
                int(mb * 1024 * 1024), month_key
            )
        except (TypeError, ValueError):
            pass

    @property
    def native_value(self) -> float:
        return round(self.coordinator.data.monthly_bytes_used / (1024.0 * 1024.0), 3)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "month_key": self.coordinator.data.monthly_key,
            "bytes_used": self.coordinator.data.monthly_bytes_used,
        }


class UBoxResolutionSensor(_UBoxBaseSensor):
    """Delivered snapshot resolution (e.g. 2304x1296)."""

    _attr_translation_key = "resolution"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: UBoxCameraCoordinator) -> None:
        super().__init__(coordinator, "resolution")

    @property
    def native_value(self) -> str | None:
        st = self.coordinator.data
        if st.width and st.height:
            return f"{st.width}x{st.height}"
        return None


class UBoxLastSnapshotSensor(_UBoxBaseSensor):
    """Timestamp of the last successful snapshot."""

    _attr_translation_key = "last_snapshot"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: UBoxCameraCoordinator) -> None:
        super().__init__(coordinator, "last_snapshot")

    @property
    def native_value(self):
        return self.coordinator.data.last_capture


class UBoxBatterySensor(_UBoxBaseSensor):
    """Battery percentage reported by UBIA cloud device_list (0 KB 4G data)."""

    _attr_translation_key = "battery"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, coordinator: UBoxCameraCoordinator) -> None:
        super().__init__(coordinator, "battery")

    @property
    def native_value(self) -> int | None:
        return self.coordinator.data.battery


class UBoxLastAlarmTimeSensor(_UBoxBaseSensor):
    """Timestamp of the most recent cloud alarm/motion event."""

    _attr_translation_key = "last_alarm"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: UBoxCameraCoordinator) -> None:
        super().__init__(coordinator, "last_alarm")

    @property
    def native_value(self):
        return self.coordinator.data.last_alarm_time

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.coordinator.data
        return {
            "event_id": st.last_alarm_id,
            "event_type": st.last_alarm_type,
            "event_message": st.last_alarm_message,
        }
