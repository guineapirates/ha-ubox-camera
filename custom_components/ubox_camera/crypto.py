"""Pure-Python UBox/UBIA P4P cipher and packet builders.

Includes the power-of-2 tail permutations (SWAP2/SWAP4/SWAP8) required for
uncorrupted HEVC relay packet decoding (e.g. 1320 B packets have rem == 8).
"""

from __future__ import annotations

import struct
import time

KEY = b"I believe 1 ^ill win the battle!"

SWAP16 = [11, 9, 8, 15, 13, 10, 12, 14, 2, 1, 5, 0, 6, 4, 7, 3]
SWAP2 = [1, 0]
SWAP4 = [2, 3, 0, 1]
SWAP8 = [7, 4, 3, 2, 1, 6, 5, 0]
TAIL_SWAPS = {2: SWAP2, 4: SWAP4, 8: SWAP8}

INV_SWAP16 = [0] * 16
for _idx, _val in enumerate(SWAP16):
    INV_SWAP16[_val] = _idx

MAGIC = 0x00101807
PAYLOAD_LEN = 0x2C
MSG_QUERYREQ = 0x00281051
MSG_QUERYRSP = 0x00821052
MSG_KNOCK = 0x00241201
MSG_RELAY_LOGIN = 0x00241205
MSG_RLYSTREAMREQ = 0x00241205
MSG_RLYSTREAMRSP = 0x00421206
MSG_RLYSTREAMRSP_ALIVE_ALIAS = 0x00421406
MSG_RELAY_BIND = 0x00241405
MSG_RELAY_LOGOUT = 0x00241207
MSG_RELAY_KCP = 0x00241409
MSG_RELAY_VIDEO = 0x0042140A

HANDSHAKE_PKT_LEN = 60
RELAY_LOGIN_LEN = 124


def _rot32(val: int, shift: int, left: bool = True) -> int:
    shift &= 0x1F
    if left:
        return ((val << shift) | (val >> (32 - shift))) & 0xFFFFFFFF
    return ((val >> shift) | (val << (32 - shift))) & 0xFFFFFFFF


def _permute16(block: bytes | bytearray, perm: list[int]) -> bytes:
    return bytes(block[perm[i]] for i in range(16))


def encode(plaintext: bytes) -> bytes:
    """Encrypt a P4P packet (16-byte blocks + power-of-2 tail swap)."""
    data = bytearray(plaintext)
    pos = 0
    rem = len(data)

    while rem >= 16:
        buf = bytearray(16)
        for i in range(0, 16, 4):
            val = struct.unpack_from("<I", data, pos + i)[0]
            struct.pack_into("<I", buf, i, _rot32(val, i + 1, left=False))
        for j in range(16):
            buf[j] ^= KEY[j]
        buf = bytearray(_permute16(buf, SWAP16))
        for i in range(0, 16, 4):
            val = struct.unpack_from("<I", buf, i)[0]
            struct.pack_into("<I", buf, i, _rot32(val, i + 3, left=False))
        data[pos : pos + 16] = buf
        pos += 16
        rem -= 16

    if rem > 0:
        tail = bytes(data[pos + j] ^ KEY[j] for j in range(rem))
        perm = TAIL_SWAPS.get(rem)
        if perm is not None:
            tail = bytes(tail[perm[j]] for j in range(rem))
        data[pos : pos + rem] = tail

    return bytes(data)


def decode(ciphertext: bytes) -> bytes:
    """Decrypt a P4P packet (inverse of encode)."""
    data = bytearray(ciphertext)
    pos = 0
    rem = len(data)

    while rem >= 16:
        buf = bytearray(16)
        for i in range(0, 16, 4):
            val = struct.unpack_from("<I", data, pos + i)[0]
            struct.pack_into("<I", buf, i, _rot32(val, i + 3, left=True))
        buf = bytearray(_permute16(buf, INV_SWAP16))
        for j in range(16):
            buf[j] ^= KEY[j]
        for i in range(0, 16, 4):
            val = struct.unpack_from("<I", buf, i)[0]
            struct.pack_into("<I", buf, i, _rot32(val, i + 1, left=True))
        data[pos : pos + 16] = buf
        pos += 16
        rem -= 16

    if rem > 0:
        tail = data[pos : pos + rem]
        perm = TAIL_SWAPS.get(rem)
        if perm is not None:
            tail = bytes(tail[perm[j]] for j in range(rem))
        for j in range(rem):
            data[pos + j] = tail[j] ^ KEY[j]

    return bytes(data)


