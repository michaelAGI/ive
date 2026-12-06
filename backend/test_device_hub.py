import asyncio
import base64
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from unittest.mock import AsyncMock, MagicMock
from types import SimpleNamespace
from device_adapter import DeviceError, AppleDeviceAdapter, png_size
from device_hub import DeviceHub, action_command
from device_hub_routes import register, HUB
from device_tools import build_tools

D = "11111111-1111-1111-1111-111111111111"
E = "22222222-2222-2222-2222-222222222222"
PNG = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", 100, 200)


class FakeAdapter:
    def __init__(self):
        self.devices = [dict(id="apple:" + D, provider_device_id=D, name="Test iPhone", model="iPhone", platform="iOS",
            os_version="27.0.1", kind="physical", connected=True, developer_mode="enabled", pairing="paired", transport="wired")]
        self.commands = []
        self.cancelled = []
        self.size = (100, 200)
        self.failure = None
        self.delay = None
        self.checks = dict(supported_mac=True, xcode_ready=True, helper_ready=True)
        self.inventory_calls = 0
        self.capture_calls = 0
        self.transports = []
        self.images = []      # Screenshots to return in order; the last one repeats. Empty: PNG.
        self.before_act = None  # Called with the number of inputs sent so far.
        self.carried = None   # What the adapter reports about the transport of one input.
    async def inventory(self):
        self.inventory_calls += 1
        return self.devices
    async def prerequisites(self): return dict(self.checks)
    async def observe(self, device, key):
        self.capture_calls += 1
        image = self.images.pop(0) if len(self.images) > 1 else self.images[0] if self.images else PNG
        return image, *self.size
    async def act(self, device, command, key, *, transport="auto", generation=None):
        if self.before_act: self.before_act(len(self.commands))
        self.commands.append((device, command))
        self.transports.append((transport, generation))
        if self.delay: await self.delay.wait()
        if self.failure: raise self.failure
        return self.carried
    async def prepare(self):
        if self.delay: await self.delay.wait()
        return dict(state="ready", message="Prepared")
    async def pair(self, device): return dict(state="needs_user", message="Trust the Mac")
    def cancel(self, key): self.cancelled.append(key)
    async def close(self): pass


class HubTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.adapter = FakeAdapter()
        self.now = 1000
        self.hub = DeviceHub(self.temp.name, self.adapter, lambda: self.now)
        self.addAsyncCleanup(self.hub.close)
    async def ready(self, session="agent"):
        await self.hub.assign(D, session)
        return await self.hub.observe(D, session)
    def command(self, frame, **extra):
        return dict(action="tap", arguments={"x": .2, "y": .3}, command_id="command-one", frame_id=frame["frame_id"], **extra)
    async def test_pairing_alone_never_grants_agent_access(self):
        with self.assertRaises(DeviceError): await self.hub.observe(D, "agent")
        self.assertEqual((await self.hub.status("agent"))["devices"], [])
    async def test_other_agent_cannot_observe_or_replace_assignment(self):
        await self.ready()
        with self.assertRaises(DeviceError): await self.hub.observe(D, "other")
        with self.assertRaises(DeviceError): await self.hub.assign(D, "other")
    async def test_real_frame_required_and_consumed_by_input(self):
        frame = await self.ready()
        value = await self.hub.act(D, "agent", self.command(frame))
        self.assertEqual(value["state"], "submitted")
        with self.assertRaises(DeviceError):
            await self.hub.act(D, "agent", {**self.command(frame), "command_id": "command-two"})
        self.assertEqual(len(self.adapter.commands), 1)
    async def test_preview_does_not_break_agents_inflight_observation(self):
        frame = await self.ready()
        preview = await self.hub.observe(D)
        self.assertNotEqual(frame["frame_id"], preview["frame_id"])
        await self.hub.act(D, "agent", self.command(frame))
        self.assertEqual(len(self.adapter.commands), 1)
    async def test_old_and_rotated_frames_never_send_touch(self):
        frame = await self.ready()
        self.now += 46
        with self.assertRaises(DeviceError): await self.hub.act(D, "agent", self.command(frame))
        frame = await self.hub.observe(D, "agent")
        self.now += 3  # Older than the orientation proof: the tap needs its own check.
        self.adapter.size = (200, 100)
        with self.assertRaises(DeviceError): await self.hub.act(D, "agent", self.command(frame))
        self.assertFalse(self.adapter.commands)
    async def test_retransmitted_command_is_not_sent_twice(self):
        frame = await self.ready()
        first = await self.hub.act(D, "agent", self.command(frame))
        second = await self.hub.act(D, "agent", self.command(frame))
        self.assertEqual(first['state'], second['state'])
        self.assertEqual(first['command_id'], second['command_id'])
        self.assertTrue(second['replayed'])
        self.assertNotIn('frame_id', second)  # Never offer an old frame as fresh.
        self.assertEqual(len(self.adapter.commands), 1)
        with self.assertRaises(DeviceError):
            await self.hub.act(D, "agent", {**self.command(frame), "arguments": {"x": .8, "y": .3}})
    async def test_uncertain_failure_is_durable_and_not_replayed_after_restart(self):
        frame = await self.ready()
        self.adapter.failure = DeviceError("outcome_unknown", "Timed out")
        result = await self.hub.act(D, "agent", self.command(frame))
        self.assertEqual(result["state"], "outcome_unknown")
        other = DeviceHub(self.temp.name, self.adapter, lambda: self.now)
        await other.assign(D, "agent")
        replay = await other.act(D, "agent", self.command(frame))
        self.assertEqual(replay['state'], result['state'])
        self.assertEqual(replay['code'], result['code'])
        self.assertTrue(replay['replayed'])
        self.assertEqual(len(self.adapter.commands), 1)
        self.assertEqual(self.hub.journal.stat().st_mode & 0o777, 0o600)
    async def test_unreadable_history_cannot_silently_replay_input(self):
        self.hub.root.mkdir(parents=True)
        self.hub.journal.write_text('{broken')
        other = DeviceHub(self.temp.name, self.adapter, lambda: self.now)
        await other.assign(D, 'agent')
        frame = await other.observe(D, 'agent')
        with self.assertRaises(DeviceError) as caught:
            await other.act(D, 'agent', self.command(frame))
        self.assertEqual(caught.exception.code, 'history_unavailable')
        self.assertFalse(self.adapter.commands)
    async def test_stop_cancels_input_and_requires_fresh_assignment(self):
        frame = await self.ready()
        self.adapter.delay = asyncio.Event()
        pending = asyncio.create_task(self.hub.act(D, "agent", self.command(frame)))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.hub.revoke(D)
        self.adapter.delay.set()
        try:
            result = await pending
            self.assertEqual(result["state"], "outcome_unknown")
        except DeviceError as exc:
            self.assertEqual(exc.code, "control_stopped")
        with self.assertRaises(DeviceError): await self.hub.observe(D, "agent")
        self.assertIn(D, self.adapter.cancelled)
    async def test_disappeared_device_revokes_access(self):
        await self.ready()
        self.adapter.devices = []
        self.now += 3  # Connection inventory has a two-second bound.
        with self.assertRaises(DeviceError): await self.hub.observe(D, "agent")
        self.assertNotIn(D, self.hub.assignments)
    async def test_status_revokes_missing_devices_and_never_marks_old_ios_ready(self):
        await self.ready()
        self.adapter.devices[0]['os_version'] = '26.0'
        self.assertFalse((await self.hub.status(refresh=True))['devices'][0]['control_available'])
        self.adapter.devices = []
        await self.hub.status(refresh=True)
        self.assertFalse(self.hub.assignments)
    async def test_lease_expiring_during_capture_never_sends_input(self):
        frame = await self.ready()
        self.now += 3
        async def delayed_observation(*args):
            self.now += 3601
            return PNG, 100, 200
        self.adapter.observe = delayed_observation
        with self.assertRaises(DeviceError): await self.hub.act(D, 'agent', self.command(frame))
        self.assertFalse(self.adapter.commands)
    async def test_expired_assignment_cannot_control(self):
        frame = await self.ready()
        self.now += 3601
        with self.assertRaises(DeviceError): await self.hub.act(D, "agent", self.command(frame))
        self.assertFalse(self.adapter.commands)
    async def test_setup_is_user_granted_and_bound_to_one_device(self):
        with self.assertRaises(DeviceError): await self.hub.setup_action("agent", "prepare")
        self.hub.setup_grant("agent", D)
        with self.assertRaises(DeviceError): await self.hub.setup_action("other", "prepare")
        with self.assertRaises(DeviceError): await self.hub.setup_action("agent", "pair", E)
    async def test_setup_checks_screen_then_honors_user_control_choice(self):
        for control in (False, True):
            self.hub.setup_grant("agent", D, control)
            await self.hub.setup_action("agent", "verify", D)
            await self.hub.setup_task
            self.assertEqual(self.hub.setup["state"], "ready")
            self.assertEqual(D in self.hub.assignments, control)
    async def test_setup_stop_does_not_resume_or_regrant(self):
        self.adapter.delay = asyncio.Event()
        self.hub.setup_grant("agent", D, True)
        await self.hub.setup_action("agent", "prepare")
        await asyncio.sleep(0)
        self.hub.stop_setup()
        self.adapter.delay.set()
        await self.hub.setup_task
        self.assertIsNone(self.hub.setup)
        self.assertFalse(self.hub.assignments)
    async def test_preparing_mac_is_not_final_setup_success(self):
        self.hub.setup_grant('agent', D, True)
        await self.hub.setup_action('agent', 'prepare')
        await self.hub.setup_task
        self.assertEqual(self.hub.setup['state'], 'step_complete')
        self.assertFalse(self.hub.assignments)
    async def test_releasing_control_cannot_reuse_completed_setup_grant(self):
        self.hub.setup_grant('agent', D, True)
        await self.hub.setup_action('agent', 'verify', D)
        await self.hub.setup_task
        self.hub.revoke(D)
        with self.assertRaises(DeviceError): await self.hub.setup_action('agent', 'verify', D)
    async def test_setup_does_not_guess_between_two_connected_phones(self):
        self.adapter.devices.append({**self.adapter.devices[0], "provider_device_id": E})
        self.hub.setup_grant("agent")
        with self.assertRaises(DeviceError): await self.hub.setup_action("agent", "pair")
        with self.assertRaises(DeviceError): await self.hub.setup_action("agent", "pair", D)
    async def test_slow_preparation_cannot_dispatch_expired_frame(self):
        frame = await self.ready()
        self.now += 3
        async def delayed_observation(*args):
            self.now += 46
            return PNG, 100, 200
        self.adapter.observe = delayed_observation
        with self.assertRaises(DeviceError) as caught:
            await self.hub.act(D, 'agent', self.command(frame))
        self.assertEqual(caught.exception.code, 'fresh_frame_required')
        self.assertFalse(self.adapter.commands)

    async def test_actions_return_the_next_usable_frame_without_extra_observe_calls(self):
        frame = await self.ready()
        first = await self.hub.act(D, 'agent', self.command(frame, settle='once'))
        self.assertIn('image_base64', first)
        self.assertNotEqual(first['frame_id'], frame['frame_id'])
        second = await self.hub.act(D, 'agent', {**self.command(first, settle='once'), 'command_id': 'command-two'})
        self.assertNotEqual(first['frame_id'], second['frame_id'])
        self.assertEqual(len(self.adapter.commands), 2)
        self.assertEqual(self.adapter.inventory_calls, 1)
        # Initial + one result per tap. The frame just read vouches for orientation (frozen clock).
        self.assertEqual(self.adapter.capture_calls, 3)
        self.assertEqual(second['captures'], {'before': 0, 'after': 1})
        self.assertFalse(second['screen_changed'])  # The fixture image is unchanged.
        self.assertEqual(second['screen_state'], 'unchanged')
        self.assertGreaterEqual(second['timings_ms']['total_ms'], 0)

    async def test_a_frame_older_than_two_seconds_gets_its_own_orientation_check(self):
        frame = await self.ready()
        self.now += 3
        result = await self.hub.act(D, 'agent', self.command(frame, settle='once'))
        self.assertEqual(result['captures'], {'before': 1, 'after': 1})
        self.assertEqual(self.adapter.capture_calls, 3)  # Initial, orientation, result: as in 1.0.43.
        self.assertIn('orientation_ms', result['timings_ms'])

    async def test_failed_post_action_capture_never_resubmits_input(self):
        frame = await self.ready()
        self.now += 3  # Capture 2 is the orientation check, capture 3 the result.
        original = self.adapter.observe
        async def observe(*args):
            if self.adapter.capture_calls == 2:
                raise DeviceError('device_command_failed', 'Screenshot unavailable')
            return await original(*args)
        self.adapter.observe = observe
        result = await self.hub.act(D, 'agent', self.command(frame))
        self.assertEqual(result['state'], 'submitted')
        self.assertIn('observation_error', result)
        self.assertNotIn('frame_id', result)
        self.assertNotIn(D, self.hub.frames)
        self.assertIsNone(self.hub.inventory_cache)
        replay = await self.hub.act(D, 'agent', self.command(frame))
        self.assertTrue(replay['replayed'])
        self.assertEqual(len(self.adapter.commands), 1)

    async def test_stop_during_post_action_capture_discards_image(self):
        frame = await self.ready()
        self.now += 3
        original = self.adapter.observe
        async def observe(*args):
            if self.adapter.capture_calls == 2:
                self.hub.revoke(D)
            return await original(*args)
        self.adapter.observe = observe
        result = await self.hub.act(D, 'agent', self.command(frame))
        self.assertEqual(result['state'], 'outcome_unknown')
        self.assertNotIn('image_base64', result)
        self.assertFalse(self.hub.frames)
        self.assertEqual(len(self.adapter.commands), 1)

    async def test_opt_out_consumes_frame_and_requires_an_explicit_observation(self):
        frame = await self.ready()
        self.now += 3
        result = await self.hub.act(D, 'agent', self.command(frame, observe_after=False))
        self.assertNotIn('frame_id', result)
        self.assertNotIn(D, self.hub.frames)
        self.assertEqual(self.adapter.capture_calls, 2)  # Initial and orientation; none after the input.

    async def test_capture_error_invalidates_discovery_before_any_later_input(self):
        await self.ready()
        self.adapter.observe = AsyncMock(side_effect=DeviceError('device_command_failed', 'Disconnected'))
        with self.assertRaises(DeviceError):
            await self.hub.observe(D, 'agent')
        self.adapter.devices = []
        with self.assertRaises(DeviceError):
            await self.hub.observe(D, 'agent')
        self.assertNotIn(D, self.hub.assignments)
        self.assertEqual(self.adapter.inventory_calls, 2)

    async def test_inventory_cache_is_bounded_and_does_not_cache_leases(self):
        await self.ready()
        rows = await self.hub.inventory()
        rows[0]['developer_mode'] = 'disabled'
        self.assertEqual((await self.hub.find(D))['developer_mode'], 'enabled')
        self.assertEqual(self.adapter.inventory_calls, 1)
        self.now += 3
        await self.hub.inventory()
        self.assertEqual(self.adapter.inventory_calls, 2)
        self.hub.revoke(D)
        with self.assertRaises(DeviceError):
            await self.hub.observe(D, 'agent')

    async def test_waiting_for_setup_does_not_cancel_or_repeat_the_job(self):
        self.adapter.delay = asyncio.Event()
        self.hub.setup_grant('agent', D)
        await self.hub.setup_action('agent', 'prepare')
        job = self.hub.setup_task
        waiting = await self.hub.setup_action('agent', 'check', wait_seconds=.001)
        self.assertEqual(waiting['setup']['state'], 'running')
        self.assertFalse(job.cancelled())
        self.adapter.delay.set()
        completed = await self.hub.setup_action('agent', 'check', wait_seconds=20)
        self.assertEqual(completed['setup']['state'], 'step_complete')
        self.assertIs(job, self.hub.setup_task)

    async def test_invalid_waits_cannot_start_setup(self):
        self.hub.setup_grant('agent', D)
        for wait in (-1, 21, True, '20', float('nan')):
            with self.subTest(wait=wait), self.assertRaises(DeviceError):
                await self.hub.setup_action('agent', 'check', wait_seconds=wait)
        self.assertIsNone(self.hub.setup_task)


