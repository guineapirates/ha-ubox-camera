"""Diagnostics support for UBox 4G Camera (redacts all credentials)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_DEVICE_PWD,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_PASSWORD_HASH,
    CONF_UID,
    DOMAIN,
)

TO_REDACT = {
    CONF_DEVICE_PWD,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_PASSWORD_HASH,
    CONF_UID,
    "token",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return redacted diagnostics for a config entry."""
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    st = coordinator.data if coordinator is not None else None
    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "state": {
            "width": st.width if st else 0,
            "height": st.height if st else 0,
            "codec": st.codec if st else None,
            "stream_index": st.stream_index if st else None,
            "last_wire_kb": st.last_wire_kb if st else None,
            "last_relay": st.last_relay if st else None,
            "last_duration_sec": st.last_duration_sec if st else None,
            "last_error": st.last_error if st else None,
            "monthly_bytes_used": st.monthly_bytes_used if st else 0,
            "monthly_key": st.monthly_key if st else "",
            "rolling_kb_hd": round(st.rolling_kb_hd, 1) if st else None,
            "rolling_kb_sd": round(st.rolling_kb_sd, 1) if st else None,
        },
    }