def try_decode(data: bytes) -> bytes:
    """Decode only if data does not already start with the cleartext P4P magic."""
    if len(data) < 4 or data[:4] == b"\x07\x18\x10\x00":
        return data
    try:
        return decode(data)
    except Exception:
        return data


def _uid_bytes(uid: str) -> bytes:
    return uid.encode("ascii")[:20].ljust(20, b"\x00")


def _password_bytes(password: str) -> bytes:
    return password.encode("ascii")[:16].ljust(16, b"\x00")


def build_handshake_plaintext(
    uid: str, msg_type: int, extra_dword: int = 0
) -> bytes:
    buf = bytearray(HANDSHAKE_PKT_LEN)
    struct.pack_into("<I", buf, 0, MAGIC)
    struct.pack_into("<I", buf, 4, PAYLOAD_LEN)
    struct.pack_into("<I", buf, 8, msg_type)
    if extra_dword:
        struct.pack_into("<I", buf, 16, extra_dword)
    buf[20:40] = _uid_bytes(uid)
    return bytes(buf)


def build_queryreq(uid: str) -> bytes:
    return encode(build_handshake_plaintext(uid, MSG_QUERYREQ))


def parse_queryrsp(data: bytes) -> list[tuple[str, int]]:
    """Parse 152 B queryrsp (0x00821052) and return discovered (ip, port) relays."""
    if len(data) < 88:
        return []
    plain = try_decode(data)
    if len(plain) < 88 or plain[:4] != struct.pack("<I", MAGIC):
        return []
    if struct.unpack_from("<I", plain, 8)[0] != MSG_QUERYRSP:
        return []

    relays: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for i in range(4):
        port = struct.unpack_from(">H", plain, 56 + i * 2)[0]
        a, b, c, d = plain[72 + i * 4 : 76 + i * 4]
        if port == 0 or a in (0, 127, 255) or a >= 224:
            continue
        entry = (f"{a}.{b}.{c}.{d}", port)
        if entry not in seen:
            seen.add(entry)
            relays.append(entry)
    return relays


def build_knock(uid: str) -> bytes:
    return encode(build_handshake_plaintext(uid, MSG_KNOCK, extra_dword=0x00000101))


def _ip_bytes(ip: str) -> bytes:
    try:
        parts = [int(x) for x in ip.split(".")]
        if len(parts) == 4 and all(0 <= p <= 255 for p in parts):
            return bytes(parts)
    except ValueError:
        pass
    return b"\x00\x00\x00\x00"


def build_relay_login(
    uid: str,
    password: str,
    session_tag: bytes,
    local_ip: str = "0.0.0.0",
    local_port: int = 0,
    attempt: int = 1,
) -> bytes:
    """124 B plaintext relay registration."""
    buf = bytearray(RELAY_LOGIN_LEN)
    struct.pack_into("<I", buf, 0, MAGIC)
    struct.pack_into("<I", buf, 4, 0x6C)
    struct.pack_into("<I", buf, 8, MSG_RELAY_LOGIN)
    struct.pack_into("<I", buf, 16, attempt)
    buf[28:32] = _ip_bytes(local_ip)
    struct.pack_into(">H", buf, 32, local_port & 0xFFFF)
    buf[40:60] = _uid_bytes(uid)
    buf[60:76] = _password_bytes(password)
    struct.pack_into(">I", buf, 80, 0x00000200)
    buf[88:92] = session_tag[:4].ljust(4, b"\x00")
    buf[92:97] = b"admin"
    struct.pack_into(">I", buf, 104, 0x00000009)
    struct.pack_into(">I", buf, 108, 0x00000100)
    struct.pack_into(">I", buf, 112, 0x000000E6)
    struct.pack_into(">I", buf, 116, 0x2A000000)
    return bytes(buf)


