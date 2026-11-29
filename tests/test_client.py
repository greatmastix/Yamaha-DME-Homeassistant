"""Tests for the asyncio client against the simulated DME."""

from __future__ import annotations

import asyncio
import unittest

from dme_lib import client as c, protocol as p
from fake_dme import FakeDme


def make_client(dme: FakeDme, **kwargs) -> c.DmeClient:
    defaults = {
        "command_interval": 0.0,
        "reply_timeout": 0.2,
        "scene_timeout": 0.5,
        "heartbeat_interval": 30,
        "reconnect_delay": 0.05,
    }
    defaults.update(kwargs)
    return c.DmeClient(dme.connect, **defaults)


async def wait_for(predicate, timeout: float = 1.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


class ClientTests(unittest.IsolatedAsyncioTestCase):
    """Request/response behaviour."""

    async def asyncSetUp(self) -> None:
        self.dme = FakeDme(params={1: -2000, 3: 1000}, curves={2: 823}, scenes={1: "Day", 2: "Night"})
        self.client = make_client(self.dme)
        await self.client.start(wait=1)
        await wait_for(lambda: self.client.available)

    async def asyncTearDown(self) -> None:
        await self.client.stop()

    async def test_heartbeat_marks_available(self) -> None:
        self.assertEqual(self.dme.received[0], "GCS 0")

    async def test_get_and_set(self) -> None:
        reply = await self.client.send(p.get_parameter(1))
        self.assertEqual(reply.value, -2000)
        reply = await self.client.send(p.set_parameter(2, 323, curve=True))
        self.assertEqual((reply.kind, reply.value), ("VOL", 323))
        self.assertEqual(self.dme.curves[2], 323)

    async def test_error(self) -> None:
        with self.assertRaises(c.DmeCommandError):
            await self.client.send(p.get_parameter(99))

    async def test_scene_recall(self) -> None:
        reply = await self.client.send(p.recall_scene(2))
        self.assertEqual(reply.scene, 2)

    async def test_notifications_reach_listeners(self) -> None:
        seen: list[p.Notification] = []
        self.client.add_notification_listener(seen.append)
        self.dme.send("PRM 0 3 500")
        await wait_for(lambda: seen)
        self.assertEqual((seen[0].index, seen[0].value), (3, 500))

    async def test_unsolicited_line_during_request(self) -> None:
        # A PRM for another index must not complete a GPR for index 1.
        seen: list[p.Notification] = []
        self.client.add_notification_listener(seen.append)
        self.dme.ignore_next = 1
        task = asyncio.create_task(self.client.send(p.get_parameter(1), retries=1))
        await asyncio.sleep(0.02)
        self.dme.send("PRM 0 3 42")
        reply = await task
        self.assertEqual((reply.index, reply.value), (1, -2000))
        self.assertIn(3, [n.index for n in seen])

    async def test_retry_after_dropped_command(self) -> None:
        self.dme.ignore_next = 1
        reply = await self.client.send(p.get_parameter(1))
        self.assertEqual(reply.value, -2000)
        self.assertEqual(self.dme.received.count("GPR 0 1"), 2)

    async def test_timeout_marks_unavailable(self) -> None:
        changes: list[bool] = []
        self.client.add_availability_listener(changes.append)
        self.dme.silent = True
        with self.assertRaises(c.DmeTimeoutError):
            await self.client.send(p.get_parameter(1))
        self.assertFalse(self.client.available)
        self.assertEqual(changes, [False])
        self.dme.silent = False
        self.dme.send("PRM 0 1 0")
        await wait_for(lambda: self.client.available)
        self.assertEqual(changes, [False, True])

    async def test_coalesce_keeps_latest_value(self) -> None:
        self.dme.silent = True  # block the first command so the others queue up
        first = asyncio.create_task(self.client.send(p.set_parameter(1, 0), retries=0))
        await asyncio.sleep(0.01)
        self.dme.silent = False
        tasks = [
            asyncio.create_task(self.client.send(p.set_parameter(1, v), coalesce=True))
            for v in (-100, -200, -300)
        ]
        with self.assertRaises(c.DmeTimeoutError):
            await first
        results = await asyncio.gather(*tasks)
        self.assertTrue(all(r.value == -300 for r in results))
        self.assertEqual([r for r in self.dme.received if r.startswith("SPR")], ["SPR 0 1 0", "SPR 0 1 -300"])

    async def test_reconnect(self) -> None:
        changes: list[bool] = []
        self.client.add_availability_listener(changes.append)
        self.dme.disconnect()
        await wait_for(lambda: changes == [False, True])
        reply = await self.client.send(p.get_parameter(3))
        self.assertEqual(reply.value, 1000)

    async def test_pending_request_fails_on_disconnect(self) -> None:
        self.dme.silent = True
        task = asyncio.create_task(self.client.send(p.get_parameter(1), timeout=5))
        await asyncio.sleep(0.02)
        self.dme.disconnect()
        with self.assertRaises(c.DmeNotConnectedError):
            await task


class PacingTests(unittest.IsolatedAsyncioTestCase):
    """Commands are spaced by command_interval."""

    async def test_interval(self) -> None:
        dme = FakeDme(params={1: 0})
        client = make_client(dme, command_interval=0.05)
        await client.start(wait=1)
        loop = asyncio.get_running_loop()
        start = loop.time()
        await asyncio.gather(*(client.send(p.get_parameter(1)) for _ in range(4)))
        # heartbeat + 4 commands -> at least 4 intervals
        self.assertGreaterEqual(loop.time() - start, 0.19)
        await client.stop()


class ConnectFailureTests(unittest.IsolatedAsyncioTestCase):
    """Connection failures are retried."""

    async def test_retry_connect(self) -> None:
        dme = FakeDme()
        attempts = 0

        async def connect():
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise OSError("no such port")
            return await dme.connect()

        client = c.DmeClient(connect, reconnect_delay=0.01, reply_timeout=0.2)
        await client.start()
        await wait_for(lambda: client.available)
        self.assertEqual(attempts, 3)
        with self.assertRaises(c.DmeNotConnectedError):
            await client.stop() or await client.send(p.get_current_scene())


if __name__ == "__main__":
    unittest.main()
