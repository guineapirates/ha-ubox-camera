"""Unit tests for pure-Python P4P cipher and packet builders."""

from __future__ import annotations

import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from custom_components.ubox_camera.crypto import (
    MSG_RLYSTREAMREQ,
    build_ioctrl_frame,
    build_kcp_push_packets,
    build_rlystreamreq,
    decode,
    encode,
    parse_queryrsp,
)


class TestP4PCrypto(unittest.TestCase):
    def test_roundtrip_lengths_0_to_64(self) -> None:
        for n in range(65):
            pt = bytes((i * 37 + n) & 0xFF for i in range(n))
            self.assertEqual(decode(encode(pt)), pt, f"failed at len={n}")

    def test_roundtrip_relay_video_size_1320(self) -> None:
        pt = bytes((i * 13) & 0xFF for i in range(1320))
        ct = encode(pt)
        self.assertNotEqual(ct, pt)
        self.assertEqual(decode(ct), pt)

    def test_known_relay_rsp_tail_swap4(self) -> None:
        relay_rsp_enc = bytes.fromhex(
            "24808d2d62bcd8d2254d498daccbcbda"
            "04a48c0d62bcd8d2242d490ceccacbd8"
            "3190d87c34e8bcc7642b490cafcbaeab"
            "04a48c0d62bcd8d261da0d7f49f9d8dd"
            "62654920"
        )
        self.assertEqual(decode(relay_rsp_enc)[-4:], b"\x00\x00\x00\x00")

    def test_parse_queryrsp_vector(self) -> None:
        queryrsp_enc = bytes.fromhex(
            "21ac8d2d62bcd8d2254d498d6ccacbd0"
            "3190d87c34e8bcc7642b490dafcbaeab"
            "d847fbcd08bd38d261da0d7f49f9d8dd"
            "f0b0ceec425e3ac6322e49ecdccafae8"
            "1ef2bab3f950e4a506c3bd180eeadecc"
            "66ec0c6ca2bcd862a7239a3751ba1b1a"
            "36c19c68629cf8d2242c490ce8ca9ad9"
            "16686c52628ad9dd243b490ceccab2d8"
            "16688c4c62dcd8c52436a97854abe8e4"
            "b48c042c26feba49"
        )
        self.assertEqual(
            parse_queryrsp(queryrsp_enc),
            [
                ("170.101.97.155", 20001),
                ("51.222.110.215", 20001),
                ("49.51.188.113", 20001),
                ("43.156.14.205", 20001),
            ],
        )

    def test_build_rlystreamreq_stream_index(self) -> None:
        hd = build_rlystreamreq("TESTUID1234567890123", "0123456789abcdef", b"\x01\x02\x03\x04", stream_index=1)
        sd = build_rlystreamreq("TESTUID1234567890123", "0123456789abcdef", b"\x01\x02\x03\x04", stream_index=0)
        self.assertEqual(len(hd), 124)
        self.assertEqual(struct.unpack_from("<I", hd, 8)[0], MSG_RLYSTREAMREQ)
        self.assertEqual(hd[82], 0x01)
        self.assertEqual(hd[110], 1)
        self.assertEqual(sd[110], 0)

    def test_build_kcp_push_packets(self) -> None:
        msgs = [build_ioctrl_frame(0, 0x2122, bytes(20)), build_ioctrl_frame(0, 0x2112, bytes(20))]
        pkts = build_kcp_push_packets(0x12345678, msgs)
        self.assertEqual(len(pkts), 2)
        for sn, (pkt, msg) in enumerate(zip(pkts, msgs)):
            conv, cmd, frg, wnd, _ts, seg_sn, una, length = struct.unpack_from("<IBBHIIII", pkt, 0)
            self.assertEqual(conv, 0x12345678)
            self.assertEqual(cmd, 0x51)
            self.assertEqual(frg, 0)
            self.assertEqual(wnd, 512)
            self.assertEqual(seg_sn, sn)
            self.assertEqual(una, 0)
            self.assertEqual(length, len(msg))
            self.assertEqual(pkt[24:], msg)


if __name__ == "__main__":
    unittest.main()