def build_rlystreamreq(
    uid: str,
    password: str,
    conv4: bytes,
    local_ip: str = "0.0.0.0",
    local_port: int = 0,
    stream_index: int = 1,
) -> bytes:
    """124 B plaintext relay stream request (stream_index: 1 = HD, 0 = SD)."""
    buf = bytearray(RELAY_LOGIN_LEN)
    struct.pack_into("<I", buf, 0, MAGIC)
    struct.pack_into("<I", buf, 4, 0x6C)
    struct.pack_into("<I", buf, 8, MSG_RLYSTREAMREQ)
    buf[16] = 0x01
    buf[28:32] = _ip_bytes(local_ip)
    struct.pack_into(">H", buf, 32, local_port & 0xFFFF)
    buf[40:60] = _uid_bytes(uid)
    buf[60:76] = _password_bytes(password)
    buf[82] = 0x01  # STREAM flag
    buf[88:92] = conv4[:4].ljust(4, b"\x00")
    buf[92:97] = b"admin"
    buf[108] = 0x09
    buf[110] = stream_index & 0xFF
    buf[111] = 0x01
    buf[116:118] = b"\x2d\x9c"
    return bytes(buf)


def parse_rlystreamrsp(data: bytes) -> dict[str, bytes] | None:
    """Parse relay stream response (0x00421206 or 0x00421406)."""
    plain = try_decode(data)
    if len(plain) < 36 or plain[:4] != struct.pack("<I", MAGIC):
        return None
    if struct.unpack_from("<I", plain, 8)[0] not in (
        MSG_RLYSTREAMRSP,
        MSG_RLYSTREAMRSP_ALIVE_ALIAS,
    ):
        return None
    return {
        "routing_tag": bytes(plain[6:8]),
        "low_tag": bytes(plain[12:14]),
        "conv": bytes(plain[24:28]),
        "payload": bytes(plain[16:36]),
        "plaintext": plain,
    }


def build_relay_bind(rsp: dict[str, bytes]) -> bytes:
    """36 B plaintext relay bind / keepalive echoing rlystreamrsp."""
    buf = bytearray(36)
    struct.pack_into("<I", buf, 0, MAGIC)
    struct.pack_into("<H", buf, 4, 0x14)
    buf[6:8] = rsp["low_tag"]
    struct.pack_into("<I", buf, 8, MSG_RELAY_BIND)
    buf[12:14] = rsp["routing_tag"]
    buf[16:36] = rsp["payload"]
    return bytes(buf)


def build_relay_logout(rsp: dict[str, bytes]) -> bytes:
    """100 B plaintext relay logout so the camera frees the session promptly."""
    buf = bytearray(100)
    struct.pack_into("<I", buf, 0, MAGIC)
    struct.pack_into("<H", buf, 4, 0x54)
    buf[6:8] = rsp["low_tag"]
    struct.pack_into("<I", buf, 8, MSG_RELAY_LOGOUT)
    buf[12:14] = rsp["routing_tag"]
    buf[16] = 0x01
    buf[24:28] = rsp["conv"]
    struct.pack_into("<H", buf, 76, 1)
    struct.pack_into("<H", buf, 78, 1)
    return bytes(buf)


def wrap_relay_kcp(kcp_payload: bytes, routing_tag: bytes) -> bytes:
    """Wrap raw KCP bytes in P4P relay envelope (0x00241409)."""
    buf = bytearray(16 + len(kcp_payload))
    struct.pack_into("<I", buf, 0, MAGIC)
    struct.pack_into("<H", buf, 4, len(kcp_payload) & 0xFFFF)
    struct.pack_into("<I", buf, 8, MSG_RELAY_KCP)
    buf[12:14] = routing_tag
    buf[16:] = kcp_payload
    return bytes(buf)


def build_ioctrl_frame(channel: int, iotype: int, data: bytes) -> bytes:
    """16 B ioctrl header + payload for KCP encapsulation."""
    buf = bytearray(16 + len(data))
    struct.pack_into("<H", buf, 0, 0x0003)
    buf[2] = channel & 0xFF
    struct.pack_into("<I", buf, 8, len(data))
    struct.pack_into("<I", buf, 12, iotype)
    buf[16:] = data
    return bytes(buf)


def build_kcp_push_packets(conv_u32: int, messages: list[bytes]) -> list[bytes]:
    """Build standard 24-byte-header KCP PUSH segments in pure Python."""
    ts = int(time.time() * 1000) & 0xFFFFFFFF
    return [
        struct.pack("<IBBHIIII", conv_u32, 0x51, 0, 512, ts, sn, 0, len(msg)) + msg
        for sn, msg in enumerate(messages)
    ]
