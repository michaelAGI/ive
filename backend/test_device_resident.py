"""Resident transport, tunnel observer and native tools of the device adapter.

Nothing here starts devicectl or contacts a device: the helper is a scripted
stand-in, every other command the adapter would start is recorded instead of
run, and the native checks only compile and run host-side code.
"""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid
import zlib

import device_adapter
from device_adapter import AppleDeviceAdapter, DeviceError, ResidentSession, tiny_png
from device_hub import DeviceHub
from resource_path import project_root

D = "11111111-1111-1111-1111-111111111111"
NATIVE = project_root() / "packaging/device-control/ive-native"
PINNED = project_root() / "packaging/device-control/ipb"

# Stand-in for ive-hid-resident: same line protocol, behaviour read from a plan file per request.
HELPER = r'''
import json, os, sys, time
plan_path, log_path = sys.argv[1], sys.argv[2]
def plan():
    with open(plan_path) as handle:
        return json.load(handle)
def log(entry):
    with open(log_path, "a") as handle:
        handle.write(json.dumps({"pid": os.getpid(), **entry}) + "\n")
def say(message):
    sys.stdout.write((message if isinstance(message, str) else json.dumps(message)) + "\n")
    sys.stdout.flush()
log({"started": sys.argv[3:]})
greeting = plan().get("greeting", {"event": "ready", "protocol": 1})
if greeting == "silent":
    time.sleep(60)
say(greeting)
refused = 0
for line in sys.stdin:
    request = json.loads(line)
    log({"request": request})
    now = plan()
    mode = now.get("modes", {}).get(request["op"], now.get("mode", "ok"))
    rid = request["id"]
    if mode == "refuse_once":
        refused += 1
        mode = "refuse" if refused == 1 else "ok"
    if mode == "refuse":
        say({"id": rid, "ok": False, "stage": now.get("stage", "connect"), "code": now.get("code", "socket_refused"), "sent": False})
    elif mode == "die":
        os._exit(3)
    elif mode == "exit6":
        os._exit(6)
    elif mode == "hang":
        time.sleep(60)
    elif mode == "garbage":
        say("this is not a reply")
    elif request["op"] == "probe":
        say({"id": rid, "ok": True, "connect_ms": 1.0, "probe_ms": 2.0, "reconnected": True,
             "touchscreen": True, "keyboard": now.get("keyboard", True)})
    else:
        say({"id": rid, "event": "dispatching"})
        if mode == "die_after_marker":
            os._exit(3)
        if mode == "hang_after_marker":
            time.sleep(60)
        if mode == "send_failed":
            say({"id": rid, "ok": False, "stage": "dispatch", "code": "send_failed", "sent": True})
        else:
            say({"id": rid, "ok": True, "connect_ms": 1.0, "probe_ms": 2.0, "send_ms": 3.0,
                 "reconnected": False, "recycle": now.get("recycle", False)})
'''


class Adapter(AppleDeviceAdapter):
    """The real adapter with every external command replaced by a record."""
    def __init__(self, folder, helper_argv):
        super().__init__(folder)
        self.helper_argv = helper_argv
        self.built = True
        self.oneshot = []
        self.oneshot_error = None
        self.ran = []
        self.run_error = None
        self.hold_argv = [sys.executable, "-c", "import time; time.sleep(30)"]
        self.builds = 0
    def resident_command(self, device):
        return [*self.helper_argv, device] if self.built else None
    def hold_command(self, device):
        return self.hold_argv
    def request_native_build(self):
        self.builds += 1
    async def act_oneshot(self, device, command, key):
        self.oneshot.append(command)
        if self.oneshot_error:
            raise self.oneshot_error
    async def run(self, argv, **options):
        self.ran.append(([str(part) for part in argv], options.get("stdin_data")))
        if self.run_error:
            raise self.run_error
        return b""


class ResidentCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        folder = Path(self.temp.name)
        self.plan_path, self.log_path = folder / "plan.json", folder / "helper.log"
        (folder / "helper.py").write_text(HELPER)
        self.plan()
        self.log_path.write_text("")
        self.adapter = Adapter(folder, [sys.executable, str(folder / "helper.py"), str(self.plan_path), str(self.log_path)])
        self.addAsyncCleanup(self.adapter.close)
        environment = patch.dict("os.environ", {})
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("IVE_DEVICE_TRANSPORT", "IVE_DEVICE_TUNNEL_HOLD"):
            os.environ.pop(name, None)

    def plan(self, **values):
        self.plan_path.write_text(json.dumps(values))
    def log(self):
        return [json.loads(line) for line in self.log_path.read_text().splitlines()]
    def requests(self):
        return [entry["request"] for entry in self.log() if "request" in entry]
    def pids(self):
        return [entry["pid"] for entry in self.log() if "started" in entry]
    async def tap(self, generation="lease-1", **options):
        return await self.adapter.act(D, ["tap", "0.25", "0.75"], D, generation=generation, **options)
    async def until(self, condition, seconds=3):
        for _ in range(int(seconds / 0.01)):
            if condition():
                return
            await asyncio.sleep(0.01)
        self.fail("The expected state was not reached.")
    def alive(self, pid):
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False


