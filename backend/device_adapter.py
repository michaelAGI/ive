"""Bounded Mac → physical iPhone adapter. No downloads or global installation.

The optional HID helper is built once from the pinned, bundled ipb sources.
It runs only on the tested macOS/Xcode/iOS 27 family; IVE itself still runs on
older Macs. All paths and command names are owned here, never supplied by MCP.

Input has two transports. The one-shot path starts the pinned wrapper per
action, as every release so far did. The resident path keeps one IVE helper
process and its verified HID connection per device and control lease; it is
used when that helper is built and answers, and the one-shot path takes over
whenever the helper cannot accept a request before anything was sent.

While the resident path is in use, one bounded `devicectl` observer per
device keeps the CoreDevice tunnel leased (the pinned wrapper does the same
for its long sessions), because the tunnel otherwise lapses about ten seconds
after the last devicectl call and takes every kept connection with it.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import signal
import struct
import tempfile
import time
import zlib

from device_hub_discovery import normalize_inventory, DiscoveryError
from resource_path import project_root


RESIDENT_PROTOCOL = 1
RESIDENT_IDLE_SECONDS = 60
RESIDENT_REQUEST_SECONDS = 16  # Above the helper's own 12 s watchdog (15 s for swipes).
RESIDENT_ACTION_SECONDS = 20   # Steps before the sending request of one action share this: the one-shot bound.
RESIDENT_FAULT_LIMIT = 3       # Consecutive fallbacks after which a lease stays on the one-shot path.
KEEP_DEFAULT_MS = 8000         # A verified connection is reused this long: below the tunnel lease of about 10 s.
KEEP_HELD_MS = 50000           # ... and this long while the tunnel has been held since its last verified use.
HOLD_SECONDS = 60              # Each tunnel observer ends by itself after this long, whatever happens to IVE.
HOLD_RENEW_SECONDS = 30        # While control stays active, a newer observer overlaps one older than this.
HOLD_EARLY_SECONDS = 5         # An observer that fails this quickly cannot hold the tunnel here.
FRAME_MAX_EDGE = 1280
FRAME_QUALITY = 80
KEY_USAGES = {"enter": 0x28, "escape": 0x29, "backspace": 0x2a, "tab": 0x2b}
UNCONFIRMED = "The operation stopped before its result was confirmed. Observe the screen before another action."


class DeviceError(Exception):
    """`sent` is False only when it is certain that no input reached the iPhone."""
    def __init__(self, code, message, status=409, sent=None):
        super().__init__(message)
        self.code, self.status, self.sent = code, status, sent


class ResidentUnavailable(Exception):
    """The resident helper could not take a request and nothing was dispatched."""
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def png_size(data):
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise DeviceError("invalid_frame", "The iPhone did not return a valid screenshot.")
    w, h = struct.unpack(">II", data[16:24])
    if not (1 <= w <= 10000 and 1 <= h <= 10000) or len(data) > 12 * 1024 * 1024:
        raise DeviceError("invalid_frame", "The iPhone screenshot has an unsupported size.")
    return w, h


def tiny_png():
    """A valid 4×8 image for checking a freshly built frame tool."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\0" + bytes([30 * y, 90, 200]) * 4 for y in range(8))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 8, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class ResidentSession:
    """One resident helper process: line-delimited JSON, one request at a time.

    The helper writes a `dispatching` line before its first HID report. Without
    that line a failed request sent nothing and may use another transport;
    with it the outcome is the helper's reply or unknown, never a retry.
    """
    def __init__(self, argv, env, generation, idle_seconds, on_idle):
        self.argv, self.env, self.generation = argv, env, generation
        self.idle_seconds, self.on_idle = idle_seconds, on_idle
        self.proc = None
        self.lock = asyncio.Lock()
        self.next_id = 0
        self.stopped = False  # Stop or reassignment: no other transport may take over.
        self.retire = False   # The helper asked to be replaced after its request budget.
        self.idle_handle = None
        self.verified_at = None  # time.monotonic() of the last request the iPhone answered

    @property
    def alive(self):
        return self.proc is not None and self.proc.returncode is None and not self.stopped

    async def start(self):
        try:
            self.proc = await asyncio.create_subprocess_exec(*map(str, self.argv), env=self.env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            raise ResidentUnavailable("spawn_failed") from exc
        try:
            ready = json.loads(await asyncio.wait_for(self.proc.stdout.readline(), 5))
            if not isinstance(ready, dict) or ready.get("event") != "ready" or ready.get("protocol") != RESIDENT_PROTOCOL:
                raise ValueError("unexpected greeting")
        except (asyncio.TimeoutError, ValueError) as exc:
            self.kill()
            await self.reaped()
            raise ResidentUnavailable("not_ready") from exc
        except asyncio.CancelledError:
            self.kill()
            await self.reaped()
            raise DeviceError("outcome_unknown", UNCONFIRMED, sent=False)
        self.rest()

    async def reaped(self):
        try:
            await asyncio.wait_for(self.proc.wait(), 2)
        except asyncio.TimeoutError:
            pass

    def kill(self):
        if self.idle_handle:
            self.idle_handle.cancel()
            self.idle_handle = None
        if self.proc and self.proc.returncode is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def stop(self):
        self.stopped = True
        self.kill()

    def rest(self):
        """Start the idle countdown; the helper also exits by itself when unused."""
        if self.idle_handle:
            self.idle_handle.cancel()
        self.idle_handle = asyncio.get_running_loop().call_later(self.idle_seconds, self.idle)

    def idle(self):
        self.idle_handle = None
        if not self.lock.locked():
            self.on_idle(self)  # The owner forgets this session and closes it.

    async def close(self):
        """Let the helper finish flushing and leave; kill it if it does not."""
        if self.idle_handle:
            self.idle_handle.cancel()
            self.idle_handle = None
        if not self.proc or self.proc.returncode is not None:
            return
        try:
            self.proc.stdin.close()
            await asyncio.wait_for(self.proc.wait(), 3)
        except (asyncio.TimeoutError, OSError):
            self.kill()

    async def marker_after_kill(self, request_id):
        """After the kill, read what the helper still wrote: was this request dispatched?"""
        try:
            rest = await asyncio.wait_for(self.proc.stdout.read(), 3)
        except (asyncio.TimeoutError, OSError):
            return True  # Cannot tell: treat as dispatched.
        for line in rest.splitlines():
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("id") == request_id and (
                    message.get("event") == "dispatching" or message.get("sent") is not False):
                return True
        return False

    async def request(self, payload, timeout=RESIDENT_REQUEST_SECONDS):
        async with self.lock:
            if not self.alive:
                raise ResidentUnavailable("not_running")
            if self.idle_handle:
                self.idle_handle.cancel()
                self.idle_handle = None
            self.next_id += 1
            request_id = self.next_id
            dispatched = False
            cancelled = False
            reason = "protocol_error"
            reply = None
            try:
                self.proc.stdin.write((json.dumps({"id": request_id, **payload}) + "\n").encode())
                await self.proc.stdin.drain()
                deadline = time.monotonic() + timeout
                while reply is None:
                    line = await asyncio.wait_for(self.proc.stdout.readline(), max(0.01, deadline - time.monotonic()))
                    if not line:
                        try:
                            # 5: request watchdog. 6: a kept connection did not answer its check in time.
                            reason = f"exited:{await asyncio.wait_for(self.proc.wait(), 1)}"
                        except asyncio.TimeoutError:
                            reason = "exited"
                        break
                    message = json.loads(line)
                    if not isinstance(message, dict) or message.get("id") != request_id:
                        break
                    if message.get("event") == "dispatching":
                        dispatched = True
                    elif isinstance(message.get("ok"), bool):
                        reply = message
                    else:
                        break
            except asyncio.TimeoutError:
                reason = "timeout"
            except asyncio.CancelledError:
                cancelled = True
            except OSError:
                reason = "pipe_closed"  # The helper was gone; what it still wrote decides below.
            except ValueError:
                pass
            if reply is None:
                # No usable answer: end this helper, then establish whether it had started sending.
                # A line that breaks the protocol says nothing reliable about that, so it counts as started.
                self.kill()
                dispatched = payload.get("op") != "probe" and (
                    dispatched or reason == "protocol_error" or await self.marker_after_kill(request_id))
                await self.reaped()
                if dispatched or cancelled or self.stopped:
                    raise DeviceError("outcome_unknown", UNCONFIRMED, sent=None if dispatched else False)
                raise ResidentUnavailable(reason)
            if reply["ok"]:
                self.retire = self.retire or reply.get("recycle") is True
                self.verified_at = time.monotonic()
                self.rest()
                return reply
            if reply.get("sent") is False and not dispatched:
                # The helper is healthy; the connection to the iPhone was not usable.
                self.rest()
                if self.stopped:
                    raise DeviceError("outcome_unknown", UNCONFIRMED, sent=False)
                raise ResidentUnavailable(f"{reply.get('stage')}:{reply.get('code')}"[:60])
            self.kill()
            await self.reaped()
            raise DeviceError("outcome_unknown", UNCONFIRMED)


class AppleDeviceAdapter:
    def __init__(self, data_dir, clock=time.monotonic):
        self.root = Path(data_dir) / "device-hub"
        self.source = project_root() / "packaging/device-control/ipb"
        self.native_source = project_root() / "packaging/device-control/ive-native"
        self.residents = {}  # assignment key → ResidentSession of the current lease
        self.resident_idle = RESIDENT_IDLE_SECONDS
        self.stops = {}  # assignment key → number of stops; a stop forbids any transport fallback
        self.holds = {}  # assignment key → tunnel observers of the current lease
        self.keep_strikes = {}  # assignment key → kept connections that did not answer their check
        self.resident_faults = {}  # assignment key → consecutive fallbacks; at the limit the lease stays one-shot
        self.background = set()  # helper shutdowns and observer watchers, awaited on close
        self.native_task = None
        self.native_attempted = set()
        self.native_tag_cache = None
        self.closing = False
        self.processes = {}  # assignment key → subprocess; Stop kills its process group
        self.starting = set()
        self.cancelled = set()
        self.checks_task = None
        self.checks_cache = None
        self.checks_until = 0
        self.checks_generation = 0
        self.clock = clock
        self.udids = {}

    def runtime(self):
        manifest = self.source / "manifest.json"
        if not manifest.is_file():
            raise DeviceError("helper_source_missing", "This IVE build is missing iPhone support. Reinstall IVE.")
        fingerprint = manifest.read_bytes() + platform.mac_ver()[0].encode() + platform.machine().encode()
        coredevice = Path('/Library/Developer/PrivateFrameworks/CoreDevice.framework/Resources/Info.plist')
        if coredevice.is_file():
            fingerprint += coredevice.read_bytes()
        digest = hashlib.sha256(fingerprint).hexdigest()[:20]
        return self.root / "runtime" / digest

    async def run(self, argv, *, timeout=20, key="setup", cwd=None, env=None, stdin_data=None):
        if key in self.processes or key in self.starting:
            raise DeviceError("operation_busy", "An operation is already running. Wait or stop it first.")
        # Do not inherit agent secrets or shell/build/helper command overrides.
        clean_env = {k: v for k, v in os.environ.items()
                     if k in {"HOME", "USER", "LOGNAME", "TMPDIR", "LANG"} or k.startswith("LC_")}
        clean_env.update({"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HIDCTL_TIMEOUT_S": "12"})
        clean_env.update(env or {})
        self.starting.add(key)
        spawn = asyncio.create_task(asyncio.create_subprocess_exec(*map(str, argv), cwd=cwd, env=clean_env,
            stdin=asyncio.subprocess.PIPE if stdin_data is not None else None,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True))
        try:
            try:
                proc = await asyncio.shield(spawn)
            except asyncio.CancelledError:
                self.cancelled.add(key)
                proc = await spawn
        except OSError as exc:
            self.cancelled.discard(key)
            raise DeviceError("tool_unavailable", "The required Apple developer tool could not be started.", 503) from exc
        finally:
            self.starting.discard(key)
        self.processes[key] = proc
        if key in self.cancelled:
            self.cancelled.discard(key)
            self.kill(key)
        try:
            out, err = await asyncio.wait_for(proc.communicate(stdin_data), timeout)
            if proc.returncode:
                # No device IDs, clipboard contents, or full compiler logs in API responses.
                raise DeviceError("device_command_failed", "The device operation failed. Unlock the iPhone and check its connection. Run setup to check the Mac.")
            return out
        except (asyncio.TimeoutError, asyncio.CancelledError):
            self.kill(key)
            await proc.communicate()
            raise DeviceError("outcome_unknown", UNCONFIRMED)
        finally:
            if self.processes.get(key) is proc:
                self.processes.pop(key, None)

    def kill(self, key):
        if key in self.starting:
            self.cancelled.add(key)
        proc = self.processes.get(key)
        if proc and proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def cancel(self, key):
        """Stop: end every process working for this key, the resident helper and tunnel observers included."""
        self.stops[key] = self.stops.get(key, 0) + 1
        self.kill(key)
        session = self.residents.pop(key, None)
        if session:
            session.stop()
            try:
                asyncio.get_running_loop()
                self.later(session.reaped())
            except RuntimeError:
                pass  # No loop to wait in; the process is already killed.
        self.release_tunnel(key)
        self.keep_strikes.pop(key, None)
        self.resident_faults.pop(key, None)

    async def close(self):
        self.closing = True
        for key in set(self.processes) | self.starting | set(self.residents) | set(self.holds):
            self.cancel(key)
        if self.native_task and not self.native_task.done():
            self.native_task.cancel()
            await asyncio.gather(self.native_task, return_exceptions=True)
        if self.background:
            await asyncio.wait(set(self.background), timeout=5)

    def later(self, work):
        task = asyncio.ensure_future(work)
        self.background.add(task)
        task.add_done_callback(self.background.discard)

    async def prerequisites(self):
        if self.checks_cache is not None and self.clock() < self.checks_until:
            return dict(self.checks_cache)
        if self.checks_task is None or self.checks_task.done():
            self.checks_task = asyncio.create_task(self._prerequisites())
        generation = self.checks_generation
        result = await asyncio.shield(self.checks_task)
        if generation == self.checks_generation:
            self.checks_cache = dict(result)
            self.checks_until = self.clock() + 30
        return dict(result)

    def invalidate_prerequisites(self):
        self.checks_cache = None
        self.checks_until = 0
        self.checks_generation += 1

    async def _prerequisites(self):
        host_ok = platform.system() == "Darwin" and platform.machine() == "arm64"
        try:
            host_ok = host_ok and int(platform.mac_ver()[0].split(".")[0]) >= 27
        except ValueError:
            host_ok = False
        xcode_ok = False
        if host_ok:
            try:
                output = await self.run(["/usr/bin/xcodebuild", "-version"], key="check-xcode", timeout=8)
                match = re.search(rb"Xcode (\d+)", output)
                xcode_ok = bool(match and int(match[1]) >= 27)
            except DeviceError:
                pass
        try:
            helper_ok = os.access(self.runtime() / "build/ipb-helper", os.X_OK)
        except DeviceError:
            helper_ok = False
        return {"supported_mac": host_ok, "xcode_ready": xcode_ok, "helper_ready": helper_ok,
            # Optional: without them control uses the one-shot helper and full-size screenshots.
            "resident_ready": helper_ok and self.native_binary("ive-hid-resident") is not None,
            "frame_tool_ready": helper_ok and self.native_binary("ive-frame") is not None,
            "requirements": "Apple silicon Mac with macOS 27+, Xcode 27+, and an iPhone with iOS 27+."}

    def native_tag(self):
        """Names the IVE-owned native tools by their source digest."""
        if self.native_tag_cache is None:
            try:
                self.native_tag_cache = hashlib.sha256((self.native_source / "manifest.json").read_bytes()).hexdigest()[:12]
            except OSError:
                self.native_tag_cache = ""
        return self.native_tag_cache

    def native_binary(self, name):
        """Path of a built and checked IVE tool for this runtime, else None."""
        tag = self.native_tag()
        if not tag:
            return None
        try:
            binary = self.runtime() / "build" / f"{name}-{tag}"
        except DeviceError:
            return None
        checked = binary.with_name(binary.name + ".ok")
        return binary if checked.is_file() and os.access(binary, os.X_OK) else None

    def request_native_build(self):
        """Build the IVE tools in the background, once per runtime and app start.

        Control never waits for this: until the tools exist it uses the one-shot
        helper and full-size screenshots, as before.
        """
        if self.native_task and not self.native_task.done():
            return
        tag = self.native_tag()
        try:
            runtime = self.runtime()
        except DeviceError:
            return
        if not tag or (runtime, tag) in self.native_attempted or not os.access(runtime / "build/ipb-helper", os.X_OK):
            return
        self.native_attempted.add((runtime, tag))
        self.native_task = asyncio.create_task(self.build_native(runtime, tag))

    async def build_native(self, runtime, tag):
        try:
            files = json.loads((self.native_source / "manifest.json").read_text())["files"]
            pinned = json.loads((self.source / "manifest.json").read_text())["files"]
            for name, digest in files.items():
                if hashlib.sha256((self.native_source / name).read_bytes()).hexdigest() != digest:
                    return
            # The resident helper compiles and links the prepared copy of the pinned sources again.
            for name, digest in pinned.items():
                if hashlib.sha256((runtime / name).read_bytes()).hexdigest() != digest:
                    return
            target = runtime / "ive-native"
            target.mkdir(exist_ok=True, mode=0o700)
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            for name in files:
                shutil.copyfile(self.native_source / name, target / name)
            env = {"CLANG_MODULE_CACHE_PATH": str(runtime / "cache"), "SWIFT_MODULECACHE_PATH": str(runtime / "cache")}
            for name in ("ive-frame", "ive-hid-resident"):
                binary = runtime / "build" / f"{name}-{tag}"
                checked = binary.with_name(binary.name + ".ok")
                if self.closing or (checked.is_file() and os.access(binary, os.X_OK)):
                    continue
                try:
                    binary.unlink(missing_ok=True)  # Never trust a half-written file from an interrupted build.
                    await self.run(["/usr/bin/make", "-f", "ive-native/Makefile", f"IVE_TAG={tag}", f"build/{binary.name}"],
                        cwd=runtime, timeout=180, key="native-build", env=env)
                    if name == "ive-frame":
                        with tempfile.TemporaryDirectory(prefix="check-", dir=self.root) as temp:
                            sample = Path(temp) / "sample.png"
                            sample.write_bytes(tiny_png())
                            report = json.loads(await self.run([binary, sample, Path(temp) / "sample.jpg", "64", "80"],
                                key="native-build", timeout=10))
                            if (report["width"], report["height"]) != (4, 8) or not (Path(temp) / "sample.jpg").stat().st_size:
                                raise ValueError("frame tool check failed")
                    else:
                        # Host-side only: loads the frameworks and reads constants; no device is contacted.
                        report = json.loads(await self.run([binary, "--selftest"], key="native-build", timeout=10))
                        if report.get("selftest") != "ok" or report.get("protocol") != RESIDENT_PROTOCOL:
                            raise ValueError("resident helper check failed")
                    checked.write_text(tag)
                except (DeviceError, ValueError, KeyError, TypeError, OSError):
                    continue
        except (OSError, ValueError, KeyError, TypeError):
            pass
        finally:
            self.invalidate_prerequisites()

    async def inventory(self):
        if platform.system() != "Darwin":
            return []
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(prefix="inventory-", dir=self.root) as temp:
            dest = Path(temp) / "devices.json"
            await self.run(["/usr/bin/xcrun", "devicectl", "list", "devices", "--timeout", "8",
                            "--json-output", dest, "--quiet"], key="inventory", timeout=12)
            try:
                raw = json.loads(dest.read_text())
                devices = normalize_inventory(raw)
                self.udids = {row["identifier"]: (row.get("properties", {}).get("hardware", {}).get("udid")
                    or row.get("hardwareProperties", {}).get("udid")) for row in raw["result"]["devices"]}
            except (ValueError, OSError, KeyError, DiscoveryError) as exc:
                raise DeviceError("discovery_failed", "Apple device discovery failed. Reconnect the iPhone and run setup.", 503) from exc
        # Do not expose the earlier spike's placeholder control state.
        for d in devices:
            d.pop("ive_control", None)
            d.pop("screen_viewing_url", None)
            d.pop("advertised_capabilities", None)
        return [d for d in devices if d["kind"] == "physical" and d["platform"].lower() in {"ios", "iphoneos"}]

    async def prepare(self):
        checks = await self.prerequisites()
        if not checks["supported_mac"]:
            raise DeviceError("unsupported_host", checks["requirements"])
        if not checks["xcode_ready"]:
            raise DeviceError("xcode_required", "Install Xcode 27 or newer, open it and finish Apple's component setup. Then continue here.")
        target = self.runtime()
        manifest = json.loads((self.source / "manifest.json").read_text())
        for name, digest in manifest["files"].items():
            source = self.source / name
            if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
                raise DeviceError("source_changed", "The bundled iPhone helper failed its integrity check. Reinstall IVE.")
        if checks["helper_ready"]:
            self.request_native_build()
            return {"state": "ready", "message": "Mac support is already prepared."}
        target.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in manifest["files"]:
            destination = target / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.source / name, destination)
        # Only the HID helper: never the upstream install/smoke/mirror targets.
        await self.run(["/usr/bin/make", "check-reports", "build/ipb-helper"], cwd=target,
            timeout=180, key="setup", env={"CLANG_MODULE_CACHE_PATH": str(target / "cache"),
                                         "SWIFT_MODULECACHE_PATH": str(target / "cache")})
        self.invalidate_prerequisites()
        self.request_native_build()
        return {"state": "ready", "message": "Mac support is prepared. Connect and unlock your iPhone."}

    async def pair(self, device):
        await self.run(["/usr/bin/xcrun", "devicectl", "manage", "pair", "--device", device,
                       "--timeout", "15", "--quiet"], key="setup", timeout=20)
        return {"state": "needs_user", "message": "Accept Trust This Computer on the iPhone if shown, then unlock it."}

    async def developer_mode(self, device):
        udid = self.udids.get(device)
        if not isinstance(udid, str) or not re.fullmatch(r"[0-9A-Fa-f-]{16,64}", udid):
            raise DeviceError("needs_user", "On the iPhone, open Settings → Privacy & Security → Developer Mode. Enable it, restart and confirm.")
        await self.run(["/usr/bin/xcrun", "devmodectl", "single", udid], key="setup", timeout=20)
        return {"state": "needs_user", "message": "Finish the Developer Mode confirmation on your iPhone. If it restarts, unlock it and continue."}

    async def open_xcode(self):
        await self.run(["/usr/bin/open", "macappstore://itunes.apple.com/app/id497799835"], key="setup", timeout=8)
        return {"state": "needs_user", "message": "Install Xcode in the App Store and open it once to finish Apple's component setup."}

    async def observe(self, device, key):
        with tempfile.TemporaryDirectory(prefix="frame-", dir=self.root) as temp:
            path = Path(temp) / "screen.png"
            await self.run(["/usr/bin/xcrun", "devicectl", "device", "capture", "screenshot", "--device", device,
                "--destination", path, "--timeout", "12", "--quiet"], key=key, timeout=16)
            if not path.is_file() or path.stat().st_size > 12 * 1024 * 1024:
                raise DeviceError("invalid_frame", "No fresh iPhone screenshot was returned.")
            image = path.read_bytes()
            width, height = png_size(image)
            return image, width, height

    async def encode_frame(self, image, *, max_edge=FRAME_MAX_EDGE, quality=FRAME_QUALITY, write=True):
        """Digest one screenshot's pixels and, with `write`, downscale it to JPEG.

        Returns None when the frame tool is not built or fails; callers then
        keep the original PNG and compare file bytes, as before.
        """
        tool = self.native_binary("ive-frame")
        if not tool:
            self.request_native_build()
            return None
        try:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.TemporaryDirectory(prefix="encode-", dir=self.root) as temp:
                source, target = Path(temp) / "screen.png", Path(temp) / "frame.jpg"
                source.write_bytes(image)
                report = json.loads(await self.run([tool, source, target if write else "-", max_edge, quality],
                    key="frame-" + secrets.token_hex(6), timeout=10))
                data = target.read_bytes() if write else None
            width, height = report["width"], report["height"]
            signature = bytes.fromhex(report["signature"])
            digest = report["pixel_sha256"]
            out = (report["out_width"], report["out_height"]) if write else (width, height)
            if (not all(isinstance(v, int) and 1 <= v <= 10000 for v in (width, height, *out))
                    or not isinstance(digest, str) or len(digest) != 64 or not signature or (write and not data)):
                return None
        except (DeviceError, ValueError, KeyError, TypeError, OSError):
            return None
        return {"image": data, "mime_type": "image/jpeg", "width": out[0], "height": out[1],
                "device_width": width, "device_height": height, "pixel_sha256": digest, "signature": signature}

    def resident_command(self, device):
        binary = self.native_binary("ive-hid-resident")
        return [binary, "serve", device] if binary else None

    def hold_command(self, device):
        # The pinned wrapper's keepalive (bin/ipb, start_tunnel_keepalive): observing a notification
        # that is never posted is the cheapest way to stay checked in. --session-timeout bounds it.
        return ["/usr/bin/xcrun", "devicectl", "device", "notification", "observe", "--device", device,
                "--name", "com.apple.ipb.tunnel.keepalive", "--session-timeout", str(HOLD_SECONDS),
                "--timeout", str(HOLD_SECONDS + 10), "--quiet"]

    async def hold_tunnel(self, device, key):
        """Keep the tunnel leased while the agent works. Returns held, started or off.

        Best effort: nothing waits for the observer, and control works without it.
        """
        if os.environ.get("IVE_DEVICE_TUNNEL_HOLD", "").strip().lower() in {"off", "0", "false", "no"}:
            self.release_tunnel(key)
            return "off"
        hold = self.holds.setdefault(key, {"procs": [], "since": None, "failures": 0})
        now = time.monotonic()
        hold["procs"] = [(proc, started) for proc, started in hold["procs"] if proc.returncode is None]
        if hold["procs"] and now - hold["procs"][-1][1] < HOLD_RENEW_SECONDS:
            return "held"
        if hold["failures"] >= 2 or self.closing:
            return "held" if hold["procs"] else "off"
        stops = self.stops.get(key, 0)
        env = {k: v for k, v in os.environ.items()
               if k in {"HOME", "USER", "LOGNAME", "TMPDIR", "LANG"} or k.startswith("LC_")}
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        try:
            proc = await asyncio.create_subprocess_exec(*map(str, self.hold_command(device)), env=env,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
        except OSError:
            hold["failures"] += 1
            return "held" if hold["procs"] else "off"
        if self.stops.get(key, 0) != stops or self.holds.get(key) is not hold:
            self.end(proc)  # Control stopped while this one started.
            return "off"
        state = "held" if hold["procs"] else "started"
        if not hold["procs"]:
            hold["since"] = now
        hold["procs"].append((proc, now))
        self.later(self.watch_hold(hold, proc, now))
        return state

    async def watch_hold(self, hold, proc, started):
        code = await proc.wait()
        if code not in (0, -signal.SIGKILL) and time.monotonic() - started < HOLD_EARLY_SECONDS:
            hold["failures"] += 1
        if not any(other.returncode is None for other, _ in hold["procs"]):
            hold["since"] = None  # The tunnel is no longer held: kept connections are not trusted for long.

    @staticmethod
    def end(proc):
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def release_tunnel(self, key):
        hold = self.holds.pop(key, None)
        for proc, _ in (hold or {}).get("procs", []):
            self.end(proc)

    def retire_resident(self, key, session):
        """Forget a session and let its helper finish and leave."""
        if self.residents.get(key) is session:
            self.residents.pop(key, None)
        self.later(session.close())

    async def resident(self, device, key, generation):
        session = self.residents.get(key)
        if session and session.generation != generation:
            # A new lease is a new connection generation: old work ends now.
            self.residents.pop(key, None)
            session.stop()
            session = None
        if session and (session.retire or not session.alive):
            self.retire_resident(key, session)
            session = None
        if session is None:
            argv = self.resident_command(device)
            if not argv:
                self.request_native_build()
                raise ResidentUnavailable("not_built")
            env = {k: v for k, v in os.environ.items()
                   if k in {"HOME", "USER", "LOGNAME", "TMPDIR", "LANG"} or k.startswith("LC_")}
            env.update({"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HIDCTL_QUIET": "1",
                        "IVE_HID_IDLE_S": str(max(1, int(self.resident_idle) + 30))})
            session = ResidentSession(argv, env, generation, self.resident_idle,
                                      lambda ended: self.retire_resident(key, ended))
            stops = self.stops.get(key, 0)
            await session.start()
            if self.stops.get(key, 0) != stops:
                session.stop()
                await session.reaped()
                raise ResidentUnavailable("stopped")
            self.residents[key] = session
        return session

    def keep_ms(self, key, session):
        """How long the helper may reuse its verified connection for the next request."""
        strikes = self.keep_strikes.get(key, 0)
        if strikes >= 2:
            return 0  # Kept connections went silent twice under this lease: open a new one per request.
        since = (self.holds.get(key) or {}).get("since")
        held = since is not None and session.verified_at is not None and since <= session.verified_at
        return KEEP_HELD_MS if held and not strikes else KEEP_DEFAULT_MS

    async def ask(self, session, device, key, payload, left, limit=RESIDENT_REQUEST_SECONDS):
        """One resident request. Like the wrapper's run_helper, a tunnel that is down is
        brought up once and the request asked again: nothing has been sent at that point."""
        for attempt in (0, 1):
            try:
                return await session.request({**payload, "keep_ms": self.keep_ms(key, session)}, min(limit, left()))
            except ResidentUnavailable as exc:
                if exc.reason == "exited:6":
                    self.keep_strikes[key] = self.keep_strikes.get(key, 0) + 1
                if exc.reason != "connect:tunnel_down" or attempt:
                    raise
            try:
                await self.run(["/usr/bin/xcrun", "devicectl", "device", "info", "details", "--device", device,
                                "--timeout", "10", "--quiet"], key=key, timeout=min(12, left()))
            except DeviceError as exc:
                if exc.code == "outcome_unknown":  # Timed out or stopped.
                    raise ResidentUnavailable("tunnel_warm_failed") from exc

    async def act_resident(self, device, command, key, generation):
        deadline = time.monotonic() + RESIDENT_ACTION_SECONDS
        def left():
            return max(0.5, deadline - time.monotonic())
        session = await self.resident(device, key, generation)
        kind = command[0]
        if kind == "tap":
            payload = {"op": "tap", "x": float(command[1]), "y": float(command[2])}
        elif kind == "swipe":
            payload = {"op": "swipe", **{name: float(value) for name, value in
                                         zip(("x1", "y1", "x2", "y2", "duration"), command[1:6])}}
        elif kind == "key":
            payload = {"op": "key", "usage": KEY_USAGES[command[1]]}
        elif kind == "home":
            payload = {"op": "home"}
        elif kind == "text":
            # The wrapper's order: find the keyboard service, write the clipboard once, paste once.
            checked = await self.ask(session, device, key, {"op": "probe"}, left)
            if checked.get("keyboard") is not True:
                raise ResidentUnavailable("probe:no_keyboard")
            await self.run(["/usr/bin/xcrun", "devicectl", "device", "pasteboard", "copy", "--device", device,
                            "--timeout", "30", "--quiet"], key=key, timeout=left(), stdin_data=command[1].encode())
            payload = {"op": "paste"}
        else:
            raise ResidentUnavailable("unsupported")
        # The request that sends input always gets its full time: cutting it short would only
        # turn a slow success into an unknown outcome. The deadline squeezes the steps before it.
        limit = RESIDENT_REQUEST_SECONDS + (3 if kind == "swipe" else 0)
        reply = await self.ask(session, device, key, payload, lambda: limit, limit)
        return {name: reply[name] for name in ("connect_ms", "probe_ms", "send_ms", "reconnected")
                if isinstance(reply.get(name), (int, float))}

    async def act_oneshot(self, device, command, key):
        runtime = self.runtime()
        if not os.access(runtime / "build/ipb-helper", os.X_OK):
            raise DeviceError("setup_required", "Let the setup agent prepare iPhone support first.", sent=False)
        await self.run(["/bin/zsh", "-f", runtime / "bin/ipb", "-s", device, *command], key=key, timeout=20,
            env={"IPB_HELPER": str(runtime / "build/ipb-helper")})

    async def act(self, device, command, key, *, transport="auto", generation=None):
        """Send one input. Returns which transport carried it and why another was skipped."""
        reason = "requested"
        if os.environ.get("IVE_DEVICE_TRANSPORT", "").strip().lower() == "oneshot":
            transport, reason = "oneshot", "disabled"
        elif transport != "oneshot" and self.resident_faults.get(key, 0) >= RESIDENT_FAULT_LIMIT:
            # The helper kept failing under this lease. Stay on the known path until the next lease.
            transport, reason = "oneshot", "resident_paused"
        if transport == "oneshot":
            # Exactly the path of the releases before the resident helper: no helper, no tunnel observer.
            if key in self.residents:
                self.retire_resident(key, self.residents[key])
            self.release_tunnel(key)
        else:
            stops = self.stops.get(key, 0)
            hold = "off"
            try:
                if self.resident_command(device):
                    hold = await self.hold_tunnel(device, key)
                carried = await self.act_resident(device, command, key, generation)
                self.resident_faults.pop(key, None)
                return {"transport": "resident", "tunnel_hold": hold, **carried}
            except ResidentUnavailable as exc:
                reason = exc.reason
                if self.stops.get(key, 0) != stops:
                    # Control was stopped meanwhile: nothing was sent, and nothing may be sent now.
                    raise DeviceError("outcome_unknown", UNCONFIRMED, sent=False) from exc
                if reason != "not_built":
                    # A helper that hung costs seconds per action: one such failure pauses it at once.
                    hung = reason in {"timeout", "exited", "exited:5", "not_ready", "protocol_error", "tunnel_warm_failed"}
                    self.resident_faults[key] = self.resident_faults.get(key, 0) + (RESIDENT_FAULT_LIMIT if hung else 1)
            except DeviceError:
                if self.stops.get(key, 0) == stops:
                    self.resident_faults[key] = self.resident_faults.get(key, 0) + 1
                raise
        await self.act_oneshot(device, command, key)
        return {"transport": "oneshot", "fallback": reason}