def png(tag, size=(100, 200)):
    """A screenshot whose bytes differ by `tag`."""
    return b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", *size) + bytes([tag])


class FrameAdapter(FakeAdapter):
    """Fake with the frame tool: pixel digest, coarse signature and a half-size JPEG."""
    def __init__(self):
        super().__init__()
        self.encodes = []
        self.encode_ok = True
    async def encode_frame(self, image, *, write=True, **_):
        self.encodes.append(write)
        if not self.encode_ok:
            return None
        width, height = png_size(image)
        return {"image": b"JPEG" + image[-1:] if write else None, "mime_type": "image/jpeg",
                "width": width // 2 if write else width, "height": height // 2 if write else height,
                "device_width": width, "device_height": height,
                "pixel_sha256": hashlib.sha256(image).hexdigest(), "signature": image[-1:] * 2048}


class HubCase(unittest.IsolatedAsyncioTestCase):
    adapter_type = FakeAdapter
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.adapter = self.adapter_type()
        self.now = 1000
        self.hub = DeviceHub(self.temp.name, self.adapter, lambda: self.now)
        self.addAsyncCleanup(self.hub.close)
    async def ready(self):
        await self.hub.assign(D, "agent")
        return await self.hub.observe(D, "agent")
    def batch(self, frame, actions=None, **extra):
        actions = actions or [("tap", {"x": .2, "y": .3}), ("type_text", {"text": "hello"}), ("key", {"key": "enter"})]
        return {"actions": [{"action": name, "arguments": args} for name, args in actions], "command_id": "batch-one",
                "frame_id": frame["frame_id"], "pause_ms": 0, "settle": "once", **extra}