class ResidentTests(ResidentCase):
    async def test_one_helper_process_serves_consecutive_actions(self):
        first = await self.tap()
        second = await self.adapter.act(D, ["key", "enter"], D, generation="lease-1")
        self.assertEqual((first["transport"], second["transport"]), ("resident", "resident"))
        self.assertEqual((first["connect_ms"], first["probe_ms"], first["send_ms"], first["reconnected"]), (1.0, 2.0, 3.0, False))
        self.assertEqual(len(self.pids()), 1)  # One process, two requests.
        self.assertEqual(self.log()[0]["started"], [D])
        self.assertEqual(self.adapter.oneshot, [])
        self.assertNotIn("fallback", first)

    async def test_requests_carry_exactly_the_validated_values(self):
        await self.tap()
        await self.adapter.act(D, ["swipe", "0.1", "0.2", "0.3", "0.4", "0.5"], D, generation="lease-1")
        await self.adapter.act(D, ["key", "backspace"], D, generation="lease-1")
        await self.adapter.act(D, ["home"], D, generation="lease-1")
        sent = [{k: v for k, v in request.items() if k not in {"id", "keep_ms"}} for request in self.requests()]
        self.assertEqual(sent, [{"op": "tap", "x": 0.25, "y": 0.75},
                                {"op": "swipe", "x1": 0.1, "y1": 0.2, "x2": 0.3, "y2": 0.4, "duration": 0.5},
                                {"op": "key", "usage": 0x2a}, {"op": "home"}])
        self.assertEqual([request["id"] for request in self.requests()], [1, 2, 3, 4])

    async def test_refused_connection_falls_back_to_the_one_shot_path(self):
        self.plan(mode="refuse", code="socket_refused")
        result = await self.tap()
        self.assertEqual(result, {"transport": "oneshot", "fallback": "connect:socket_refused"})
        self.assertEqual(self.adapter.oneshot, [["tap", "0.25", "0.75"]])  # The same action, once.
        self.plan()
        self.assertEqual((await self.tap())["transport"], "resident")  # The helper stayed usable.
        self.assertEqual(len(self.pids()), 1)

    async def test_helper_dying_before_dispatch_falls_back(self):
        self.plan(mode="die")
        result = await self.tap()
        self.assertEqual(result, {"transport": "oneshot", "fallback": "exited:3"})
        self.assertEqual(len(self.adapter.oneshot), 1)
        self.plan()
        self.assertEqual((await self.tap())["transport"], "resident")
        self.assertEqual(len(self.pids()), 2)  # A new helper replaced the dead one.

    async def test_helper_dying_after_dispatch_is_unknown_and_never_retried(self):
        self.plan(mode="die_after_marker")
        with self.assertRaises(DeviceError) as caught:
            await self.tap()
        self.assertEqual((caught.exception.code, caught.exception.sent), ("outcome_unknown", None))
        self.assertEqual(self.adapter.oneshot, [])
        self.assertEqual(len(self.requests()), 1)

    async def test_helper_silent_after_dispatch_is_unknown_and_never_retried(self):
        self.plan(mode="hang_after_marker")
        with patch.object(device_adapter, "RESIDENT_REQUEST_SECONDS", 0.4), self.assertRaises(DeviceError) as caught:
            await self.tap()
        self.assertEqual((caught.exception.code, caught.exception.sent), ("outcome_unknown", None))
        self.assertEqual(self.adapter.oneshot, [])
        await self.until(lambda: not self.alive(self.pids()[0]))  # The silent helper was ended.

    async def test_helper_silent_before_dispatch_falls_back_then_the_lease_stays_one_shot(self):
        self.plan(mode="hang")
        with patch.object(device_adapter, "RESIDENT_REQUEST_SECONDS", 0.4):
            result = await self.tap()
        self.assertEqual(result, {"transport": "oneshot", "fallback": "timeout"})
        self.plan()
        self.assertEqual(await self.tap(), {"transport": "oneshot", "fallback": "resident_paused"})
        self.assertEqual(len(self.pids()), 1)  # Not started again under this lease.
        self.adapter.cancel(D)  # A new lease tries the helper again.
        self.assertEqual((await self.tap("lease-2"))["transport"], "resident")

    async def test_three_fallbacks_in_a_row_pause_the_helper_and_a_success_resets_the_count(self):
        self.plan(mode="refuse")
        await self.tap()
        await self.tap()
        self.plan()
        self.assertEqual((await self.tap())["transport"], "resident")
        self.plan(mode="refuse")
        for _ in range(3):
            self.assertEqual((await self.tap())["fallback"], "connect:socket_refused")
        self.assertEqual((await self.tap())["fallback"], "resident_paused")

    async def test_reported_send_failure_and_unreadable_replies_are_unknown_and_never_retried(self):
        for mode in ("send_failed", "garbage"):
            with self.subTest(mode=mode):
                self.plan(mode=mode)
                with self.assertRaises(DeviceError) as caught:
                    await self.adapter.act(D, ["home"], D, generation="lease-1")
                self.assertEqual(caught.exception.code, "outcome_unknown")
        self.assertEqual(self.adapter.oneshot, [])

    async def test_an_unreadable_reply_before_dispatch_is_not_treated_as_sent(self):
        self.plan(modes={"probe": "garbage"})
        result = await self.adapter.act(D, ["text", "hello"], D, generation="lease-1")
        self.assertEqual(result, {"transport": "oneshot", "fallback": "protocol_error"})
        self.assertEqual(self.adapter.ran, [])  # The clipboard was not touched by the resident path.

    async def test_stop_during_a_request_sends_nothing_on_any_transport(self):
        self.plan(mode="hang")
        pending = asyncio.create_task(self.tap())
        await self.until(lambda: self.requests())
        self.adapter.cancel(D)
        with self.assertRaises(DeviceError) as caught:
            await pending
        self.assertEqual((caught.exception.code, caught.exception.sent), ("outcome_unknown", False))
        self.assertEqual(self.adapter.oneshot, [])  # A stop is never answered with another transport.
        await self.until(lambda: not self.alive(self.pids()[0]))
        self.assertNotIn(D, self.adapter.residents)

    async def test_stop_while_the_helper_starts_sends_nothing(self):
        self.plan(greeting="silent")
        pending = asyncio.create_task(self.tap())
        await self.until(lambda: self.pids())
        self.adapter.cancel(D)
        pending.cancel()
        with self.assertRaises(DeviceError) as caught:
            await pending
        self.assertIs(caught.exception.sent, False)
        self.assertEqual((self.adapter.oneshot, self.requests()), ([], []))
        await self.until(lambda: not self.alive(self.pids()[0]))

    async def test_new_lease_replaces_the_helper(self):
        await self.tap("lease-1")
        await self.tap("lease-2")
        old, new = self.pids()
        await self.until(lambda: not self.alive(old))
        self.assertTrue(self.alive(new))
        self.assertEqual(self.adapter.residents[D].generation, "lease-2")

    async def test_idle_helper_leaves_and_the_next_action_starts_a_new_one(self):
        self.adapter.resident_idle = 0.2
        await self.tap()
        first = self.pids()[0]
        await self.until(lambda: D not in self.adapter.residents and not self.alive(first))
        await self.tap()
        self.assertEqual(len(self.pids()), 2)

    async def test_helper_asking_for_replacement_is_recycled(self):
        self.plan(recycle=True)
        await self.tap()
        self.plan()
        await self.tap()
        first, second = self.pids()
        await self.until(lambda: not self.alive(first))
        self.assertTrue(self.alive(second))

    async def test_missing_helper_uses_the_one_shot_path_and_asks_for_the_build(self):
        self.adapter.built = False
        for _ in range(4):  # Not having the helper is no fault: it is never "paused".
            self.assertEqual(await self.tap(), {"transport": "oneshot", "fallback": "not_built"})
        self.assertEqual(self.adapter.builds, 4)
        self.assertEqual((self.pids(), self.adapter.holds), ([], {}))  # No helper, no tunnel observer.

    async def test_helper_that_cannot_start_or_greets_wrongly_falls_back(self):
        self.adapter.helper_argv = [str(Path(self.temp.name) / "missing-binary")]
        self.assertEqual(await self.tap(), {"transport": "oneshot", "fallback": "spawn_failed"})
        self.adapter.cancel(D)
        self.adapter.helper_argv = [sys.executable, str(Path(self.temp.name) / "helper.py"), str(self.plan_path), str(self.log_path)]
        for greeting in ({"event": "ready", "protocol": 2}, "hello", ["ready"]):
            self.adapter.cancel(D)
            self.plan(greeting=greeting)
            self.assertEqual(await self.tap(), {"transport": "oneshot", "fallback": "not_ready"})
        self.assertEqual(len(self.adapter.oneshot), 4)

    async def test_text_checks_the_keyboard_writes_the_clipboard_once_then_pastes(self):
        result = await self.adapter.act(D, ["text", "grüße; $(whoami)"], D, generation="lease-1")
        self.assertEqual(result["transport"], "resident")
        self.assertEqual([request["op"] for request in self.requests()], ["probe", "paste"])
        (argv, stdin), = self.adapter.ran
        self.assertEqual(argv, ["/usr/bin/xcrun", "devicectl", "device", "pasteboard", "copy", "--device", D, "--timeout", "30", "--quiet"])
        self.assertEqual(stdin, "grüße; $(whoami)".encode())  # On stdin, never on a command line.

    async def test_text_without_a_keyboard_service_leaves_the_clipboard_to_the_one_shot_path(self):
        self.plan(keyboard=False)
        result = await self.adapter.act(D, ["text", "hello"], D, generation="lease-1")
        self.assertEqual(result, {"transport": "oneshot", "fallback": "probe:no_keyboard"})
        self.assertEqual(self.adapter.ran, [])
        self.assertEqual([request["op"] for request in self.requests()], ["probe"])

    async def test_clipboard_failure_is_unknown_and_nothing_is_pasted(self):
        self.adapter.run_error = DeviceError("device_command_failed", "The device operation failed.")
        with self.assertRaises(DeviceError) as caught:
            await self.adapter.act(D, ["text", "hello"], D, generation="lease-1")
        self.assertIsNone(caught.exception.sent)  # The clipboard may have changed.
        self.assertEqual([request["op"] for request in self.requests()], ["probe"])
        self.assertEqual(self.adapter.oneshot, [])

    async def test_steps_before_the_sending_request_share_one_deadline(self):
        self.plan(modes={"probe": "hang"})
        with patch.object(device_adapter, "RESIDENT_ACTION_SECONDS", 0.4):
            result = await self.adapter.act(D, ["text", "hello"], D, generation="lease-1")
        self.assertEqual(result, {"transport": "oneshot", "fallback": "timeout"})
        self.assertEqual(self.adapter.ran, [])  # The clipboard was never written on the resident path.

    async def test_tunnel_down_is_warmed_once_and_asked_again(self):
        self.plan(mode="refuse_once", code="tunnel_down")
        result = await self.tap()
        self.assertEqual(result["transport"], "resident")
        self.assertEqual([argv[2:5] for argv, _ in self.adapter.ran], [["device", "info", "details"]])
        self.assertEqual([request["op"] for request in self.requests()], ["tap", "tap"])
        self.plan(mode="refuse", code="tunnel_down")  # Still down after warming: the one-shot path takes over.
        self.assertEqual(await self.tap(), {"transport": "oneshot", "fallback": "connect:tunnel_down"})
        self.assertEqual(len(self.adapter.ran), 2)

    async def test_environment_and_per_call_switch_force_the_one_shot_path(self):
        await self.tap()
        helper = self.pids()[0]
        observer = self.adapter.holds[D]["procs"][0][0]
        self.assertEqual(await self.tap(transport="oneshot"), {"transport": "oneshot", "fallback": "requested"})
        await self.until(lambda: not self.alive(helper) and observer.returncode is not None)  # The old path, nothing kept.
        with patch.dict("os.environ", {"IVE_DEVICE_TRANSPORT": "oneshot"}):
            self.assertEqual(await self.tap(), {"transport": "oneshot", "fallback": "disabled"})
        self.assertEqual((len(self.pids()), self.adapter.holds), (1, {}))

    async def test_kept_connection_window_follows_the_tunnel_observer(self):
        await self.tap()
        await self.tap()
        self.assertEqual([request["keep_ms"] for request in self.requests()], [8000, 50000])
        self.plan(mode="exit6")  # A kept connection did not answer its check in time.
        self.assertEqual((await self.tap())["fallback"], "exited:6")
        self.plan()
        await self.tap()
        await self.tap()
        self.assertEqual([request["keep_ms"] for request in self.requests()][-2:], [8000, 8000])  # No long window again.
        self.plan(mode="exit6")
        await self.tap()
        self.plan()
        await self.tap()
        self.assertEqual(self.requests()[-1]["keep_ms"], 0)  # Twice: a new connection per request.

    async def test_tunnel_observer_starts_once_is_reused_and_ends_on_stop(self):
        self.assertEqual((await self.tap())["tunnel_hold"], "started")
        self.assertEqual((await self.tap())["tunnel_hold"], "held")
        (observer, _), = self.adapter.holds[D]["procs"]
        self.assertIsNone(observer.returncode)
        with patch.object(device_adapter, "HOLD_RENEW_SECONDS", 0):
            self.assertEqual((await self.tap())["tunnel_hold"], "held")
        self.assertEqual(len(self.adapter.holds[D]["procs"]), 2)  # A newer one overlaps the older one.
        procs = [proc for proc, _ in self.adapter.holds[D]["procs"]]
        self.adapter.cancel(D)
        await self.until(lambda: all(proc.returncode is not None for proc in procs))
        self.assertEqual(self.adapter.holds, {})

    async def test_failing_tunnel_observer_is_given_up_for_the_lease(self):
        self.adapter.hold_argv = [sys.executable, "-c", "import sys; sys.exit(2)"]
        for expected in ("started", "started"):
            self.assertEqual((await self.tap())["tunnel_hold"], expected)
            await self.until(lambda: self.adapter.holds[D]["since"] is None and not self.adapter.background)
        self.assertEqual(self.adapter.holds[D]["failures"], 2)
        self.assertEqual((await self.tap())["tunnel_hold"], "off")
        self.assertEqual((await self.tap())["transport"], "resident")  # Control goes on without it.
        self.assertTrue(all(request["keep_ms"] == 8000 for request in self.requests()))

    async def test_tunnel_observer_can_be_switched_off(self):
        with patch.dict("os.environ", {"IVE_DEVICE_TUNNEL_HOLD": "off"}):
            self.assertEqual((await self.tap())["tunnel_hold"], "off")
        self.assertEqual(self.adapter.holds, {})

    async def test_close_ends_helper_and_observer(self):
        await self.tap()
        helper, (observer, _) = self.pids()[0], self.adapter.holds[D]["procs"][0]
        await self.adapter.close()
        await self.until(lambda: not self.alive(helper) and observer.returncode is not None)
        self.assertEqual((self.adapter.residents, self.adapter.holds, self.adapter.background), ({}, {}, set()))


