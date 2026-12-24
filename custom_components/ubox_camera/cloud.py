"""UBIA cloud REST API helper (device discovery, battery, online state, alarms)."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import aiohttp

PORTAL_BASE = "https://portal.ubianet.com"


class UBoxCloudError(Exception):
    """Raised when UBIA cloud authentication or lookup fails."""


class UBoxCloudAuthError(UBoxCloudError):
    """Raised when UBIA cloud credentials or session token are rejected."""


@dataclass(slots=True)
class CloudDevice:
    """Camera record returned by /api/v2/user/device_list."""

    uid: str
    name: str
    device_pwd: str
    device_user: str = "admin"
    is_owner: bool = False
    online_state: str | None = None
    battery: int | None = None


@dataclass(slots=True)
class CloudAlarmEvent:
    """Alarm / motion event returned by UBIA cloud event endpoints."""

    event_id: str
    uid: str
    event_time: datetime
    event_type: str = "motion"
    event_message: str = ""
    image_url: str | None = None
    ai_flag: int = 0
    battery: int | None = None


def hash_password_candidates(password: str) -> list[str]:
    """Encode a UBox password using UBIA's HMAC-SHA1 zero-key Base64 scheme."""
    digest = hmac.new(b"\x00" * 64, password.encode("utf-8"), hashlib.sha1).digest()
    url_safe = base64.urlsafe_b64encode(digest).decode("ascii").replace("=", ",")
    standard = base64.b64encode(digest).decode("ascii").replace("=", ",")
    return list(dict.fromkeys([url_safe, standard]))


def _headers(token: str | None = None, uuid: str = "") -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "X-UbiaAPI-CallContext": (
            f"source=app&app=ubox&ver=3.0.0&os=android&lang=en&uuid={uuid}"
        ),
    }
    if token:
        headers["X-Ubia-Auth-UserToken"] = token
    return headers


def _parse_epoch_utc(val: Any) -> datetime | None:
    if val is None or val == "":
        return None
    try:
        ts = float(val)
        if ts > 1_000_000_000_000:  # milliseconds
            ts /= 1000.0
        if ts <= 0:
            return None
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None


def _safe_int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def parse_cloud_events(raw_resp: dict[str, Any], uid: str) -> list[CloudAlarmEvent]:
    """Parse events from either /api/user/qry/cloudvideo/list/v2 or /api/user/cloud_list."""
    if not isinstance(raw_resp, dict) or raw_resp.get("code") != 0:
        return []
    data = raw_resp.get("data") or {}
    items = data.get("items")
    if not isinstance(items, list):
        items = data.get("list")
    if not isinstance(items, list):
        return []

    events: list[CloudAlarmEvent] = []
    seen_ids: set[str] = set()
    for raw in items:
        if not isinstance(raw, dict):
            continue
        ev_uid = str(raw.get("uid") or raw.get("device_uid") or "").strip()
        if ev_uid and uid and ev_uid != uid:
            continue

        event_id = str(
            raw.get("itemid") or raw.get("id") or raw.get("uuid") or ""
        ).strip()
        ev_time = (
            _parse_epoch_utc(raw.get("event_time"))
            or _parse_epoch_utc(raw.get("et_utc"))
            or _parse_epoch_utc(raw.get("bt_utc"))
        )
        if not ev_time:
            continue
        if not event_id:
            event_id = f"{ev_uid or uid}:{int(ev_time.timestamp())}"
        if event_id in seen_ids:
            continue
        seen_ids.add(event_id)

        image_url = raw.get("cloud_image_url") or raw.get("img_url") or None
        if isinstance(image_url, str):
            image_url = image_url.strip() or None
        else:
            image_url = None

        raw_type = raw.get("event_type", raw.get("type", "motion"))
        event_type = str(raw_type) if raw_type not in (None, "") else "motion"
        event_message = str(raw.get("event_type_message") or "").strip()
        ai_flag = _safe_int(raw.get("ai_flag")) or 0
        battery = _safe_int(raw.get("battery"))

        events.append(
            CloudAlarmEvent(
                event_id=event_id,
                uid=ev_uid or uid,
                event_time=ev_time,
                event_type=event_type,
                event_message=event_message,
                image_url=image_url,
                ai_flag=ai_flag,
                battery=battery,
            )
        )

    events.sort(key=lambda e: e.event_time, reverse=True)
    return events


