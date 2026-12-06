"""Device assignments and setup orchestration; no implicit control on pairing."""
from __future__ import annotations

import asyncio
import base64
import copy
from collections import OrderedDict
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import time

from device_adapter import AppleDeviceAdapter, DeviceError
from helper_command import python_command
from resource_path import project_root

DEVICE_ID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
COMMAND_ID = re.compile(r"^[A-Za-z0-9_-]{8,100}$")
LEASE_SECONDS = 3600
FRAME_SECONDS = 45
INVENTORY_SECONDS = 2
MAX_ACTIONS = 8          # Hard cap on one device_act call.
ORIENTATION_SECONDS = 2  # How long a portrait screenshot vouches for coordinates. 0: one before every tap or swipe.
ACT_BUDGET_SECONDS = 30  # No further action starts after this much of one call, so the call ends within the MCP timeout.
SETTLE_BUDGET_SECONDS = 45  # ... and no further readiness screenshot after this much.
PAUSE_DEFAULT_MS = 400   # Between two actions of one call, so the second does not land in the first one's animation.
PAUSE_MAX_MS = 2000
SETTLE_DEFAULT_MS = 3000
SETTLE_MAX_MS = 8000
SETTLE_MAX_CAPTURES = 6
PREVIEW_SECONDS = 3      # The owner preview reuses a screenshot this recent.
STEADY_CELL_DELTA = 16   # Stability: a signature cell counts as moved above this luminance step,
STEADY_CELLS = 6         # and up to this many of the 2048 cells may move (cursor blink, clock).


def device_id(value):
    if not isinstance(value, str) or not DEVICE_ID.fullmatch(value):
        raise DeviceError("invalid_device", "Choose an iPhone from the device list.", 400)
    return value


def action_command(action, args):
    if not isinstance(args, dict):
        raise DeviceError("invalid_action", "Action arguments must be an object.", 400)
    def number(key, low=0, high=1):
        value = args.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
            raise DeviceError("invalid_action", f"{key} must be between {low} and {high}.", 400)
        return str(value)
    if action == "tap" and set(args) == {"x", "y"}:
        return ["tap", number("x"), number("y")]
    if action == "swipe" and set(args) in ({"x1", "y1", "x2", "y2"}, {"x1", "y1", "x2", "y2", "duration"}):
        return ["swipe", *[number(k) for k in ("x1", "y1", "x2", "y2")],
                number("duration", .1, 2) if "duration" in args else "0.3"]
    if action == "type_text" and set(args) == {"text"}:
        value = args.get("text")
        if isinstance(value, str) and 0 < len(value) <= 4000 and "\x00" not in value:
            return ["text", value]
    if action == "home" and not args:
        return ["home"]
    if action == "key" and set(args) == {"key"} and args.get("key") in {"enter", "backspace", "escape", "tab"}:
        return ["key", args["key"]]
    raise DeviceError("invalid_action", "Use tap, swipe, type_text, home or a supported key with the documented arguments.", 400)


def action_steps(body):
    """Validate the whole request before anything runs: [(name, command)], is_list."""
    listed = body.get("actions")
    if listed is None:
        return [(body.get("action"), action_command(body.get("action"), body.get("arguments", {})))], False
    if "action" in body or "arguments" in body:
        raise DeviceError("invalid_action", "Send either one action with arguments or an actions list, not both.", 400)
    if not isinstance(listed, list) or not 1 <= len(listed) <= MAX_ACTIONS:
        raise DeviceError("invalid_action", f"actions must list 1 to {MAX_ACTIONS} actions.", 400)
    steps = []
    for item in listed:
        if not isinstance(item, dict) or not set(item) <= {"action", "arguments"}:
            raise DeviceError("invalid_action", "Each listed action needs action and arguments only.", 400)
        steps.append((item.get("action"), action_command(item.get("action"), item.get("arguments", {}))))
    return steps, True


def bounded(body, key, default, high):
    value = body.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= high:
        raise DeviceError("invalid_action", f"{key} must be between 0 and {high}.", 400)
    return value


def choice(body, key, default, allowed):
    value = body.get(key, default)
    if value not in allowed:
        raise DeviceError("invalid_action", f"{key} must be one of: {', '.join(allowed)}.", 400)
    return value