class HubWithResidentAdapterTests(ResidentCase):
    """The hub driving the real adapter: only discovery and the screenshot are stand-ins."""
    async def asyncSetUp(self):
        await super().asyncSetUp()
        screen = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", 100, 200)
        async def inventory():
            return [dict(id="apple:" + D, provider_device_id=D, name="Test iPhone", model="iPhone", platform="iOS", os_version="27.0.1",
                         kind="physical", connected=True, developer_mode="enabled", pairing="paired", transport="wired")]
        async def observe(device, key):
            return screen, 100, 200
        self.adapter.inventory, self.adapter.observe = inventory, observe
        self.adapter.native_binary = lambda name: None  # No frame tool: the hub keeps the PNG.
        self.hub = DeviceHub(self.temp.name, self.adapter)
        self.addAsyncCleanup(self.hub.close)

    def batch(self, frame, command_id):
        return {"device_id": D, "frame_id": frame["frame_id"], "command_id": command_id, "pause_ms": 0, "actions": [
            {"action": "tap", "arguments": {"x": 0.5, "y": 0.5}}, {"action": "type_text", "arguments": {"text": "hello"}},
            {"action": "key", "arguments": {"key": "enter"}}]}

    async def test_batch_goes_through_one_helper_and_stop_ends_everything(self):
        grant = await self.hub.assign(D, "agent")
        frame = await self.hub.observe(D, "agent")
        self.assertEqual((frame["mime_type"], frame["width"], frame["device_width"]), ("image/png", 100, 100))
        result = await self.hub.act(D, "agent", self.batch(frame, "batch-one"))
        self.assertEqual((result["state"], result["completed"]), ("submitted", 3))
        self.assertEqual([step["transport"] for step in result["actions"]], ["resident"] * 3)
        self.assertEqual([step["tunnel_hold"] for step in result["actions"]], ["started", "held", "held"])
        self.assertEqual(result["actions"][0]["send_ms"], 3.0)
        self.assertEqual([request["op"] for request in self.requests()], ["tap", "probe", "paste", "key"])
        self.assertEqual(len(self.pids()), 1)
        self.assertEqual(self.log()[0]["started"], [D])
        self.assertEqual(self.adapter.residents[D].generation, grant["lease_id"])
        self.assertEqual((result["screen_state"], result["settle"]["captures"]), ("unchanged", 2))  # Resident input: one more look.
        helper, observer = self.pids()[0], self.adapter.holds[D]["procs"][0][0]
        self.hub.revoke(D)
        await self.until(lambda: not self.alive(helper) and observer.returncode is not None)
        with self.assertRaises(DeviceError):
            await self.hub.act(D, "agent", self.batch(result, "batch-two"))
        self.assertEqual(len(self.requests()), 4)  # Nothing reached the helper after Stop.

    async def test_helper_failure_inside_a_batch_falls_back_per_action(self):
        await self.hub.assign(D, "agent")
        frame = await self.hub.observe(D, "agent")
        self.plan(modes={"paste": "refuse"})
        result = await self.hub.act(D, "agent", self.batch(frame, "batch-one"))
        self.assertEqual((result["state"], result["completed"]), ("submitted", 3))
        self.assertEqual([(step["transport"], step.get("fallback")) for step in result["actions"]],
                         [("resident", None), ("oneshot", "connect:socket_refused"), ("resident", None)])
        self.assertEqual(self.adapter.oneshot, [["text", "hello"]])

    async def test_unknown_outcome_from_the_helper_stops_the_batch_without_fallback(self):
        await self.hub.assign(D, "agent")
        frame = await self.hub.observe(D, "agent")
        self.plan(modes={"paste": "die_after_marker"})
        result = await self.hub.act(D, "agent", self.batch(frame, "batch-one"))
        self.assertEqual(result["state"], "outcome_unknown")
        self.assertEqual([step["state"] for step in result["actions"]], ["submitted", "outcome_unknown", "not_run"])
        self.assertEqual(self.adapter.oneshot, [])
        self.assertNotIn("image_base64", result)

    async def test_new_lease_starts_a_new_helper(self):
        await self.hub.assign(D, "agent")
        frame = await self.hub.observe(D, "agent")
        await self.hub.act(D, "agent", self.batch(frame, "batch-one"))
        first = self.pids()[0]
        await self.hub.assign(D, "agent")
        await self.until(lambda: not self.alive(first))
        frame = await self.hub.observe(D, "agent")
        await self.hub.act(D, "agent", self.batch(frame, "batch-two"))
        self.assertEqual(len(self.pids()), 2)


