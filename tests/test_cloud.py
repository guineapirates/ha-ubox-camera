"""Unit tests for UBIA cloud alarm parsing and token-caching client."""

from __future__ import annotations

import asyncio
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from custom_components.ubox_camera import cloud


class TestUBoxCloud(unittest.TestCase):
    def test_hash_password_candidates(self) -> None:
        hashes = cloud.hash_password_candidates("secret")
        self.assertGreaterEqual(len(hashes), 1)
        self.assertTrue(all(h.endswith(",") for h in hashes))
        self.assertTrue(all("=" not in h for h in hashes))

    def test_parse_cloud_events_v2_items(self) -> None:
        raw = {
            "code": 0,
            "data": {
                "items": [
                    {
                        "uid": "CAM_A",
                        "itemid": "ev1",
                        "et_utc": 1700000100,
                        "img_url": "https://example.com/1.jpg",
                        "event_type": "pir",
                    },
                    {
                        "uid": "CAM_A",
                        "itemid": "ev2",
                        "et_utc": 1700000200,
                        "img_url": "https://example.com/2.jpg",
                        "event_type": "human",
                    },
                    {
                        "uid": "CAM_A",
                        "itemid": "ev2",  # duplicate
                        "et_utc": 1700000200,
                        "img_url": "https://example.com/2.jpg",
                    },
                    {
                        "uid": "OTHER_CAM",
                        "itemid": "ev_other",
                        "et_utc": 1700000300,
                    },
                ]
            },
        }
        events = cloud.parse_cloud_events(raw, "CAM_A")
        self.assertEqual([e.event_id for e in events], ["ev2", "ev1"])
        self.assertEqual(events[0].image_url, "https://example.com/2.jpg")
        self.assertEqual(events[0].event_type, "human")

    def test_parse_cloud_events_v1_list(self) -> None:
        raw = {
            "code": 0,
            "data": {
                "list": [
                    {
                        "device_uid": "CAM_A",
                        "id": "cl1",
                        "event_time": 1700000500,
                        "cloud_image_url": "https://example.com/cl1.jpg",
                        "type": 1,
                        "event_type_message": "Motion detected",
                        "ai_flag": 1,
                        "battery": 88,
                    }
                ]
            },
        }
        events = cloud.parse_cloud_events(raw, "CAM_A")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_id, "cl1")
        self.assertEqual(events[0].event_message, "Motion detected")
        self.assertEqual(events[0].ai_flag, 1)
        self.assertEqual(events[0].battery, 88)

    def test_cloud_client_reauth_on_expiry(self) -> None:
        calls = {"login": 0, "events": 0}

        async def fake_login(session, email, hashes):
            calls["login"] += 1
            return f"tok_{calls['login']}", "uuid1", hashes[0]

        async def fake_events(session, token, uuid, uid, lookback_sec=86400):
            calls["events"] += 1
            if token == "tok_1":
                raise cloud.UBoxCloudAuthError("expired")
            return [
                cloud.CloudAlarmEvent(
                    event_id="e1",
                    uid=uid,
                    event_time=cloud._parse_epoch_utc(1700000500),
                )
            ]

        async def run():
            client = cloud.UBoxCloudClient(object(), "u@example.com", "hash,")
            with (
                patch.object(cloud, "async_login_with_hashes", fake_login),
                patch.object(cloud, "async_fetch_cloud_events", fake_events),
            ):
                evs = await client.async_get_recent_events("CAM_A")
            self.assertEqual(len(evs), 1)
            self.assertEqual(calls["login"], 2)
            self.assertEqual(calls["events"], 2)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
