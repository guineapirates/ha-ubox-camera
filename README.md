<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="custom_components/ubox_camera/brand/dark_logo.png">
    <source media="(prefers-color-scheme: light)" srcset="custom_components/ubox_camera/brand/logo.png">
    <img alt="UBox 4G Camera (P4P) for Home Assistant" src="custom_components/ubox_camera/brand/logo.png" width="420">
  </picture>
</p>

# UBox 4G Camera (P4P) for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![Validate](https://github.com/guineapirates/ha-ubox-camera/actions/workflows/validate.yaml/badge.svg)](https://github.com/guineapirates/ha-ubox-camera/actions/workflows/validate.yaml)
[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=guineapirates&repository=ha-ubox-camera&category=integration)
[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=ubox_camera)

A custom Home Assistant integration for **UBox / UBIA 4G, solar, and battery cameras** using the UBIA P4P cloud-relay protocol.

Designed specifically for **minimal cellular (4G SIM) data usage**, **full 3 MP HD snapshots**, and **optional zero-SIM-cost cloud alarm polling** — with **zero C dependencies** so it installs cleanly on Home Assistant OS (`x86_64` and `aarch64`).

---

## Features

- **Highest resolution available (`2304×1296` 3 MP HEVC)** — requests the camera's main HD stream (`stream_index=1`) by default, with optional **SD (`640×360`)** mode and automatic fallback if a camera only exposes SD.
- **Zero C dependencies** — pure-Python P4P block cipher (including power-of-2 tail byte permutations `SWAP2`/`SWAP4`/`SWAP8` required for uncorrupted HEVC decoding) + minimal KCP framing (`requirements: []`).
- **Zero cellular waste on dashboard views** — the camera entity serves the cached latest snapshot and only wakes the 4G camera on your schedule or on manual trigger.
- **Scalable scheduling & daylight/nighttime control**:
  - **Daylight only** — uses Home Assistant's built-in `sun.sun` with a configurable sun elevation offset (`°`).
  - **Daylight + Nighttime** — configure the same interval or a separate slower nighttime interval.
  - Skips redundant back-to-back scheduled captures if a snapshot was already taken within the active interval.
- **Live monthly 4G data calculator in Settings** — 2-step Options Flow shows exact projected requests/day, MB/day, and **MB/month** before saving, automatically calibrated from real measured wire bytes (TX + RX + 28 B IPv4/UDP overhead per packet).
- **Optional UBIA cloud alarm & status polling (0 KB extra 4G SIM data)** — polls `portal.ubianet.com` for motion/alarm events, alarm thumbnails, battery %, and online connectivity, and fires `ubox_camera_alarm` events in Home Assistant.
- **Dynamic relay discovery** — automatically queries `m1`–`m6.ubianet.com` for your camera's regional relays and caches them with TTL refresh.
- **UI translations** — English (`en`) and German (`de`).

---

## Measured 4G Wire Data Usage

Measured directly over the UBIA P4P relay path on a solar 4G UBox camera (HEVC Main, early-stop immediately after the first clean IDR keyframe + clean `relay_logout`, including IPv4/UDP headers):

| Quality | Resolution | Wire Data / Request | 1×/day | Every 6 h (12 h day) | Every 1 h (12 h day) |
| --- | --- | ---: | ---: | ---: | ---: |
| **HD** | `2304×1296` | **~83–185 KB** | **~2.5–5.5 MB/mo** | ~5–11 MB/mo | ~30–66 MB/mo |
| **SD** | `640×360` | **~48 KB** | **~1.5 MB/mo** | ~3.0 MB/mo | ~18 MB/mo |

*Scene complexity affects keyframe size. The integration tracks a rolling average of real bytes delivered by your camera and updates the monthly estimate automatically.*

---

## Installation

### Method 1: One-Click (My Home Assistant)

Click the **Open HACS Repository** badge above to open this repository directly in HACS / Marketplace, click **Download**, and restart Home Assistant. After restarting, click **Add Integration** above (or open **Settings → Devices & Services**).

### Method 2: Custom Repository in HACS / Marketplace

1. Open **HACS** (or **Marketplace**) in the Home Assistant sidebar.
2. Open the menu (**⋮**) → **Custom repositories**.
3. Add:
   - **Repository:** `https://github.com/guineapirates/ha-ubox-camera`
   - **Category:** **Integration**
4. Search for **UBox 4G Camera (P4P)**, click **Download**, and **restart Home Assistant**.

### Method 3: Manual Installation