class BatchTests(HubCase):
    async def test_batch_runs_in_order_and_returns_one_screenshot(self):
        frame = await self.ready()
        result = await self.hub.act(D, "agent", self.batch(frame))
        self.assertEqual([command for _, command in self.adapter.commands],
                         [["tap", "0.2", "0.3"], ["text", "hello"], ["key", "enter"]])
        self.assertEqual((result["state"], result["requested"], result["completed"]), ("submitted", 3, 3))
        self.assertEqual([(step["index"], step["action"], step["state"]) for step in result["actions"]],
                         [(0, "tap", "submitted"), (1, "type_text", "submitted"), (2, "key", "submitted")])
        self.assertIn("image_base64", result)
        self.assertNotEqual(result["frame_id"], frame["frame_id"])
        self.assertEqual(self.adapter.capture_calls, 2)  # The first observation and ONE result for three inputs.
        self.assertEqual(self.adapter.inventory_calls, 1)
        # The next call acts on the returned frame; the consumed one is gone.
        with self.assertRaises(DeviceError):
            await self.hub.act(D, "agent", {**self.batch(frame), "command_id": "batch-two"})
        again = await self.hub.act(D, "agent", {**self.batch(result), "command_id": "batch-three"})
        self.assertEqual(again["completed"], 3)

    async def test_typed_text_is_never_written_to_the_journal(self):
        frame = await self.ready()
        await self.hub.act(D, "agent", self.batch(frame, [("type_text", {"text": "secret-pin-4711"})]))
        self.assertNotIn("secret-pin-4711", self.hub.journal.read_text())

    async def test_cap_and_shape_are_rejected_before_anything_runs(self):
        frame = await self.ready()
        tap = ("tap", {"x": .5, "y": .5})
        bad = [self.batch(frame, [tap] * 9), {**self.batch(frame), "actions": []}, {**self.batch(frame), "actions": "tap"},
               {**self.batch(frame), "action": "tap", "arguments": {"x": .5, "y": .5}},
               {**self.batch(frame), "actions": [{"action": "tap", "arguments": {"x": .5, "y": .5}, "command": "ls"}]},
               self.batch(frame, [tap, tap, ("shell", {"command": "whoami"})]),
               self.batch(frame, [tap, ("tap", {"x": 1.5, "y": .5})]),
               self.batch(frame, pause_ms=2001), self.batch(frame, pause_ms=-1), self.batch(frame, pause_ms=True),
               self.batch(frame, settle="soon"), self.batch(frame, settle_timeout_ms=8001),
               self.batch(frame, image_detail="huge"), self.batch(frame, transport="usb")]
        for body in bad:
            with self.subTest(body=body), self.assertRaises(DeviceError) as caught:
                await self.hub.act(D, "agent", body)
            self.assertEqual(caught.exception.code, "invalid_action")
        self.assertFalse(self.adapter.commands)
        self.assertEqual((await self.hub.act(D, "agent", self.batch(frame, [tap] * 8)))["completed"], 8)  # The frame was kept.

    async def test_batch_stops_at_the_first_uncertain_action_and_is_not_replayed(self):
        frame = await self.ready()
        def fail_second(sent):
            self.adapter.failure = DeviceError("outcome_unknown", "Timed out") if sent == 1 else None
        self.adapter.before_act = fail_second
        result = await self.hub.act(D, "agent", self.batch(frame))
        self.assertEqual((result["state"], result["completed"], result["code"]), ("outcome_unknown", 1, "outcome_unknown"))
        self.assertEqual([step["state"] for step in result["actions"]], ["submitted", "outcome_unknown", "not_run"])
        self.assertIn("Action 2 of 3", result["message"])
        self.assertNotIn("image_base64", result)  # Unknown outcome: the agent observes deliberately.
        self.assertEqual(len(self.adapter.commands), 2)
        self.adapter.before_act = self.adapter.failure = None
        replay = await self.hub.act(D, "agent", self.batch(frame))
        self.assertTrue(replay["replayed"])
        self.assertEqual([step["state"] for step in replay["actions"]], ["submitted", "outcome_unknown", "not_run"])
        self.assertEqual(len(self.adapter.commands), 2)
        with self.assertRaises(DeviceError) as caught:  # Same id, other actions.
            await self.hub.act(D, "agent", self.batch(frame, [("home", {})]))
        self.assertEqual(caught.exception.code, "command_id_reused")

    async def test_an_action_that_was_certainly_not_sent_ends_the_batch_as_partial(self):
        frame = await self.ready()
        def refuse_second(sent):
            self.adapter.failure = DeviceError("setup_required", "Prepare first", sent=False) if sent == 1 else None
        self.adapter.before_act = refuse_second
        result = await self.hub.act(D, "agent", self.batch(frame))
        self.assertEqual((result["state"], result["completed"], result["requested"]), ("partial", 1, 3))
        self.assertEqual([step["state"] for step in result["actions"]], ["submitted", "not_sent", "not_run"])
        self.assertEqual(result["stopped"]["index"], 1)
        self.assertIn("image_base64", result)  # The screen after the one action that ran.
        self.assertIn("Do not send the submitted actions again", result["next_step"])
        # On disk the state stays one that 1.0.43 can read.
        stored = json.loads(self.hub.journal.read_text())["agent:%s:batch-one" % D]
        self.assertEqual(stored["state"], "submitted")
        self.assertIsInstance(stored["digest"], str)

    async def test_permission_is_asked_again_before_every_further_action(self):
        frame = await self.ready()
        asked = []
        async def authorize():
            asked.append(len(self.adapter.commands))
            if len(asked) == 2:
                raise DeviceError("control_denied", "A controlling agent session is required.", 403)
        result = await self.hub.act(D, "agent", self.batch(frame), authorize)
        self.assertEqual(asked, [1, 2])  # Before the second and the third action; the route covers the first.
        self.assertEqual((result["state"], result["completed"]), ("partial", 2))
        self.assertEqual(result["stopped"]["code"], "control_denied")
        self.assertEqual(len(self.adapter.commands), 2)

    async def test_a_permission_check_that_breaks_counts_as_denied(self):
        frame = await self.ready()
        async def authorize():
            raise RuntimeError("database closed")
        result = await self.hub.act(D, "agent", self.batch(frame), authorize)
        self.assertEqual((result["state"], result["completed"], result["stopped"]["code"]), ("partial", 1, "control_denied"))

    async def test_stop_between_actions_sends_nothing_further(self):
        frame = await self.ready()
        async def authorize():
            self.hub.revoke(D)
        result = await self.hub.act(D, "agent", self.batch(frame), authorize)
        self.assertEqual(len(self.adapter.commands), 1)
        self.assertEqual([step["state"] for step in result["actions"]], ["submitted", "not_run", "not_run"])
        self.assertEqual(result["state"], "outcome_unknown")
        self.assertNotIn("image_base64", result)
        self.assertIn(D, self.adapter.cancelled)

    async def test_lease_expiring_between_actions_sends_nothing_further(self):
        frame = await self.ready()
        self.adapter.before_act = lambda sent: setattr(self, "now", self.now + 3601)
        result = await self.hub.act(D, "agent", self.batch(frame))
        self.assertEqual(len(self.adapter.commands), 1)
        self.assertEqual(result["actions"][1]["state"], "not_run")
        self.assertNotIn("image_base64", result)

    async def test_frame_expiring_inside_a_batch_stops_it(self):
        frame = await self.ready()
        self.adapter.before_act = lambda sent: setattr(self, "now", self.now + 46)
        result = await self.hub.act(D, "agent", self.batch(frame, [("home", {}), ("home", {})]))
        self.assertEqual((result["state"], result["completed"], result["stopped"]["code"]), ("partial", 1, "fresh_frame_required"))
        self.assertEqual(len(self.adapter.commands), 1)

    async def test_a_call_that_runs_out_of_time_returns_what_ran(self):
        frame = await self.ready()
        with patch("device_hub.ACT_BUDGET_SECONDS", 0):
            result = await self.hub.act(D, "agent", self.batch(frame))
        self.assertEqual((result["state"], result["completed"], result["stopped"]["code"]), ("partial", 1, "batch_budget"))
        self.assertEqual(len(self.adapter.commands), 1)
        self.assertIn("frame_id", result)

    async def test_orientation_proof_is_renewed_inside_a_long_batch(self):
        frame = await self.ready()
        self.adapter.before_act = lambda sent: setattr(self, "now", self.now + 1.5)  # Each input takes 1.5 s.
        taps = [("tap", {"x": .1, "y": .1})] * 4
        result = await self.hub.act(D, "agent", self.batch(frame, taps))
        self.assertEqual(result["completed"], 4)
        # Tap 1 and 2 ride on the frame just read; by tap 3 it is 3 s old, so a new check is taken, which covers tap 4.
        self.assertEqual(result["captures"], {"before": 1, "after": 1})
        self.assertEqual(self.adapter.capture_calls, 3)

    async def test_rotation_inside_a_batch_stops_before_the_next_touch(self):
        frame = await self.ready()
        def rotate(sent):
            self.now += 3
            self.adapter.size = (200, 100)
        self.adapter.before_act = rotate
        result = await self.hub.act(D, "agent", self.batch(frame, [("tap", {"x": .1, "y": .1}), ("tap", {"x": .9, "y": .9})]))
        self.assertEqual(len(self.adapter.commands), 1)
        self.assertEqual((result["state"], result["stopped"]["code"]), ("partial", "orientation_changed"))

    async def test_keys_and_text_never_take_an_orientation_screenshot(self):
        frame = await self.ready()
        self.now += 30
        result = await self.hub.act(D, "agent", self.batch(frame, [("type_text", {"text": "a"}), ("key", {"key": "enter"}), ("home", {})]))
        self.assertEqual(result["captures"], {"before": 0, "after": 1})

    async def test_default_pause_separates_batched_actions_only(self):
        frame = await self.ready()
        body = self.batch(frame)
        del body["pause_ms"]
        with patch("device_hub.asyncio.sleep", new=AsyncMock()) as sleep:
            result = await self.hub.act(D, "agent", body)
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [0.4, 0.4])  # Between three actions.
        self.assertEqual(result["timings_ms"]["pause_ms"], 800)
        with patch("device_hub.asyncio.sleep", new=AsyncMock()) as sleep:
            await self.hub.act(D, "agent", dict(action="home", arguments={}, command_id="single-one", frame_id=result["frame_id"]))
        sleep.assert_not_awaited()  # A single action never waits.

    async def test_single_action_keeps_its_1_0_43_identity_and_old_records_replay(self):
        frame = await self.ready()
        body = dict(action="tap", arguments={"x": .2, "y": .3}, command_id="command-one", frame_id=frame["frame_id"])
        await self.hub.act(D, "agent", body)
        stored = json.loads(self.hub.journal.read_text())["agent:%s:command-one" % D]
        self.assertEqual(stored["digest"], hashlib.sha256(json.dumps(["tap", "0.2", "0.3"]).encode()).hexdigest())
        # A record written by 1.0.43 has four keys only.
        old = {"command_id": "command-old", "digest": stored["digest"], "state": "submitted", "message": "Input submitted."}
        self.hub.journal.write_text(json.dumps({"agent:%s:command-old" % D: old}))
        other = DeviceHub(self.temp.name, self.adapter, lambda: self.now)
        await other.assign(D, "agent")
        replay = await other.act(D, "agent", {**body, "command_id": "command-old"})
        self.assertEqual((replay["state"], replay["replayed"]), ("submitted", True))
        self.assertEqual(len(self.adapter.commands), 1)
        # A one-item list is a different request from the same single action.
        with self.assertRaises(DeviceError) as caught:
            await other.act(D, "agent", {"actions": [{"action": "tap", "arguments": {"x": .2, "y": .3}}],
                                         "command_id": "command-old", "frame_id": "x" * 32})
        self.assertEqual(caught.exception.code, "command_id_reused")

    async def test_restart_during_a_batch_leaves_the_running_action_unknown(self):
        self.hub.root.mkdir(parents=True)
        digest = hashlib.sha256(json.dumps({"actions": [["home"], ["home"], ["home"]]}).encode()).hexdigest()
        self.hub.journal.write_text(json.dumps({"agent:%s:batch-one" % D: {
            "command_id": "batch-one", "digest": digest, "state": "running", "requested": 3, "completed": 1,
            "actions": [{"index": 0, "action": "home", "state": "submitted"}, {"index": 1, "action": "home", "state": "running"},
                        {"index": 2, "action": "home", "state": "not_run"}]}}))
        other = DeviceHub(self.temp.name, self.adapter, lambda: self.now)
        await other.assign(D, "agent")
        replay = await other.act(D, "agent", {"actions": [{"action": "home", "arguments": {}}] * 3,
                                              "command_id": "batch-one", "frame_id": "x" * 32})
        self.assertEqual(replay["state"], "outcome_unknown")
        self.assertEqual([step["state"] for step in replay["actions"]], ["submitted", "outcome_unknown", "not_run"])
        self.assertFalse(self.adapter.commands)

    async def test_transport_facts_and_timings_are_reported_per_action(self):
        frame = await self.ready()
        self.now += 3
        self.adapter.carried = {"transport": "resident", "tunnel_hold": "held", "connect_ms": 1.5, "probe_ms": 2.5,
                                "send_ms": 3.5, "reconnected": False, "private": "dropped"}
        result = await self.hub.act(D, "agent", self.batch(frame, [("tap", {"x": .1, "y": .1}), ("home", {})], transport="auto"))
        step = result["actions"][0]
        self.assertEqual((step["transport"], step["tunnel_hold"], step["send_ms"]), ("resident", "held", 3.5))
        self.assertNotIn("private", step)
        self.assertIn("input_ms", step)
        for name in ("discovery_ms", "orientation_ms", "input_ms", "capture_ms", "total_ms"):
            self.assertIn(name, result["timings_ms"])
        self.assertEqual(self.adapter.transports[0], ("auto", self.hub.assignments[D]["lease_id"]))
        again = await self.hub.act(D, "agent", {**self.batch(result, [("home", {})], transport="oneshot"), "command_id": "batch-two"})
        self.assertEqual(self.adapter.transports[-1][0], "oneshot")
        self.assertIn("timings_ms", await self.hub.observe(D, "agent"))
        self.assertEqual(again["completed"], 1)

    async def test_a_new_lease_ends_work_started_under_the_old_one(self):
        first = await self.hub.assign(D, "agent")
        self.assertEqual(self.adapter.cancelled, [])
        second = await self.hub.assign(D, "agent")
        self.assertNotEqual(first["lease_id"], second["lease_id"])
        self.assertEqual(self.adapter.cancelled, [D])

    async def test_owner_preview_reuses_a_recent_screenshot_and_never_queues_behind_the_agent(self):
        frame = await self.ready()
        preview = await self.hub.observe(D)
        self.assertTrue(preview["cached"])
        self.assertEqual(preview["image_base64"], frame["image_base64"])
        self.assertNotEqual(preview["frame_id"], frame["frame_id"])
        self.assertEqual(self.adapter.capture_calls, 1)
        self.now += 4  # Older than the reuse window: the preview takes its own screenshot.
        self.assertNotIn("cached", await self.hub.observe(D))
        self.assertEqual(self.adapter.capture_calls, 2)
        self.now += 4
        self.adapter.delay = asyncio.Event()
        pending = asyncio.create_task(self.hub.act(D, "agent", self.batch(frame, [("home", {})])))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertTrue((await asyncio.wait_for(self.hub.observe(D), 1))["cached"])  # The agent holds the device.
        self.adapter.delay.set()
        self.assertEqual((await pending)["completed"], 1)
        other = await self.hub.assign(D, "agent")  # A new lease never shows the old lease's screen.
        self.assertNotIn("cached", await self.hub.observe(D))
        self.assertTrue(other["lease_id"])


