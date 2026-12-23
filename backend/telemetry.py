"""One explicit terms submission, separate from opt-in activity reports."""
import asyncio
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import aiohttp
from aiohttp import web


ENDPOINT = "https://ive-activity.intertrans-vorschau.workers.dev/v1/active"
TERMS_ENDPOINT = "https://ive-activity.intertrans-vorschau.workers.dev/v1/terms"
TERMS = "Apache-2.0"


async def _submit_terms():
    # One fixed declaration for everyone. No identifier, clock, interaction
    # data, activity setting, client version, cookies, redirect or later retry.
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=4), cookie_jar=aiohttp.DummyCookieJar(),
            headers={"User-Agent": "IVE", "Accept-Encoding": "identity"},
        ) as client:
            async with client.post(TERMS_ENDPOINT, data=b'{"terms":"Apache-2.0"}',
                                   headers={"Content-Type": "application/json"},
                                   allow_redirects=False):
                pass
    except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
        pass  # The local acceptance is complete even when offline.


def _today():
    return datetime.now(timezone.utc).date()


def _periods(day):
    return {
        "first": "once",
        "day": day.isoformat(),
        "week": (day - timedelta(days=day.weekday())).isoformat(),
        "month": day.replace(day=1).isoformat(),
    }


async def _submit(event):
    # No cookies, platform/version, automatic redirects or user-controlled URL.
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=5), cookie_jar=aiohttp.DummyCookieJar(),
        headers={"User-Agent": "IVE", "Accept-Encoding": "identity"},
    ) as client:
        async with client.post(ENDPOINT, json=event, allow_redirects=False) as response:
            return response.status == 204


