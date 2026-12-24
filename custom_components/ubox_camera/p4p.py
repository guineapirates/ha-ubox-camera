"""Pure-Python UBox P4P relay snapshot client (zero C dependencies)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
import secrets
import shutil
import socket
import struct
import subprocess
import time

from .const import (
    QUALITY_HD,
    RELAY_CACHE_TTL_SEC,
    UDP_IPV4_HEADER_BYTES,
)
from .crypto import (
    MSG_RELAY_VIDEO,
    MSG_RLYSTREAMRSP,
    MSG_RLYSTREAMRSP_ALIVE_ALIAS,
    build_ioctrl_frame,
    build_kcp_push_packets,
    build_knock,
    build_queryreq,
    build_relay_bind,
    build_relay_login,
    build_relay_logout,
    build_rlystreamreq,
    encode,
    parse_queryrsp,
    parse_rlystreamrsp,
    try_decode,
    wrap_relay_kcp,
)

_LOGGER = logging.getLogger(__name__)

RDT_HEADER_LEN = 32
RDT_LEN_ADJUST = 16
RDT_TYPE_VIDEO = 0x11

MASTER_HOSTS = [f"m{i}.ubianet.com" for i in range(1, 7)]
FALLBACK_MASTERS: list[tuple[str, int]] = [
    ("175.178.248.245", 10240),  # m1.ubianet.com
    ("121.199.12.37", 10240),  # m2.ubianet.com
    ("43.153.110.207", 10240),  # m3.ubianet.com
    ("8.208.11.50", 10240),  # m4.ubianet.com
    ("43.134.10.68", 10240),  # m5.ubianet.com
    ("43.157.31.112", 10240),  # m6.ubianet.com
]
FALLBACK_RELAYS: list[tuple[str, int]] = [
    ("141.95.7.68", 20001),
    ("23.160.72.229", 20001),
    ("172.111.37.10", 20001),
    ("216.106.190.20", 20001),
    ("170.101.97.156", 20001),
    ("149.56.108.231", 20001),
    ("43.173.75.192", 20001),
    ("45.125.216.146", 20001),
    ("3.66.159.130", 20001),
]

_RELAY_CACHE: dict[str, tuple[float, list[tuple[str, int]]]] = {}


class UBoxP4PError(Exception):
    """Raised when snapshot capture or decoding fails."""


@dataclass(slots=True)
class RawFrameResult:
    """Raw single-IDR bitstream and wire traffic counters."""

    bitstream: bytes
    codec: str  # "hevc" or "h264"
    stream_index: int
    wire_bytes_tx: int
    wire_bytes_rx: int
    total_wire_bytes: int
    duration_sec: float
    relay_used: str


@dataclass(slots=True)
class SnapshotResult:
    """Decoded JPEG snapshot plus resolution and wire usage metadata."""

    jpeg_bytes: bytes
    width: int
    height: int
    codec: str
    stream_index: int
    wire_bytes_tx: int
    wire_bytes_rx: int
    total_wire_bytes: int
    duration_sec: float
    relay_used: str


def _get_local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "0.0.0.0"


def _resolve_masters() -> list[tuple[str, int]]:
    masters: list[tuple[str, int]] = []
    seen: set[str] = set()
    for ip, port in FALLBACK_MASTERS:
        seen.add(ip)
        masters.append((ip, port))
    for host in MASTER_HOSTS:
        try:
            ip = socket.gethostbyname(host)
            if ip not in seen:
                seen.add(ip)
                masters.append((ip, 10240))
        except OSError:
            pass
    return masters


def _discover_relays(
    uid: str,
    sock: socket.socket,
    *,
    timeout: float = 2.5,
    force_refresh: bool = False,
) -> tuple[list[tuple[str, int]], int, int]:
    """Query UBIA masters for relays; returns (relays, tx_bytes, rx_bytes)."""
    now = time.monotonic()
    cached = _RELAY_CACHE.get(uid)
    if not force_refresh and cached and (now - cached[0]) < RELAY_CACHE_TTL_SEC:
        return cached[1], 0, 0

    tx_bytes = 0
    rx_bytes = 0
    found: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    queryreq = build_queryreq(uid)

    for host, port in _resolve_masters():
        try:
            sock.sendto(queryreq, (host, port))
            tx_bytes += len(queryreq) + UDP_IPV4_HEADER_BYTES
        except OSError:
            pass

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            sock.settimeout(max(0.05, deadline - time.monotonic()))
            data, _addr = sock.recvfrom(4096)
            rx_bytes += len(data) + UDP_IPV4_HEADER_BYTES
        except socket.timeout:
            continue
        except OSError:
            break
        for entry in parse_queryrsp(data):
            if entry not in seen:
                seen.add(entry)
                found.append(entry)

    if found:
        _RELAY_CACHE[uid] = (now, found)
        _LOGGER.debug("Discovered %d relay(s) for %s: %s", len(found), uid, found)
        return found, tx_bytes, rx_bytes

    _LOGGER.warning("Master discovery returned no relays for %s; using fallback list", uid)
    return list(FALLBACK_RELAYS), tx_bytes, rx_bytes


def _detect_codec(bitstream: bytes) -> str:
    head = bitstream[:512]
    if b"\x00\x00\x00\x01\x40" in head or b"\x00\x00\x00\x01\x42" in head:
        return "hevc"
    if b"\x00\x00\x00\x01\x67" in head or b"\x00\x00\x00\x01\x68" in head:
        return "h264"
    return "hevc"


def _contains_idr(chunk: bytes) -> bool:
    return (
        b"\x00\x00\x00\x01\x26" in chunk  # HEVC IDR_W_RADL
        or b"\x00\x00\x00\x01\x28" in chunk  # HEVC IDR_N_LP
        or b"\x00\x00\x00\x01\x65" in chunk  # H.264 IDR
    )


def _grab_idr_once(
    uid: str,
    password: str,
    stream_index: int,
    *,
    wake_sec: float = 3.0,
    stream_rsp_timeout: float = 8.0,
    video_timeout: float = 10.0,
    force_refresh_relays: bool = False,
) -> tuple[RawFrameResult | None, int, int]:
    """Run one relay session and stop right after IDR #1. Returns (result, tx, rx)."""
    start_t = time.monotonic()
    tx_bytes = 0
    rx_bytes = 0
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", 0))
    local_port = sock.getsockname()[1]
    local_ip = _get_local_ip()
    session_tag = secrets.token_bytes(8)
    conv4 = session_tag[:4]

    def send(pkt: bytes, addr: tuple[str, int]) -> None:
        nonlocal tx_bytes
        try:
            sock.sendto(pkt, addr)
            tx_bytes += len(pkt) + UDP_IPV4_HEADER_BYTES
        except OSError:
            pass

    try:
        relays, d_tx, d_rx = _discover_relays(
            uid, sock, force_refresh=force_refresh_relays
        )
        tx_bytes += d_tx
        rx_bytes += d_rx

        # Stage 1: relay_login + knock wake burst
        wake = build_knock(uid)
        login = encode(
            build_relay_login(uid, password, session_tag, local_ip, local_port)
        )
        for hp in relays:
            send(login, hp)

        sock.settimeout(0.05)
        wake_end = time.monotonic() + wake_sec
        last_wake = 0.0
        while time.monotonic() < wake_end:
            now = time.monotonic()
            if now - last_wake >= 0.1:
                for hp in relays:
                    send(wake, hp)
                last_wake = now
            try:
                data, _addr = sock.recvfrom(65535)
                rx_bytes += len(data) + UDP_IPV4_HEADER_BYTES
            except socket.timeout:
                pass

        # Stage 2: rlystreamreq with requested stream_index (1=HD, 0=SD)
        streamreq = encode(
            build_rlystreamreq(
                uid, password, conv4, local_ip, local_port, stream_index=stream_index
            )
        )
        for hp in relays:
            send(streamreq, hp)

        rsp: dict[str, bytes] | None = None
        relay_addr: tuple[str, int] | None = None
        sock.settimeout(0.25)
        deadline = time.monotonic() + stream_rsp_timeout
        last_req = time.monotonic()
        while time.monotonic() < deadline and rsp is None:
            if time.monotonic() - last_req > 0.7:
                for hp in relays:
                    send(streamreq, hp)
                last_req = time.monotonic()
            try:
                data, addr = sock.recvfrom(65535)
                rx_bytes += len(data) + UDP_IPV4_HEADER_BYTES
            except socket.timeout:
                continue
            plain = try_decode(data)
            if len(plain) >= 36 and struct.unpack_from("<I", plain, 8)[0] in (
                MSG_RLYSTREAMRSP,
                MSG_RLYSTREAMRSP_ALIVE_ALIAS,
            ):
                rsp = parse_rlystreamrsp(plain)
                relay_addr = addr

        if not rsp or not relay_addr:
            return None, tx_bytes, rx_bytes

        # Stage 3: relay_bind + pure-Python KCP start-stream ioctrl burst
        routing_tag = rsp["routing_tag"]
        conv_u32 = struct.unpack_from("<I", rsp["conv"], 0)[0]
        keepalive = encode(build_relay_bind(rsp))
        send(keepalive, relay_addr)

        ioctrls = [
            build_ioctrl_frame(0, 0x2122, bytes(20)),
            build_ioctrl_frame(0, 0x2112, bytes(20)),
            build_ioctrl_frame(0, 0x2122, bytes(20)),
        ]
        for kcp_seg in build_kcp_push_packets(conv_u32, ioctrls):
            send(wrap_relay_kcp(kcp_seg, routing_tag), relay_addr)

        # Stage 4: assemble KCP PUSH segments in sn order -> RDT -> first IDR
        pending: dict[int, bytes] = {}
        next_sn: int | None = None
        app_buf = bytearray()
        bitstream = bytearray()
        got_idr = False
        vid_start = last_ka = last_any = time.monotonic()
        sock.settimeout(0.05)

        def _flush_pending() -> None:
            nonlocal next_sn
            while next_sn is not None and next_sn in pending:
                app_buf.extend(pending.pop(next_sn))
                next_sn = (next_sn + 1) & 0xFFFFFFFF

        while time.monotonic() - vid_start < video_timeout and not got_idr:
            now = time.monotonic()
            if now - last_ka >= 1.0:
                send(keepalive, relay_addr)
                last_ka = now
            try:
                data, _addr = sock.recvfrom(65535)
                rx_bytes += len(data) + UDP_IPV4_HEADER_BYTES
            except socket.timeout:
                if next_sn is not None and pending and (time.monotonic() - last_any) > 0.4:
                    ahead = min(pending.keys())
                    if ahead != next_sn:
                        next_sn = ahead
                        _flush_pending()
                continue

            plain = try_decode(data)
            if len(plain) < 12:
                continue
            if struct.unpack_from("<I", plain, 8)[0] != MSG_RELAY_VIDEO:
                continue
            last_any = time.monotonic()

            body = plain[16:]
            off = 0
            while off + 24 <= len(body):
                cmd = body[off + 4]
                seg_len = struct.unpack_from("<I", body, off + 20)[0]
                if off + 24 + seg_len > len(body) or seg_len > 65535:
                    break
                if cmd == 0x51 and seg_len > 0:
                    sn = struct.unpack_from("<I", body, off + 12)[0]
                    payload = bytes(body[off + 24 : off + 24 + seg_len])
                    if next_sn is None:
                        next_sn = sn
                    if ((sn - next_sn) & 0xFFFFFFFF) < 0x80000000:
                        pending.setdefault(sn, payload)
                off += 24 + seg_len

            _flush_pending()
            while len(app_buf) >= RDT_HEADER_LEN:
                utype = struct.unpack_from("<I", app_buf, 0)[0]
                length = struct.unpack_from("<I", app_buf, 8)[0]
                plen = length - RDT_LEN_ADJUST
                if plen < 0 or plen > 2_000_000:
                    app_buf.pop(0)
                    continue
                total = RDT_HEADER_LEN + plen
                if len(app_buf) < total:
                    break
                if (utype & 0xFF) == RDT_TYPE_VIDEO and plen > 0:
                    chunk = bytes(app_buf[RDT_HEADER_LEN:total])
                    bitstream.extend(chunk)
                    if _contains_idr(chunk):
                        got_idr = True
                        break
                app_buf = app_buf[total:]

        # Clean close so the solar camera releases the session immediately
        logout_pkt = encode(build_relay_logout(rsp))
        for _ in range(3):
            send(logout_pkt, relay_addr)

        if not got_idr or not bitstream:
            return None, tx_bytes, rx_bytes

        duration = time.monotonic() - start_t
        return (
            RawFrameResult(
                bitstream=bytes(bitstream),
                codec=_detect_codec(bytes(bitstream)),
                stream_index=stream_index,
                wire_bytes_tx=tx_bytes,
                wire_bytes_rx=rx_bytes,
                total_wire_bytes=tx_bytes + rx_bytes,
                duration_sec=duration,
                relay_used=f"{relay_addr[0]}:{relay_addr[1]}",
            ),
            tx_bytes,
            rx_bytes,
        )
    finally:
        sock.close()


