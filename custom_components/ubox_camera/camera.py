"""Camera platform serving cached snapshots without waking the 4G camera."""

from __future__ import annotations

from typing import Any

from homeassistant.components.camera import Camera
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
    """Set up the UBox camera entity."""
    coordinator: UBoxCameraCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([UBoxCameraEntity(coordinator)])


class UBoxCameraEntity(CoordinatorEntity[UBoxCameraCoordinator], Camera):
    """Serves the latest cached snapshot (never wakes the SIM camera on view)."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, coordinator: UBoxCameraCoordinator) -> None:
        CoordinatorEntity.__init__(self, coordinator)
        Camera.__init__(self)
        self._attr_unique_id = f"{coordinator.uid}_camera"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.uid)},
            name=coordinator.camera_name,
            manufacturer="UBox / UBIA",
            model="4G P4P Camera",
        )

    @property
    def is_streaming(self) -> bool:
        return False

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return cached JPEG bytes; zero cellular traffic on dashboard views."""
        return self.coordinator.data.jpeg_bytes if self.coordinator.data else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.coordinator.data
        est = st.estimate
        return {
            "resolution": (
                f"{st.width}x{st.height}" if st.width and st.height else None
            ),
            "codec": st.codec,
            "stream_quality": self.coordinator.stream_quality,
            "capture_mode": self.coordinator.capture_mode,
            "last_wire_kb": st.last_wire_kb,
            "estimated_monthly_mb": est.mb_per_month if est else None,
            "relay_used": st.last_relay,
            "last_capture": (
                st.last_capture.isoformat() if st.last_capture else None
            ),
            "last_error": st.last_error,
        }
