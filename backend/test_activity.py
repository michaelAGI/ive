import asyncio
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import telemetry


class ActiveUseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        env = patch.dict(os.environ, {"IVE_TELEMETRY": "on"})
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.counter = telemetry.ActivityCounter(self.root)
        self.submit = AsyncMock(return_value=True)
        p = patch.object(telemetry, "_submit", self.submit)
        p.start()
        self.addCleanup(p.stop)

    async def test_no_consent_or_background_reports(self):
        c = self.counter
        self.assertEqual(c.status()["choice"], "ask")
        await c.active()
        self.assertFalse(c.path.exists())
        self.assertTrue(c.choose("offer")["offered"])
        self.assertFalse(telemetry.ActivityCounter(self.root).choose("offer")["offered"])
        self.assertEqual(c.status()["choice"], "off")
        await c.active()
        c.choose("on")
        self.assertFalse(c.choose("offer")["offered"])
        self.assertEqual(c.status()["choice"], "on")
        c.choose("off")
        await c.active()
        self.submit.assert_not_awaited()

    async def test_restart_parallel_windows_and_no_identifiers(self):
        self.counter.choose("on")
        await asyncio.gather(*(self.counter.active() for _ in range(10)))
        self.submit.assert_awaited_once()
        event = self.submit.await_args.args[0]
        self.assertEqual(set(event), {"date", "day", "week", "month", "first"})
        self.assertEqual(len(set(event.values())), 5)
        for key in ("first", "day", "week", "month"):
            self.assertRegex(event[key], r"^[0-9a-f]{32}$")
        again = telemetry.ActivityCounter(self.root)
        await again.active()
        again.choose("off")
        again.choose("on")
        await again.active()
        self.submit.assert_awaited_once()
        with again._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(ticket) FROM marks").fetchone()[0], 0)

    async def test_new_active_days_monday_and_month(self):
        self.counter.choose("on")
        for value in ("2026-12-27", "2026-12-28", "2026-12-31", "2027-01-01", "2027-01-04"):
            with patch.object(telemetry, "_today", return_value=date.fromisoformat(value)):
                self.assertEqual((await self.counter.active())["counted"], value)
        events = [call.args[0] for call in self.submit.await_args_list]
        self.assertEqual([sorted(set(e)-{"date"}) for e in events], [
            ["day", "first", "month", "week"], ["day", "week"], ["day"],
            ["day", "month"], ["day", "week"],
        ])
        values = [v for e in events for k, v in e.items() if k != "date"]
        self.assertEqual(len(set(values)), len(values))

    async def test_lost_reply_offline_restart_and_retry_across_days(self):
        c = self.counter
        c.choose("on")
        self.submit.side_effect = [OSError(), False, True]
        with patch.object(telemetry, "_today", return_value=date(2026, 12, 21)):
            self.assertIsNone((await c.active())["counted"])
            await c.active()
            self.submit.assert_awaited_once()
            await telemetry.ActivityCounter(self.root).active()
        with patch.object(telemetry, "_today", return_value=date(2026, 12, 22)):
            await telemetry.ActivityCounter(self.root).active()
        a, b, d = [call.args[0] for call in self.submit.await_args_list]
        self.assertEqual(a, b)
        self.assertNotEqual(b["day"], d["day"])
        for key in ("first", "week", "month"):
            self.assertEqual(b[key], d[key])

    async def test_opt_out_cancels_pending_delivery(self):
        started = asyncio.Event()

        async def hold(_):
            started.set()
            await asyncio.sleep(30)

        self.submit.side_effect = hold
        self.counter.choose("on")
        active = asyncio.create_task(self.counter.active())
        await asyncio.wait_for(started.wait(), 1)
        self.counter.choose("off")
        self.assertEqual((await asyncio.wait_for(active, 1))["choice"], "off")
        await telemetry.ActivityCounter(self.root).active()
        self.submit.assert_awaited_once()

    async def test_explicit_environment_veto(self):
        self.counter.choose("on")
        with patch.dict(os.environ, {"IVE_TELEMETRY": "off"}):
            forced = telemetry.ActivityCounter(self.root)
        self.assertTrue(forced.status()["locked"])
        self.assertEqual(forced.choose("on")["choice"], "off")
        await forced.active()
        self.submit.assert_not_awaited()

    async def test_local_routes_validate_payload_and_do_not_leak_receipts(self):
        app = web.Application()

        def guard(req):
            if req.headers.get("test-actor") != "local":
                return web.Response(status=403)

        telemetry.register(app, self.root, guard)
        async with TestClient(TestServer(app)) as client:
            for method in ("get", "put", "post"):
                r = await client.request(method, "/api/activity", json={"choice":"on"})
                self.assertEqual(r.status, 403)
            local = {"test-actor":"local"}
            for bad in ({"choice":True}, {"choice":"on", "extra":1}, [], {"choice":"ask"}):
                r = await client.put("/api/activity", headers=local, json=bad)
                self.assertEqual(r.status, 400)
            r = await client.post("/api/activity", headers=local, json={"offer": True})
            self.assertTrue((await r.json())["offered"])
            r = await client.put("/api/activity", headers=local, json={"choice":"on"})
            self.assertEqual((await r.json())["choice"], "on")
            self.submit.assert_not_awaited()
            self.assertEqual((await client.post("/api/activity", headers=local, json={"text":"secret"})).status, 400)
            r = await client.post("/api/activity", headers=local, json={})
            self.assertEqual(set(await r.json()), {"counted","locked","choice"})
            self.assertEqual(r.headers["Cache-Control"], "no-store")
            self.submit.assert_awaited_once()