class OneShotTests(unittest.IsolatedAsyncioTestCase):
    async def test_unprepared_mac_is_certainly_not_sent(self):
        with tempfile.TemporaryDirectory() as folder:
            adapter = AppleDeviceAdapter(folder)
            with self.assertRaises(DeviceError) as caught:
                await adapter.act(D, ["home"], D, generation="lease-1")
            self.assertEqual((caught.exception.code, caught.exception.sent), ("setup_required", False))
            await adapter.close()

    async def test_commands_can_receive_input_on_stdin(self):
        with tempfile.TemporaryDirectory() as folder:
            adapter = AppleDeviceAdapter(folder)
            out = await adapter.run([sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read().upper())"],
                                    key="stdin-check", stdin_data="grüße".encode())
            self.assertEqual(out.decode(), "GRÜSSE")
            await adapter.close()


def big_png(width, height, shade):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    row = b"\0" + bytes([shade, 90, 200]) * width
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * height, 1)) + chunk(b"IEND", b""))


class NativeSourceTests(unittest.IsolatedAsyncioTestCase):
    def test_manifest_matches_the_bundled_sources(self):
        manifest = json.loads((NATIVE / "manifest.json").read_text())
        self.assertEqual(manifest["protocol"], device_adapter.RESIDENT_PROTOCOL)
        self.assertEqual(sorted(manifest["files"]), ["Makefile", "ive_frame.m", "ive_hid_resident.m"])
        for name, digest in manifest["files"].items():
            self.assertEqual(hashlib.sha256((NATIVE / name).read_bytes()).hexdigest(), digest, name)

    def test_pinned_sources_are_untouched_and_the_app_bundles_the_native_folder(self):
        for name, digest in json.loads((PINNED / "manifest.json").read_text())["files"].items():
            self.assertEqual(hashlib.sha256((PINNED / name).read_bytes()).hexdigest(), digest, name)
        self.assertIn('"packaging/device-control/ive-native"', (project_root() / "packaging/ive-backend.spec").read_text())

    def test_helper_and_adapter_agree_on_keys_and_limits(self):
        source = (NATIVE / "ive_hid_resident.m").read_text()
        self.assertIn("IVE_PROTOCOL = %d," % device_adapter.RESIDENT_PROTOCOL, source)
        self.assertIn("IVE_KEEP_DEFAULT_MS = %d," % device_adapter.KEEP_DEFAULT_MS, source)
        self.assertLess(device_adapter.KEEP_HELD_MS, 120000)  # IVE_KEEP_MAX_MS
        self.assertEqual(device_adapter.KEY_USAGES, {"enter": 0x28, "escape": 0x29, "backspace": 0x2a, "tab": 0x2b})
        self.assertGreater(device_adapter.RESIDENT_REQUEST_SECONDS, 12)  # IVE_REQUEST_TIMEOUT_S

    def prepared(self, folder):
        """An adapter whose runtime is a private copy of the pinned sources with a pretend helper."""
        adapter = AppleDeviceAdapter(folder)
        runtime = Path(folder) / "runtime"
        for name in json.loads((PINNED / "manifest.json").read_text())["files"]:
            (runtime / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(PINNED / name, runtime / name)
        (runtime / "build").mkdir()
        (runtime / "build/ipb-helper").write_text("#!/bin/sh\n")
        (runtime / "build/ipb-helper").chmod(0o700)
        adapter.runtime = lambda: runtime
        adapter.ran = []
        async def run(argv, **options):
            argv = [str(part) for part in argv]
            adapter.ran.append(argv)
            if argv[0] == "/usr/bin/make":
                (runtime / argv[-1]).write_text("#!/bin/sh\n")
                (runtime / argv[-1]).chmod(0o700)
                return b""
            if argv[-1] == "--selftest":
                return adapter.selftest
            if "ive-frame-" in argv[0]:
                Path(argv[2]).write_bytes(b"\xff\xd8jpeg")
                return b'{"width":4,"height":8,"out_width":4,"out_height":8,"pixel_sha256":"' + b"0" * 64 + b'","signature":"00"}'
            adapter.environment = options.get("env")
            return b""
        adapter.run = run
        adapter.selftest = b'{"selftest":"ok","protocol":1}'
        return adapter, runtime

    async def test_tools_are_built_in_the_background_and_trusted_only_after_their_self_check(self):
        with tempfile.TemporaryDirectory() as folder:
            adapter, runtime = self.prepared(folder)
            tag = adapter.native_tag()
            self.assertEqual(len(tag), 12)
            self.assertIsNone(adapter.native_binary("ive-frame"))
            self.assertIsNone(await adapter.encode_frame(tiny_png()))  # Not built: full PNG, and the build is requested.
            await adapter.native_task
            self.assertEqual([argv[:4] + argv[-1:] for argv in adapter.ran if argv[0] == "/usr/bin/make"],
                             [["/usr/bin/make", "-f", "ive-native/Makefile", f"IVE_TAG={tag}", f"build/{name}-{tag}"]
                              for name in ("ive-frame", "ive-hid-resident")])
            self.assertEqual(adapter.native_binary("ive-frame"), runtime / f"build/ive-frame-{tag}")
            self.assertEqual(adapter.resident_command(D), [runtime / f"build/ive-hid-resident-{tag}", "serve", D])
            self.assertEqual(sorted(path.name for path in (runtime / "ive-native").iterdir()), ["Makefile", "ive_frame.m", "ive_hid_resident.m"])
            adapter.ran.clear()
            adapter.native_attempted.clear()
            adapter.request_native_build()
            await adapter.native_task
            self.assertEqual(adapter.ran, [])  # Already built and checked: nothing runs again.
            await adapter.close()

    async def test_a_failed_self_check_leaves_the_one_shot_path_in_place(self):
        with tempfile.TemporaryDirectory() as folder:
            adapter, runtime = self.prepared(folder)
            adapter.selftest = b'{"selftest":"failed","protocol":1}'
            adapter.request_native_build()
            await adapter.native_task
            self.assertIsNone(adapter.resident_command(D))
            self.assertIsNotNone(adapter.native_binary("ive-frame"))
            adapter.ran.clear()
            adapter.request_native_build()  # Once per app start: no build loop.
            self.assertEqual(adapter.ran, [])
            # Input goes through the pinned wrapper exactly as before.
            self.assertEqual(await adapter.act(D, ["tap", "0.5", "0.5"], D, generation="lease-1"),
                             {"transport": "oneshot", "fallback": "not_built"})
            self.assertEqual(adapter.ran, [["/bin/zsh", "-f", str(runtime / "bin/ipb"), "-s", D, "tap", "0.5", "0.5"]])
            self.assertEqual(adapter.environment, {"IPB_HELPER": str(runtime / "build/ipb-helper")})
            await adapter.close()

    async def test_changed_sources_are_never_built(self):
        for target in ("native", "pinned"):
            with self.subTest(changed=target), tempfile.TemporaryDirectory() as folder:
                adapter, runtime = self.prepared(folder)
                if target == "native":
                    adapter.native_source = Path(folder) / "ive-native"
                    shutil.copytree(NATIVE, adapter.native_source)
                    with (adapter.native_source / "ive_hid_resident.m").open("a") as handle:
                        handle.write("// changed\n")
                else:
                    with (runtime / "Sources/action_sender.m").open("a") as handle:
                        handle.write("// changed\n")
                adapter.request_native_build()
                await adapter.native_task
                self.assertEqual(adapter.ran, [])
                self.assertIsNone(adapter.resident_command(D))
                await adapter.close()


TOOLCHAIN = platform.system() == "Darwin" and shutil.which("clang") is not None


@unittest.skipUnless(TOOLCHAIN, "needs clang on macOS")
class FrameToolTests(unittest.IsolatedAsyncioTestCase):
    """Compiles the real frame tool (public frameworks only) and runs it on generated images."""
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.tool = Path(cls.folder.name) / "ive-frame"
        built = subprocess.run(["clang", "-fobjc-arc", "-O2", "-Wall", "-Wextra", "-Werror", "-o", str(cls.tool), str(NATIVE / "ive_frame.m"),
                                "-framework", "Foundation", "-framework", "ImageIO", "-framework", "CoreGraphics"],
                               capture_output=True, text=True, timeout=120)
        if built.returncode:
            raise AssertionError("ive_frame.m does not compile cleanly:\n" + built.stderr)
    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.adapter = AppleDeviceAdapter(self.temp.name)
        self.adapter.native_binary = lambda name: self.tool if name == "ive-frame" else None
        self.addAsyncCleanup(self.adapter.close)

    async def test_downscales_to_jpeg_and_reports_device_pixels(self):
        frame = await self.adapter.encode_frame(big_png(600, 2600, 40))
        self.assertEqual((frame["device_width"], frame["device_height"]), (600, 2600))
        self.assertEqual((frame["width"], frame["height"], frame["mime_type"]), (295, 1280, "image/jpeg"))
        self.assertEqual(frame["image"][:3], b"\xff\xd8\xff")
        self.assertLess(len(frame["image"]), len(big_png(600, 2600, 40)) * 10)
        self.assertEqual(len(frame["signature"]), 2048)
        self.assertEqual(len(frame["pixel_sha256"]), 64)

    async def test_small_screens_are_not_enlarged(self):
        frame = await self.adapter.encode_frame(big_png(300, 650, 40))
        self.assertEqual((frame["width"], frame["height"]), (300, 650))

    async def test_pixel_digest_ignores_file_bytes_and_sees_pixel_changes(self):
        def recompressed(level):
            def chunk(kind, data):
                return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
            rows = (b"\0" + bytes([40, 90, 200]) * 300) * 650
            return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 300, 650, 8, 2, 0, 0, 0))
                    + chunk(b"IDAT", zlib.compress(rows, level)) + chunk(b"IEND", b""))
        one, two = recompressed(1), recompressed(9)
        self.assertNotEqual(one, two)  # Different files, same pixels.
        first = await self.adapter.encode_frame(one, write=False)
        second = await self.adapter.encode_frame(two, write=False)
        other = await self.adapter.encode_frame(big_png(300, 650, 41), write=False)
        self.assertEqual(first["pixel_sha256"], second["pixel_sha256"])
        self.assertNotEqual(first["pixel_sha256"], other["pixel_sha256"])
        self.assertIsNone(first["image"])
        self.assertEqual((first["width"], first["height"]), (300, 650))
        self.assertEqual(first["signature"], second["signature"])

    async def test_unreadable_input_falls_back(self):
        self.assertIsNone(await self.adapter.encode_frame(b"not an image"))
        self.assertEqual(list(Path(self.temp.name, "device-hub").glob("encode-*")), [])  # No screenshot left on disk.


