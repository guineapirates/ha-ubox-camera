"""Unit tests for KCP reassembly and HD warm-recapture logic in p4p.py."""

from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
COMP_PARENT = os.path.join(ROOT, "custom_components")
if COMP_PARENT not in sys.path:
    sys.path.insert(0, COMP_PARENT)

from ubox_camera import p4p  # noqa: E402


def _make_raw(
    size: int,
    *,
    stream_index: int = 1,
    had_gap: bool = False,
    tx: int = 1_000,
    rx: int = 50_000,
) -> p4p.RawFrameResult:
    return p4p.RawFrameResult(
        bitstream=b"\x00\x00\x00\x01\x26" + b"x" * max(0, size - 5),
        codec="hevc",
        stream_index=stream_index,
        wire_bytes_tx=tx,
        wire_bytes_rx=rx,
        total_wire_bytes=tx + rx,
        duration_sec=1.0,
        relay_used="141.95.7.68:20001",
        had_gap=had_gap,
    )


class TestKcpStreamReassembler(unittest.TestCase):
    def test_out_of_order_start_keeps_sn_zero(self) -> None:
        r = p4p._KcpStreamReassembler()
        self.assertEqual(r.add_segment(1, b"ONE", now=0.0), b"")
        self.assertEqual(r.add_segment(0, b"ZERO", now=0.01), b"ZEROONE")
        self.assertFalse(r.had_gap)
        self.assertEqual(r.next_sn, 2)

    def test_nonzero_start_flushes_after_settle(self) -> None:
        r = p4p._KcpStreamReassembler()
        self.assertEqual(r.add_segment(5, b"FIVE", now=1.0), b"")
        self.assertEqual(r.add_segment(6, b"SIX", now=1.05), b"")
        self.assertEqual(r.check_timeouts(1.20), b"")
        self.assertEqual(r.check_timeouts(1.26), b"FIVESIX")
        self.assertFalse(r.had_gap)
        self.assertEqual(r.next_sn, 7)

    def test_missing_middle_filled_before_gap_skip_stays_clean(self) -> None:
        r = p4p._KcpStreamReassembler()
        self.assertEqual(r.add_segment(0, b"A", now=0.0), b"A")
        self.assertEqual(r.add_segment(2, b"C", now=0.1), b"")
        self.assertEqual(r.check_timeouts(0.1 + p4p.KCP_GAP_SKIP_SEC - 0.1), b"")
        self.assertFalse(r.had_gap)
        self.assertEqual(r.add_segment(1, b"B", now=0.5), b"BC")
        self.assertFalse(r.had_gap)
        self.assertEqual(r.next_sn, 3)

    def test_permanent_gap_skips_and_sets_had_gap(self) -> None:
        r = p4p._KcpStreamReassembler()
        self.assertEqual(r.add_segment(0, b"A", now=0.0), b"A")
        self.assertEqual(r.add_segment(2, b"C", now=0.1), b"")
        self.assertEqual(r.check_timeouts(0.1 + p4p.KCP_GAP_SKIP_SEC + 0.01), b"C")
        self.assertTrue(r.had_gap)
        self.assertEqual(r.next_sn, 3)


class TestWarmRecapture(unittest.TestCase):
    def test_crisp_hd_idr_single_call(self) -> None:
        crisp = _make_raw(120_000, tx=2_000, rx=130_000)
        with patch.object(
            p4p, "_grab_idr_once", return_value=(crisp, 2_000, 130_000)
        ) as mock_grab:
            res = p4p.capture_raw_idr_sync(
                "UID123", "PWD123", quality="hd", warm_recapture_delay_sec=0.0
            )
        self.assertEqual(mock_grab.call_count, 1)
        self.assertEqual(len(res.bitstream), 120_000)
        self.assertEqual(res.total_wire_bytes, 132_000)

    def test_starved_cold_wake_hd_triggers_one_warm_recapture(self) -> None:
        cold = _make_raw(50_000, tx=1_500, rx=70_000)
        warm = _make_raw(120_000, tx=1_200, rx=135_000)
        with patch.object(
            p4p,
            "_grab_idr_once",
            side_effect=[(cold, 1_500, 70_000), (warm, 1_200, 135_000)],
        ) as mock_grab:
            res = p4p.capture_raw_idr_sync(
                "UID123", "PWD123", quality="hd", warm_recapture_delay_sec=0.0
            )
        self.assertEqual(mock_grab.call_count, 2)
        self.assertEqual(mock_grab.call_args_list[1].kwargs["wake_sec"], p4p.WARM_WAKE_SEC)
        self.assertEqual(len(res.bitstream), 120_000)
        self.assertEqual(res.wire_bytes_tx, 2_700)
        self.assertEqual(res.wire_bytes_rx, 205_000)
        self.assertEqual(res.total_wire_bytes, 207_700)

    def test_dark_scene_bounded_at_two_calls_picks_larger(self) -> None:
        cold = _make_raw(45_000, tx=1_000, rx=55_000)
        warm = _make_raw(60_000, tx=1_000, rx=68_000)
        with patch.object(
            p4p,
            "_grab_idr_once",
            side_effect=[(cold, 1_000, 55_000), (warm, 1_000, 68_000)],
        ) as mock_grab:
            res = p4p.capture_raw_idr_sync(
                "UID123", "PWD123", quality="hd", warm_recapture_delay_sec=0.0
            )
        self.assertEqual(mock_grab.call_count, 2)
        self.assertEqual(len(res.bitstream), 60_000)
        self.assertEqual(res.total_wire_bytes, 125_000)

    def test_damaged_hd_prefers_clean_warm_frame(self) -> None:
        damaged = _make_raw(100_000, had_gap=True, tx=1_000, rx=110_000)
        clean = _make_raw(95_000, had_gap=False, tx=1_000, rx=105_000)
        with patch.object(
            p4p,
            "_grab_idr_once",
            side_effect=[(damaged, 1_000, 110_000), (clean, 1_000, 105_000)],
        ) as mock_grab:
            res = p4p.capture_raw_idr_sync(
                "UID123", "PWD123", quality="hd", warm_recapture_delay_sec=0.0
            )
        self.assertEqual(mock_grab.call_count, 2)
        self.assertFalse(res.had_gap)
        self.assertEqual(len(res.bitstream), 95_000)
        self.assertEqual(res.total_wire_bytes, 217_000)

    def test_sd_capture_skips_warm_recapture(self) -> None:
        sd = _make_raw(25_000, stream_index=0, tx=1_000, rx=40_000)
        with patch.object(
            p4p, "_grab_idr_once", return_value=(sd, 1_000, 40_000)
        ) as mock_grab:
            res = p4p.capture_raw_idr_sync(
                "UID123", "PWD123", quality="sd", warm_recapture_delay_sec=0.0
            )
        self.assertEqual(mock_grab.call_count, 1)
        self.assertEqual(len(res.bitstream), 25_000)
        self.assertEqual(res.total_wire_bytes, 41_000)


if __name__ == "__main__":
    unittest.main()