def frame_tool_off():
    """IVE_DEVICE_FRAMES=full: the frame path of 1.0.43, original PNGs compared by their bytes."""
    return os.environ.get("IVE_DEVICE_FRAMES", "").strip().lower() == "full"


def default_detail():
    return "full" if frame_tool_off() else "standard"


def same_pixels(a, b):
    """Strict: did anything on screen differ? Pixel digests when both exist, else the PNG bytes."""
    if a.get("digest") and b.get("digest"):
        return a["digest"] == b["digest"]
    return a["sha256"] == b["sha256"]


def steady(a, b):
    """Tolerant: is the screen at rest between two screenshots, ignoring a blinking cursor or the clock?"""
    one, two = a.get("signature"), b.get("signature")
    if one and two and len(one) == len(two):
        return sum(abs(x - y) > STEADY_CELL_DELTA for x, y in zip(one, two)) <= STEADY_CELLS
    return same_pixels(a, b)


def public_result(record):
    """Journal record → tool result. `partial` is derived so the stored states stay the 1.0.43 set."""
    result = {k: v for k, v in record.items() if k != "digest"}
    if record["state"] == "submitted" and record.get("completed", 1) < record.get("requested", 1):
        result["state"] = "partial"
    return result


class DeviceHub:
    def __init__(self, data_dir, adapter=None, clock=time.time):
        self.root = Path(data_dir) / "device-hub"
        self.adapter = adapter or AppleDeviceAdapter(data_dir)
        self.clock = clock
        self.assignments = {}
        self.frames = {}
        self.previews = {}  # Last returned screenshot per device, for the owner preview only.
        self.locks = {}
        self.setup = None
        self.setup_task = None
        self.scan_task = None
        self.inventory_cache = None
        self.inventory_at = 0
        self.inventory_generation = 0
        self.journal = self.root / "commands.json"
        self.results = OrderedDict()
        self.journal_error = False
        try:
            if self.journal.stat().st_size > 2 * 1024 * 1024:
                raise ValueError("Oversized input journal")
            rows = json.loads(self.journal.read_text())
            if not isinstance(rows, dict):
                raise ValueError("Invalid input journal")
            for key, value in rows.items():
                if (not isinstance(value, dict) or not isinstance(value.get("digest"), str)
                        or value.get("state") not in {"running", "submitted", "outcome_unknown"}):
                    raise ValueError("Invalid input record")
                if value["state"] == "running":
                    value["state"] = "outcome_unknown"
                # A batch interrupted by a restart: the action in flight is unknown, later ones never ran.
                for step in value.get("actions") or []:
                    if isinstance(step, dict) and step.get("state") == "running":
                        step["state"] = "outcome_unknown"
                self.results[key] = value
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            self.journal_error = True

    def save_results(self):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        while len(self.results) > 256:
            self.results.popitem(last=False)
        path = self.root / (".commands-" + secrets.token_hex(8))
        try:
            with path.open("x") as handle:
                os.chmod(path, 0o600)
                json.dump(self.results, handle)
            os.replace(path, self.journal)
        finally:
            path.unlink(missing_ok=True)

    def invalidate_inventory(self):
        self.inventory_cache = None
        self.inventory_generation += 1

    async def inventory(self, *, refresh=False):
        if refresh:
            self.invalidate_inventory()
        if self.inventory_cache is not None and 0 <= self.clock() - self.inventory_at < INVENTORY_SECONDS:
            return copy.deepcopy(self.inventory_cache)
        if self.scan_task is None or self.scan_task.done():
            self.scan_task = asyncio.create_task(self.adapter.inventory())
        generation = self.inventory_generation
        try:
            devices = await asyncio.shield(self.scan_task)
        except Exception:
            self.invalidate_inventory()
            raise
        rows = [{**d, "id": d["provider_device_id"]} for d in devices]
        if generation == self.inventory_generation:
            self.inventory_cache = copy.deepcopy(rows)
            self.inventory_at = self.clock()
        return rows

    async def find(self, identifier, *, refresh=False):
        device_id(identifier)
        devices = await self.inventory(refresh=refresh)
        found = next((d for d in devices if d["id"] == identifier), None)
        if not found:
            self.revoke(identifier)
            raise DeviceError("device_disconnected", "This iPhone is not available. Reconnect and unlock it.")
        return found

    def lease(self, identifier, session_id=None):
        grant = self.assignments.get(identifier)
        if not grant or grant["expires_at"] <= self.clock():
            self.revoke(identifier)
            raise DeviceError("assignment_required", "Assign this iPhone to the agent in Devices first.", 403)
        if session_id is not None and grant["session_id"] != session_id:
            raise DeviceError("assignment_required", "This iPhone is assigned to a different session.", 403)
        return grant

    async def assign(self, identifier, session_id):
        await self.find(identifier, refresh=True)
        current = self.assignments.get(identifier)
        if current and current["expires_at"] > self.clock() and current["session_id"] != session_id:
            raise DeviceError("device_busy", "Stop the current agent before assigning another one.")
        grant = {"session_id": session_id, "lease_id": secrets.token_hex(16),
                 "expires_at": self.clock() + LEASE_SECONDS}
        self.assignments[identifier] = grant
        self.frames.pop(identifier, None)
        self.previews.pop(identifier, None)
        if current:
            # A new lease is a new generation: work started under the old one ends here.
            self.adapter.cancel(identifier)
        return grant

    def revoke(self, identifier):
        self.assignments.pop(identifier, None)
        self.frames.pop(identifier, None)
        self.previews.pop(identifier, None)
        self.adapter.cancel(identifier)
        self.invalidate_inventory()
        if self.setup and self.setup.get("device_id") == identifier and self.setup.get("state") == "ready":
            self.stop_setup()

    def setup_grant(self, session_id, identifier=None, control_after_setup=False):
        if (self.setup and self.setup["state"] != "ready" and self.setup["expires_at"] > self.clock()
                and self.setup["session_id"] != session_id):
            raise DeviceError("setup_busy", "Stop the current setup agent first.")
        self.setup = {"session_id": session_id, "device_id": device_id(identifier) if identifier else None,
            "control_after_setup": control_after_setup is True,
            "expires_at": self.clock() + LEASE_SECONDS, "state": "waiting_for_agent",
            "message": "The setup agent will check the Mac and the connected iPhone."}
        return dict(self.setup)

    def require_setup(self, session_id):
        if not self.setup or self.setup["session_id"] != session_id or self.setup["expires_at"] <= self.clock():
            raise DeviceError("setup_grant_required", "Choose Let an agent set it up in Devices first.", 403)
        return self.setup

    def stop_setup(self):
        self.setup = None
        if self.setup_task and not self.setup_task.done():
            self.setup_task.cancel()
        self.adapter.cancel("setup")

    async def setup_action(self, session_id, action, identifier=None, wait_seconds=0):
        grant = self.require_setup(session_id)
        if (isinstance(wait_seconds, bool) or not isinstance(wait_seconds, (int, float))
                or not math.isfinite(wait_seconds) or not 0 <= wait_seconds <= 20):
            raise DeviceError("invalid_wait", "wait_seconds must be between 0 and 20.", 400)
        if action == "check":
            if wait_seconds and self.setup_task and not self.setup_task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(self.setup_task), wait_seconds)
                except asyncio.TimeoutError:
                    pass
                except asyncio.CancelledError:
                    if self.setup is grant:
                        raise
                self.require_setup(session_id)
            return await self.status(session_id)
        if wait_seconds:
            raise DeviceError("invalid_wait", "Use wait_seconds only with check.", 400)
        if self.setup_task and not self.setup_task.done():
            return dict(grant)
        if action not in {"prepare", "pair", "developer_mode", "open_xcode", "verify"}:
            raise DeviceError("invalid_setup_action", "Unknown setup step.", 400)
        if action in {"pair", "developer_mode", "verify"}:
            devices = await self.inventory()
            chosen = grant["device_id"]
            if not chosen:
                candidates = [d for d in devices if d["connected"] or d["transport"] == "wired"]
                if len(candidates) != 1:
                    raise DeviceError("choose_device", "Connect one iPhone, or choose the intended iPhone in Devices.")
                chosen = candidates[0]["id"]
            if identifier and identifier != chosen:
                raise DeviceError("wrong_device", "Setup is assigned to a different iPhone.", 403)
            device = await self.find(chosen)
            grant["device_id"] = chosen
        if self.require_setup(session_id) is not grant:
            raise DeviceError("setup_replaced", "Setup was stopped or replaced. Check its current state.", 403)
        grant.update(state="running", step=action, message={
            "prepare": "Preparing Mac support…", "pair": "Pairing with your iPhone…",
            "developer_mode": "Requesting Developer Mode…", "open_xcode": "Opening Xcode in the App Store…",
            "verify": "Checking a fresh screenshot…"}[action])
        self.invalidate_inventory()
        invalidate_checks = getattr(self.adapter, "invalidate_prerequisites", None)
        if invalidate_checks:
            invalidate_checks()
        async def work():
            try:
                if action == "verify":
                    self.validate_device(device)
                    if not (await self.adapter.prerequisites())["helper_ready"]:
                        raise DeviceError("setup_required", "Prepare Mac support before verifying setup.")
                    await self.adapter.observe(chosen, "setup")
                    if self.setup is not grant:
                        return
                    self.require_setup(session_id)
                    if grant["control_after_setup"]:
                        await self.assign(chosen, session_id)
                    result = {"state": "ready", "message": "Your iPhone is connected. The agent can now observe its screen and perform your tasks."
                        if grant["control_after_setup"] else "Your iPhone screen is reachable. Choose an agent to start control."}
                elif action in {"pair", "developer_mode"}:
                    result = await getattr(self.adapter, action)(chosen)
                else:
                    result = await getattr(self.adapter, action)()
                if action != "verify" and result.get("state") == "ready":
                    result = {**result, "state": "step_complete"}
                if self.setup is grant:
                    grant.update(result)
            except DeviceError as exc:
                if self.setup is grant:
                    grant.update(state="needs_user", code=exc.code, message=str(exc))
            except asyncio.CancelledError:
                pass
            except Exception:
                if self.setup is grant:
                    grant.update(state="failed", code="setup_failed", message="Setup could not finish. Check Xcode and reconnect the iPhone, then continue.")
            finally:
                self.invalidate_inventory()
                if invalidate_checks:
                    invalidate_checks()
        self.setup_task = asyncio.create_task(work())
        return dict(grant)

    @staticmethod
    def validate_device(device):
        try:
            supported = int(device["os_version"].split(".")[0]) >= 27
        except (ValueError, KeyError):
            supported = False
        if not supported:
            raise DeviceError("unsupported_ios", "iPhone control requires iOS 27 or newer.")
        if device["developer_mode"] != "enabled":
            raise DeviceError("developer_mode_required", "Enable Developer Mode in Settings → Privacy & Security on your iPhone, restart and confirm.")

    async def status(self, session_id=None, *, refresh=False):
        if refresh:
            self.invalidate_inventory()
            invalidate_checks = getattr(self.adapter, "invalidate_prerequisites", None)
            if invalidate_checks:
                invalidate_checks()
        checks = await self.adapter.prerequisites()
        error = None
        try:
            devices = await self.inventory() if checks["supported_mac"] and checks["xcode_ready"] else []
        except DeviceError as exc:
            devices, error = [], {"code": exc.code, "message": str(exc)}
        for identifier in list(self.assignments):
            if (self.assignments[identifier]["expires_at"] <= self.clock()
                    or (not error and identifier not in {d["id"] for d in devices})):
                self.revoke(identifier)
        if self.setup and self.setup["expires_at"] <= self.clock():
            self.stop_setup()
        setup = self.setup if self.setup and (session_id is None or self.setup["session_id"] == session_id) else None
        visible = []
        for d in devices:
            grant = self.assignments.get(d["id"])
            if session_id and not setup and (not grant or grant["session_id"] != session_id):
                continue
            try:
                self.validate_device(d)
                ready = bool(checks["supported_mac"] and checks["xcode_ready"] and checks["helper_ready"]
                             and (d["connected"] or d["transport"] == "wired"))
            except DeviceError:
                ready = False
            visible.append({**d, "assignment": dict(grant) if grant else None,
                "control_available": ready,
                "frame_available": d["id"] in self.frames})
        return {"checks": checks, "devices": visible, "setup": dict(setup) if setup else None, "error": error,
            "photo_duplicate_report": {"argv_prefix": python_command(str(project_root() / "scripts/photo_duplicate_report.py")),
                "usage": "Append the explicitly chosen export folder, optionally --output NEW_REPORT.json. "
                         "Read-only exact SHA-256 duplicates; no iPhone filesystem access, deletion, models or network. "
                         "Never point it at the Photos library. Similar images require separate review."}}

    def current(self, identifier, grant, message="Control was stopped."):
        if self.assignments.get(identifier) is not grant or grant["expires_at"] <= self.clock():
            raise DeviceError("control_stopped", message, 403)

    async def observe(self, identifier, session_id=None, detail=None):
        started = time.perf_counter()
        grant = self.lease(identifier, session_id)
        detail = choice({"image_detail": detail} if detail is not None else {}, "image_detail", default_detail(), ("standard", "full"))
        lock = self.locks.setdefault(identifier, asyncio.Lock())
        if session_id is None:
            # The owner preview never queues behind the agent or costs it a screenshot.
            shown = self.previews.get(identifier)
            if shown and shown["lease_id"] == grant["lease_id"] and (
                    lock.locked() or 0 <= self.clock() - shown["observed_at"] < PREVIEW_SECONDS):
                return {**shown, "frame_id": secrets.token_hex(16), "cached": True}
        async with lock:
            timings = {}
            checked = time.perf_counter()
            device = await self.find(identifier)
            self.validate_device(device)
            timings["discovery_ms"] = round((time.perf_counter() - checked) * 1000, 1)
            frame = await self.capture_frame(identifier, session_id, grant, detail, timings)
            timings["total_ms"] = round((time.perf_counter() - started) * 1000, 1)
            frame["timings_ms"] = timings
            return frame

    async def shoot(self, identifier, timings, phase="capture_ms"):
        """One device screenshot while the caller holds the device lock."""
        began = time.perf_counter()
        try:
            image, width, height = await self.adapter.observe(identifier, identifier)
        finally:
            timings[phase] = round(timings.get(phase, 0) + (time.perf_counter() - began) * 1000, 1)
        return {"image": image, "width": width, "height": height, "at": self.clock(),
                "sha256": hashlib.sha256(image).hexdigest()}

    async def digest(self, shot, timings, write=False):
        """Add the pixel digest and signature, and with `write` the downscaled frame, when the adapter can."""
        if "digest" in shot and (not write or "encoded" in shot):
            return shot
        encode = None if frame_tool_off() else getattr(self.adapter, "encode_frame", None)
        began = time.perf_counter()
        encoded = await encode(shot["image"], write=write) if encode else None
        timings["encode_ms"] = round(timings.get("encode_ms", 0) + (time.perf_counter() - began) * 1000, 1)
        # A frame whose size disagrees with the screenshot is never used for coordinates.
        if encoded and (encoded["device_width"], encoded["device_height"]) != (shot["width"], shot["height"]):
            encoded = None
        if encoded or "digest" not in shot:
            shot["digest"] = encoded["pixel_sha256"] if encoded else None
            shot["signature"] = encoded["signature"] if encoded else None
        if write:
            shot["encoded"] = encoded if encoded and encoded.get("image") else None
        return shot

    async def publish(self, identifier, session_id, grant, shot, detail, timings):
        """Turn a screenshot into the frame the caller may act on."""
        await self.digest(shot, timings, write=detail == "standard")
        self.current(identifier, grant, "Control was stopped. The screenshot was discarded.")
        encoded = shot.get("encoded") if detail == "standard" else None
        frame = {"frame_id": secrets.token_hex(16), "observed_at": shot["at"],
                 "width": shot["width"], "height": shot["height"], "lease_id": grant["lease_id"],
                 "sha256": shot["sha256"], "digest": shot["digest"], "signature": shot["signature"]}
        # Owner preview must not invalidate the agent's in-flight frame.
        if session_id is not None:
            self.frames[identifier] = frame
        image = encoded["image"] if encoded else shot["image"]
        width, height = (encoded["width"], encoded["height"]) if encoded else (shot["width"], shot["height"])
        result = {"frame_id": frame["frame_id"], "observed_at": frame["observed_at"],
                  # width/height describe the returned image; normalized coordinates are the same in both sizes.
                  "width": width, "height": height, "device_width": shot["width"], "device_height": shot["height"],
                  "image_scale": round(width / shot["width"], 6), "lease_id": grant["lease_id"],
                  "image_sha256": shot["sha256"], "device_id": identifier,
                  "image_base64": base64.b64encode(image).decode(),
                  "mime_type": encoded["mime_type"] if encoded else "image/png"}
        self.previews[identifier] = dict(result)
        return result

    async def capture_frame(self, identifier, session_id, grant, detail, timings):
        """Capture while the caller holds the device lock; never rediscover mid-step."""
        self.current(identifier, grant)
        try:
            shot = await self.shoot(identifier, timings)
        except (DeviceError, OSError) as exc:
            self.invalidate_inventory()
            if session_id is not None:
                self.frames.pop(identifier, None)
            if isinstance(exc, OSError):
                raise DeviceError("capture_failed", "The screenshot could not be read. Observe again before another input.") from exc
            raise
        return await self.publish(identifier, session_id, grant, shot, detail, timings)

    async def settle(self, identifier, grant, baseline, mode, budget_ms, encode, started, timings):
        """Bounded readiness check after input: (final screenshot, state, facts).

        unchanged: no screenshot within the bound differed from the one before the input.
        changed:   the screen differs; whether it has come to rest was not checked.
        stable:    it differed, and two consecutive screenshots then matched.
        timed_out: it was still changing when the bound was reached.

        `once` takes one screenshot. `auto` takes a second one only if the
        first shows no change yet (the caller uses it after resident input
        only). `stable` keeps comparing consecutive screenshots until the
        screen rests or the caller's bound is reached. No mode sleeps: the
        wait is the time the screenshots take.
        """
        began = time.perf_counter()
        write = encode and mode != "stable"
        shot = await self.shoot(identifier, timings)
        await self.digest(baseline, timings)  # After the screenshot, so it never delays it.
        await self.digest(shot, timings, write=write)
        changed = not same_pixels(baseline, shot)
        rested = False
        facts = {"mode": mode, "captures": 1}
        while facts["captures"] < {"once": 1, "auto": 2}.get(mode, SETTLE_MAX_CAPTURES):
            if mode == "auto" and changed:
                break
            if time.perf_counter() - started > SETTLE_BUDGET_SECONDS:
                break
            # `stable` always compares at least two screenshots; after that the caller's bound decides.
            if facts["captures"] >= 2 and (time.perf_counter() - began) * 1000 >= budget_ms:
                break
            try:
                self.current(identifier, grant)
                following = await self.digest(await self.shoot(identifier, timings), timings, write=write)
            except (DeviceError, OSError) as exc:
                # The earlier screenshot stays valid; report what is known so far.
                self.invalidate_inventory()
                facts["error"] = getattr(exc, "code", "capture_failed")
                break
            facts["captures"] += 1
            rested = steady(shot, following)
            shot = following
            changed = changed or not same_pixels(baseline, shot)
            if mode == "stable" and changed and rested:
                break
        facts["waited_ms"] = round((time.perf_counter() - began) * 1000, 1)
        if not changed:
            return shot, "unchanged", facts
        if mode != "stable":
            return shot, "changed", facts
        return shot, "stable" if rested else "timed_out", facts

    async def act(self, identifier, session_id, body, authorize=None):
        started = time.perf_counter()
        grant = self.lease(identifier, session_id)
        observe_after = body.get("observe_after", True)
        if not isinstance(observe_after, bool):
            raise DeviceError("invalid_action", "observe_after must be a boolean.", 400)
        mode = choice(body, "settle", "auto", ("auto", "stable", "once"))
        budget_ms = bounded(body, "settle_timeout_ms", SETTLE_DEFAULT_MS, SETTLE_MAX_MS)
        pause_ms = bounded(body, "pause_ms", PAUSE_DEFAULT_MS, PAUSE_MAX_MS)
        detail = choice(body, "image_detail", default_detail(), ("standard", "full"))
        transport = choice(body, "transport", "auto", ("auto", "oneshot"))
        if self.journal_error:
            raise DeviceError("history_unavailable", "IVE cannot read its device input history. Control is paused to prevent repeated input. Restore the history or contact support before continuing.", 503)
        steps, listed = action_steps(body)
        cid = body.get("command_id", "")
        if not isinstance(cid, str) or not COMMAND_ID.fullmatch(cid):
            raise DeviceError("command_id_required", "Supply a unique command_id (8–100 letters, digits, underscores or hyphens).", 400)
        key = f"{session_id}:{identifier}:{cid}"
        # A single action keeps its 1.0.43 digest, so a retransmission across an update is still recognized.
        commands = [command for _, command in steps]
        digest = hashlib.sha256(json.dumps({"actions": commands} if listed else commands[0], ensure_ascii=True).encode()).hexdigest()
        async with self.locks.setdefault(identifier, asyncio.Lock()):
            if key in self.results:
                previous = self.results[key]
                if previous["digest"] != digest:
                    raise DeviceError("command_id_reused", "This command_id belongs to a different action.")
                return {**public_result(previous), "replayed": True,
                        "next_step": "Read the previous result or observe again. This input was not sent again."}
            self.current(identifier, grant)
            frame = self.frames.get(identifier)
            if (not frame or frame["frame_id"] != body.get("frame_id") or frame["lease_id"] != grant["lease_id"]
                    or self.clock() - frame["observed_at"] > FRAME_SECONDS):
                raise DeviceError("fresh_frame_required", "Observe the iPhone again before sending this action.")
            timings = {}
            checked = time.perf_counter()
            device = await self.find(identifier)
            self.validate_device(device)
            timings["discovery_ms"] = round((time.perf_counter() - checked) * 1000, 1)
            timings["orientation_ms"] = 0
            timings["input_ms"] = 0

            actions = [{"index": index, "action": name, "state": "not_run"} for index, (name, _) in enumerate(steps)]
            record = {"command_id": cid, "digest": digest, "state": "running",
                      "requested": len(steps), "completed": 0, "actions": actions}
            captures = {"before": 0, "after": 0}
            baseline = frame
            # The frame the agent read vouches for its own orientation while it is fresh.
            proof_at = frame["observed_at"] if frame["width"] < frame["height"] else None
            stopped = None
            try:
                for index, (name, command) in enumerate(steps):
                    drop_frame = False  # Before the first input: does this failure invalidate the frame?
                    try:
                        if index:
                            if pause_ms:
                                await asyncio.sleep(pause_ms / 1000)
                                timings["pause_ms"] = timings.get("pause_ms", 0) + pause_ms
                            if authorize:
                                # Permissions are read again for every action, never cached.
                                try:
                                    await authorize()
                                except DeviceError:
                                    raise
                                except Exception as exc:
                                    raise DeviceError("control_denied", "The session's permission could not be confirmed.", 403) from exc
                            if time.perf_counter() - started > ACT_BUDGET_SECONDS:
                                raise DeviceError("batch_budget", "This call ran out of time. Read the screen and send the remaining actions again.")
                            self.current(identifier, grant)
                            if self.clock() - frame["observed_at"] > FRAME_SECONDS:
                                raise DeviceError("fresh_frame_required", "The observation expired during the batch. Observe again.")
                        # Confirm orientation immediately before coordinate-based actions.
                        if command[0] in {"tap", "swipe"} and not (
                                proof_at is not None and 0 <= self.clock() - proof_at < ORIENTATION_SECONDS):
                            drop_frame = True
                            try:
                                shot = await self.shoot(identifier, timings, "orientation_ms")
                            except DeviceError:
                                self.invalidate_inventory()
                                raise
                            captures["before"] += 1
                            if shot["width"] >= shot["height"] or (shot["width"], shot["height"]) != (frame["width"], frame["height"]):
                                raise DeviceError("orientation_changed", "Hold the iPhone in portrait and observe its screen again.")
                            proof_at = shot["at"]
                            if index == 0:
                                baseline = shot  # The freshest view of the screen before any input.
                            drop_frame = False
                            self.current(identifier, grant)
                            drop_frame = True
                            if self.clock() - frame["observed_at"] > FRAME_SECONDS:
                                raise DeviceError("fresh_frame_required", "The observation expired while preparing input. Observe again.")
                        drop_frame = False
                        self.current(identifier, grant)  # Last check; nothing is awaited between here and the dispatch.
                    except DeviceError as exc:
                        if index == 0:
                            # Nothing was sent and nothing is recorded: the caller starts over.
                            if drop_frame:
                                self.frames.pop(identifier, None)
                            raise
                        stopped = exc
                        break
                    if index == 0:
                        self.frames.pop(identifier, None)
                        self.results[key] = record
                    step = actions[index]
                    step["state"] = "running"
                    self.save_results()  # Persist before dispatch. A restart cannot blindly replay input.
                    input_started = time.perf_counter()
                    try:
                        carried = await self.adapter.act(identifier, command, identifier,
                                                         transport=transport, generation=grant["lease_id"])
                        step["state"] = "submitted"
                        if isinstance(carried, dict):
                            step.update({k: v for k, v in carried.items() if k in {
                                "transport", "fallback", "tunnel_hold", "connect_ms", "probe_ms", "send_ms", "reconnected"}})
                    except DeviceError as exc:
                        step.update(state="not_sent" if exc.sent is False else "outcome_unknown", code=exc.code, message=str(exc))
                        self.invalidate_inventory()
                    finally:
                        step["input_ms"] = round((time.perf_counter() - input_started) * 1000, 1)
                        timings["input_ms"] = round(timings["input_ms"] + step["input_ms"], 1)
                        if self.assignments.get(identifier) is not grant:
                            step.update(state="outcome_unknown", message="Control stopped during the action. Check the screen before continuing.")
                    if step["state"] != "submitted":
                        break
                    record["completed"] = index + 1

                done, total = record["completed"], len(steps)
                failed = next((step for step in actions if step["state"] in {"outcome_unknown", "not_sent"}), None)
                if failed and (failed["state"] == "outcome_unknown" or done == 0):
                    record.update(state="outcome_unknown", message=failed["message"] if total == 1 or failed["state"] == "not_sent" else
                                  f"Action {failed['index'] + 1} of {total} has an unknown outcome: {failed['message']} "
                                  f"{done} earlier action(s) were submitted; later ones did not run.")
                    if failed.get("code"):
                        record["code"] = failed["code"]
                elif failed or stopped:
                    reason = stopped or DeviceError(failed["code"], failed["message"])
                    record.update(state="submitted", stopped={"index": done, "code": reason.code, "message": str(reason)},
                                  message=f"Stopped before action {done + 1} of {total}: {reason} "
                                          f"Actions 1 to {done} were submitted; the rest did not run.")
                else:
                    record.update(state="submitted", message="Input submitted. Observe the iPhone to verify the result.")
                self.save_results()
            finally:
                if record["state"] == "running" and self.results.get(key) is record:
                    # An unexpected failure after input began must not leave a record that reads as still running.
                    for step in actions:
                        if step["state"] == "running":
                            step["state"] = "outcome_unknown"
                    record.update(state="outcome_unknown", message="The action was interrupted. Check the screen before continuing.")
                    try:
                        self.save_results()
                    except OSError:
                        pass
            result = public_result(record)
            if observe_after and record["state"] == "submitted":
                try:
                    self.current(identifier, grant)
                    try:
                        # The second look of `auto` stands in for the fixed wait the one-shot helper has before
                        # it exits. After a one-shot input one screenshot is enough, exactly as before.
                        quick = actions[record["completed"] - 1].get("transport") == "resident"
                        shot, screen_state, facts = await self.settle(
                            identifier, grant, baseline, mode if mode != "auto" or quick else "once", budget_ms,
                            detail == "standard", started, timings)
                        facts["mode"] = mode
                        captures["after"] = facts["captures"]
                    except (DeviceError, OSError) as exc:
                        self.invalidate_inventory()
                        if isinstance(exc, OSError):
                            raise DeviceError("capture_failed", "The screenshot could not be read. Observe again before another input.") from exc
                        raise
                    result.update(await self.publish(identifier, session_id, grant, shot, detail, timings))
                    result.update(screen_state=screen_state, screen_changed=screen_state != "unchanged", settle=facts)
                    if result["state"] == "submitted":
                        result["message"] = "Input submitted. Inspect the returned screenshot; use its frame_id for the next action."
                    else:
                        result["next_step"] = ("Continue from the returned screenshot with the remaining actions and a new "
                                               "command_id. Do not send the submitted actions again.")
                except DeviceError as exc:
                    # The input is already journaled. A failed screenshot cannot
                    # turn this into a safe-to-retry input or lose its outcome.
                    self.frames.pop(identifier, None)
                    result["observation_error"] = {"code": exc.code, "message": str(exc)}
                    result["next_step"] = "Observe again before another input; do not repeat the submitted input."
                    if self.assignments.get(identifier) is not grant or grant["expires_at"] <= self.clock():
                        record.update(state="outcome_unknown", message="Control stopped while observing the action result.")
                        self.save_results()
                        result.update(state=record["state"], message=record["message"])
            timings["total_ms"] = round((time.perf_counter() - started) * 1000, 1)
            result["timings_ms"] = timings
            result["captures"] = captures
            return result

    async def close(self):
        self.stop_setup()
        for identifier in list(self.assignments):
            self.revoke(identifier)
        await self.adapter.close()
        pending = [t for t in (self.setup_task, self.scan_task) if t and not t.done()]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