@unittest.skipUnless(TOOLCHAIN and os.environ.get("IVE_TEST_NATIVE_BUILD") == "1",
                     "set IVE_TEST_NATIVE_BUILD=1 to compile and link the resident helper (needs Xcode 27)")
class NativeBuildTests(unittest.IsolatedAsyncioTestCase):
    """The real build, exactly as the app runs it. Host-side only: no device is contacted."""
    async def test_prepared_runtime_builds_both_tools_and_the_helper_answers_without_a_device(self):
        with tempfile.TemporaryDirectory() as folder:
            adapter = AppleDeviceAdapter(folder)
            runtime = Path(folder) / "runtime"
            adapter.runtime = lambda: runtime
            for name in json.loads((PINNED / "manifest.json").read_text())["files"]:
                (runtime / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(PINNED / name, runtime / name)
            cache = {"CLANG_MODULE_CACHE_PATH": str(runtime / "cache"), "SWIFT_MODULECACHE_PATH": str(runtime / "cache")}
            await adapter.run(["/usr/bin/make", "check-reports", "build/ipb-helper"], cwd=runtime, timeout=300, key="setup", env=cache)
            adapter.request_native_build()
            await adapter.native_task
            self.assertIsNotNone(adapter.native_binary("ive-frame"))
            argv = adapter.resident_command(str(uuid.uuid4()))  # A random id: there is no such device.
            self.assertIsNotNone(argv)
            session = ResidentSession(argv, {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/")}, "lease", 30, lambda ended: None)
            await session.start()
            with self.assertRaises(device_adapter.ResidentUnavailable) as caught:  # Rejected before any connection is opened.
                await session.request({"op": "tap", "x": 2, "y": 0.5})
            self.assertEqual(caught.exception.reason, "request:bad_request")
            await session.close()
            self.assertEqual(session.proc.returncode, 0)
            frame = await adapter.encode_frame(big_png(600, 2600, 40))
            self.assertEqual((frame["width"], frame["height"]), (295, 1280))
            await adapter.close()


if __name__ == "__main__":
    unittest.main()