async def _post_json(
    session: aiohttp.ClientSession,
    path: str,
    body: dict[str, Any],
    *,
    token: str | None = None,
    uuid: str = "",
) -> dict[str, Any]:
    import aiohttp as _aiohttp

    url = PORTAL_BASE + path
    try:
        async with session.post(
            url,
            json=body,
            headers=_headers(token=token, uuid=uuid),
            timeout=_aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status in (401, 403):
                raise UBoxCloudAuthError(f"UBIA cloud HTTP {resp.status}")
            if resp.status >= 500:
                raise UBoxCloudError(f"UBIA cloud HTTP {resp.status}")
            return await resp.json(content_type=None)
    except _aiohttp.ClientError as err:
        raise UBoxCloudError(f"Connection to UBIA cloud failed: {err}") from err


async def async_login_with_hashes(
    session: aiohttp.ClientSession,
    email: str,
    password_hashes: list[str],
) -> tuple[str, str, str]:
    """Authenticate and return (token, uuid, matched_password_hash)."""
    last_resp: dict[str, Any] = {}
    for pwd_hash in password_hashes:
        resp = await _post_json(
            session,
            "/api/v3/login",
            {
                "account": email,
                "password": pwd_hash,
                "app": "ubox",
                "app_version": "3.0.0",
                "device_type": 1,
                "lang": "en",
                "brand": "Apple",
            },
        )
        last_resp = resp
        if resp.get("code") == 0:
            data = resp.get("data") or {}
            token = str(data.get("Token") or data.get("token") or "")
            uuid = str(data.get("uuid") or "")
            if token:
                return token, uuid, pwd_hash

    msg = last_resp.get("msg") or last_resp.get("message") or f"code={last_resp.get('code')}"
    raise UBoxCloudAuthError(f"UBIA login failed: {msg}")


async def async_fetch_devices(
    session: aiohttp.ClientSession,
    token: str,
    uuid: str,
) -> list[CloudDevice]:
    """Fetch all cameras associated with the authenticated UBIA account."""
    resp = await _post_json(
        session,
        "/api/v2/user/device_list",
        {},
        token=token,
        uuid=uuid,
    )
    if resp.get("code") != 0:
        code = resp.get("code")
        if str(code) in ("401", "403", "1002", "1003", "10002", "10003"):
            raise UBoxCloudAuthError(f"device_list auth error: code={code}")
        raise UBoxCloudError(f"device_list failed: code={code}")

    ddata = resp.get("data") or {}
    infos = ddata.get("infos") or ddata.get("items") or []
    devices: list[CloudDevice] = []
    for raw in infos:
        uid = str(raw.get("device_uid") or raw.get("uid") or "").strip()
        pwd = str(raw.get("device_pwd") or "").strip()
        if not uid or not pwd:
            continue
        name = str(raw.get("device_name") or raw.get("name") or uid).strip()
        dyn = raw.get("dynamic_info") or {}
        online = dyn.get("online_state", raw.get("online_state"))
        battery = _safe_int(dyn.get("battery", raw.get("battery")))
        devices.append(
            CloudDevice(
                uid=uid,
                name=name,
                device_pwd=pwd,
                device_user=str(raw.get("device_user") or "admin"),
                is_owner=bool(raw.get("is_owner", False)),
                online_state=str(online) if online is not None else None,
                battery=battery,
            )
        )
    return devices


async def async_fetch_cloud_events(
    session: aiohttp.ClientSession,
    token: str,
    uuid: str,
    uid: str,
    *,
    lookback_sec: int = 86400,
) -> list[CloudAlarmEvent]:
    """Fetch recent alarm/motion events from UBIA cloud (0 KB 4G SIM data)."""
    now_ts = int(time.time())
    begin_ts = now_ts - max(60, int(lookback_sec))
    end_ts = now_ts + 3600

    # Primary endpoint: /api/user/qry/cloudvideo/list/v2
    try:
        resp_v2 = await _post_json(
            session,
            "/api/user/qry/cloudvideo/list/v2",
            {
                "device_uids": [uid],
                "begin": begin_ts,
                "end": end_ts,
            },
            token=token,
            uuid=uuid,
        )
        events = parse_cloud_events(resp_v2, uid)
        if events:
            return events
    except UBoxCloudAuthError:
        raise
    except UBoxCloudError:
        pass

    # Fallback endpoint: /api/user/cloud_list
    resp_v1 = await _post_json(
        session,
        "/api/user/cloud_list",
        {
            "summer_time": 0,
            "time_revised": True,
            "device_uid": [uid],
            "token": token,
            "time_diff": 0,
            "page": 1,
            "timestamp": [begin_ts, end_ts],
        },
        token=token,
        uuid=uuid,
    )
    if resp_v1.get("code") != 0:
        code = resp_v1.get("code")
        if str(code) in ("401", "403", "1002", "1003", "10002", "10003"):
            raise UBoxCloudAuthError(f"cloud_list auth error: code={code}")
    return parse_cloud_events(resp_v1, uid)


async def async_download_image(
    session: aiohttp.ClientSession, url: str
) -> bytes | None:
    """Download an alarm thumbnail JPEG from a cloud URL."""
    import aiohttp as _aiohttp

    try:
        async with session.get(
            url, timeout=_aiohttp.ClientTimeout(total=15)
        ) as resp:
            if resp.status != 200:
                return None
            data = await resp.read()
            return data if data else None
    except _aiohttp.ClientError:
        return None


class UBoxCloudClient:
    """Stateful UBIA cloud client with token caching and single re-auth retry."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password_hash: str,
    ) -> None:
        self._session = session
        self._email = email
        self._password_hash = password_hash
        self._token: str | None = None
        self._uuid: str = ""

    async def _ensure_login(self, *, force: bool = False) -> tuple[str, str]:
        if force or not self._token:
            token, uuid, _matched = await async_login_with_hashes(
                self._session, self._email, [self._password_hash]
            )
            self._token = token
            self._uuid = uuid
        return self._token, self._uuid

    async def async_get_device(self, uid: str) -> CloudDevice | None:
        """Return device record for uid, retrying login once if token expired."""
        for attempt in range(2):
            token, uuid = await self._ensure_login(force=(attempt > 0))
            try:
                devices = await async_fetch_devices(self._session, token, uuid)
                return next((d for d in devices if d.uid == uid), None)
            except UBoxCloudAuthError:
                if attempt == 1:
                    raise
                self._token = None
        return None

    async def async_get_recent_events(
        self, uid: str, *, lookback_sec: int = 86400
    ) -> list[CloudAlarmEvent]:
        """Return recent alarm events for uid, retrying login once if token expired."""
        for attempt in range(2):
            token, uuid = await self._ensure_login(force=(attempt > 0))
            try:
                return await async_fetch_cloud_events(
                    self._session, token, uuid, uid, lookback_sec=lookback_sec
                )
            except UBoxCloudAuthError:
                if attempt == 1:
                    raise
                self._token = None
        return []

    async def async_download_image(self, url: str) -> bytes | None:
        return await async_download_image(self._session, url)