1. Download or clone this repository and copy `custom_components/ubox_camera/` into `/config/custom_components/ubox_camera/`.
2. Restart Home Assistant.

---

## Configuration

Go to **Settings → Devices & Services → Add Integration → UBox 4G Camera (P4P)** and choose one of two setup modes:

- **UBox Cloud Auto-Discovery + Alarms** — sign in once with your UBox email & password to fetch the camera UID and 16-char `device_pwd` and enable zero-SIM-data alarm polling, battery %, and online state. *Your plaintext account password is never stored; only the HMAC-SHA1 hash is kept.*
- **Manual Credentials (P4P only)** — enter your camera's 20-char `UID` and 16-char `device_pwd` directly with no cloud login. You can upgrade to Cloud Polling later via **Reconfigure**.

### Scaling & Settings Options

Open **Configure** on your camera entry at any time to adjust:
- **Image quality** (`hd` `2304×1296` / `sd` `640×360`)
- **Capture window** (`daylight_only` / `daylight_and_night`)
- **Daylight interval** (`5`–`1440` min)
- **Nighttime interval** (`15`–`1440` min)
- **Sun elevation offset** (`-18°` to `+18°`)
- **Cloud alarm polling** (enable/disable, poll interval `1`–`60` min, alarm cooldown `30`–`3600` s — when cloud sign-in is configured)

Submitting displays a **confirmation preview** with the exact recalculated requests/day, MB/day, and **MB/month** before saving.

---

## Entities Created

### Always Available (P4P Snapshots)

| Entity | Unit / Type | Device Class | Notes |
| --- | --- | --- | --- |
| **Camera** (`camera.<name>`) | image/jpeg | — | Serves cached latest snapshot (`0 KB` on view) |
| **Capture snapshot now** (`button.<name>_capture_snapshot`) | button | — | Forces an immediate snapshot (day or night) |
| **Last request data** (`sensor.<name>_last_request_data`) | `kB` | `data_size` | Exact TX + RX + UDP/IP wire data of last capture |
| **Estimated monthly data** (`sensor.<name>_estimated_monthly_data`) | `MB` | `data_size` | Live projection from current schedule & rolling KB |
| **Monthly data used** (`sensor.<name>_monthly_data_used`) | `MB` | `data_size` | Cumulative monthly total (persisted across restarts) |
| **Snapshot resolution** (`sensor.<name>_resolution`) | string | — | Diagnostic (e.g. `2304x1296`) |
| **Last snapshot** (`sensor.<name>_last_snapshot`) | timestamp | `timestamp` | Time of last successful capture |

### When Configured with UBox Cloud Sign-In (0 KB Extra 4G Data)

| Entity | Unit / Type | Device Class | Notes |
| --- | --- | --- | --- |
| **Motion alarm** (`binary_sensor.<name>_motion_alarm`) | on/off | `motion` | Active for configured cooldown on new cloud events |
| **Online** (`binary_sensor.<name>_online`) | on/off | `connectivity` | Diagnostic online status from UBIA cloud |
| **Battery** (`sensor.<name>_battery`) | `%` | `battery` | Battery level reported by UBIA cloud |
| **Last alarm** (`sensor.<name>_last_alarm`) | timestamp | `timestamp` | Timestamp + metadata of latest cloud event |
| **Last alarm thumbnail** (`image.<name>_last_alarm_image`) | image/jpeg | — | Thumbnail of the latest motion event |

---

## Action & Event

- **Action `ubox_camera.capture_snapshot`** — wake the camera immediately and capture a snapshot (optional `quality`: `hd` or `sd`).
- **Event `ubox_camera_alarm`** — fired on the Home Assistant event bus whenever a new cloud alarm/motion event is detected (payload includes `entry_id`, `camera_name`, `uid`, `event_id`, `event_time`, `event_type`, `event_message`, `ai_flag`).

---

## Privacy & Security

- No personal UIDs, credentials, or device data are committed to this repository.
- Diagnostics automatically redact `device_pwd`, `password`, `password_hash`, `email`, `uid`, and `token`.
- Cloud login stores only the UBIA HMAC-SHA1 password hash (never your plaintext account password).

## Attribution & License

Released under the [MIT License](LICENSE). Includes original DRM-free geometric brand icons and logos under the same MIT License.

Protocol research builds on independent reverse-engineering from [mahumadad/ubox-p4p](https://github.com/mahumadad/ubox-p4p) (MIT) and [JEMcats/ubox_camera_api](https://github.com/JEMcats/ubox_camera_api). No affiliation with, or endorsement by, UBox/UBIA.
