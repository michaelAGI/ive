import asyncio
import os
import sqlite3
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

    async def test_accepted_submission_only_once_during_live_retries_or_reopen(self):
        begun, release = asyncio.Event(), asyncio.Event()

        async def hold():
            begun.set()
            await release.wait()

        app = web.Application()
        telemetry.register(app, self.root, lambda r: None if r.headers.get('actor') == 'owner' else web.Response(status=403))
        payload = {"terms": telemetry.TERMS, "choice": "off", "send": True}
        with patch.object(telemetry, "_submit_terms", side_effect=hold) as submit:
            async with TestClient(TestServer(app)) as client:
                self.assertEqual((await client.put('/api/activity', json=payload)).status, 403)
                async def accept(**kwargs):
                    r = await client.put('/api/activity', json={**payload, **kwargs}, headers={'actor':'owner'})
                    return r.status
                for bad in [1, "true", None, []]:
                    self.assertEqual(await accept(send=bad), 400)
                self.assertEqual(await accept(extra="value"), 400)
                submit.assert_not_called()
                replies = await asyncio.wait_for(asyncio.gather(accept(), accept(), accept()), 2)
                self.assertEqual(replies, [200] * 3)
                await asyncio.wait_for(begun.wait(), 1)
                self.assertFalse(release.is_set())
                c = telemetry.ActivityCounter(self.root)
                self.assertEqual(c.accept_terms("off", send=True)["terms"], telemetry.TERMS)
                self.assertEqual((await c.active())["choice"], "off")
                release.set()
                await asyncio.sleep(0)
                submit.assert_awaited_once_with()
                self.submit.assert_not_awaited()

    async def test_local_legacy_locked_and_previous_choices_cannot_send(self):
        with patch.object(telemetry, "_submit_terms") as send:
            for idx, (old, locked) in enumerate([(None,False), ("on",False), ("off",False), (None,True)]):
                root = self.root / str(idx)
                root.mkdir()
                with patch.dict(os.environ, IVE_TELEMETRY="off" if locked else "on"):
                    c = telemetry.ActivityCounter(root)
                    if old:
                        with c._transaction() as db:
                            db.execute("INSERT INTO consent VALUES (1, ?)", (old,))
                    if locked or old:
                        c.accept_terms("keep", send=True)
                    else:
                        c.accept_terms("off")
                    c.accept_terms("off", send=True)
                    c.choose("off")
            await asyncio.sleep(0)
            send.assert_not_called()

    async def test_declaration_is_constant_and_never_redirects_or_retries(self):
        seen = []
        async def receive(r):
            seen.append((r.path, await r.read(), r.headers.get('User-Agent'), r.headers.get('Cookie')))
            return web.Response(status=307, headers={"Location":"/other", "Set-Cookie":"id=invalid"})
        app = web.Application()
        app.router.add_post("/{any}", receive)
        async with TestServer(app) as service:
            with patch.object(telemetry, "TERMS_ENDPOINT", str(service.make_url("/terms"))):
                c = self.counter
                self.assertEqual(c.accept_terms("off", send=True)["terms"], telemetry.TERMS)
                await c.terms_submission
                c.accept_terms("off", send=True)
                await asyncio.sleep(0)
        self.assertEqual(seen, [('/terms', b'{"terms":"Apache-2.0"}', 'IVE', None)])
        self.assertEqual(telemetry.ActivityCounter(self.root).status()["choice"], "off")

    async def test_offline_submission_is_not_queued(self):
        with patch.object(telemetry.aiohttp, "ClientSession", side_effect=OSError("offline")) as http:
            self.counter.accept_terms("on", send=True)
            await self.counter.terms_submission
            reopened = telemetry.ActivityCounter(self.root)
            self.assertEqual(reopened.status()["terms"], telemetry.TERMS)
            await reopened.active()
            reopened.accept_terms("on", send=True)
            await asyncio.sleep(0)
            self.assertEqual(http.call_count, 1)
            self.assertEqual(self.submit.await_count, 1)

    async def test_no_consent_or_background_reports(self):
        c = self.counter
        self.assertEqual(c.status()["choice"], "ask")
        await c.active()
        self.assertFalse(c.path.exists())
        self.assertIsNone(c.status()["terms"])
        with self.assertRaises(ValueError):
            c.choose("on")
        with self.assertRaises(ValueError):
            c.accept_terms("keep")
        self.assertIsNone(c.status()["terms"])
        self.assertEqual(c.accept_terms("off")["terms"], "Apache-2.0")
        self.assertEqual(telemetry.ActivityCounter(self.root).status(), c.status())
        self.assertEqual(c.status()["choice"], "off")
        await c.active()
        c.choose("on")
        self.assertEqual(c.status()["choice"], "on")
        c.choose("off")
        await c.active()
        self.submit.assert_not_awaited()

    async def test_first_start_is_one_local_action_and_stale_tabs_cannot_enable(self):
        a = self.counter
        b = telemetry.ActivityCounter(self.root)
        self.assertEqual(a.status(), b.status())
        self.assertFalse(a.path.exists())
        self.assertEqual(a.accept_terms("on")["choice"], "on")
        self.assertEqual(b.accept_terms("off")["choice"], "off")
        self.assertEqual(a.accept_terms("on")["choice"], "off")
        with a._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM terms").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM marks").fetchone()[0], 0)
        await b.active()
        self.submit.assert_not_awaited()

    async def test_upgrade_preserves_both_prior_choices_and_receipts(self):
        for choice in ("off", "on"):
            directory = self.root / choice
            directory.mkdir()
            c = telemetry.ActivityCounter(directory)
            db = sqlite3.connect(c.path)
            with db:
                db.execute("CREATE TABLE consent (id INTEGER PRIMARY KEY, choice TEXT NOT NULL)")
                db.execute("INSERT INTO consent VALUES (1, ?)", (choice,))
                db.execute("CREATE TABLE marks (kind TEXT PRIMARY KEY, start TEXT NOT NULL, ticket TEXT)")
                db.execute("INSERT INTO marks VALUES ('first', 'once', NULL)")
            db.close()
            self.assertIsNone(c.status()["terms"])
            self.assertEqual(c.status()["choice"], choice)
            await c.active()
            self.submit.assert_not_awaited()
            with self.assertRaises(ValueError):
                c.accept_terms("on" if choice == "off" else "off")
            self.assertEqual(c.accept_terms("keep")["choice"], choice)
            self.assertEqual(telemetry.ActivityCounter(directory).status()["terms"], "Apache-2.0")
            with c._transaction() as db:
                self.assertEqual(db.execute("SELECT kind, start, ticket FROM marks").fetchall(),
                                 [("first", "once", None)])
        self.submit.assert_not_awaited()

    async def test_locked_profile_can_accept_terms_without_opting_in(self):
        with patch.dict(os.environ, {"IVE_TELEMETRY": "off"}):
            c = telemetry.ActivityCounter(self.root)
            with self.assertRaises(ValueError):
                c.accept_terms("on")
            status = c.accept_terms("keep")
            self.assertTrue(status["locked"])
            self.assertEqual(status["terms"], "Apache-2.0")
            self.assertEqual(status["choice"], "off")
        self.assertEqual(self.counter.status()["choice"], "off")
        await self.counter.active()
        self.submit.assert_not_awaited()

    async def test_interrupted_acceptance_rolls_back_both_decisions(self):
        with self.counter._transaction() as db:
            db.execute("CREATE TRIGGER fail BEFORE INSERT ON terms BEGIN SELECT RAISE(ABORT, 'full'); END;")
        with self.assertRaises(sqlite3.IntegrityError):
            self.counter.accept_terms("on")
        self.assertIsNone(self.counter.status()["terms"])
        self.assertEqual(self.counter.status()["choice"], "ask")
        await self.counter.active()
        self.submit.assert_not_awaited()

    async def test_restart_parallel_windows_and_no_identifiers(self):
        self.counter.accept_terms("on")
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
        self.counter.accept_terms("on")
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
        c.accept_terms("on")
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
        self.counter.accept_terms("on")
        active = asyncio.create_task(self.counter.active())
        await asyncio.wait_for(started.wait(), 1)
        self.counter.choose("off")
        self.assertEqual((await asyncio.wait_for(active, 1))["choice"], "off")
        await telemetry.ActivityCounter(self.root).active()
        self.submit.assert_awaited_once()

    async def test_explicit_environment_veto(self):
        self.counter.accept_terms("on")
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
            for bad in ({"choice":True}, {"choice":"on", "extra":1}, [], {"choice":"ask"},
                        {"choice":"on"}, {"terms":"Apache-2.0"}, {"terms":"other","choice":"on"},
                        {"terms":"Apache-2.0","choice":"keep"}, {"terms":"Apache-2.0","choice":True}):
                r = await client.put("/api/activity", headers=local, json=bad)
                self.assertEqual(r.status, 400)
            r = await client.post("/api/activity", headers=local, json={"offer": True})
            self.assertEqual(r.status, 400)
            r = await client.put("/api/activity", headers=local, json={"terms":"Apache-2.0","choice":"on"})
            self.assertEqual((await r.json())["choice"], "on")
            self.submit.assert_not_awaited()
            self.assertEqual((await client.post("/api/activity", headers=local, json={"text":"secret"})).status, 400)
            r = await client.post("/api/activity", headers=local, json={})
            self.assertEqual(set(await r.json()), {"counted","locked","choice","terms"})
            self.assertEqual(r.headers["Cache-Control"], "no-store")
            self.submit.assert_awaited_once()