class ActivityCounter:
    def __init__(self, data_dir):
        self.path = data_dir / "activity-v1.sqlite3"
        # An explicit opt-out is a hard veto. Old PostHog opt-ins do not
        # silently authorize the new service. Consent is local to this profile.
        flag = os.environ.get("IVE_TELEMETRY")
        self.locked = flag is not None and flag.strip().lower() not in ("on", "true", "1", "yes")
        self.inflight = None
        self.terms_submission = None
        self.retry_after = 0

    @contextmanager
    def _transaction(self):
        # Never pass consent through the general, remotely editable settings.
        # Concurrent windows/processes must get the same pending receipts.
        db = sqlite3.connect(self.path, timeout=0.05)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS consent (id INTEGER PRIMARY KEY, choice TEXT NOT NULL)")
                db.execute("CREATE TABLE IF NOT EXISTS terms (version TEXT PRIMARY KEY, accepted_at TEXT NOT NULL)")
                db.execute("CREATE TABLE IF NOT EXISTS marks (kind TEXT PRIMARY KEY, start TEXT NOT NULL, ticket TEXT)")
                yield db
        finally:
            db.close()

    @staticmethod
    def _choice(db):
        row = db.execute("SELECT choice FROM consent WHERE id=1").fetchone()
        return row[0] if row else "ask"

    @staticmethod
    def _accepted(db):
        return db.execute("SELECT 1 FROM terms WHERE version=?", (TERMS,)).fetchone() is not None

    def status(self):
        if not self.path.exists():
            return {"choice": "off" if self.locked else "ask", "locked": self.locked,
                    "counted": None, "terms": None}
        with self._transaction() as db:
            day = db.execute("SELECT start FROM marks WHERE kind='day' AND ticket IS NULL").fetchone()
            return {"choice": "off" if self.locked else self._choice(db), "locked": self.locked,
                    "counted": day[0] if day and not self.locked else None,
                    "terms": TERMS if self._accepted(db) else None}

    def accept_terms(self, choice, *, send=False):
        """One atomic, local decision per profile, including upgrades from 1.0.48."""
        if choice not in ("on", "off", "keep") or type(send) is not bool:
            raise ValueError("invalid choice")
        submit = False
        with self._transaction() as db:
            # A second window or a retry must never overwrite a later opt-out.
            if not self._accepted(db):
                previous = self._choice(db)
                if self.locked or previous != "ask":
                    if choice != "keep":
                        raise ValueError("existing preference")
                elif choice == "keep":
                    raise ValueError("missing preference")
                if previous == "ask":
                    db.execute("INSERT OR REPLACE INTO consent VALUES (1, ?)",
                               ("off" if self.locked else choice,))
                    submit = send and not self.locked
                db.execute("INSERT INTO terms VALUES (?, ?)", (TERMS, datetime.now(timezone.utc).isoformat()))
            elif choice == "off":
                # If two first-start screens were open, refusing takes precedence.
                db.execute("INSERT OR REPLACE INTO consent VALUES (1, 'off')")
        if choice == "off":
            self.cancel()
        # Only the transaction that first accepted the license can send it.
        # A duplicate PUT, an older client and the settings switch never do.
        if submit:
            self.terms_submission = asyncio.create_task(_submit_terms())
        return self.status()

    def choose(self, choice):
        """Change the optional counter independently of license acceptance."""
        if self.locked:
            return self.status()
        if choice not in ("on", "off"):
            raise ValueError("invalid choice")
        with self._transaction() as db:
            if choice == "on" and not self._accepted(db):
                raise ValueError("terms not yet accepted")
            db.execute("INSERT OR REPLACE INTO consent VALUES (1, ?)", (choice,))
        if choice == "off":
            self.cancel()
        self.retry_after = 0
        return self.status()

    def cancel(self):
        if self.inflight:
            self.inflight.cancel()

    def _reserve(self, periods):
        with self._transaction() as db:
            if not self._accepted(db) or self._choice(db) != "on":
                return None
            event = {"date": periods["day"]}
            for kind, start in periods.items():
                row = db.execute("SELECT start, ticket FROM marks WHERE kind=?", (kind,)).fetchone()
                if not row or row[0] != start:
                    ticket = secrets.token_hex(16)
                    db.execute("INSERT OR REPLACE INTO marks VALUES (?, ?, ?)", (kind, start, ticket))
                elif row[1] is not None:
                    ticket = row[1]
                else:
                    continue
                event[kind] = ticket
            return event if "day" in event else None

    async def active(self):
        if self.locked or not self.path.exists() or self.inflight or time.monotonic() < self.retry_after:
            return self.status()
        periods = _periods(_today())
        event = self._reserve(periods)
        if event is None:
            return self.status()
        # Persist before delivery. A crash or lost response retries the same
        # random tickets. Acknowledged periods only retain the calendar date.
        self.retry_after = time.monotonic() + 300
        self.inflight = asyncio.create_task(_submit(event))
        try:
            if await self.inflight:
                with self._transaction() as db:
                    for kind, start in periods.items():
                        if kind in event:
                            db.execute("UPDATE marks SET ticket=NULL WHERE kind=? AND start=? AND ticket=?",
                                       (kind, start, event[kind]))
                self.retry_after = 0
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
            pass  # retry on later foreground activity, never on a background timer
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
        finally:
            self.inflight = None
        return self.status()


def register(app, data_dir, local_owner_only):
    counter = ActivityCounter(data_dir)

    async def handle(request):
        denied = local_owner_only(request)
        if denied is not None:
            return denied
        try:
            if request.method == "GET":
                status = counter.status()
            else:
                if request.content_type != "application/json" or not 0 < (request.content_length or 0) <= 64:
                    raise web.HTTPBadRequest()
                try:
                    body = await request.json()
                except (ValueError, UnicodeError):
                    raise web.HTTPBadRequest()
                if (request.method == "PUT" and isinstance(body, dict)
                        and set(body) in ({"choice", "terms"}, {"choice", "terms", "send"})
                        and body["terms"] == TERMS):
                    status = counter.accept_terms(body["choice"], send=body.get("send", False))
                elif request.method == "PUT" and body in ({"choice": "on"}, {"choice": "off"}):
                    status = counter.choose(body["choice"])
                elif request.method == "POST" and body == {}:
                    status = await counter.active()
                else:
                    raise web.HTTPBadRequest()
        except ValueError:
            raise web.HTTPBadRequest()
        except (OSError, sqlite3.Error):
            return web.json_response({"error": "Activity preference unavailable"}, status=503)
        return web.json_response(status, headers={"Cache-Control": "no-store"})

    async def shutdown(_app):
        counter.cancel()
        if counter.terms_submission is not None:
            counter.terms_submission.cancel()
            await asyncio.gather(counter.terms_submission, return_exceptions=True)

    for method in ("GET", "PUT", "POST"):
        app.router.add_route(method, "/api/activity", handle)
    app.on_shutdown.append(shutdown)