class BatchWithFrameToolTests(BatchTests):
    """The same rules hold when screenshots are downscaled and compared by pixels."""
    adapter_type = FrameAdapter


class ReadinessTests(HubCase):
    adapter_type = FrameAdapter
    async def act(self, after, **extra):
        """One home press on screen 0, followed by the screenshots `after`."""
        self.adapter.images = [png(0)]
        self.adapter.carried = {"transport": extra.pop("carried_by", "resident")}
        frame = await self.ready()
        self.adapter.images = [png(tag) for tag in after]
        body = self.batch(frame, [("home", {})], **extra)
        return await self.hub.act(D, "agent", body)

    async def test_auto_takes_one_screenshot_when_the_screen_changed(self):
        result = await self.act([100], settle="auto")
        self.assertEqual((result["screen_state"], result["screen_changed"], result["settle"]["captures"]), ("changed", True, 1))

    async def test_auto_looks_once_more_when_nothing_changed_yet(self):
        result = await self.act([0, 100], settle="auto")
        self.assertEqual((result["screen_state"], result["settle"]["captures"]), ("changed", 2))
        self.assertEqual(result["captures"], {"before": 0, "after": 2})
        self.assertEqual(base64.b64decode(result["image_base64"]), b"JPEG" + bytes([100]))  # The latest screenshot.

    async def test_auto_reports_unchanged_after_two_equal_screenshots(self):
        result = await self.act([0], settle="auto")
        self.assertEqual((result["screen_state"], result["screen_changed"], result["settle"]["captures"]), ("unchanged", False, 2))

    async def test_auto_after_a_one_shot_input_takes_one_screenshot_as_before(self):
        result = await self.act([0, 100], settle="auto", carried_by="oneshot")
        self.assertEqual((result["screen_state"], result["settle"]), ("unchanged", {"mode": "auto", "captures": 1, "waited_ms": result["settle"]["waited_ms"]}))
        self.assertEqual(self.adapter.capture_calls, 2)  # The first observation and one result.

    async def test_once_never_takes_a_second_screenshot(self):
        result = await self.act([0], settle="once")
        self.assertEqual((result["screen_state"], result["settle"]["captures"]), ("unchanged", 1))

    async def test_stable_waits_until_two_screenshots_match(self):
        result = await self.act([100, 200, 200], settle="stable")
        self.assertEqual((result["screen_state"], result["settle"]["captures"]), ("stable", 3))
        self.assertEqual(base64.b64decode(result["image_base64"]), b"JPEG" + bytes([200]))

    async def test_stable_ignores_a_blinking_cursor_but_not_a_real_change(self):
        result = await self.act([100, 105], settle="stable")  # 5 luminance steps: at rest.
        self.assertEqual((result["screen_state"], result["settle"]["captures"]), ("stable", 2))

    async def test_stable_is_bounded_and_reports_timed_out(self):
        self.adapter.images = []
        result = await self.act(list(range(20, 250, 20)), settle="stable", settle_timeout_ms=8000)
        self.assertEqual((result["screen_state"], result["settle"]["captures"]), ("timed_out", 6))  # Hard cap on screenshots.
        self.assertIn("image_base64", result)

    async def test_stable_stops_at_the_callers_bound(self):
        result = await self.act([20, 60, 100, 140], settle="stable", settle_timeout_ms=0)
        self.assertEqual((result["screen_state"], result["settle"]["captures"]), ("timed_out", 2))

    async def test_stable_reports_unchanged_when_nothing_ever_moved(self):
        result = await self.act([0], settle="stable", settle_timeout_ms=0)
        self.assertEqual((result["screen_state"], result["settle"]["captures"]), ("unchanged", 2))

    async def test_a_failed_recheck_keeps_the_screenshot_already_taken(self):
        self.adapter.images = [png(0)]
        frame = await self.ready()
        original = self.adapter.observe
        async def observe(*args):
            if self.adapter.capture_calls == 2:
                raise DeviceError("device_command_failed", "Screenshot unavailable")
            return await original(*args)
        self.adapter.observe = observe
        self.adapter.carried = {"transport": "resident"}
        result = await self.hub.act(D, "agent", self.batch(frame, [("home", {})], settle="auto"))
        self.assertEqual((result["state"], result["screen_state"], result["settle"]["error"]), ("submitted", "unchanged", "device_command_failed"))
        self.assertIn("frame_id", result)
        self.assertIsNone(self.hub.inventory_cache)

    async def test_without_the_frame_tool_changes_are_judged_by_the_file(self):
        self.adapter.encode_ok = False
        result = await self.act([100], settle="auto")
        self.assertEqual((result["screen_state"], result["mime_type"]), ("changed", "image/png"))
        self.assertEqual((await self.act([0], settle="once", command_id="batch-two"))["screen_state"], "unchanged")