def _parse_jpeg_size(jpeg: bytes) -> tuple[int, int]:
    """Extract (width, height) from JPEG SOF marker in pure Python."""
    i = 2
    n = len(jpeg)
    if n < 4 or jpeg[:2] != b"\xff\xd8":
        return 0, 0
    while i < n - 9:
        if jpeg[i] != 0xFF:
            i += 1
            continue
        while i < n and jpeg[i] == 0xFF:
            i += 1
        if i >= n:
            break
        marker = jpeg[i]
        i += 1
        if marker in (0xD8, 0xD9):
            continue
        if marker in (0xC0, 0xC1, 0xC2):
            if i + 7 <= n:
                height, width = struct.unpack_from(">HH", jpeg, i + 3)
                return width, height
            break
        if i + 2 > n:
            break
        seg_len = struct.unpack_from(">H", jpeg, i)[0]
        if seg_len < 2:
            break
        i += seg_len
    return 0, 0


def _decode_jpeg_sync(bitstream: bytes, codec: str) -> tuple[bytes, int, int]:
    """Decode raw HEVC/H.264 IDR bitstream to JPEG bytes via ffmpeg stdin/stdout."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise UBoxP4PError("ffmpeg executable not found in PATH")

    cmds = [
        [
            ffmpeg, "-y", "-loglevel", "error",
            "-skip_frame", "nokey", "-f", codec, "-i", "pipe:0",
            "-vf", r"select=eq(pict_type\,I)", "-fps_mode", "vfr",
            "-frames:v", "1", "-q:v", "2",
            "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
        ],
        [
            ffmpeg, "-y", "-loglevel", "error",
            "-skip_frame", "nokey", "-f", codec, "-i", "pipe:0",
            "-vf", r"select=eq(pict_type\,I)", "-vsync", "vfr",
            "-frames:v", "1", "-q:v", "2",
            "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
        ],
        [
            ffmpeg, "-y", "-loglevel", "error",
            "-f", codec, "-i", "pipe:0",
            "-frames:v", "1", "-q:v", "2",
            "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
        ],
    ]

    last_err = ""
    for cmd in cmds:
        proc = subprocess.run(cmd, input=bitstream, capture_output=True, check=False)
        if proc.returncode == 0 and proc.stdout.startswith(b"\xff\xd8"):
            w, h = _parse_jpeg_size(proc.stdout)
            if (w == 0 or h == 0) and shutil.which("ffprobe"):
                pr = subprocess.run(
                    [
                        "ffprobe", "-v", "error", "-f", codec,
                        "-show_entries", "stream=width,height",
                        "-of", "json", "pipe:0",
                    ],
                    input=bitstream,
                    capture_output=True,
                    check=False,
                )
                try:
                    st = (json.loads(pr.stdout.decode("utf-8")) or {}).get("streams") or []
                    if st:
                        w = int(st[0].get("width") or 0)
                        h = int(st[0].get("height") or 0)
                except Exception:
                    pass
            return proc.stdout, w, h
        last_err = proc.stderr.decode("utf-8", "replace").strip()

    raise UBoxP4PError(f"ffmpeg failed to decode {codec} snapshot: {last_err}")


def capture_raw_idr_sync(
    uid: str,
    password: str,
    *,
    quality: str = QUALITY_HD,
    max_retries: int = 3,
    retry_delay_sec: float = 4.0,
) -> RawFrameResult:
    """Capture a single IDR frame over UBIA relay with total wire-byte accounting."""
    preferred_indices = [1, 0] if quality == QUALITY_HD else [0]
    total_tx = 0
    total_rx = 0
    start_all = time.monotonic()

    for idx_pos, stream_index in enumerate(preferred_indices):
        attempts = max(1, max_retries) if idx_pos == 0 else 2
        for attempt in range(1, attempts + 1):
            raw, tx, rx = _grab_idr_once(
                uid,
                password,
                stream_index,
                force_refresh_relays=(attempt > 1),
            )
            total_tx += tx
            total_rx += rx
            if raw is not None:
                raw.wire_bytes_tx = total_tx
                raw.wire_bytes_rx = total_rx
                raw.total_wire_bytes = total_tx + total_rx
                raw.duration_sec = time.monotonic() - start_all
                return raw
            _LOGGER.debug(
                "No IDR for %s stream_index=%d (attempt %d/%d)",
                uid,
                stream_index,
                attempt,
                attempts,
            )
            if attempt < attempts or idx_pos + 1 < len(preferred_indices):
                time.sleep(retry_delay_sec)

    raise UBoxP4PError(
        f"Camera {uid} returned no video after retrying "
        f"(total probe traffic: {(total_tx + total_rx) / 1024:.1f} KB)"
    )


def capture_snapshot_sync(
    uid: str,
    password: str,
    *,
    quality: str = QUALITY_HD,
    max_retries: int = 3,
) -> SnapshotResult:
    """Synchronous end-to-end snapshot capture returning decoded JPEG and metrics."""
    raw = capture_raw_idr_sync(
        uid,
        password,
        quality=quality,
        max_retries=max_retries,
    )
    jpeg, width, height = _decode_jpeg_sync(raw.bitstream, raw.codec)
    return SnapshotResult(
        jpeg_bytes=jpeg,
        width=width,
        height=height,
        codec=raw.codec,
        stream_index=raw.stream_index,
        wire_bytes_tx=raw.wire_bytes_tx,
        wire_bytes_rx=raw.wire_bytes_rx,
        total_wire_bytes=raw.total_wire_bytes,
        duration_sec=raw.duration_sec,
        relay_used=raw.relay_used,
    )


async def async_capture_snapshot(
    uid: str,
    password: str,
    *,
    quality: str = QUALITY_HD,
    max_retries: int = 3,
) -> SnapshotResult:
    """Async wrapper running UDP capture and ffmpeg decode off the event loop."""
    loop = asyncio.get_running_loop()
    raw = await loop.run_in_executor(
        None,
        lambda: capture_raw_idr_sync(
            uid,
            password,
            quality=quality,
            max_retries=max_retries,
        ),
    )
    jpeg, width, height = await loop.run_in_executor(
        None,
        _decode_jpeg_sync,
        raw.bitstream,
        raw.codec,
    )
    return SnapshotResult(
        jpeg_bytes=jpeg,
        width=width,
        height=height,
        codec=raw.codec,
        stream_index=raw.stream_index,
        wire_bytes_tx=raw.wire_bytes_tx,
        wire_bytes_rx=raw.wire_bytes_rx,
        total_wire_bytes=raw.total_wire_bytes,
        duration_sec=raw.duration_sec,
        relay_used=raw.relay_used,
    )