class FrameTests(HubCase):
    adapter_type = FrameAdapter
    async def test_standard_frames_are_smaller_and_coordinates_stay_fractions(self):
        frame = await self.ready()
        self.assertEqual((frame["mime_type"], frame["width"], frame["height"]), ("image/jpeg", 50, 100))
        self.assertEqual((frame["device_width"], frame["device_height"], frame["image_scale"]), (100, 200, 0.5))
        self.assertEqual(base64.b64decode(frame["image_base64"])[:4], b"JPEG")
        self.now += 3  # The orientation check compares device pixels, not the smaller image.
        result = await self.hub.act(D, "agent", self.batch(frame, [("tap", {"x": .25, "y": .75})]))
        self.assertEqual(result["completed"], 1)
        self.assertEqual(self.adapter.commands[0][1], ["tap", "0.25", "0.75"])  # Sent as given: no pixel arithmetic.
        self.assertEqual((result["width"], result["device_width"]), (50, 100))

    async def test_full_detail_returns_the_original_png(self):
        await self.hub.assign(D, "agent")
        frame = await self.hub.observe(D, "agent", "full")
        self.assertEqual((frame["mime_type"], frame["width"], frame["height"], frame["image_scale"]), ("image/png", 100, 200, 1.0))
        self.assertEqual(base64.b64decode(frame["image_base64"]), PNG)
        result = await self.hub.act(D, "agent", self.batch(frame, [("home", {})], image_detail="full"))
        self.assertEqual(result["mime_type"], "image/png")
        with self.assertRaises(DeviceError):
            await self.hub.observe(D, "agent", "huge")

    async def test_environment_switch_keeps_full_frames(self):
        with patch.dict("os.environ", {"IVE_DEVICE_FRAMES": "full"}):
            frame = await self.ready()
            self.assertEqual(frame["mime_type"], "image/png")
            result = await self.hub.act(D, "agent", self.batch(frame, [("home", {})]))
            self.assertEqual((result["mime_type"], result["screen_state"]), ("image/png", "unchanged"))
        self.assertEqual(self.adapter.encodes, [])  # The frame tool is not run at all.

    async def test_frame_tool_failure_or_size_mismatch_falls_back_to_the_png(self):
        self.adapter.encode_ok = False
        frame = await self.ready()
        self.assertEqual((frame["mime_type"], frame["width"]), ("image/png", 100))
        self.adapter.encode_ok = True
        async def wrong_size(image, **_):
            return {"image": b"JPEG", "mime_type": "image/jpeg", "width": 10, "height": 20, "device_width": 300,
                    "device_height": 600, "pixel_sha256": "0" * 64, "signature": b"\0" * 2048}
        self.adapter.encode_frame = wrong_size
        frame = await self.hub.observe(D, "agent")
        self.assertEqual((frame["mime_type"], frame["width"], frame["device_width"]), ("image/png", 100, 100))


class AdapterCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_prerequisites_are_shared_cached_and_invalidatable(self):
        with tempfile.TemporaryDirectory() as folder:
            now = [100]
            adapter = AppleDeviceAdapter(folder, clock=lambda: now[0])
            adapter._prerequisites = AsyncMock(return_value={'helper_ready': False})
            await asyncio.gather(adapter.prerequisites(), adapter.prerequisites())
            await adapter.prerequisites()
            self.assertEqual(adapter._prerequisites.await_count, 1)
            adapter.invalidate_prerequisites()
            adapter._prerequisites.return_value = {'helper_ready': True}
            now[0] = 101
            self.assertTrue((await adapter.prerequisites())['helper_ready'])
            now[0] = 132
            await adapter.prerequisites()
            self.assertEqual(adapter._prerequisites.await_count, 3)


class ValidationTests(unittest.TestCase):
    def test_mcp_timeout_covers_input_plus_following_capture(self):
        import worker_mcp_server as worker
        import mcp_server as commander
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{}'
        for module in (worker, commander):
            for path, timeout in [('/device-hub/act', 90), ('/device-hub/observe', 60), ('/sessions', 30)]:
                with self.subTest(module=module.__name__, path=path), patch('urllib.request.urlopen', return_value=response) as request:
                    module.api_call('POST', path, {})
                    self.assertEqual(request.call_args.kwargs['timeout'], timeout)

    def test_bad_coordinates_commands_and_text_rejected_before_execution(self):
        for action, args in [("tap", {"x": True, "y": 0}), ("tap", {"x": float("nan"), "y": 0}),
            ("tap", {"x": 1.1, "y": 0}), ("tap", {"x": ";rm -rf", "y": 0}), ("shell", {"command": "whoami"}),
            ("type_text", {"text": "x\x00y"}), ("key", {"key": "power"})]:
            with self.subTest(action=action, args=args), self.assertRaises(DeviceError): action_command(action, args)
        self.assertEqual(action_command("type_text", {"text": "hello; $(whoami)"}), ["text", "hello; $(whoami)"])
    def test_image_must_be_png_with_sane_dimensions(self):
        self.assertEqual(png_size(PNG), (100, 200))
        for data in [b"broken", PNG[:16] + struct.pack(">II", 999999, 20)]:
            with self.assertRaises(DeviceError): png_size(data)
    def test_mcp_emits_image_and_frame_metadata_together(self):
        tools = build_tools(lambda *args: {"image_base64": "aW1hZ2U=", "frame_id": "frame-123"})
        for tool in ('device_observe', 'device_act'):
            result = tools[tool]["handler"]({"device_id": D})
            self.assertEqual([x["type"] for x in result["_mcp_content"]], ["text", "image"])
            self.assertIn('frame-123', result["_mcp_content"][0]["text"])
    def test_mcp_labels_the_image_with_its_real_type(self):
        for given, expected in [("image/jpeg", "image/jpeg"), ("image/png", "image/png"), (None, "image/png"), ("text/html", "image/png")]:
            tools = build_tools(lambda *args: {"image_base64": "aW1hZ2U=", "frame_id": "frame-123", "mime_type": given})
            image = tools["device_act"]["handler"]({"device_id": D})["_mcp_content"][1]
            self.assertEqual((image["mimeType"], image["data"]), (expected, "aW1hZ2U="))
    def test_tool_contract_offers_batches_within_the_hub_cap(self):
        import device_hub
        import device_tools
        self.assertEqual(device_tools.MAX_ACTIONS, device_hub.MAX_ACTIONS)
        tools = build_tools(lambda *args: {})
        schema = tools["device_act"]["inputSchema"]
        self.assertEqual(schema["required"], ["device_id", "frame_id", "command_id"])
        self.assertFalse(schema["additionalProperties"])
        actions = schema["properties"]["actions"]
        self.assertEqual((actions["minItems"], actions["maxItems"]), (1, device_hub.MAX_ACTIONS))
        self.assertEqual(actions["items"]["required"], ["action", "arguments"])
        self.assertFalse(actions["items"]["additionalProperties"])
        self.assertEqual(actions["items"]["properties"]["action"]["enum"], ["tap", "swipe", "type_text", "home", "key"])
        self.assertEqual(schema["properties"]["pause_ms"]["maximum"], device_hub.PAUSE_MAX_MS)
        self.assertEqual(schema["properties"]["pause_ms"]["default"], device_hub.PAUSE_DEFAULT_MS)
        self.assertEqual(schema["properties"]["settle_timeout_ms"]["maximum"], device_hub.SETTLE_MAX_MS)
        self.assertEqual(schema["properties"]["settle_timeout_ms"]["default"], device_hub.SETTLE_DEFAULT_MS)
        self.assertEqual(schema["properties"]["settle"]["enum"], ["auto", "stable", "once"])
        self.assertEqual(schema["properties"]["transport"]["enum"], ["auto", "oneshot"])
        self.assertEqual(tools["device_observe"]["inputSchema"]["properties"]["image_detail"]["enum"], ["standard", "full"])
        for phrase in ("up to 8 inputs", "ONE fresh screenshot", "state=partial", "never resend the completed ones",
                       "do not call device_observe again", "do not prove task success"):
            self.assertIn(phrase, tools["device_act"]["description"])
        self.assertIn("read the screenshot that call returns", tools["device_observe"]["description"])
        self.assertNotIn("faster", (tools["device_act"]["description"] + tools["device_observe"]["description"]).lower())
    def test_mcp_preserves_errors_as_errors(self):
        tools = build_tools(lambda *args: {"error": "Not assigned", "status": 403})
        self.assertTrue(tools["device_act"]["handler"]({})["_mcp_error"])
    def test_worker_roles_and_commander_publish_the_same_device_contract(self):
        import worker_mcp_server as worker
        import mcp_server as commander
        worker_tools, sources = worker.compose_tool_registry('worker')
        for name in build_tools(lambda *args: {}):
            self.assertEqual(worker_tools[name]['inputSchema'], commander.TOOLS[name]['inputSchema'])
            self.assertEqual(sources[name], 'device-hub')
        for role in ('brainstormer', 'planner', 'architect', 'secure'):
            self.assertNotIn('device_act', worker.compose_tool_registry(role)[0])
    def test_real_mcp_dispatchers_preserve_image_content_and_error_status(self):
        import worker_mcp_server as worker
        import mcp_server as commander
        for payload, error in [({'frame_id': 'fresh', 'image_base64': 'aW1hZ2U='}, False), ({'error': 'Stopped'}, True)]:
            registry = build_tools(lambda *args: dict(payload))
            for module, dispatch in ((worker, worker.handle_request), (commander, commander.handle_jsonrpc)):
                with patch.object(module, 'TOOLS', registry):
                    result = dispatch({'id': 1, 'method': 'tools/call', 'params': {'name': 'device_observe', 'arguments': {'device_id': D}}})['result']
                self.assertEqual(result['isError'], error)
                self.assertEqual([item['type'] for item in result['content']], ['text'] if error else ['text', 'image'])
    def test_device_mutations_are_not_classified_as_read_only(self):
        from tool_semantics import classify_tool_call
        for name, operation in [('device_list', 'read'), ('device_observe', 'read'), ('device_act', 'execute'), ('device_setup', 'execute')]:
            self.assertEqual(classify_tool_call('mcp__worker-board__' + name, {}).operation, operation)


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.row = dict(id="agent", cli_type="claude", permission_mode="bypassPermissions")
        async def get_session(sid): return dict(self.row) if sid == "agent" else None
        @web.middleware
        async def auth(request, handler):
            if request.headers.get("Test-Owner") == "yes": request["auth"] = {"owner": True}
            return await handler(request)
        app = web.Application(middlewares=[auth])
        register(app, data_dir=self.temp.name, get_session=get_session, local_owner=lambda req, ctx: ctx.get("owner"))
        self.hub = app[HUB]
        self.hub.adapter = FakeAdapter()
        # Exercise the registered HTTP handlers without opening a local socket.
        # This also runs in environments that disallow binding test servers.
        async def post(path, json=None, headers=None):
            request = make_mocked_request("POST", path, headers=headers or {}, app=app)
            request._match_info = await app.router.resolve(request)
            request.json = AsyncMock(return_value=json)
            if (headers or {}).get("Test-Owner") == "yes": request["auth"] = {"owner": True}
            response = await request.match_info.handler(request)
            async def body():
                import json as codec
                return codec.loads(response.body)
            return SimpleNamespace(status=response.status, json=body)
        self.client = SimpleNamespace(post=post)
        self.addAsyncCleanup(self.hub.close)
        self.owner = {"Test-Owner": "yes"}
        self.agent = {"Test-Owner": "yes", "X-IVE-Session-Id": "agent", "X-IVE-Session-Type": "worker", "X-IVE-Session-Proof": "valid"}
    async def test_remote_and_agent_cannot_grant_themselves_access(self):
        for headers in [{}, self.agent]:
            r = await self.client.post('/api/device-hub/assign', json={"device_id": D, "session_id": "agent"}, headers=headers)
            self.assertEqual(r.status, 403)
        self.assertFalse(self.hub.assignments)
    async def test_legacy_or_forged_proof_cannot_observe(self):
        await self.hub.assign(D, "agent")
        for proof_state in ["legacy", "mismatch"]:
            with patch('device_hub_routes.session_proofs.check', return_value=proof_state):
                r = await self.client.post('/api/device-hub/observe', json={"device_id": D}, headers=self.agent)
                self.assertEqual(r.status, 403)
    async def test_real_route_owner_assign_agent_observe_then_stop(self):
        r = await self.client.post('/api/device-hub/assign', json={"device_id": D, "session_id": "agent"}, headers=self.owner)
        self.assertEqual(r.status, 200)
        with patch('device_hub_routes.session_proofs.check', return_value="ok"):
            r = await self.client.post('/api/device-hub/observe', json={"device_id": D}, headers=self.agent)
            self.assertEqual(r.status, 200)
            self.assertIn("frame_id", await r.json())
        await self.client.post('/api/device-hub/unassign', json={"device_id": D}, headers=self.owner)
        self.assertFalse(self.hub.assignments)
    async def test_plan_mode_set_during_a_batch_stops_before_the_next_action(self):
        await self.client.post('/api/device-hub/assign', json={"device_id": D, "session_id": "agent"}, headers=self.owner)
        self.hub.adapter.before_act = lambda sent: self.row.update(permission_mode="plan")  # Changed while action 1 runs.
        home = {"action": "home", "arguments": {}}
        with patch('device_hub_routes.session_proofs.check', return_value="ok"):
            frame = await (await self.client.post('/api/device-hub/observe', json={"device_id": D}, headers=self.agent)).json()
            r = await self.client.post('/api/device-hub/act', headers=self.agent, json={
                "device_id": D, "frame_id": frame["frame_id"], "command_id": "batch-one", "pause_ms": 0, "actions": [home, home, home]})
        result = await r.json()
        self.assertEqual((r.status, result["state"], result["completed"]), (200, "partial", 1))
        self.assertEqual(result["stopped"]["code"], "control_denied")
        self.assertEqual(len(self.hub.adapter.commands), 1)
    async def test_archived_session_or_withdrawn_proof_during_a_batch_stops_it(self):
        home = {"action": "home", "arguments": {}}
        for number, change in enumerate(("archive", "proof")):
            self.row.pop("archived", None)
            await self.client.post('/api/device-hub/assign', json={"device_id": D, "session_id": "agent"}, headers=self.owner)
            with patch('device_hub_routes.session_proofs.check', return_value="ok") as check:
                def changed(sent, change=change, check=check):
                    if change == "archive": self.row["archived"] = True
                    else: check.return_value = "mismatch"
                self.hub.adapter.before_act = changed
                frame = await (await self.client.post('/api/device-hub/observe', json={"device_id": D}, headers=self.agent)).json()
                sent = len(self.hub.adapter.commands)
                r = await self.client.post('/api/device-hub/act', headers=self.agent, json={
                    "device_id": D, "frame_id": frame["frame_id"], "command_id": f"batch-run-{number}", "pause_ms": 0, "actions": [home, home]})
            result = await r.json()
            self.assertEqual((result.get("state"), result.get("completed"), len(self.hub.adapter.commands) - sent), ("partial", 1, 1), (change, result))
    async def test_route_passes_the_requested_image_detail(self):
        await self.client.post('/api/device-hub/assign', json={"device_id": D, "session_id": "agent"}, headers=self.owner)
        with patch('device_hub_routes.session_proofs.check', return_value="ok"):
            r = await self.client.post('/api/device-hub/observe', json={"device_id": D, "image_detail": "full"}, headers=self.agent)
            self.assertEqual((r.status, (await r.json())["mime_type"]), (200, "image/png"))
            r = await self.client.post('/api/device-hub/observe', json={"device_id": D, "image_detail": "huge"}, headers=self.agent)
            self.assertEqual(r.status, 400)
    async def test_changing_to_plan_mode_blocks_device_input(self):
        frame = await self.hub.assign(D, "agent")
        self.row["permission_mode"] = "plan"
        with patch('device_hub_routes.session_proofs.check', return_value="ok"):
            r = await self.client.post('/api/device-hub/act', json={"device_id": D}, headers=self.agent)
            self.assertEqual(r.status, 403)
        self.assertFalse(self.hub.adapter.commands)


if __name__ == '__main__': unittest.main()
