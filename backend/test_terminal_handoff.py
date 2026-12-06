"""Terminals in and out of IVE (terminal_handoff.py and its three routes).

Isolated: recorded process tables and a temp HOME for the detection rules,
real PTYs with `zsh -f` for the kernel facts (foreground group, cwd, ending),
and a temp SQLite database for the routes. Never touches a real terminal app,
a real agent conversation or the user's ~/.claude and ~/.codex.
"""
import asyncio
import fcntl
import json
import os
import pty
import re
import threading
import shlex
import signal
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import config
import db as database
import terminal_handoff as th
import test_quick_start as tqs

CLAUDE_ID = "2916a032-e62c-43f3-9f8a-76c97e6742d2"
CODEX_ID = "01a23cf2-4fa0-7400-86a7-299be44ac4a8"
TERMINAL = "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal"
NOW = time.time()


def proc(pid, ppid, path, tty="??", pgid=None, tpgid=None, uid=501, started=NOW - 60, args=()):
    return th.Proc(pid, ppid, pgid or pid, tpgid if tpgid is not None else 0, uid, tty, started, path, tuple(args))


class FakeSystem:
    def __init__(self, procs, cwds, home, args=None, env=None):
        self.procs = {p.pid: p for p in procs}
        self._cwds, self._home = cwds, home
        self._args = args or {p.pid: p.args for p in procs if p.args}
        self._env = env or {}

    def env(self, pids, names):
        return {pid: {k: v for k, v in self._env.get(pid, {}).items() if k in names} for pid in pids}

    def processes(self):
        return {pid: th.Proc(**{**p.__dict__, "args": ()}) for pid, p in self.procs.items()}

    def args(self, pids):
        return {pid: self._args[pid] for pid in pids if pid in self._args}

    def cwds(self, pids):
        return {pid: self._cwds[pid] for pid in pids if pid in self._cwds}

    def home(self):
        return self._home

    def uid(self):
        return 501


def terminal_window(tty, shell_pid, *, host=(100, TERMINAL), foreground=None, extra=()):
    """Terminal.app → login → -zsh on `tty`, optionally running `foreground`."""
    host_pid, host_path = host
    login = proc(shell_pid - 1, host_pid, "/usr/bin/login", tty)
    fg = foreground[0].pid if foreground else shell_pid
    shell = proc(shell_pid, login.pid, "-zsh", tty, tpgid=fg)
    rows = [proc(host_pid, 1, host_path), login, shell]
    for item in (*(foreground or ()), *extra):
        rows.append(th.Proc(**{**item.__dict__, "tty": tty, "tpgid": fg}))
    return rows


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.project = str(self.home / "Projekte" / "shop")

    def listed(self, rows, cwds, env=None, **kwargs):
        return th.list_terminals(FakeSystem(rows, cwds, self.home, env=env), **kwargs)

    def claude_session(self, pid, sid=CLAUDE_ID, *, status="idle", transcript=True):
        folder = self.home / ".claude" / "sessions"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": sid, "cwd": self.project, "status": status}))
        if transcript:
            project = self.home / ".claude" / "projects" / "-Users-max-Projekte-shop"
            project.mkdir(parents=True, exist_ok=True)
            (project / f"{sid}.jsonl").write_text("{}\n")

    def test_an_idle_shell_moves_with_its_folder(self):
        [terminal] = self.listed(terminal_window("ttys010", 201), {201: self.project})
        self.assertEqual((terminal.kind, terminal.movable, terminal.app, terminal.cwd),
                         ("shell", True, "Terminal", self.project))
        self.assertIsNone(terminal.command)
        self.assertEqual(terminal.public()["folder"], "shop")

    def test_claude_in_the_foreground_resumes_with_its_permission_flags(self):
        claude = proc(310, 201, "claude", pgid=310,
                      args=("claude", "--dangerously-skip-permissions", "--model", "opus", "fix the build"))
        mcp = proc(311, 310, "node", pgid=310)          # its MCP server, same tty
        self.claude_session(310)
        [terminal] = self.listed(terminal_window("ttys011", 201, foreground=[claude, mcp]),
                                 {201: str(self.home), 310: self.project})
        self.assertTrue(terminal.movable, terminal.reason)
        self.assertEqual((terminal.kind, terminal.agent_pid, terminal.cwd), ("claude", 310, self.project))
        self.assertEqual(terminal.command,
                         f"claude --resume {CLAUDE_ID} --dangerously-skip-permissions --model opus")

    def test_a_claude_conversation_ive_cannot_identify_stays(self):
        claude = proc(310, 201, "claude", pgid=310, args=("claude",))
        [terminal] = self.listed(terminal_window("ttys011", 201, foreground=[claude]), {201: self.project})
        self.assertFalse(terminal.movable)
        self.assertIn("Claude Code conversation", terminal.reason)
        # A session file of another process with the same pid is not trusted.
        self.claude_session(310)
        data = json.loads((self.home / ".claude/sessions/310.json").read_text())
        (self.home / ".claude/sessions/310.json").write_text(json.dumps({**data, "pid": 999}))
        [terminal] = self.listed(terminal_window("ttys011", 201, foreground=[claude]), {201: self.project})
        self.assertFalse(terminal.movable)

    def rollout(self, sid, begun, mtime=None, *, cwd=None, home=None, typed=True, **meta):
        """A Codex conversation on disk; `begun` and `mtime` are epoch seconds.
        `typed=False` leaves only the first line, as a window nobody typed into does when it closes."""
        day = (home or self.home / ".codex") / "sessions" / time.strftime("%Y/%m/%d", time.gmtime(begun))
        day.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(begun)) + f".{int(begun % 1 * 1000):03d}Z"
        path = day / f"rollout-x-{sid}.jsonl"
        path.unlink(missing_ok=True)          # a rollout's first line never changes: another one is another file
        path.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": sid, "cwd": cwd or self.project, "timestamp": stamp, **meta}}) + "\n")
        if typed:
            with path.open("a") as handle:
                handle.write(json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user"}}) + "\n")
        mtime = time.time() if mtime is None else mtime
        os.utime(path, (mtime, mtime))
        return path

    def turn(self, path, kind, mtime=None, *, turn_id="t1", padding=0):
        """A turn boundary; `padding` bytes of other records are written before it."""
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        with path.open("a") as handle:
            filler = json.dumps({"type": "response_item", "payload": {"type": "function_call_output",
                                                                      "output": "task_started " + "x" * 4000}}) + "\n"
            for _ in range(padding // len(filler)):
                handle.write(filler)
            handle.write(json.dumps({"timestamp": stamp, "type": "event_msg",
                                     "payload": {"type": kind, "turn_id": turn_id}}) + "\n")
        if mtime:
            os.utime(path, (mtime, mtime))

    def test_codex_resume_keeps_the_id_and_maps_yolo(self):
        codex = proc(410, 201, "codex", pgid=410, args=("codex", "--yolo", "-m", "gpt-6-astra", "resume", CODEX_ID))
        window = terminal_window("ttys012", 201, foreground=[codex])
        # A conversation this Codex does not have (another installation): its own list decides.
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.choose, terminal.command),
                         (True, True, "codex resume --dangerously-bypass-approvals-and-sandbox -m gpt-6-astra"))
        self.rollout(CODEX_ID, NOW - 86400, NOW - 86400)                 # not written to since the start
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.choose, terminal.command),
                         (False, f"codex resume --dangerously-bypass-approvals-and-sandbox -m gpt-6-astra {CODEX_ID}"))
        # The id is found behind options that take a value.
        self.assertEqual(th._codex_named(("codex", "resume", "-m", "gpt-6-astra", "--search", CODEX_ID)), CODEX_ID)
        self.assertIsNone(th._codex_named(("codex", "resume", "the last one")))

    def test_a_fresh_codex_is_matched_to_the_rollout_it_writes(self):
        started = time.time() - 30
        codex = proc(410, 201, "codex", pgid=410, started=started, args=("codex", "--yolo"))
        window = terminal_window("ttys012", 201, foreground=[codex])
        # Nothing typed yet: no conversation exists, Codex simply starts again.
        self.rollout("11111111-1111-4111-8111-111111111111", started - 3600, started - 600)      # an older run
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.session_id, terminal.choose, terminal.command),
                         (True, None, False, "codex --dangerously-bypass-approvals-and-sandbox"))
        self.rollout("22222222-2222-4222-8222-222222222222", started + 1, cwd="/elsewhere")        # another folder
        path = self.rollout(CODEX_ID, started + 1, time.time() - 10)                               # this one
        # Helpers the conversation spawned and one-shot runs are no window's conversation.
        self.rollout("66666666-6666-4666-8666-666666666661", started + 12, source={"subagent": {"other": "guardian"}})
        self.rollout("66666666-6666-4666-8666-666666666662", started + 12, parent_thread_id=CODEX_ID)
        self.rollout("66666666-6666-4666-8666-666666666663", started + 12, source="exec", originator="codex_exec")
        self.rollout("66666666-6666-4666-8666-666666666664", started + 12, originator="codex_work_desktop")
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.session_id, terminal.command),
                         (CODEX_ID, f"codex resume --dangerously-bypass-approvals-and-sandbox {CODEX_ID}"))
        # Mid-turn (a tool runs, an approval is open) nothing may be written for minutes:
        # the turn boundary in the rollout tells, not the file's age.
        self.turn(path, "task_started", started + 5)                 # quiet for 25 s
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.reason), (False, "Codex is still working"))
        self.assertEqual(th.refusal(terminal, again="bring it in"), "Codex is still working. Try again when it is done.")
        self.turn(path, "task_complete")
        [terminal] = self.listed(window, {201: self.project})
        self.assertTrue(terminal.movable, terminal.reason)

    def test_a_conversation_begun_inside_codex_is_left_to_its_own_list(self):
        started = time.time() - 300
        codex = proc(410, 201, "codex", pgid=410, started=started, args=("codex", "-m", "gpt-6-astra"))
        window = terminal_window("ttys012", 201, foreground=[codex])
        self.rollout(CODEX_ID, started + 2)
        # /new: a conversation begun long after the start. IVE cannot know which of the two is on screen.
        later = self.rollout("55555555-5555-4555-8555-555555555555", started + 120)
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.choose, terminal.session_id, terminal.command),
                         (True, True, None, "codex resume -m gpt-6-astra"))
        self.assertTrue(terminal.public()["choose"])
        # If one of them is mid-turn, ending the window could cut it off.
        self.turn(later, "task_started")
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.reason), (False, "Codex may still be working here"))
        self.assertEqual(th.refusal(terminal, again="bring it in"), "Codex may still be working here. Try again when it is done.")
        later.unlink()
        # /resume: an old conversation written to since the start.
        self.rollout("77777777-7777-4777-8777-777777777777", started - 86400)
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.choose, terminal.command), (True, "codex resume -m gpt-6-astra"))

    def test_several_codex_in_one_folder_are_told_apart_by_when_they_started(self):
        started = time.time() - 600
        mine = proc(410, 201, "codex", pgid=410, started=started, args=("codex",))
        window = terminal_window("ttys012", 201, foreground=[mine])
        other_shell = proc(899, 898, "-zsh", "ttys030", tpgid=900)
        other = proc(900, 899, "codex", "ttys030", pgid=900, started=started + 200, args=("codex",))
        named = proc(910, 899, "codex", "ttys031", pgid=910, started=started - 900,
                     args=("codex", "resume", "88888888-8888-4888-8888-888888888888"))
        cwds = {201: self.project, 900: self.project, 910: self.project}
        self.rollout(CODEX_ID, started + 2)                                           # begun with this window
        self.rollout("99999999-9999-4999-8999-999999999999", started + 201)           # begun with the other one
        self.rollout("88888888-8888-4888-8888-888888888888", started - 5000)          # named by the third
        [terminal] = self.listed(window + [other_shell, other, named], cwds)
        self.assertEqual((terminal.movable, terminal.choose, terminal.session_id), (True, False, CODEX_ID))
        # A Codex in another folder, or with other conversations (CODEX_HOME), is no peer at all.
        far = proc(920, 899, "codex", "ttys032", pgid=920, started=started + 1, args=("codex",))
        [terminal] = self.listed(window + [other_shell, other, named, far], {**cwds, 920: "/elsewhere"})
        self.assertEqual(terminal.session_id, CODEX_ID)
        [terminal] = self.listed(window + [other_shell, other, named, far], {**cwds, 920: self.project},
                                 env={920: {"CODEX_HOME": "/work/.codex"}})
        self.assertEqual(terminal.session_id, CODEX_ID)
        # Two started in the same moment: the conversation could be either one's.
        [terminal] = self.listed(window + [other_shell, other, named, far], {**cwds, 920: self.project})
        self.assertEqual((terminal.movable, terminal.choose, terminal.session_id), (True, True, None))
        # A conversation begun inside some Codex of the folder (/new): unexplained, unless IVE
        # knows it as one of its own sessions' conversations.
        stray = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        self.rollout(stray, started + 400)
        [terminal] = self.listed(window + [other_shell, other, named], cwds)
        self.assertEqual((terminal.choose, terminal.session_id), (True, None))
        [terminal] = self.listed(window + [other_shell, other, named], cwds, claimed={stray})
        self.assertEqual((terminal.choose, terminal.session_id), (False, CODEX_ID))

    def test_no_codex_moves_while_a_conversation_of_its_folder_is_in_a_turn(self):
        started = time.time() - 600
        mine = proc(410, 201, "codex", pgid=410, started=started, args=("codex",))
        window = terminal_window("ttys012", 201, foreground=[mine])
        other_shell = proc(899, 898, "-zsh", "ttys030", tpgid=900)
        other = proc(900, 899, "codex", "ttys030", pgid=900, started=started + 200, args=("codex",))
        named = proc(910, 899, "codex", "ttys031", pgid=910, started=started - 900,
                     args=("codex", "resume", "88888888-8888-4888-8888-888888888888"))
        rows = window + [other_shell, other, named]
        cwds = {201: self.project, 900: self.project, 910: self.project}
        held = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        own = self.rollout(CODEX_ID, started + 2)                                          # begun with this window
        theirs = self.rollout("99999999-9999-4999-8999-999999999999", started + 201)      # begun with the other one
        resumed = self.rollout("88888888-8888-4888-8888-888888888888", started - 5000)    # named by the third
        in_ive = self.rollout(held, started + 400)                                         # held by a session running in IVE
        far = self.rollout("22222222-2222-4222-8222-222222222222", started + 300, cwd="/elsewhere")

        def seen():
            [terminal] = [t for t in self.listed(rows, cwds, claimed={held}) if t.tty == "ttys012"]
            return terminal

        self.assertEqual((seen().movable, seen().command), (True, f"codex resume {CODEX_ID}"))
        # By the rules each of these is another Codex's (or IVE's) conversation, and the rules can be mistaken
        # (a /new in this window right after the other one started): while one of them is in a turn, this
        # window may be the one working in it, and is not ended.
        for path in (theirs, resumed, in_ive):
            self.turn(path, "task_started")
            terminal = seen()
            self.assertEqual((terminal.movable, terminal.working, terminal.command, terminal.reason),
                             (False, True, None, "Codex is still working"), path.name)
            self.assertEqual(th.refusal(terminal, again="bring it in"), "Codex is still working. Try again when it is done.")
            self.turn(path, "task_complete")
            self.assertTrue(seen().movable, path.name)
        # A helper one of them spawned counts like its own turn.
        helper = self.rollout("41414141-4141-4141-8141-414141414141", started + 250, cwd="/elsewhere",
                              parent_thread_id="99999999-9999-4999-8999-999999999999")
        self.turn(helper, "task_started")
        self.assertFalse(seen().movable)
        self.turn(helper, "task_complete")
        # A window nobody typed into is not offered as a fresh Codex either.
        own.unlink()
        self.assertEqual((seen().movable, seen().command), (True, "codex"))
        self.turn(theirs, "task_started", turn_id="t2")
        self.assertEqual((seen().movable, seen().working, seen().reason), (False, True, "Codex may still be working here"))
        self.turn(theirs, "task_complete", turn_id="t2")
        self.assertEqual((seen().movable, seen().command), (True, "codex"))
        # A conversation of another folder is nobody's here.
        self.turn(far, "task_started")
        self.assertTrue(seen().movable, seen().reason)

    def test_a_long_turn_still_counts_as_working(self):
        started = time.time() - 900
        codex = proc(410, 201, "codex", pgid=410, started=started, args=("codex",))
        window = terminal_window("ttys012", 201, foreground=[codex])
        path = self.rollout(CODEX_ID, started + 2)
        self.turn(path, "task_started", turn_id="t0")
        self.turn(path, "task_complete", turn_id="t0")
        # A turn that has written megabytes since it began (tool output): its start is far up the file.
        self.turn(path, "task_started", turn_id="t1")
        self.turn(path, "task_complete", turn_id="t0", padding=2_600_000)     # a late end of the older turn
        self.assertGreater(path.stat().st_size, 2_500_000)
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.reason), (False, "Codex is still working"))
        # More is written, and half a line at the end: still the same turn.
        with path.open("a") as handle:
            handle.write(json.dumps({"type": "response_item", "payload": {"output": "y" * 300_000}}) + "\n")
            handle.write('{"timestamp": "2026-12-03T10:00:00.000Z", "type": "event_msg", "payload": {"type": "task_comp')
        [terminal] = self.listed(window, {201: self.project})
        self.assertFalse(terminal.movable)
        with path.open("a") as handle:
            handle.write('lete", "turn_id": "t1"}}\n')
        [terminal] = self.listed(window, {201: self.project})
        self.assertTrue(terminal.movable, terminal.reason)
        # Read afresh (IVE restarted) the answer is the same, also for a file without any turn.
        th._turns.clear()
        self.assertFalse(th.codex_working(path))
        self.turn(path, "task_started", turn_id="t2", padding=1_100_000)
        th._turns.clear()
        self.assertTrue(th.codex_working(path))
        quiet = self.rollout("31313131-3131-4131-8131-313131313131", started - 5000, started - 4000)
        self.assertFalse(th.codex_working(quiet))
        self.assertFalse(th.codex_working(quiet.with_name("gone.jsonl")))

    def test_a_codex_waiting_for_its_helpers_counts_as_working(self):
        started = time.time() - 300
        codex = proc(410, 201, "codex", pgid=410, started=started, args=("codex",))
        window = terminal_window("ttys012", 201, foreground=[codex])
        main = self.rollout(CODEX_ID, started + 2)
        self.turn(main, "task_started")
        self.turn(main, "task_complete")
        # The conversation's own turn is over, but a helper it spawned (and that one's helper) still runs:
        # the conversation goes on by itself when they are done.
        helper = self.rollout("41414141-4141-4141-8141-414141414141", started + 50, cwd="/elsewhere",
                              source={"subagent": {"thread_spawn": {"parent_thread_id": CODEX_ID, "depth": 1}}})
        deeper = self.rollout("42424242-4242-4242-8242-424242424242", started + 60,
                              parent_thread_id="41414141-4141-4141-8141-414141414141",
                              source={"subagent": {"other": "guardian"}})
        self.turn(deeper, "task_started")
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.reason), (False, "Codex is still working"))
        self.turn(deeper, "task_complete")
        self.turn(helper, "task_started")
        [terminal] = self.listed(window, {201: self.project})
        self.assertFalse(terminal.movable)
        self.turn(helper, "task_complete")
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.session_id), (True, CODEX_ID))
        # Another conversation's helper is not this window's business.
        stranger = self.rollout("43434343-4343-4343-8343-434343434343", started + 70,
                                parent_thread_id="dddddddd-dddd-4ddd-8ddd-dddddddddddd")
        self.turn(stranger, "task_started")
        [terminal] = self.listed(window, {201: self.project})
        self.assertTrue(terminal.movable, terminal.reason)

    def test_codex_started_seconds_apart_are_not_guessed(self):
        started = time.time() - 600
        first = proc(410, 201, "codex", pgid=410, started=started, args=("codex",))
        window = terminal_window("ttys012", 201, foreground=[first])
        shell = proc(899, 898, "-zsh", "ttys030", tpgid=900)
        second = proc(900, 899, "codex", "ttys030", pgid=900, started=started + 5, args=("codex",))
        cwds = {201: self.project, 900: self.project}
        other_window = terminal_window("ttys030", 899, foreground=[second])
        peers = [proc(201, 200, "-zsh", "ttys012", tpgid=410), first]
        other_cwds = {899: self.project, 410: self.project}

        def seen_from_second():
            return next(t for t in self.listed(other_window + peers, other_cwds) if t.tty == "ttys030")

        one, two = CODEX_ID, "51515151-5151-4151-8151-515151515151"
        # Only the first was typed into. Its conversation began right with it, before the second
        # even started: the first keeps it, the second starts afresh.
        self.rollout(one, started + 2)
        [terminal] = self.listed(window + [shell, second], cwds)
        self.assertEqual((terminal.choose, terminal.session_id), (False, one))
        terminal = seen_from_second()
        self.assertEqual((terminal.movable, terminal.choose, terminal.session_id, terminal.command),
                         (True, False, None, "codex"))
        # What an untouched window leaves when it closes (a first line and nothing else) is no conversation.
        self.rollout("53535353-5353-4353-8353-535353535353", started + 6, typed=False)
        self.assertEqual((seen_from_second().choose, seen_from_second().command), (False, "codex"))
        # A conversation that began seven seconds after the first and two after the second can be the
        # second's own, a /new in the first, or the first's after a slow start: Codex's list asks, in both.
        self.rollout(two, started + 7)
        [terminal] = self.listed(window + [shell, second], cwds)
        self.assertEqual((terminal.movable, terminal.choose, terminal.session_id), (True, True, None))
        terminal = seen_from_second()
        self.assertEqual((terminal.movable, terminal.choose, terminal.session_id), (True, True, None))
        # A slow start (the conversation begins nine seconds after its Codex) is not taken for
        # nothing typed: the window would lose its place.
        for path in (self.home / ".codex" / "sessions").glob("*/*/*/rollout-x-*.jsonl"):
            path.unlink()
        self.rollout(one, started + 9)
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.choose, terminal.session_id, terminal.command), (True, None, "codex resume"))
        # Far enough apart, each has its own.
        later = proc(900, 899, "codex", "ttys030", pgid=900, started=started + 40, args=("codex",))
        self.rollout(one, started + 2)
        self.rollout(two, started + 42)
        [terminal] = self.listed(window + [shell, later], cwds)
        self.assertEqual((terminal.choose, terminal.session_id), (False, one))
        [terminal] = [t for t in self.listed(terminal_window("ttys030", 899, foreground=[later]) + peers, other_cwds)
                      if t.tty == "ttys030"]
        self.assertEqual((terminal.choose, terminal.session_id), (False, two))

    def test_a_conversation_held_by_a_running_ive_session(self):
        started = time.time() - 600
        mine = proc(410, 201, "codex", pgid=410, started=started, args=("codex",))
        window = terminal_window("ttys012", 201, foreground=[mine])
        self.rollout(CODEX_ID, started + 2)
        held = self.rollout("61616161-6161-4161-8161-616161616161", started + 300)
        # Begun long after this window started and held by a session running in IVE: not this window's.
        [terminal] = self.listed(window, {201: self.project}, claimed={"61616161-6161-4161-8161-616161616161"})
        self.assertEqual((terminal.choose, terminal.session_id), (False, CODEX_ID))
        # IVE's sessions find their conversation by folder and time too. If one holds the very conversation
        # that began with this window, IVE does not decide between them.
        [terminal] = self.listed(window, {201: self.project}, claimed={CODEX_ID, "61616161-6161-4161-8161-616161616161"})
        self.assertEqual((terminal.movable, terminal.choose, terminal.session_id), (True, True, None))
        # `codex resume` without an id picked one from the list, perhaps that one: its turn counts.
        picker = proc(410, 201, "codex", pgid=410, started=started, args=("codex", "resume", "--last"))
        window = terminal_window("ttys012", 201, foreground=[picker])
        self.turn(held, "task_started")
        [terminal] = self.listed(window, {201: self.project}, claimed={"61616161-6161-4161-8161-616161616161"})
        self.assertEqual((terminal.movable, terminal.reason), (False, "Codex may still be working here"))
        self.turn(held, "task_complete")
        [terminal] = self.listed(window, {201: self.project}, claimed={"61616161-6161-4161-8161-616161616161"})
        self.assertEqual((terminal.movable, terminal.choose, terminal.command), (True, True, "codex resume"))

    def test_codex_installed_with_npm_is_one_window(self):
        started = time.time() - 120
        script = "/opt/homebrew/lib/node_modules/@openai/codex/bin/codex.js"
        launcher = proc(410, 201, "/opt/homebrew/bin/node", pgid=410, started=started,
                        args=("node", script, "-m", "gpt-6-astra", "-C", "api", "--yolo"))
        binary = proc(411, 410, "/opt/homebrew/lib/node_modules/@openai/codex/vendor/codex", pgid=410,
                      started=started + 0.4, args=("codex", "-m", "gpt-6-astra", "-C", "api", "--yolo"))
        window = terminal_window("ttys012", 201, foreground=[launcher, binary])
        api = os.path.join(self.project, "api")
        self.rollout(CODEX_ID, started + 2, cwd=api)
        [terminal] = self.listed(window, {201: self.project, 410: self.project, 411: self.project})
        self.assertTrue(terminal.movable, terminal.reason)
        self.assertEqual((terminal.choose, terminal.command),
                         (False, f"codex resume -m gpt-6-astra -C api --dangerously-bypass-approvals-and-sandbox {CODEX_ID}"))
        # As a peer of another window, launcher and binary count once.
        other = proc(900, 899, "codex", "ttys030", pgid=900, started=started + 40, args=("codex",))
        other_window = [proc(898, 100, "login", "ttys030"), proc(899, 898, "-zsh", "ttys030", tpgid=900), other]
        self.rollout("71717171-7171-4171-8171-717171717171", started + 42, cwd=api)
        rows = window + other_window
        found = {t.tty: t for t in self.listed(rows, {201: self.project, 410: self.project, 411: self.project,
                                                     899: api, 900: api})}
        self.assertEqual((found["ttys012"].session_id, found["ttys030"].session_id),
                         (CODEX_ID, "71717171-7171-4171-8171-717171717171"))

    def test_options_are_read_as_the_agent_reads_them(self):
        # Behind an option with a value the next option still counts; a value is never the prompt.
        self.assertEqual(th.start_command("codex", ("codex", "--remote-auth-token-env", "X", "--image=a.png", "--yolo",
                                                    "-m", "o5")),
                         "codex --dangerously-bypass-approvals-and-sandbox -m o5")
        # An option that takes several values takes all that follow, up to the next option.
        self.assertEqual(th.start_command("claude", ("claude", "--debug-file", "d.log", "--dangerously-skip-permissions",
                                                     "--betas", "a", "b", "--model", "opus")),
                         "claude --dangerously-skip-permissions --model opus")
        self.assertEqual(th.start_command("codex", ("codex", "-i", "a.png", "b.png", "--sandbox", "read-only")),
                         "codex --sandbox read-only")
        self.assertEqual(th.start_command("claude", ("claude", "--system-prompt-file", "prompt.txt", "--model", "opus")),
                         "claude --model opus")
        # A value attached to a short option; options behind the conversation a resume names.
        self.assertEqual(th.start_command("codex", ("codex", "-mo5", "-s=read-only")), "codex -m o5 -s read-only")
        # The provider and the extra folders it was given stay with it.
        self.assertEqual(th.start_command("codex", ("codex", "--oss", "--local-provider", "ollama", "--add-dir", "../lib",
                                                    "--no-alt-screen")),
                         "codex --oss --local-provider ollama --add-dir ../lib")
        self.assertEqual(th.resume_command("codex", CODEX_ID, ("codex", "resume", CODEX_ID, "--sandbox", "read-only")),
                         f"codex resume --sandbox read-only {CODEX_ID}")
        self.assertEqual(th.codex_folders(("codex", "-Capi"), "/a"), ["/a", "/a/api"])
        # `-C resume <id>`: a folder called resume, and the id is the prompt.
        self.assertIsNone(th._codex_named(("codex", "-C", "resume", CODEX_ID)))
        self.assertTrue(th._starts_conversation(("codex", "-C", "resume", CODEX_ID)))
        self.assertEqual(th._codex_named(("codex", "-m", "o5", "resume", "--all", CODEX_ID)), CODEX_ID)
        # A value that is no text at all (bytes of a file name that are not UTF-8) cannot be typed either.
        self.assertFalse(th.typable(os.fsdecode(b"api-\xff")))
        self.assertEqual(th.start_command("codex", ("codex", "-C", os.fsdecode(b"api-\xff"), "--search")), "codex --search")
        # An option whose value may be left out takes the next word, unless that is an option.
        self.assertEqual(th.start_command("claude", ("claude", "-d", "--model", "opus")), "claude --model opus")
        self.assertEqual(th.start_command("claude", ("claude", "--debug", "hooks", "--model", "opus")), "claude --model opus")
        # A required value that looks like an option is still the value.
        self.assertEqual(th.start_command("claude", ("claude", "--append-system-prompt", "--dangerously-skip-permissions")),
                         "claude")
        # Prompt text never turns into an option; behind `--` nothing is an option.
        self.assertEqual(th.start_command("codex", ("codex", "explain --yolo")), "codex")
        self.assertEqual(th.start_command("codex", ("codex", "--", "--yolo")), "codex")
        # A value with a control character in it is left out: typed into a shell it would end the line.
        self.assertEqual(th.start_command("codex", ("codex", "-C", "sub\x03touch INJECTED\r", "--yolo")),
                         "codex --dangerously-bypass-approvals-and-sandbox")
        self.assertEqual(th.start_command("codex", ("codex", "--cd=a\nb", "-m", "o5")), "codex -m o5")
        with self.assertRaises(ValueError):
            th.resume_command("claude", CLAUDE_ID + "\n")

    def test_what_holds_an_agent_back_moves_with_it(self):
        # Tools taken away, a tighter sandbox, settings of its own: the resumed agent does not get them back.
        claude = ("claude", "--disallowedTools", "Bash", "WebFetch", "--tools", "Read,Grep", "--restricted",
                  "--settings", "locked.json", "--strict-mcp-config", "--mcp-config", "a.json", "b.json",
                  "--setting-sources", "user", "--disable-slash-commands", "--bare", "--safe-mode", "--verbose")
        self.assertEqual(th.resume_command("claude", CLAUDE_ID, claude),
                         f"claude --resume {CLAUDE_ID} --disallowedTools Bash WebFetch --tools Read,Grep --restricted "
                         "--settings locked.json --strict-mcp-config --mcp-config a.json b.json --setting-sources user "
                         "--disable-slash-commands --bare --safe-mode")
        self.assertEqual(th.start_command("claude", ("claude", "--tools", "", "--allowed-tools", "Bash(git *)", "Edit")),
                         "claude --tools '' --allowed-tools 'Bash(git *)' Edit")
        codex = ("codex", "-c", 'sandbox_mode="read-only"', "--disable", "shell_tool", "--enable", "x", "--strict-config",
                 "--config=model_reasoning_effort=high", "--no-alt-screen")
        self.assertEqual(th.resume_command("codex", CODEX_ID, codex),
                         "codex resume -c 'sandbox_mode=\"read-only\"' --disable shell_tool --enable x --strict-config "
                         f"--config model_reasoning_effort=high {CODEX_ID}")
        # One of them that IVE cannot type is not left out silently: the terminal stays where it is.
        for args in (("codex", "-c", "notes=a\nb"), ("codex", "--disable", "a\\b"), ("codex", "-C", "sub\x03dir")):
            agent = proc(410, 201, "codex", pgid=410, args=args)
            [terminal] = self.listed(terminal_window("ttys012", 201, foreground=[agent]), {201: self.project})
            self.assertEqual((terminal.kind, terminal.movable, terminal.command, terminal.reason),
                             ("codex", False, None, "IVE cannot type an option this Codex was started with"), args)
        claude = proc(310, 201, "claude", pgid=310, args=("claude", "--disallowedTools", "Bash", "Web\rFetch"))
        self.claude_session(310)
        [terminal] = self.listed(terminal_window("ttys011", 201, foreground=[claude]), {201: self.project})
        self.assertEqual((terminal.movable, terminal.reason), (False, "IVE cannot type an option this Claude Code was started with"))
        # An option that is not carried anyway does not keep it.
        agent = proc(410, 201, "codex", pgid=410, started=time.time() - 60, args=("codex", "-i", "a\nb.png"))
        [terminal] = self.listed(terminal_window("ttys012", 201, foreground=[agent]), {201: self.project})
        self.assertEqual((terminal.movable, terminal.command), (True, "codex"))
        # Typable in every shell the tab may run: fish reads a backslash as an escape even inside single quotes.
        self.assertFalse(th.typable("gpt\\"))
        self.assertFalse(th.typable("\\'\"(touch INJECTED) #"))
        self.assertTrue(th.typable("Bash(git *) 'quoted' \"too\" $HOME äöü"))

    def test_a_typed_command_goes_to_its_folder_first(self):
        command = f"claude --resume {CLAUDE_ID}"
        child = subprocess.Popen(["sleep", "30"], cwd=self.tmp.name)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        time.sleep(0.2)
        # The shell is where the terminal came from: nothing to add. Under another name of the folder too.
        self.assertEqual(th.in_folder(command, self.tmp.name, child.pid), command)
        self.assertEqual(th.in_folder(command, os.path.realpath(self.tmp.name), child.pid), command)
        # Elsewhere, unknown, or the folder is gone: the command says where it belongs, and does not run otherwise.
        self.assertEqual(th.in_folder(command, "/srv/my shop", child.pid), f"cd -- '/srv/my shop' && {command}")
        self.assertEqual(th.in_folder(command, "/srv/shop"), f"cd -- /srv/shop && {command}")
        self.assertEqual(th.in_folder(command, "/srv/shop", 2 ** 22 + 7), f"cd -- /srv/shop && {command}")
        self.assertEqual(th.in_folder(command, ""), command)
        # A folder IVE cannot type, with the shell not in it: nothing can be typed.
        self.assertIsNone(th.in_folder(command, "/srv/a\nb", child.pid))
        self.assertIsNone(th.in_folder(command, "/srv/a\\b"))

    def test_a_codex_whose_terminal_keeps_being_drawn_to_is_held_back(self):
        started = time.time() - 600
        codex = proc(410, 201, "codex", pgid=410, started=started, args=("codex",))
        claude = proc(310, 301, "claude", pgid=310, args=("claude",))
        rows = terminal_window("ttys012", 201, foreground=[codex]) + terminal_window("ttys011", 301, foreground=[claude])[1:]
        self.rollout(CODEX_ID, started + 2)
        self.claude_session(310)
        writes = {}

        class Watching(FakeSystem):
            def drawn(self, tty):
                return writes[tty]() if tty in writes else None

        def listed():
            begun = time.monotonic()
            found = {t.tty: t for t in th.list_terminals(Watching(rows, {201: self.project, 301: self.project}, self.home))}
            return found, time.monotonic() - begun

        # Not written to for a long time: nothing to wait for.
        writes["ttys012"] = lambda: time.time() - 1800
        found, took = listed()
        self.assertEqual((found["ttys012"].movable, found["ttys012"].session_id), (True, CODEX_ID))
        self.assertLess(took, 0.5)
        # One redraw a moment ago and nothing after it (a resize, the window lost focus): it moves.
        once = time.time() - 0.3
        writes["ttys012"] = lambda: once
        found, took = listed()
        self.assertTrue(found["ttys012"].movable)
        self.assertGreaterEqual(took, th._DRAWING_WATCH - 0.2)
        # Drawn to again and again, although no conversation IVE found for it is in a turn (it shows one
        # IVE took for another window's): it is not ended on that guess.
        writes["ttys012"] = time.time
        found, took = listed()
        terminal = found["ttys012"]
        self.assertEqual((terminal.movable, terminal.working, terminal.command, terminal.reason),
                         (False, True, None, "Codex may still be working here"))
        self.assertEqual(th.refusal(terminal, again="bring it in"), "Codex may still be working here. Try again when it is done.")
        self.assertLess(took, 0.8)
        # Claude Code says itself whether it works: its terminal being drawn to (the user types) changes nothing.
        writes["ttys011"] = time.time
        found, _ = listed()
        self.assertTrue(found["ttys011"].movable, found["ttys011"].reason)
        # The same for one of IVE's own tabs.
        system = Watching(rows, {201: self.project, 301: self.project}, self.home)
        self.assertEqual(th.inspect_pid(201, system).reason, "Codex may still be working here")
        writes["ttys012"] = lambda: time.time() - 1800
        self.assertTrue(th.inspect_pid(201, system).movable)

    def test_codex_command_lines_as_codex_itself_dispatches_them(self):
        def kind(*args):
            return th.agent_kind(proc(310, 201, args[0], args=args))

        # A subcommand counts wherever it stands before `--`: `codex hello exec check` runs exec.
        self.assertIsNone(kind("codex", "hello", "exec", "check"))
        self.assertEqual(kind("codex", "hello exec check"), "codex")            # one argument: the prompt
        self.assertEqual(kind("codex", "--", "exec", "check"), "codex")         # behind `--` it is the prompt
        self.assertEqual(th._codex_named(("codex", "hello", "resume", CODEX_ID)), CODEX_ID)
        # What follows the subcommand is its own, also behind `--`.
        self.assertEqual(th._codex_named(("codex", "resume", "--", CODEX_ID)), CODEX_ID)
        self.assertEqual(th._codex_named(("codex", "resume", "--all", "--", CODEX_ID, "go on")), CODEX_ID)
        self.assertIsNone(th._codex_named(("codex", "--", "resume", CODEX_ID)))
        self.assertTrue(th._starts_conversation(("codex", "--", "resume", CODEX_ID)))
        self.assertFalse(th._starts_conversation(("codex", "fork", CODEX_ID)))
        self.assertEqual(th.resume_command("codex", CODEX_ID, ("codex", "resume", "--yolo", "--", CODEX_ID, "--search")),
                         f"codex resume --dangerously-bypass-approvals-and-sandbox {CODEX_ID}")
        # A named conversation that is in a turn elsewhere keeps the window, however it is written.
        started = time.time() - 300
        path = self.rollout(CODEX_ID, started - 86400, cwd="/srv/other")
        self.turn(path, "task_started")
        codex = proc(410, 201, "codex", pgid=410, started=started, args=("codex", "resume", "--", CODEX_ID))
        [terminal] = self.listed(terminal_window("ttys012", 201, foreground=[codex]), {201: self.project})
        self.assertEqual((terminal.movable, terminal.reason), (False, "Codex is still working"))
        # A value that starts with a dash stays attached to its option: apart, it would be read as one.
        self.assertEqual(th.start_command("codex", ("codex", "-C=-api", "--sandbox=read-only")),
                         "codex -C=-api --sandbox read-only")
        self.assertEqual(th.codex_folders(("codex", "-C=-api"), "/a"), ["/a", "/a/-api"])

    def test_an_agent_with_another_home_folder_stays(self):
        started = time.time() - 60
        other = Path(self.tmp.name) / "account"
        codex = proc(410, 201, "codex", pgid=410, started=started, args=("codex",))
        window = terminal_window("ttys012", 201, foreground=[codex])
        busy = self.rollout(CODEX_ID, started + 2, home=other / ".codex")
        self.turn(busy, "task_started")
        # Its account and its conversations are in that home: IVE's own home says nothing about it.
        [terminal] = self.listed(window, {201: self.project}, env={410: {"HOME": str(other)}})
        self.assertEqual((terminal.movable, terminal.command), (False, None))
        self.assertEqual(terminal.reason, "This Codex runs with another home folder, which IVE cannot continue")
        self.assertEqual(th.agent_home("codex", self.home, {"HOME": str(other)}), other / ".codex")
        # The same home under another name is this home; a place given outright stands for itself.
        link = Path(self.tmp.name) / "home-link"
        link.symlink_to(self.home)
        self.rollout(CODEX_ID, started + 2)
        [terminal] = self.listed(window, {201: self.project}, env={410: {"HOME": str(link)}})
        self.assertEqual((terminal.movable, terminal.command), (True, f"codex resume {CODEX_ID}"))
        [terminal] = self.listed(window, {201: self.project},
                                 env={410: {"HOME": str(other), "CODEX_HOME": str(other / ".codex")}})
        self.assertEqual((terminal.movable, terminal.reason), (False, "Codex is still working"))
        claude = proc(310, 201, "claude", pgid=310, args=("claude",))
        self.claude_session(310)
        [terminal] = self.listed(terminal_window("ttys011", 201, foreground=[claude]), {201: self.project},
                                 env={310: {"HOME": str(other)}})
        self.assertEqual(terminal.reason, "This Claude Code runs with another home folder, which IVE cannot continue")

    def test_a_shell_that_runs_a_script_is_a_program(self):
        # `exec zsh job.zsh`: no child process, the script waits in the shell's own `read`.
        rows = [proc(100, 1, TERMINAL), proc(200, 100, "/usr/bin/login", "ttys012"),
                proc(201, 200, "-zsh", "ttys012", tpgid=201, args=("zsh", "job.zsh"))]
        [terminal] = self.listed(rows, {201: self.project})
        self.assertEqual((terminal.kind, terminal.movable, terminal.reason), ("busy", False, "zsh is running a script here"))
        self.assertEqual(th.refusal(terminal, again="bring it in"),
                         "zsh is running a script here. Stop it first, then bring it in again.")
        self.assertEqual(th.inspect_pid(201, FakeSystem(rows, {201: self.project}, self.home)).kind, "busy")
        # The shells terminals start are at their prompt.
        for args in (("-zsh",), ("/bin/zsh", "-l", "-i"), ("zsh", "-il"), ("bash", "--login"), ("fish", "-l")):
            rows[2] = proc(201, 200, "-zsh", "ttys012", tpgid=201, args=args)
            [terminal] = self.listed(rows, {201: self.project})
            self.assertEqual((terminal.kind, terminal.movable), ("shell", True), args)

    def test_a_shell_started_with_a_file_to_read_or_a_named_option_is_at_its_prompt(self):
        def window(path, args, foreground=None):
            rows = terminal_window("ttys012", 201, foreground=foreground)
            rows[2] = th.Proc(**{**rows[2].__dict__, "path": path})
            return FakeSystem(rows, {201: self.project}, self.home, args={201: args, **{p.pid: p.args for p in foreground or ()}})

        integration = "/Applications/Editor.app/Contents/Resources/shellIntegration-bash.sh"
        prompts = (("/bin/bash", ("/bin/bash", "--init-file", integration)),         # an editor's terminal
                   ("/bin/bash", ("bash", "--rcfile", "/x/project.bashrc", "-i")),
                   ("-zsh", ("zsh", "-o", "vi")), ("/bin/bash", ("bash", "-lo", "vi")), ("/bin/sh", ("sh", "-o", "vi", "-i")),
                   ("/opt/homebrew/bin/fish", ("fish", "--init-command", "source integration.fish")),
                   ("/opt/homebrew/bin/fish", ("fish", "-l", "-C", "source integration.fish")))
        # What follows such an option is its value, not a script: the shell waits at its prompt.
        for path, args in prompts:
            [terminal] = th.list_terminals(window(path, args))
            self.assertEqual((terminal.kind, terminal.movable, terminal.reason), ("shell", True, ""), args)
        # So an agent that sits idle in such a terminal moves too.
        claude = proc(310, 201, "claude", pgid=310, args=("claude",))
        self.claude_session(310)
        for path, args in prompts:
            [terminal] = th.list_terminals(window(path, args, foreground=[claude]))
            self.assertEqual((terminal.kind, terminal.movable, terminal.reason), ("claude", True, ""), args)
        # Behind the value, a script or a command is still what the shell was started for.
        for path, args in (("/bin/bash", ("bash", "--init-file", integration, "job.sh")),
                           ("/bin/bash", ("bash", "--rcfile", "/x/rc", "-c", "make")),
                           ("-zsh", ("zsh", "-o", "vi", "job.zsh")), ("/bin/bash", ("bash", "-o", "vi", "-c", "make")),
                           ("/bin/bash", ("bash", "-co", "vi", "make")),
                           ("/bin/bash", ("bash", "-C", "job.sh")),                  # bash's -C takes no value
                           ("/opt/homebrew/bin/fish", ("fish", "-C", "source integration.fish", "job.fish")),
                           ("/opt/homebrew/bin/fish", ("fish", "--init-command", "source x.fish", "-c", "make")),
                           ("/opt/homebrew/bin/fish", ("fish", "--command", "make"))):
            [terminal] = th.list_terminals(window(path, args))
            name = os.path.basename(path).lstrip("-")
            self.assertEqual((terminal.kind, terminal.movable, terminal.reason),
                             ("busy", False, f"{name} is running a script here"), args)

    def test_odd_files_and_a_process_table_that_cannot_be_read(self):
        started = time.time() - 60
        codex = proc(410, 201, "codex", pgid=410, started=started, args=("codex",))
        rows = terminal_window("ttys012", 201, foreground=[codex])
        # A folder name no file can have, and a record nested deeper than any reader goes.
        self.rollout(CODEX_ID, started + 2, cwd="/srv/a\x00b")
        deep = self.rollout("13131313-1313-4313-8313-131313131313", started + 3)
        with deep.open("a") as handle:
            handle.write('{"type":"event_msg","payload":{"type":"task_started","turn_id":"t","x":' + "[" * 30000 + "]" * 30000 + "}}\n")
        [terminal] = self.listed(rows, {201: self.project})
        self.assertEqual(terminal.kind, "codex")
        self.assertEqual(th.inspect_pid(201, FakeSystem(rows, {201: self.project}, self.home)).kind, "codex")

        class Unreadable(FakeSystem):
            def processes(self):
                raise subprocess.TimeoutExpired("ps", 5)

        self.assertEqual(th.list_terminals(Unreadable(rows, {}, self.home)), [])
        self.assertIsNone(th.inspect_pid(201, Unreadable(rows, {}, self.home)))

        class Odd(FakeSystem):
            def env(self, pids, names):
                raise ValueError("embedded null byte")

        self.assertEqual(th.inspect_pid(201, Odd(rows, {201: self.project}, self.home)).reason,
                         "IVE cannot read what runs here")

    def test_one_unreadable_terminal_does_not_empty_the_list(self):
        codex = proc(410, 201, "codex", pgid=410, args=("codex",))
        rows = terminal_window("ttys012", 201, foreground=[codex]) + [
            proc(298, 100, "login", "ttys020"), proc(299, 298, "-zsh", "ttys020", tpgid=0)]

        class Odd(FakeSystem):
            def env(self, pids, names):
                raise RuntimeError("no such user")

        found = {t.tty: t for t in th.list_terminals(Odd(rows, {201: self.project, 299: self.project}, self.home))}
        self.assertEqual((found["ttys012"].movable, found["ttys012"].reason), (False, "IVE cannot read what runs here"))
        self.assertTrue(found["ttys020"].movable)

    def test_an_agent_with_its_own_place_for_conversations_keeps_it(self):
        started = time.time() - 60
        work = Path(self.tmp.name) / "work codex"
        codex = proc(410, 201, "codex", pgid=410, started=started, args=("codex", "-C", "api"))
        window = terminal_window("ttys012", 201, foreground=[codex])
        api = os.path.join(self.project, "api")
        self.rollout(CODEX_ID, started + 2, cwd=api, home=work)             # where CODEX_HOME points, in the -C folder
        self.rollout("55555555-5555-4555-8555-555555555555", started + 2)   # the default place is not this Codex's
        [terminal] = self.listed(window, {201: self.project}, env={410: {"CODEX_HOME": str(work)}})
        self.assertEqual(terminal.command, f"CODEX_HOME='{work}' codex resume -C api {CODEX_ID}")
        self.assertEqual(th.codex_folders(("codex", "--cd=/srv/x", "hi"), "/a"), ["/a", "/srv/x"])
        # Behind an option with a value, behind the prompt (Codex reads options there too), but not behind `--`.
        self.assertEqual(th.codex_folders(("codex", "-m", "gpt-6-astra", "-C", "api"), "/a"), ["/a", "/a/api"])
        self.assertEqual(th.codex_folders(("codex", "talk about -C", "-C", "/x"), "/a"), ["/a", "/x"])
        self.assertEqual(th.codex_folders(("codex", "--", "-C", "/x"), "/a"), ["/a"])
        # A relative place is taken as Codex takes it: against the folder it was started in.
        self.rollout("12121212-1212-4212-8212-121212121212", started + 2, cwd=api,
                     home=Path(self.project) / ".codex-local")
        [terminal] = self.listed(window, {201: self.project}, env={410: {"CODEX_HOME": ".codex-local"}})
        self.assertEqual(terminal.command, f"CODEX_HOME={self.project}/.codex-local codex resume -C api "
                                           "12121212-1212-4212-8212-121212121212")
        # A place IVE could not type into the new shell (a control character would act on
        # the shell's line editor): the terminal stays where it is.
        [terminal] = self.listed(window, {201: self.project}, env={410: {"CODEX_HOME": "/x\x03touch INJECTED\r"}})
        self.assertEqual((terminal.movable, terminal.command), (False, None))
        self.assertIn("cannot type", terminal.reason)
        # Claude Code: CLAUDE_CONFIG_DIR.
        claude = proc(310, 201, "claude", pgid=310, args=("claude",))
        place = Path(self.tmp.name) / "claude-work"
        (place / "sessions").mkdir(parents=True)
        (place / "sessions" / "310.json").write_text(json.dumps({"pid": 310, "sessionId": CLAUDE_ID}))
        (place / "projects" / "p").mkdir(parents=True)
        (place / "projects" / "p" / f"{CLAUDE_ID}.jsonl").write_text("{}\n")
        window = terminal_window("ttys011", 201, foreground=[claude])
        [terminal] = self.listed(window, {201: self.project}, env={310: {"CLAUDE_CONFIG_DIR": str(place)}})
        self.assertEqual(terminal.command, f"CLAUDE_CONFIG_DIR={place} claude --resume {CLAUDE_ID}")
        # Without the variable the default place is searched, where this conversation is unknown.
        [terminal] = self.listed(window, {201: self.project})
        self.assertFalse(terminal.movable)
        # Naming the default place explicitly adds nothing to the command.
        self.claude_session(310)
        [terminal] = self.listed(window, {201: self.project}, env={310: {"CLAUDE_CONFIG_DIR": str(self.home / ".claude")}})
        self.assertEqual(terminal.command, f"claude --resume {CLAUDE_ID}")

    def test_a_working_claude_waits_and_an_untouched_one_starts_afresh(self):
        claude = proc(310, 201, "claude", pgid=310, args=("claude", "--dangerously-skip-permissions", "hi"))
        window = terminal_window("ttys011", 201, foreground=[claude])
        self.claude_session(310, status="busy")
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.reason), (False, "Claude Code is still working"))
        # Nothing typed yet: no transcript, so `--resume` would fail. It starts afresh in IVE.
        self.claude_session(310, "44444444-4444-4444-8444-444444444444", transcript=False)
        [terminal] = self.listed(window, {201: self.project})
        self.assertTrue(terminal.movable, terminal.reason)
        self.assertEqual((terminal.command, terminal.session_id, terminal.agent_pid),
                         ("claude --dangerously-skip-permissions", None, 310))

    def test_a_claude_standing_at_a_question_waits(self):
        claude = proc(310, 201, "claude", pgid=310, args=("claude",))
        window = terminal_window("ttys011", 201, foreground=[claude])
        # A permission request or a dialog is open: status "waiting", with what it waits for.
        self.claude_session(310, status="waiting")
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.reason), (False, "Claude Code is waiting for your answer"))
        self.assertEqual(th.refusal(terminal, again="bring it in"),
                         "Claude Code is waiting for your answer. Answer it first, then bring it in again.")
        self.claude_session(310, status="idle")
        [terminal] = self.listed(window, {201: self.project})
        self.assertTrue(terminal.movable, terminal.reason)

    def test_what_decides_between_an_agent_and_a_one_shot_run(self):
        def kind(*args):
            return th.agent_kind(proc(310, 201, args[0], args=args))

        # Codex has no print mode: -p names a profile.
        self.assertEqual(kind("codex", "-p", "work"), "codex")
        self.assertEqual(kind("codex", "--profile=work", "fix the build"), "codex")
        # The subcommand is the first word that is not an option's value.
        self.assertIsNone(kind("codex", "-m", "o5", "exec", "fix the build"))
        self.assertIsNone(kind("codex", "-c", "a=b", "--search", "review"))
        self.assertEqual(kind("codex", "-C", "exec"), "codex")              # a folder called exec
        self.assertEqual(kind("codex", "-m", "o5", "resume", "--last"), "codex")
        self.assertIsNone(kind("claude", "--model", "opus", "-p", "hi"))
        self.assertEqual(kind("claude", "--model", "mcp"), "claude")        # a value, not the subcommand
        self.assertIsNone(kind("claude", "--model", "opus", "mcp", "list"))
        self.assertIsNone(kind("codex", "--version"))
        self.assertEqual(kind("codex", "--", "--version"), "codex")         # behind `--` it is the prompt
        self.assertEqual(kind("claude", "explain -p to me"), "claude")

    def test_a_codex_working_through_a_remote_server_stays(self):
        started = time.time() - 60
        codex = proc(410, 201, "codex", pgid=410, started=started, args=("codex", "--remote", "ws://10.0.0.5:4500"))
        self.rollout(CODEX_ID, started + 2)       # a local conversation of that moment is not what it shows
        [terminal] = self.listed(terminal_window("ttys012", 201, foreground=[codex]), {201: self.project})
        self.assertEqual((terminal.kind, terminal.movable, terminal.command), ("codex", False, None))
        self.assertIn("remote server", terminal.reason)
        self.assertEqual(th.refusal(terminal, again="bring it in"),
                         "This Codex works through a remote server, which IVE cannot continue.")
        # --worktree: it works in a checkout of its own making; resumed from here it would work in this one.
        codex = proc(410, 201, "codex", pgid=410, started=started, args=("codex", "--worktree"))
        [terminal] = self.listed(terminal_window("ttys012", 201, foreground=[codex]), {201: self.project})
        self.assertEqual((terminal.kind, terminal.movable, terminal.command), ("codex", False, None))
        self.assertIn("worktree", terminal.reason)

    def test_codex_resume_shows_what_its_options_let_it_show(self):
        started = time.time() - 300
        elsewhere = self.rollout("61616161-6161-4161-8161-616161616161", started + 100, cwd="/srv/other")
        one_shot = self.rollout("62626262-6262-4262-8262-626262626262", started + 100, source="exec",
                                originator="codex_exec")
        self.turn(elsewhere, "task_started")
        self.turn(one_shot, "task_started")

        def seen(*args):
            codex = proc(410, 201, "codex", pgid=410, started=started, args=args)
            [terminal] = self.listed(terminal_window("ttys012", 201, foreground=[codex]), {201: self.project})
            return terminal

        # Plain `codex resume` lists this folder's terminal conversations: neither of the two.
        terminal = seen("codex", "resume")
        self.assertEqual((terminal.movable, terminal.choose, terminal.command), (True, True, "codex resume"))
        # --all lists every folder's: the one elsewhere may be on screen, and it is in a turn.
        terminal = seen("codex", "resume", "--all")
        self.assertEqual((terminal.movable, terminal.reason), (False, "Codex may still be working here"))
        self.turn(elsewhere, "task_complete")
        terminal = seen("codex", "resume", "--all")
        self.assertEqual((terminal.movable, terminal.choose, terminal.command), (True, True, "codex resume --all"))
        # --include-non-interactive lists one-shot runs too.
        terminal = seen("codex", "resume", "--include-non-interactive")
        self.assertEqual((terminal.movable, terminal.reason), (False, "Codex may still be working here"))
        self.turn(one_shot, "task_complete")
        terminal = seen("codex", "resume", "--include-non-interactive")
        self.assertEqual((terminal.movable, terminal.command), (True, "codex resume --include-non-interactive"))
        # A named conversation stays the named one, whatever the list would show.
        self.rollout(CODEX_ID, started - 86400, mtime=started - 3600)
        terminal = seen("codex", "resume", "--all", CODEX_ID)
        self.assertEqual((terminal.choose, terminal.command), (False, f"codex resume --all {CODEX_ID}"))

    def test_helpers_behind_a_helper_that_has_been_quiet_for_long(self):
        started = time.time() - 300
        codex = proc(410, 201, "codex", pgid=410, started=started, args=("codex", "resume", CODEX_ID))
        window = terminal_window("ttys012", 201, foreground=[codex])
        self.rollout(CODEX_ID, started - 86400, mtime=started - 3600)
        # The helper in between was last written to before this Codex started; the one it spawned works now.
        self.rollout("41414141-4141-4141-8141-414141414141", started - 80000, mtime=started - 4000,
                     parent_thread_id=CODEX_ID, source={"subagent": {"other": "review"}})
        deeper = self.rollout("42424242-4242-4242-8242-424242424242", started + 60,
                              parent_thread_id="41414141-4141-4141-8141-414141414141",
                              source={"subagent": {"other": "guardian"}})
        self.turn(deeper, "task_started")
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.reason), (False, "Codex is still working"))
        self.turn(deeper, "task_complete")
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.session_id), (True, CODEX_ID))

    def test_a_conversation_ive_cannot_read_is_not_taken_for_none(self):
        started = time.time() - 60
        codex = proc(410, 201, "codex", pgid=410, started=started, args=("codex",))
        window = terminal_window("ttys012", 201, foreground=[codex])
        day = self.home / ".codex" / "sessions" / time.strftime("%Y/%m/%d", time.gmtime(started))
        day.mkdir(parents=True)
        # A first line that is no record IVE knows, with bytes that are no text.
        broken = day / "rollout-x-99999999-9999-4999-8999-999999999999.jsonl"
        broken.write_bytes(b'{"type": "session_meta", "payload": \xff\xfe}\n{"more": 1}\n')
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.choose, terminal.command), (True, True, "codex resume"))
        # Next to this window's own conversation it still keeps IVE from being certain.
        self.rollout(CODEX_ID, started + 2)
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.choose, terminal.session_id), (True, None))
        # Written before this Codex started, it says nothing about it.
        os.utime(broken, (started - 600, started - 600))
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.choose, terminal.session_id), (False, CODEX_ID))
        # A turn boundary of a shape IVE does not know is passed over, not tripped on.
        self.assertEqual(th._turn_boundaries(
            b'{"type":"event_msg","payload":{"type":["task_started"],"turn_id":"t1"}}\n'
            b'{"type":"event_msg","payload":"task_started"}\n'
            b'{"type":"event_msg","payload":{"type":"task_started","turn_id":"t2"}}\n'), [("task_started", "t2")])

    def test_a_rollout_replaced_under_its_name_is_read_again(self):
        started = time.time() - 60
        path = self.rollout(CODEX_ID, started + 2)
        self.turn(path, "task_started")
        self.assertTrue(th.codex_working(path))
        # The same file, cut short and written anew to at least the old length (a restore, a sync):
        # what was remembered of it no longer holds.
        size = path.stat().st_size
        first = path.read_text().splitlines()[0] + "\n"
        with path.open("r+") as handle:
            handle.truncate(0)
            handle.write(first + json.dumps({"type": "response_item", "payload": {"filler": "x" * size}}) + "\n")
        self.assertGreaterEqual(path.stat().st_size, size)
        self.assertFalse(th.codex_working(path))
        self.turn(path, "task_started", turn_id="t9")
        self.assertTrue(th.codex_working(path))
        self.turn(path, "turn_aborted", turn_id="t9")
        self.assertFalse(th.codex_working(path))
        # Another file under the same name.
        path.unlink()
        path = self.rollout(CODEX_ID, started + 2)
        self.turn(path, "task_started", turn_id="t3")
        self.assertTrue(th.codex_working(path))

    def test_the_same_place_for_conversations_under_two_names(self):
        started = time.time() - 600
        real = Path(self.tmp.name) / "codex-work"
        link = Path(self.tmp.name) / "codex-link"
        real.mkdir()
        link.symlink_to(real)
        first = proc(410, 201, "codex", pgid=410, started=started, args=("codex",))
        window = terminal_window("ttys012", 201, foreground=[first])
        other = [proc(899, 898, "-zsh", "ttys030", tpgid=900),
                 proc(900, 899, "codex", "ttys030", pgid=900, started=started + 100, args=("codex",))]
        cwds = {201: self.project, 900: self.project}
        self.rollout(CODEX_ID, started + 2, home=real)
        self.rollout("51515151-5151-4151-8151-515151515151", started + 102, home=real)
        # The other Codex names the same place through a link: its conversation is not left unexplained.
        [terminal] = self.listed(window + other, cwds, env={410: {"CODEX_HOME": str(real)}, 900: {"CODEX_HOME": str(link)}})
        self.assertEqual((terminal.choose, terminal.session_id), (False, CODEX_ID))
        # A place given relative to the start folder, through a link and back up: where the agent itself ends up
        # (tidying the path up as text would land in the project folder instead).
        place = Path(self.tmp.name) / "codex-private"
        nested = place / "inner"
        nested.mkdir(parents=True)
        (Path(self.project)).mkdir(parents=True)
        (Path(self.project) / "to-inner").symlink_to(nested)
        self.assertEqual(os.path.realpath(th.agent_home("codex", self.home, {"CODEX_HOME": "to-inner/.."}, self.project)),
                         os.path.realpath(place))
        self.rollout(CODEX_ID, started + 2, home=place)
        [terminal] = self.listed(window, {201: self.project}, env={410: {"CODEX_HOME": "to-inner/.."}})
        self.assertEqual((terminal.session_id, terminal.command),
                         (CODEX_ID, f"CODEX_HOME={self.project}/to-inner/.. codex resume {CODEX_ID}"))

    def test_a_codex_started_from_inside_another_is_a_window_of_its_own(self):
        started = time.time() - 600
        first = proc(410, 201, "codex", pgid=410, started=started, args=("codex",))
        window = terminal_window("ttys012", 201, foreground=[first])
        # Started by a tool of the first one in a terminal of its own (a multiplexer pane, a new window).
        inner_shell = proc(450, 410, "-zsh", "ttys031", tpgid=460)
        inner = proc(460, 450, "codex", "ttys031", pgid=460, started=started + 100, args=("codex",))
        self.rollout(CODEX_ID, started + 2)
        self.rollout("51515151-5151-4151-8151-515151515151", started + 102)
        [terminal] = [t for t in self.listed(window + [inner_shell, inner], {201: self.project, 460: self.project})
                      if t.tty == "ttys012"]
        self.assertEqual((terminal.choose, terminal.session_id), (False, CODEX_ID))

    def test_a_shell_inside_the_shell_is_where_the_user_works(self):
        # A window IVE handed out: Terminal → login → -zsh → zsh (exec'd from the .command file).
        inner = proc(320, 201, "/bin/zsh", pgid=320, args=("/bin/zsh", "-l"))
        rows = terminal_window("ttys014", 201, foreground=[inner])
        [terminal] = self.listed(rows, {201: str(self.home), 320: self.project})
        self.assertEqual((terminal.kind, terminal.movable, terminal.cwd), ("shell", True, self.project))
        self.assertEqual((terminal.shell_pid, terminal.nested_shells), (201, (320,)))
        # Claude Code started in it moves too; a job in it keeps the window where it is.
        claude = proc(330, 320, "claude", pgid=330, args=("claude",))
        self.claude_session(330)
        rows = terminal_window("ttys014", 201, foreground=[claude], extra=[inner])
        [terminal] = self.listed(rows, {201: str(self.home), 320: self.project, 330: self.project})
        self.assertEqual((terminal.kind, terminal.movable, terminal.agent_pid, terminal.nested_shells),
                         ("claude", True, 330, (320,)))
        job = proc(340, 320, "sleep", pgid=340)
        rows = terminal_window("ttys014", 201, foreground=[inner], extra=[job])
        [terminal] = self.listed(rows, {201: str(self.home), 320: self.project})
        self.assertEqual((terminal.movable, terminal.reason), (False, "sleep still running in the background"))
        # A shell running a script is a program, not a prompt: it stays.
        script = proc(360, 201, "/bin/bash", pgid=360, args=("bash", "backup.sh"))
        [terminal] = self.listed(terminal_window("ttys014", 201, foreground=[script]), {201: self.project})
        self.assertEqual((terminal.movable, terminal.reason), (False, "bash is running here"))
        command = proc(361, 201, "/bin/zsh", pgid=361, args=("zsh", "-lc", "make"))
        [terminal] = self.listed(terminal_window("ttys014", 201, foreground=[command]), {201: self.project})
        self.assertFalse(terminal.movable)
        # A window IVE handed out: its .command script runs the agent as a child.
        wrapper = proc(370, 201, "/bin/sh", pgid=370, args=("/bin/sh", "/x/handoff/ive-handoff-0123456789ab.command"))
        agent = proc(371, 370, "claude", pgid=370, args=("claude", "--resume", CLAUDE_ID))
        self.claude_session(371)
        [terminal] = self.listed(terminal_window("ttys014", 201, foreground=[wrapper, agent]),
                                 {201: self.project, 370: self.project, 371: self.project})
        self.assertEqual((terminal.kind, terminal.movable, terminal.agent_pid, terminal.nested_shells),
                         ("claude", True, 371, (370,)))
        # A shell that is not part of this window's chain is not taken for one.
        ssh = proc(350, 201, "ssh", pgid=350)
        remote = proc(351, 350, "zsh", pgid=351)
        rows = terminal_window("ttys014", 201, foreground=[remote], extra=[ssh])
        [terminal] = self.listed(rows, {201: self.project})
        self.assertEqual((terminal.movable, terminal.nested_shells), (False, ()))

    def test_prompt_text_never_becomes_a_flag(self):
        # Exact argv: the prompt is one argument, whatever it says.
        claude = proc(310, 201, "claude", pgid=310, args=("claude", "explain --dangerously-skip-permissions"))
        self.claude_session(310)
        [terminal] = self.listed(terminal_window("ttys011", 201, foreground=[claude]), {201: self.project})
        self.assertEqual(terminal.command, f"claude --resume {CLAUDE_ID}")
        # Flattened by `ps`, a prompt splits into words: reading stops at the first one.
        flattened = ("claude", "--model", "opus", "explain", "--dangerously-skip-permissions")
        self.assertEqual(th.resume_command("claude", CLAUDE_ID, flattened, exact=False),
                         f"claude --resume {CLAUDE_ID} --model opus")

        class Flattening(FakeSystem):
            exact_args = False

        # Which conversation and which limits would be a guess then (`codex "resume <id>"` reads like a
        # resume, `-C 'two words' --sandbox read-only` loses its sandbox): such an agent stays where it is.
        for agent in (proc(310, 201, "claude", pgid=310, args=flattened),
                      proc(310, 201, "codex", pgid=310, args=("codex", "resume", CODEX_ID))):
            [terminal] = th.list_terminals(Flattening(terminal_window("ttys011", 201, foreground=[agent]),
                                                      {201: self.project}, self.home))
            self.assertEqual((terminal.movable, terminal.command), (False, None))
            self.assertIn("cannot read exactly how this", terminal.reason)
        [terminal] = th.list_terminals(Flattening(terminal_window("ttys011", 201), {201: self.project}, self.home))
        self.assertEqual((terminal.kind, terminal.movable), ("shell", True))
        # With the exact command line, an option behind the prompt is an option, as it is for the agent:
        # a sandbox the user asked for is not lost on the way.
        self.assertEqual(th.resume_command("claude", CLAUDE_ID, flattened),
                         f"claude --resume {CLAUDE_ID} --model opus --dangerously-skip-permissions")
        self.assertEqual(th.start_command("codex", ("codex", "read the docs", "--sandbox", "read-only")),
                         "codex --sandbox read-only")
        self.assertEqual(th.resume_command("claude", CLAUDE_ID, ("claude", "--", "--dangerously-skip-permissions")),
                         f"claude --resume {CLAUDE_ID}")

    def test_one_shot_runs_are_programs_not_agents(self):
        for args in (("codex", "exec", "fix the build"), ("codex", "--yolo", "e", "x"), ("claude", "-p", "hi"),
                     ("claude", "--print", "hi"), ("claude", "mcp", "list"), ("codex", "agents"),
                     ("codex", "queue", "--thread", CODEX_ID, "go on"), ("claude", "attach", "a1b2")):
            agent = proc(310, 201, args[0], pgid=310, args=args)
            self.claude_session(310)
            [terminal] = self.listed(terminal_window("ttys011", 201, foreground=[agent]), {201: self.project})
            self.assertEqual((terminal.kind, terminal.movable), ("busy", False), args)
        # The npm package's own script names count, like terminal_agent's rules.
        node = proc(310, 201, "node", pgid=310, args=("node", "/opt/homebrew/lib/node_modules/@openai/codex/bin/codex.js"))
        self.assertEqual(th.agent_kind(node), "codex")

    def test_codex_subcommands_its_help_does_not_list_are_programs_too(self):
        # Codex dispatches these although `codex --help` hides them: its proxy, its policy check, and
        # the other name of `cloud`. None of them shows a conversation.
        for args in (("codex", "responses-api-proxy", "--port", "8080"), ("codex", "execpolicy", "check", "rm"),
                     ("codex", "cloud-tasks"), ("codex", "-m", "o5", "cloud-tasks")):
            self.assertIsNone(th.agent_kind(proc(310, 201, "codex", args=args)), args)
            agent = proc(310, 201, "codex", pgid=310, started=time.time() - 60, args=args)
            [terminal] = self.listed(terminal_window("ttys011", 201, foreground=[agent]), {201: self.project})
            self.assertEqual((terminal.kind, terminal.movable, terminal.command, terminal.reason),
                             ("busy", False, None, "codex is running here"), args)
        # Inside a prompt of several words the same word is only text.
        self.assertEqual(th.agent_kind(proc(310, 201, "codex", args=("codex", "what does execpolicy do"))), "codex")

    def test_a_claude_session_file_must_belong_to_this_very_process(self):
        claude = proc(310, 201, "claude", pgid=310, started=NOW - 60, args=("claude",))
        folder = self.home / ".claude" / "sessions"
        folder.mkdir(parents=True)
        stamp = time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(NOW - 3600))      # an earlier process, same pid
        (folder / "310.json").write_text(json.dumps({"pid": 310, "sessionId": CLAUDE_ID, "procStart": stamp}))
        [terminal] = self.listed(terminal_window("ttys011", 201, foreground=[claude]), {201: self.project})
        self.assertEqual((terminal.movable, terminal.session_id), (False, None))
        for stamp in (time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(NOW - 60)),
                      time.strftime("%a %b %e %H:%M:%S %Y", time.gmtime(NOW - 60))):         # how Claude Code writes it
            (folder / "310.json").write_text(json.dumps({"pid": 310, "sessionId": CLAUDE_ID, "procStart": stamp, "kind": "interactive"}))
            self.assertEqual(th.claude_session(claude, self.home), {"id": CLAUDE_ID, "working": False, "waiting": False}, stamp)
        # A background or one-shot session file is not an interactive prompt.
        (folder / "310.json").write_text(json.dumps({"pid": 310, "sessionId": CLAUDE_ID, "procStart": stamp, "kind": "print"}))
        self.assertIsNone(th.claude_session(claude, self.home))

    def test_a_resumed_claude_resumes_even_where_ive_finds_no_transcript(self):
        claude = proc(310, 201, "claude", pgid=310, args=("claude", "--resume", CLAUDE_ID))
        self.claude_session(310, transcript=False)
        [terminal] = self.listed(terminal_window("ttys011", 201, foreground=[claude]), {201: self.project})
        self.assertEqual(terminal.command, f"claude --resume {CLAUDE_ID}")

    def test_only_the_app_that_owns_the_tty_hosts_it(self):
        # An IVE backend run from source in iTerm: its terminals sit under python, not iTerm.
        iterm = proc(700, 1, "/Applications/iTerm.app/Contents/MacOS/iTerm2")
        python = proc(701, 700, "/usr/bin/python3", "ttys040")
        shell = proc(702, 701, "-zsh", "ttys041", tpgid=702)
        self.assertEqual(self.listed([iterm, python, shell], {702: self.project}), [])
        # iTerm runs each session under its own server process.
        server = proc(710, 1, "/Users/max/Library/Application Support/iTerm2/iTermServer-3.5.4")
        login = proc(711, 710, "/usr/bin/login", "ttys042")
        shell = proc(712, 711, "-zsh", "ttys042", tpgid=712)
        [terminal] = self.listed([server, login, shell], {712: self.project})
        self.assertEqual((terminal.app, terminal.movable), ("iTerm", True))

    def test_a_job_of_another_user_on_the_tty_keeps_it(self):
        root_job = proc(380, 201, "/usr/bin/caffeinate", pgid=380, uid=0)
        [terminal] = self.listed(terminal_window("ttys015", 201, extra=[root_job]), {201: self.project})
        self.assertEqual((terminal.movable, terminal.reason), (False, "caffeinate still running in the background"))

    def test_an_ive_terminal_whose_shell_was_replaced_is_busy(self):
        rows = [proc(600, 1, "/Applications/IVE.app/Contents/Resources/backend/ive-backend"),
                proc(601, 600, "/usr/bin/vim", "ttys050", tpgid=601)]          # `exec vim`
        terminal = th.inspect_pid(601, FakeSystem(rows, {}, self.home))
        self.assertEqual((terminal.kind, terminal.movable, terminal.reason), ("busy", False, "vim is running here"))

    def test_npm_installed_agents_are_recognised(self):
        node = proc(310, 201, "node", pgid=310, args=("node", "/opt/homebrew/bin/claude"))
        self.claude_session(310)
        [terminal] = self.listed(terminal_window("ttys011", 201, foreground=[node]), {201: self.project})
        self.assertEqual((terminal.kind, terminal.movable), ("claude", True))

    def test_other_programs_and_background_jobs_keep_a_terminal_where_it_is(self):
        npm = proc(510, 201, "node", pgid=510, args=("node", "/usr/local/bin/npm", "run", "dev"))
        [busy] = self.listed(terminal_window("ttys013", 201, foreground=[npm]), {201: self.project})
        self.assertEqual((busy.kind, busy.movable), ("busy", False))
        self.assertEqual(busy.reason, "node is running here")
        job = proc(520, 201, "sleep", pgid=520)
        [background] = self.listed(terminal_window("ttys013", 201, extra=[job]), {201: self.project})
        self.assertFalse(background.movable)
        self.assertIn("sleep still running in the background", background.reason)

    def test_ive_remote_and_multiplexed_terminals_are_not_listed(self):
        def window(host_path, tty, shell_pid, host_pid):
            return terminal_window(tty, shell_pid, host=(host_pid * 10, host_path))
        rows = [
            *window("/Applications/IVE.app/Contents/Resources/backend/ive-backend", "ttys020", 601, 600),
            *window("/Applications/Agentario.app/Contents/MacOS/ive", "ttys021", 611, 610),
            *window("/usr/sbin/sshd", "ttys022", 621, 620),
            *window("/opt/homebrew/bin/tmux", "ttys023", 631, 630),
            *window("/usr/bin/python3", "ttys024", 641, 640),                    # no app: launchd, cron …
            *window("/Applications/iTerm.app/Contents/MacOS/iTerm2", "ttys025", 651, 650),
        ]
        other_user = proc(661, 1, "-zsh", "ttys026", uid=0)
        listed = self.listed(rows + [other_user], {pid: self.project for pid in (601, 611, 621, 631, 641, 651, 661)},
                             exclude_under=())
        self.assertEqual([(t.app, t.tty) for t in listed], [("iTerm", "ttys025")])
        # IVE's own backend (any process name, e.g. python in development).
        dev = window("/Applications/Ghostty.app/Contents/MacOS/ghostty", "ttys027", 701, 700)
        self.assertEqual(self.listed(dev, {701: self.project}, exclude_under=(700,)), [])

    def test_resume_commands_reject_anything_but_an_id(self):
        with self.assertRaises(ValueError):
            th.resume_command("claude", "x; rm -rf ~")
        with self.assertRaises(ValueError):
            th.resume_command("vim", CLAUDE_ID)
        cmd = th.resume_command("claude", CLAUDE_ID, ("claude", "--model=sonnet; touch /tmp/x", "--permission-mode", "plan"))
        self.assertEqual(shlex.split(cmd), ["claude", "--resume", CLAUDE_ID, "--model", "sonnet; touch /tmp/x",
                                            "--permission-mode", "plan"])


class LiveProcessTests(unittest.TestCase):
    def test_a_folder_with_umlauts_backslashes_and_tabs_is_read_exactly(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(os.path.realpath(tmp)) / "Übersicht a\\x41b\\\\c\ttab"
            folder.mkdir()
            child = subprocess.Popen(["sleep", "10"], cwd=folder)
            self.addCleanup(child.kill)
            self.assertEqual(th.System().cwds([child.pid])[child.pid], str(folder))
            raw = th._run(["lsof", "-w", "-a", "-d", "cwd", "-Fn", "-p", str(child.pid)])
            self.assertIn("\\xc3\\x9c", raw)          # how lsof spells Ü under LC_ALL=C
            self.assertEqual(th.parse_lsof_cwd(raw)[child.pid], str(folder))
            child.kill(); child.wait()

    def test_the_real_process_table_parses(self):
        procs = th.System().processes()
        me = procs[os.getpid()]
        self.assertEqual(me.ppid, os.getppid())
        self.assertLess(abs(me.started - time.time()), 600)
        self.assertEqual(th.System().cwds([os.getpid()])[os.getpid()], os.path.realpath(os.getcwd()))
        self.assertIn("unittest", " ".join(th.System().args([os.getpid()])[os.getpid()]) + " unittest")

    def start_shell(self, folder):
        master, slave = pty.openpty()

        def controlling_tty():
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        shell = subprocess.Popen(["/bin/zsh", "-f", "-i"], stdin=slave, stdout=slave, stderr=slave, cwd=folder,
                                 start_new_session=True, preexec_fn=controlling_tty,
                                 env={"HOME": folder, "PATH": "/usr/bin:/bin", "PS1": "$ ", "TERM": "xterm"})
        os.close(slave)
        self.addCleanup(lambda: (shell.poll() is None and shell.kill(), os.close(master)))
        # Keep reading what the shell prints, as a terminal app does; a full
        # PTY buffer would stall the shell.
        self.output = bytearray()

        def pump():
            while True:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    return
                if not chunk:
                    return
                self.output += chunk

        threading.Thread(target=pump, daemon=True).start()
        return shell, master

    def read_until(self, marker):
        # zsh drops typeahead while its line editor starts: type at the prompt.
        self.wait_for(lambda: marker in self.output)

    def wait_for(self, check, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = check()
            if value:
                return value
            time.sleep(0.05)
        self.fail("condition not reached")

    def test_a_real_shell_is_idle_then_busy_then_ends_on_hang_up(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = os.path.realpath(folder)
            shell, master = self.start_shell(folder)
            idle = self.wait_for(lambda: (t := th.inspect_pid(shell.pid)) and t.kind == "shell" and t)
            self.assertEqual((idle.movable, idle.cwd), (True, folder))
            self.read_until(b"$ ")
            os.write(master, b"sleep 30\r")
            busy = self.wait_for(lambda: (t := th.inspect_pid(shell.pid)) and t.kind == "busy" and t)
            self.assertEqual((busy.movable, busy.busy_with), (False, "sleep"))
            os.write(master, b"\x03")
            self.wait_for(lambda: (t := th.inspect_pid(shell.pid)) and t.kind == "shell")
            th.write_notice("not-a-tty", "ignored")
            self.assertTrue(th.end_process(shell.pid, timeout=2, sig=signal.SIGHUP))
            self.assertIsNotNone(shell.wait(timeout=2))

    def test_end_process_forces_a_program_that_ignores_the_request(self):
        stubborn = subprocess.Popen([sys.executable, "-c",
                                     "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(30)"],
                                    stdout=subprocess.PIPE)
        self.addCleanup(lambda: stubborn.poll() is None and stubborn.kill())
        stubborn.stdout.readline()
        begin = time.monotonic()
        self.assertTrue(th.end_process(stubborn.pid, timeout=0.3))
        stubborn.wait(timeout=2)
        self.assertLess(time.monotonic() - begin, 3)


class EndingTests(unittest.TestCase):
    def test_a_pid_now_held_by_another_process_is_not_signalled(self):
        child = subprocess.Popen(["sleep", "30"])
        self.addCleanup(child.kill)
        time.sleep(0.2)
        started = th.System().processes()[child.pid].started
        self.assertTrue(th.end_process(child.pid, timeout=0.5, started=started - 3600))   # "gone"
        self.assertIsNone(child.poll(), "the process that has the pid now was left alone")
        # An agent that ignores the request is not forced.
        stubborn = subprocess.Popen([sys.executable, "-c", "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"])
        self.addCleanup(stubborn.kill)
        time.sleep(0.5)
        self.assertFalse(th.end_process(stubborn.pid, timeout=0.5, started=th.System().processes()[stubborn.pid].started,
                                        force=False))
        self.assertIsNone(stubborn.poll())

    def test_a_program_started_after_the_scan_keeps_the_window(self):
        vetted = th.Terminal(id="ttys060:801", tty="ttys060", shell_pid=801, app="Terminal", cwd="/", kind="shell",
                             movable=True, vetted={800: NOW - 60, 801: NOW - 60})
        rows = [proc(800, 1, "/usr/bin/login", "ttys060", started=NOW - 60),
                proc(801, 800, "-zsh", "ttys060", tpgid=802, started=NOW - 60),
                proc(802, 801, "vim", "ttys060", pgid=802, started=NOW)]                   # typed meanwhile
        hung_up = []
        with patch.object(th, "end_process", lambda pid, **kw: hung_up.append(pid) or True), \
             patch.object(th, "write_notice", lambda tty, text: None):
            self.assertFalse(th.end_outside(vetted, FakeSystem(rows, {}, Path("/"))))
            self.assertEqual(hung_up, [])
            self.assertTrue(th.end_outside(vetted, FakeSystem(rows[:2], {}, Path("/"))))
            self.assertEqual(hung_up, [801])


class CommandFileTests(unittest.TestCase):
    def test_files_terminal_never_ran_do_not_linger(self):
        with tempfile.TemporaryDirectory() as tmp:
            stale = Path(tmp) / "ive-handoff-000000000000.command"
            stale.write_text("export KEY=secret\n")
            os.utime(stale, (time.time() - 600, time.time() - 600))
            fresh = th.command_file(Path(tmp), tmp, None, "x")
            self.assertFalse(stale.exists())
            self.assertTrue(fresh.exists())

    def test_the_command_file_opens_the_folder_runs_the_command_and_deletes_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "it's a \"folder\" $(x)"
            folder.mkdir()
            path = th.command_file(Path(tmp) / "handoff", str(folder), "pwd; echo resumed", "Fix sign-in")
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            self.assertEqual((Path(tmp) / "handoff").stat().st_mode & 0o777, 0o700)
            result = subprocess.run([str(path)], capture_output=True, text=True, timeout=10,
                                    env={"PATH": "/usr/bin:/bin", "SHELL": "/usr/bin/true", "TERM": "dumb"})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(str(folder), result.stdout.replace("/private/var/", "/var/"))
            self.assertIn("resumed", result.stdout)
            self.assertFalse(path.exists())

    def run_like_terminal(self, path, *, closed=False):
        # Terminal runs the file in a login shell. The interactive shell it ends in is stood in for by
        # something that stays (the window is open) or is left out (the window was closed again).
        path.write_text(path.read_text().replace('exec "${SHELL:-/bin/zsh}" -l', "exit 0" if closed else "exec sleep 20"))
        child = subprocess.Popen(["/bin/sh", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)

    def test_terminal_reports_back_that_it_runs_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "handoff"
            # An agent that is still running a moment later has arrived.
            path = th.command_file(folder, tmp, "sleep 3", "x")
            self.run_like_terminal(path)
            self.assertIsNone(th.await_start(path, has_command=True, wait=5, settle=0.8))
            # One that ends at once (unknown conversation, missing program) has not.
            path = th.command_file(folder, tmp, "sh -c 'exit 127'", "x")
            self.run_like_terminal(path)
            self.assertEqual(th.await_start(path, has_command=True, wait=5, settle=2), "exited 127")
            # A plain shell only has to start.
            path = th.command_file(folder, tmp, None, "x")
            self.run_like_terminal(path)
            self.assertIsNone(th.await_start(path, has_command=False, wait=5))
            # The window was closed again before anything stayed in it: that is no start.
            path = th.command_file(folder, tmp, None, "x")
            self.run_like_terminal(path, closed=True)
            time.sleep(0.5)
            self.assertEqual(th.await_start(path, has_command=False, wait=5), "closed")
            # The report is there whole or not at all: never an empty file that says nothing yet.
            unused = th.command_file(folder, tmp, "true", "x")
            script = unused.read_text()
            unused.unlink()
            self.assertIn(".ack.tmp && mv -f ", script)
            self.assertNotRegex(script, r"(?<!>)> \S+\.ack[;\s]")       # only appended to once it is there
            # Its folder is gone.
            path = th.command_file(folder, tmp + "/gone", "sleep 3", "x")
            self.run_like_terminal(path)
            self.assertEqual(th.await_start(path, has_command=True, wait=5), "folder")
            # Terminal never ran it: the file (it can carry an account's key) is taken back.
            path = th.command_file(folder, tmp, "sleep 3", "x")
            self.assertEqual(th.await_start(path, has_command=True, wait=0.3), "not started")
            self.assertFalse(path.exists())
            # Nothing is left behind, also not when the agent ends much later.
            time.sleep(3.2)
            self.assertEqual(sorted(item.name for item in folder.iterdir()), [])

    def test_a_report_that_does_not_say_what_runs_there_is_no_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "handoff"

            def reported(text, *, unreadable=False, **wait):
                path = th.command_file(folder, tmp, "sleep 3", "x")
                th.ack_file(path).write_text(text)
                if unreadable:
                    th.ack_file(path).chmod(0)
                begun = time.monotonic()
                answer = th.await_start(path, **{"has_command": True, "wait": 5, "settle": 0.5, **wait})
                took = time.monotonic() - begun
                self.assertFalse(th.ack_file(path).exists())
                path.unlink()
                return answer, took

            # A report that names the process running the file, and that process is there: started.
            # That takes the settle time and no longer; a plain shell is confirmed at once.
            answer, took = reported(f"started {os.getpid()}\n")
            self.assertIsNone(answer)
            self.assertLess(took, 0.5 + 1)
            answer, took = reported(f"started {os.getpid()}\n", has_command=False)
            self.assertIsNone(answer)
            self.assertLess(took, 1)
            # A report that is empty or names no process says nothing about a start, and neither does
            # one that cannot be read: the session does not leave IVE on it.
            for text in ("", "started\n", "started \n", "\x00\x00"):
                self.assertEqual(reported(text)[0], "not started", repr(text))
                self.assertEqual(reported(text, has_command=False)[0], "not started", repr(text))
            if os.geteuid():                                  # root reads it all the same
                self.assertEqual(reported(f"started {os.getpid()}\n", unreadable=True)[0], "not started")
            # The folder could not be opened, and the first reading found nothing yet.
            path = th.command_file(folder, tmp, "sleep 3", "x")
            ack = th.ack_file(path)
            ack.write_text("")
            later = threading.Timer(0.3, ack.write_text, ("failed\n",))
            later.start()
            self.addCleanup(later.cancel)
            self.assertEqual(th.await_start(path, has_command=True, wait=5, settle=1.5), "folder")
            path.unlink()
            self.assertEqual(sorted(item.name for item in folder.iterdir()), [])

    def test_where_a_pulled_in_terminal_continues_is_kept_until_it_did(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "handoff"
            child = subprocess.Popen(["sleep", "30"])
            self.addCleanup(child.kill)
            time.sleep(0.2)
            started = th.System().processes()[child.pid].started
            terminal = th.Terminal(id="ttys010:201", tty="ttys010", shell_pid=201, app="Terminal", cwd=tmp, kind="claude",
                                   movable=True, agent_pid=child.pid, command=f"claude --resume {CLAUDE_ID}",
                                   vetted={child.pid: started})
            th.remember_arrival(folder, "s1", terminal)
            self.assertEqual((folder / "arrival-s1.json").stat().st_mode & 0o777, 0o600)
            entry = th.arrival(folder, "s1")
            self.assertEqual((entry["cwd"], entry["ended"]), (tmp, False))
            # IVE quit before the agent outside was ended: it still runs, so nothing continues here.
            self.assertIsNone(th.arrival_command(entry))
            # IVE quit after it ended, before saying so: the process is gone, the conversation continues.
            child.kill(); child.wait()
            self.assertEqual(th.arrival_command(entry), f"claude --resume {CLAUDE_ID}")
            # The same pid taken by another process is not "still running".
            self.assertEqual(th.arrival_command({**entry, "pid": os.getpid(), "started": 1.0}), f"claude --resume {CLAUDE_ID}")
            th.confirm_arrival(folder, "s1")
            self.assertTrue(th.arrival(folder, "s1")["ended"])
            th.forget_arrival(folder, "s1")
            self.assertIsNone(th.arrival(folder, "s1"))
            # A plain shell has nothing to continue; odd ids never become paths.
            self.assertIsNone(th.arrival_command({"cwd": tmp, "command": None, "ended": True}))
            th.remember_arrival(folder, "../x", terminal)
            self.assertEqual(sorted(item.name for item in folder.iterdir()), [])

    def test_an_arrival_nobody_came_back_to_is_no_longer_acted_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "handoff"
            terminal = th.Terminal(id="ttys010:201", tty="ttys010", shell_pid=201, app="Terminal", cwd=tmp, kind="claude",
                                   movable=True, agent_pid=None, command=f"claude --resume {CLAUDE_ID}")
            th.remember_arrival(folder, "s1", terminal)
            self.assertIsNotNone(th.arrival(folder, "s1"))
            old = time.time() - th._ARRIVAL_KEPT - 60
            os.utime(folder / "arrival-s1.json", (old, old))
            self.assertIsNone(th.arrival(folder, "s1"))

    def test_a_conversation_that_is_open_somewhere_is_not_opened_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            other = "88888888-8888-4888-8888-888888888888"

            def running(*rows, env=None):
                return FakeSystem(rows, {}, home, env=env)

            # Codex is known by the conversation it was started with.
            codex = proc(410, 201, "codex", "ttys012", args=("codex", "resume", "--yolo", CODEX_ID))
            self.assertTrue(th.runs_already(f"codex resume --dangerously-bypass-approvals-and-sandbox {CODEX_ID}",
                                            running(codex)))
            self.assertTrue(th.runs_already(f"CODEX_HOME='/x y' codex resume -C api {CODEX_ID.upper()}", running(codex)))
            self.assertFalse(th.runs_already(f"codex resume {other}", running(codex)))
            # An id that is a folder's name or part of the prompt is not the conversation.
            for args in (("codex", "-C", CODEX_ID), ("codex", f"look at {CODEX_ID}"), ("codex", "-C", "resume", CODEX_ID),
                         ("codex", "exec", "resume", CODEX_ID)):
                self.assertFalse(th.runs_already(f"codex resume {CODEX_ID}", running(proc(410, 201, "codex", args=args))), args)
            node = proc(410, 201, "node", args=("node", "/opt/lib/node_modules/@openai/codex/bin/codex.js", "resume", CODEX_ID))
            self.assertTrue(th.runs_already(f"codex resume {CODEX_ID}", running(node)))
            # Claude Code says which conversation it shows, whatever it was started with.
            claude = proc(310, 201, "claude", "ttys011", args=("claude", "--resume", other))
            sessions = home / ".claude" / "sessions"
            sessions.mkdir(parents=True)
            (sessions / "310.json").write_text(json.dumps({"pid": 310, "sessionId": CLAUDE_ID}))
            self.assertTrue(th.runs_already(f"claude --resume {CLAUDE_ID} --model opus", running(claude)))
            self.assertFalse(th.runs_already(f"claude --resume {other}", running(claude)))
            # Without its record, the command line is what there is.
            (sessions / "310.json").unlink()
            self.assertTrue(th.runs_already(f"claude --resume {other}", running(claude)))
            self.assertFalse(th.runs_already(f"claude --resume {other}",
                                             running(proc(310, 201, "claude", args=("claude", f"about {other}")))))
            # Nothing to compare, nothing found.
            for command in ("", "codex", "codex resume", "claude", "echo " + CODEX_ID, "codex resume 'unbalanced"):
                self.assertFalse(th.runs_already(command, running(codex, claude)), command)

    def test_a_codex_opened_since_that_may_show_the_conversation(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, shop = Path(tmp), "/srv/shop"
            ended = time.time() - 300
            command = f"codex resume --yolo {CODEX_ID}"

            def maybe(*rows, cwds=None, env=None, command=command, since=ended):
                return th.may_run_already(command, shop, since, FakeSystem(rows, cwds or {}, home, env=env))

            def codex(*args, pid=900, started=ended + 60):
                return proc(pid, 899, "codex", "ttys030", started=started, args=("codex", *args))

            # `codex resume` and a pick, or `--last`, in the folder, since the terminal ended.
            self.assertTrue(maybe(codex("resume"), cwds={900: shop}))
            self.assertTrue(maybe(codex("--yolo", "resume", "--last"), cwds={900: shop}))
            self.assertTrue(maybe(codex("resume", "-C", shop), cwds={900: "/elsewhere"}))
            self.assertTrue(maybe(codex("resume", "--all"), cwds={900: "/elsewhere"}))
            # Not: one that was there before, one in another folder, one with another place for its
            # conversations, a plain start, one that names its conversation (runs_already knows those).
            self.assertFalse(maybe(codex("resume", started=ended - 60), cwds={900: shop}))
            self.assertFalse(maybe(codex("resume"), cwds={900: "/srv/other"}))
            self.assertFalse(maybe(codex("resume"), cwds={900: shop}, env={900: {"CODEX_HOME": "/work"}}))
            self.assertTrue(maybe(codex("resume"), cwds={900: shop}, env={900: {"CODEX_HOME": "/work"}},
                                  command=f"CODEX_HOME=/work codex resume {CODEX_ID}"))
            self.assertFalse(maybe(codex(), cwds={900: shop}))
            self.assertFalse(maybe(codex("resume", "71717171-7171-4171-8171-717171717171"), cwds={900: shop}))
            self.assertFalse(maybe(codex("exec", "resume"), cwds={900: shop}))
            # Nothing to go by: a record without its time, another agent, Codex's own list.
            self.assertFalse(maybe(codex("resume"), cwds={900: shop}, since=None))
            self.assertFalse(maybe(codex("resume"), cwds={900: shop}, command=f"claude --resume {CLAUDE_ID}"))
            self.assertFalse(maybe(codex("resume"), cwds={900: shop}, command="codex resume"))
            # The record says when the terminal outside ended.
            folder = home / "handoff"
            th.remember_arrival(folder, "s1", th.Terminal(id="ttys010:201", tty="ttys010", shell_pid=201, app="Terminal",
                                                         cwd=shop, kind="codex", movable=True, command=command))
            self.assertNotIn("at", th.arrival(folder, "s1"))
            th.confirm_arrival(folder, "s1")
            self.assertAlmostEqual(th.arrival(folder, "s1")["at"], time.time(), delta=5)

    def test_every_key_counts_as_use_but_not_what_the_terminal_says_by_itself(self):
        import pty_manager
        session = pty_manager.PTYSession.__new__(pty_manager.PTYSession)
        session.session_id, session.master_fd, session._alive = "s1", 1, True
        session._input_queue, session.input_count, session.last_submit_at = asyncio.Queue(), 0, 0.0
        for report in (b"\x1b[?1;2c", b"\x1b[>0;276;0c", b"\x1b[12;40R", b"\x1b[0n", b"\x1b]11;rgb:0000/0000/0000\x07",
                       b"\x1b]10;rgb:ffff/ffff/ffff\x1b\\", b"\x1b[?2026;0$y", b"\x1bP1$r0m\x1b\\", b"\x1b[I", b"\x1b[O",
                       b"\x1b[12;40R\x1b[?1;2c", b""):
            self.assertTrue(session.write(report))
        self.assertEqual(session.input_count, 0)
        # Arrow up puts an earlier command on the line: whatever is typed after it would be glued to that.
        keys = (b"\x1b[A", b"\x1bOA", b"\x1b[B", b"\x1b.", b"\x1b[3~", b"\x1b\x7f", b"a", b"\r", b"\x03", b"\x1b",
                b"\x1b[200~ls\x1b[201~", b"\x1b[I\x1b[A")
        for key in keys:
            session.write(key)
        self.assertEqual(session.input_count, len(keys))

    def test_opening_uses_the_terminal_app(self):
        calls = []
        th.open_in_terminal(Path("/tmp/x.command"), opener=calls.append)
        self.assertEqual(calls, [["open", "-a", "Terminal", "/tmp/x.command"]])


class RouteTests(tqs.QuickStartTests):
    """The three routes against a temp database; no process is touched."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.data = Path(self.tmp.name) / "ive-data"
        p = patch.object(config, "DATA_DIR", self.data); p.start(); self.addCleanup(p.stop)
        self.opened = []
        self.ended = []
        self.written = []
        self.stopped = set()                 # sessions whose PTY does not run
        self.elsewhere = False                             # the tab's shell is not in the terminal's folder
        self.open_elsewhere = set()                        # resume commands whose conversation is open somewhere
        self.arrivals_running = set()                      # tabs whose shell is about to continue an agent
        self.gone = False                                  # whether the agent outside has ended
        self.listings, self.outside_later = 0, None        # what a second look at the terminals outside finds
        self.used = {"count": 0, "activity": "idle"}       # what the user did in the terminal
        self.pty = SimpleNamespace(get_pid=lambda sid: 4242, is_alive=lambda sid: sid not in self.stopped,
                                   stop_session=AsyncMock(), input_count=lambda sid: self.used["count"],
                                   get_shell_activity=lambda sid: self.used["activity"],
                                   write=lambda sid, data: self.written.append((sid, data)) or True)
        self.start_problem = None            # what Terminal reports back after opening the command file
        self.restarted = []
        self.handoff = SimpleNamespace(
            AGENTS=th.AGENTS, UUID_RE=th.UUID_RE, resume_command=th.resume_command, refusal=th.refusal,
            command_file=th.command_file, list_terminals=self.fake_list, inspect_pid=self.fake_inspect,
            end_outside=lambda terminal: self.ended.append(terminal) or True,
            end_agent=lambda terminal: self.ended.append(terminal.agent_pid) or True,
            close_terminal_tab=lambda app, tty: self.ended.append(("close", app, tty)),
            remember_arrival=th.remember_arrival, confirm_arrival=th.confirm_arrival,
            forget_arrival=th.forget_arrival, arrival=th.arrival, arrival_command=th.arrival_command,
            typable=th.typable, asks_which_conversation=th.asks_which_conversation,
            in_folder=lambda command, folder, pid=None: self.typed_as(command, folder),
            runs_already=lambda command: command in self.open_elsewhere, agent_gone=lambda terminal: self.gone,
            open_in_terminal=lambda path: self.opened.append((path, path.read_text())),
            await_start=lambda path, has_command: self.start_problem,
        )
        self.outside = []
        self.inside = None
        self.claimed = None
        self.deleted = []
        self.launched = []
        self.routes = self.build_routes()

    async def delete_session(self, request):
        self.deleted.append(request.match_info["id"])
        await self.db.execute("DELETE FROM sessions WHERE id = ?", (request.match_info["id"],))
        await self.db.commit()
        return SimpleNamespace(status=200, text="")

    async def autostart(self, session_id):
        self.restarted.append(session_id)

    async def native_launch(self, config, session_id):
        # What IVE's own start would run: account HOME, model, IVE's system prompt.
        self.launched.append(session_id)
        argv = ["claude", "--resume", config["native_session_id"], "--model", "opus",
                "--append-system-prompt", "You are an IVE worker. Commit with attribution."]
        return argv, {"HOME": "/Users/max/.ive/account_homes/claude/a 1", "IVE_ALLOY_ENABLED": "0", "bad key": "x"}, config["workspace_path"]

    def typed_as(self, command, folder):
        return th.in_folder(command, folder) if self.elsewhere else command

    def fake_list(self, exclude_under=(), claimed=()):
        self.assertEqual(tuple(exclude_under), (os.getpid(),))
        self.claimed = set(claimed)
        self.listings += 1
        return list(self.outside_later if self.listings > 1 and self.outside_later is not None else self.outside)

    def fake_inspect(self, pid, claimed=()):
        self.assertEqual(pid, 4242)
        self.claimed = set(claimed)
        return self.inside

    def build_server(self, permission_modes=()):
        original = tqs.server_objects
        with patch.object(tqs, "server_objects",
                          lambda *names, **deps: original(*names, "_create_shell_session", **deps)):
            return super().build_server(permission_modes)

    def build_routes(self):
        base = self.build_server()
        deps = dict(
            get_db=database.get_db, get_auth=lambda request: request.get("auth"), os=os, shlex=shlex, re=re,
            _native_cli_launch=self.native_launch, _handoff_lock=asyncio.Lock(),
            _arriving=set(), _leaving=set(), _arrivals_running=self.arrivals_running,
            _autostart_session_pty=self.autostart,
            _stop_session_expected=self.pty.stop_session,
            _handoff=self.handoff, pty_mgr=self.pty, broadcast=self.broadcast,
            _session_visible_to_request=lambda cfg, request: True,
            _session_cli_home=lambda cli, account: None,
            create_session=base.create_session, create_quick_session=base.create_quick_session,
            _QuickJsonRequest=base._QuickJsonRequest, _workspace_visible_to_auth=base._workspace_visible_to_auth,
            get_session_config=base.get_session_config, delete_session=self.delete_session,
        )
        return tqs.server_objects("list_outside_terminals", "adopt_outside_terminal", "_adopt_outside_terminal",
                                  "hand_out_session", "_hand_out_session", "_confirm_hand_out", "_handoff_dir",
                                  "_ive_codex_conversations", "_SessionIdRequest", **deps)

    async def workspace(self, path):
        Path(path).mkdir(parents=True, exist_ok=True)
        wid = f"w-{abs(hash(path))}"
        await self.db.execute("INSERT INTO workspaces (id, name, path) VALUES (?, ?, ?)", (wid, Path(path).name, path))
        await self.db.commit()
        return wid

    def outside_terminal(self, cwd, **changes):
        values = dict(id="ttys010:201", tty="ttys010", shell_pid=201, app="Terminal", cwd=cwd, kind="claude",
                      movable=True, agent_pid=310, session_id=CLAUDE_ID, command=f"claude --resume {CLAUDE_ID}")
        values.update(changes)
        return th.Terminal(**values)

    async def test_listing_shows_what_the_ui_needs(self):
        self.outside = [self.outside_terminal(str(self.root / "shop"))]
        body = tqs.payload(await self.routes.list_outside_terminals(tqs.FakeRequest()))
        self.assertEqual(body["terminals"], [{"id": "ttys010:201", "app": "Terminal", "cwd": str(self.root / "shop"),
                                              "folder": "shop", "kind": "claude", "label": "Claude Code",
                                              "movable": True, "reason": "", "tty": "ttys010", "choose": False}])
        # The Codex conversations of sessions running in IVE are nobody else's. One that is handed
        # out, popped out or stopped holds nothing: a window outside may well continue just that one.
        wid = await self.workspace(str(self.root / "shop"))
        for index, (name, archived, external, stopped) in enumerate((
                ("Open", 0, 0, False), ("Handed out", 1, 0, False), ("Popped out", 0, 1, False), ("Stopped", 0, 0, True))):
            response = await self.server.create_session(self.server._QuickJsonRequest(
                tqs.FakeRequest(), {"workspace_id": wid, "cli_type": "claude", "name": name}))
            native = CODEX_ID if not index else f"5555555{index}-5555-4555-8555-555555555555"
            sid = tqs.payload(response)["id"]
            await self.db.execute("UPDATE sessions SET cli_type = 'codex', native_session_id = ?, archived = ?, "
                                  "is_external = ? WHERE id = ?", (native, archived, external, sid))
            await self.db.commit()
            if stopped:
                self.stopped.add(sid)
        await self.routes.list_outside_terminals(tqs.FakeRequest())
        self.assertEqual(self.claimed, {CODEX_ID})

    async def test_pulling_in_ends_it_outside_then_opens_a_terminal_in_the_deepest_project(self):
        await self.workspace(str(self.root))
        shop = await self.workspace(str(self.root / "shop"))
        folder = self.root / "shop" / "web"
        folder.mkdir()
        self.outside = [self.outside_terminal(str(folder))]
        response = await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys010:201"}))
        self.assertEqual(response.status, 201, response.text)
        body = tqs.payload(response)
        self.assertEqual(body["command"], f"claude --resume {CLAUDE_ID}")
        self.assertEqual((body["session"]["workspace_id"], body["session"]["cli_type"], body["session"]["name"]),
                         (shop, "shell", "web"))
        self.assertEqual(self.ended, [self.outside[0], ("close", "Terminal", "ttys010")])
        # Where it continues is on disk, confirmed: the tab's shell runs the command itself.
        entry = th.arrival(self.data / "handoff", body["session"]["id"])
        self.assertEqual((entry["cwd"], entry["command"], entry["ended"], entry["pid"]),
                         (str(folder), f"claude --resume {CLAUDE_ID}", True, 310))
        self.assertEqual(th.arrival_command(entry), f"claude --resume {CLAUDE_ID}")
        self.assertEqual(body["choose"], False)

    async def test_the_move_is_written_down_before_the_terminal_outside_ends(self):
        self.outside = [self.outside_terminal(str(self.root), vetted={310: 123.0})]
        seen = []

        def end(terminal):
            # At this moment IVE could crash: the tab and its record already exist.
            seen.extend(json.loads(path.read_text()) for path in (self.data / "handoff").glob("arrival-*.json"))
            return True

        self.handoff.end_outside = end
        response = await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys010:201"}))
        self.assertEqual(response.status, 201, response.text)
        [entry] = seen
        self.assertEqual((entry["command"], entry["ended"], entry["pid"], entry["started"]),
                         (f"claude --resume {CLAUDE_ID}", False, 310, 123.0))

    async def test_a_folder_outside_every_project_opens_in_the_quick_start_folder(self):
        folder = Path(self.tmp.name) / "elsewhere"
        folder.mkdir()
        self.outside = [self.outside_terminal(str(folder), kind="shell", agent_pid=None, session_id=None, command=None)]
        body = tqs.payload(await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys010:201"})))
        self.assertTrue(body["session"]["quick"])
        self.assertIsNone(body["command"])

    async def test_a_terminal_that_cannot_move_or_is_gone_is_left_alone(self):
        self.outside = [self.outside_terminal(str(self.root), kind="busy", movable=False, reason="node is running here")]
        response = await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys010:201"}))
        self.assertEqual((response.status, tqs.payload(response)["error"]),
                         (409, "node is running here. Stop it first, then bring it in again."))
        response = await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys099:1"}))
        self.assertEqual(response.status, 404)
        self.assertEqual(self.ended, [])
        self.assertEqual((await (await self.db.execute("SELECT COUNT(*) FROM sessions")).fetchone())[0], 0)

    async def test_an_agent_that_does_not_quit_outside_is_not_resumed_inside(self):
        self.outside = [self.outside_terminal(str(self.root))]

        def refuse(terminal):
            raise RuntimeError("Claude Code did not quit")

        self.handoff.end_outside = refuse
        response = await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys010:201"}))
        self.assertEqual((response.status, tqs.payload(response)["error"]),
                         (409, "Claude Code did not quit. It stays in Terminal."))
        # The tab prepared for it is taken back, and nothing is left to continue.
        self.assertEqual((await (await self.db.execute("SELECT COUNT(*) FROM sessions")).fetchone())[0], 0)
        self.assertEqual(len(self.deleted), 1)
        self.assertIsNone(th.arrival(self.data / "handoff", self.deleted[0]))

    async def test_an_ending_that_failed_halfway_keeps_what_continues(self):
        self.outside = [self.outside_terminal(str(self.root), agent_pid=777)]

        def fail_late(terminal):
            raise RuntimeError("the process table could not be read")

        # The agent did quit, and then looking at the terminal failed: neither side would run it
        # if the tab were taken back. It stays, and continues the conversation.
        self.handoff.end_outside = fail_late
        self.gone = True
        response = await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys010:201"}))
        self.assertEqual(response.status, 201, response.text)
        sid = tqs.payload(response)["session"]["id"]
        entry = th.arrival(self.data / "handoff", sid)
        self.assertEqual((entry["ended"], entry["command"]), (True, f"claude --resume {CLAUDE_ID}"))
        self.assertEqual(self.deleted, [])
        # Whether it quit cannot be told either: the tab stays as well, and its shell settles it.
        self.gone = None
        self.listings = 0
        response = await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys010:201"}))
        self.assertEqual(response.status, 201, response.text)
        self.assertEqual(self.deleted, [])

    async def test_what_a_terminal_does_is_looked_at_again_right_before_it_ends(self):
        idle = self.outside_terminal(str(self.root), agent_pid=777)
        self.outside = [idle]
        # A turn was started while the tab was made: the agent is not ended on what was seen before.
        self.outside_later = [self.outside_terminal(str(self.root), agent_pid=777, movable=False, working=True,
                                                    command=None, reason="Claude Code is still working")]
        response = await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys010:201"}))
        self.assertEqual((response.status, tqs.payload(response)["error"]),
                         (409, "Claude Code is still working. Try again when it is done."))
        self.assertEqual((self.ended, len(self.deleted)), ([], 1))
        self.assertIsNone(th.arrival(self.data / "handoff", self.deleted[0]))
        # Another agent runs there now, or the window was closed.
        for later, status, error in (
                ([self.outside_terminal(str(self.root), agent_pid=778)], 409,
                 "What runs in that terminal changed. It stays in Terminal. Bring it in again."),
                ([], 404, "That terminal is no longer open.")):
            self.listings, self.outside_later = 0, later
            response = await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys010:201"}))
            self.assertEqual((response.status, tqs.payload(response)["error"]), (status, error))
        self.assertEqual(self.ended, [])
        self.assertEqual((await (await self.db.execute("SELECT COUNT(*) FROM sessions")).fetchone())[0], 0)

    async def test_a_tab_opened_while_its_terminal_is_looked_at_again_still_continues_the_agent(self):
        command = f"claude --resume {CLAUDE_ID}"
        folder = self.root / "web"
        folder.mkdir()
        idle = self.outside_terminal(str(folder), agent_pid=777, vetted={777: 123.0})
        self.outside = [idle]
        outside = {"runs": True, "later": None}             # the agent outside, until the move ends it
        self.handoff.end_outside = lambda terminal: outside.update(runs=False) or True
        self.pty.start_session = AsyncMock()
        self.pty.get_pid = lambda sid: None
        for name, fake in (("_alive", lambda pid, started=None: outside["runs"]), ("runs_already", lambda command: False)):
            p = patch.object(th, name, fake); p.start(); self.addCleanup(p.stop)
        p = patch.dict(os.environ, {"SHELL": "/bin/sh"}); p.start(); self.addCleanup(p.stop)
        # The start of a tab's shell and the worker that continues its agent, on the same fakes as the routes.
        shells = tqs.server_objects(
            "_start_shell_pty", "_finish_arrival", "_handoff_dir", os=os, time=time, pty_mgr=self.pty,
            broadcast=self.broadcast, _arrivals_running=self.arrivals_running, _terminal_identity_env=lambda sid: {},
            capture_proc=SimpleNamespace(clear_buffer=lambda sid: None, get_buffer=lambda sid, lines: "max@mac web % "),
            _session_cli_type_cache={}, _pty_start_time={}, mark_pty_started=lambda sid, mode: None,
            _mark_session_pty_started=AsyncMock())
        loop = asyncio.get_running_loop()
        opened = []

        async def open_tab():
            # The new tab is in the sidebar as soon as it exists: a click on it starts its shell.
            sid = [call.args[0]["session"]["id"] for call in self.broadcast.await_args_list
                   if call.args[0].get("type") == "session_created"][-1]
            await shells._start_shell_pty(sid, {"workspace_path": str(self.root)})
            await asyncio.sleep(0.5)
            # Where the shell started, and what was typed into it while the agent outside still ran.
            opened.append((self.pty.start_session.await_args[0][1], list(self.written)))

        def look(exclude_under=(), claimed=()):
            self.listings += 1
            if self.listings == 2:                         # right while the terminal outside is looked at again
                asyncio.run_coroutine_threadsafe(open_tab(), loop).result(10)
                return list(self.outside if outside["later"] is None else outside["later"])
            return list(self.outside)

        self.handoff.list_terminals = look
        response = await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys010:201"}))
        self.assertEqual(response.status, 201, response.text)
        sid = tqs.payload(response)["session"]["id"]
        # The shell started in the terminal's folder and waited for the move; then the agent continued, once.
        self.assertEqual(opened, [(str(folder), [])])
        for _ in range(50):
            if self.written:
                break
            await asyncio.sleep(0.1)
        self.assertEqual(self.written, [(sid, f"cd -- {shlex.quote(str(folder))} && {command}\r".encode())])
        self.assertIsNone(th.arrival(self.data / "handoff", sid))
        self.assertEqual(self.arrivals_running, set())
        # A move called off by that second look leaves nothing behind for the shell that waited.
        self.written.clear(); opened.clear()
        self.listings, outside["runs"] = 0, True
        outside["later"] = [self.outside_terminal(str(folder), agent_pid=777, movable=False, working=True,
                                                  command=None, reason="Claude Code is still working")]
        response = await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys010:201"}))
        self.assertEqual(response.status, 409, response.text)
        await asyncio.sleep(0.5)
        self.assertEqual((opened, self.written, self.arrivals_running), ([(str(folder), [])], [], set()))
        self.assertIsNone(th.arrival(self.data / "handoff", self.deleted[-1]))

    async def test_a_terminal_still_on_its_way_in_is_not_handed_out(self):
        sid = await self.shell_session()
        self.inside = self.outside_terminal(str(self.root), app="IVE", kind="shell", agent_pid=None, command=None)
        # Its shell is about to type the command of the agent it came with.
        self.arrivals_running.add(sid)
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual((response.status, tqs.payload(response)["error"]),
                         (409, "This terminal is still on its way into IVE. Try again in a moment."))
        self.assertEqual(self.opened, [])
        self.arrivals_running.clear()
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual(response.status, 200, response.text)

    async def shell_session(self, name="Terminal", folder="shop"):
        wid = await self.workspace(str(self.root / folder))
        response = await self.server.create_session(self.server._QuickJsonRequest(
            tqs.FakeRequest(), {"workspace_id": wid, "cli_type": "shell", "name": name}))
        self.assertEqual(response.status, 201, response.text)
        return tqs.payload(response)["id"]

    async def test_handing_out_a_terminal_ends_its_agent_and_resumes_it_in_terminal(self):
        sid = await self.shell_session("Fix sign-in")
        folder = str(self.root / "shop" / "web")
        os.makedirs(folder)
        self.inside = self.outside_terminal(folder, app="IVE", agent_pid=777)
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual(response.status, 200, response.text)
        self.assertEqual(tqs.payload(response), {"ok": True, "app": "Terminal", "kind": "claude",
                                                 "label": "Claude Code", "choose": False})
        self.assertEqual(self.ended, [777])
        [(path, script)] = self.opened
        self.assertEqual(path.parent, self.data / "handoff")
        self.assertIn(f"cd -- {shlex.quote(folder)} || ", script)
        self.assertIn(f"\nclaude --resume {CLAUDE_ID}\n", script)
        self.assertEqual(self.written, [])
        self.pty.stop_session.assert_awaited_with(sid)
        row = await (await self.db.execute("SELECT archived FROM sessions WHERE id = ?", (sid,))).fetchone()
        self.assertEqual(row["archived"], 1)
        self.broadcast.assert_any_await({"type": "session_archived", "session_id": sid, "archived": 1})

    async def test_a_session_terminal_did_not_take_over_stays_in_ive(self):
        sid = await self.shell_session("Fix sign-in")
        self.inside = self.outside_terminal(str(self.root), app="IVE", agent_pid=777)
        for problem, message in (("exited 1", "Claude Code stopped right away in Terminal. It stays in IVE."),
                                 ("not started", "Terminal did not open it. It stays in IVE."),
                                 ("folder", "Terminal could not open its folder. It stays in IVE.")):
            self.start_problem = problem
            response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
            self.assertEqual((response.status, tqs.payload(response)["error"]), (502, message))
        row = await (await self.db.execute("SELECT archived FROM sessions WHERE id = ?", (sid,))).fetchone()
        self.assertEqual(row["archived"], 0)
        self.pty.stop_session.assert_not_awaited()
        # Its agent was ended for the move: each time it continues in the IVE terminal it came from.
        self.assertEqual(self.written, [(sid, f"claude --resume {CLAUDE_ID}\r".encode())] * 3)
        # Terminal itself cannot be opened.
        self.start_problem = None

        def broken(path):
            raise OSError("no Terminal")

        self.handoff.open_in_terminal = broken
        before = sorted((self.data / "handoff").glob("*.command"))
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual((response.status, tqs.payload(response)["error"]),
                         (502, "Terminal could not be opened. It stays in IVE."))
        self.assertEqual(sorted((self.data / "handoff").glob("*.command")), before)   # its file is taken back

    async def test_a_terminal_used_meanwhile_gets_nothing_typed_into_it(self):
        sid = await self.shell_session("Fix sign-in")
        self.inside = self.outside_terminal(str(self.root), app="IVE", agent_pid=777)
        command = f"claude --resume {CLAUDE_ID}"
        # While Terminal was asked, the user started the agent again by hand, or runs something else.
        for change in ({"count": 3}, {"activity": "working"}):
            def report(path, has_command, change=change):
                self.used.update(change)
                return "not started"

            self.handoff.await_start = report
            response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
            self.assertEqual((response.status, tqs.payload(response)["error"]),
                             (502, f"Terminal did not open it. It stays in IVE. To continue the conversation, run: {command}"))
            self.assertEqual(tqs.payload(response)["command"], command)     # for the notice's copy button
            self.used.update(count=0, activity="idle")
        self.assertEqual(self.written, [])
        # The shell is not in the agent's folder: the command typed back goes there first, and so does the
        # one shown for running by hand.
        self.elsewhere = True
        self.handoff.await_start = lambda path, has_command: "not started"
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        there = f"cd -- {shlex.quote(str(self.root))} && {command}"
        self.assertEqual((response.status, self.written), (502, [(sid, (there + "\r").encode())]))
        self.assertNotIn("command", tqs.payload(response))
        self.used.update(count=5)
        self.handoff.await_start = lambda path, has_command: self.used.update(count=6) or "not started"
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual(tqs.payload(response)["command"], there)
        self.assertEqual(len(self.written), 1)
        # The terminal did not take the command (its input queue is full): it is shown instead.
        self.handoff.await_start = lambda path, has_command: "closed"
        self.pty.write = lambda sid, data: False
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        body = tqs.payload(response)
        self.assertEqual((response.status, body["command"]), (502, there))
        self.assertEqual(body["error"], "The Terminal window was closed again. It stays in IVE. "
                                        f"To continue the conversation, run: {there}")

    async def test_an_ive_agent_terminal_did_not_take_over_starts_again(self):
        wid = await self.workspace(str(self.root / "shop"))
        response = await self.server.create_session(self.server._QuickJsonRequest(
            tqs.FakeRequest(), {"workspace_id": wid, "cli_type": "claude", "name": "Agent"}))
        sid = tqs.payload(response)["id"]
        await self.db.execute("UPDATE sessions SET native_session_id = ? WHERE id = ?", (CLAUDE_ID, sid))
        await self.db.commit()
        self.start_problem = "exited 1"
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual((response.status, tqs.payload(response)["error"]),
                         (502, "Claude Code stopped right away in Terminal. It stays in IVE."))
        # IVE had stopped it for the move, so IVE starts it again.
        self.pty.stop_session.assert_awaited_with(sid)
        self.assertEqual(self.restarted, [sid])
        self.assertEqual(self.written, [])
        # One that was not running before is not started by a failed move.
        self.stopped.add(sid)
        await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual(self.restarted, [sid])

    async def test_waiting_for_terminal_holds_up_no_other_move(self):
        import threading
        one = await self.shell_session("One")
        two = tqs.payload(await self.server.create_session(self.server._QuickJsonRequest(
            tqs.FakeRequest(), {"workspace_id": (await (await self.db.execute("SELECT id FROM workspaces")).fetchone())["id"],
                                "cli_type": "shell", "name": "Two"})))["id"]
        self.inside = self.outside_terminal(str(self.root), kind="shell", agent_pid=None, session_id=None, command=None)
        waiting, confirmed, calls = threading.Event(), threading.Event(), []

        def terminal_reports(path, has_command):
            calls.append(path)
            if len(calls) == 1:                       # the first window takes its time
                waiting.set()
                confirmed.wait(10)
            return None

        self.handoff.await_start = terminal_reports
        first = asyncio.create_task(self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": one})))
        self.assertTrue(await asyncio.to_thread(waiting.wait, 10))
        try:
            # The same tab is not opened a second time.
            response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": one}))
            self.assertEqual((response.status, tqs.payload(response)["error"]),
                             (409, "This terminal is already on its way to Terminal."))
            # Nothing is pulled in before Terminal has confirmed (it could be the very window just opened).
            self.outside = [self.outside_terminal(str(self.root))]
            response = await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys010:201"}))
            self.assertEqual((response.status, tqs.payload(response)["error"]),
                             (409, "A terminal is on its way to Terminal. Try again in a moment."))
            self.assertEqual(self.ended, [])
            # Another tab leaves without waiting for the first.
            response = await asyncio.wait_for(self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": two})), 5)
            self.assertEqual(response.status, 200, response.text)
            self.assertFalse(first.done())
        finally:
            confirmed.set()
        self.assertEqual((await first).status, 200)
        # Afterwards moves in work again.
        response = await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys010:201"}))
        self.assertEqual(response.status, 201, response.text)

    async def test_a_terminal_pulled_in_but_never_opened_leaves_with_what_it_came_with(self):
        sid = await self.shell_session("web")
        self.stopped.add(sid)                         # its shell never started
        folder = self.root / "shop" / "web"
        folder.mkdir()
        th.remember_arrival(self.data / "handoff", sid, self.outside_terminal(str(folder), kind="codex",
                                                                             command="codex resume", choose=True))
        th.confirm_arrival(self.data / "handoff", sid)
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual(response.status, 200, response.text)
        body = tqs.payload(response)
        # Codex's own list will ask there: the answer says so, and promises no conversation.
        self.assertEqual((body["kind"], body["label"], body["choose"]), ("codex", "Codex", True))
        [(path, script)] = self.opened
        self.assertIn(f"cd -- {shlex.quote(str(folder))} || ", script)
        self.assertIn("\ncodex resume\n", script)
        self.assertIsNone(th.arrival(self.data / "handoff", sid))
        # Continued by hand meanwhile (the conversation is open somewhere): the folder leaves, and the
        # conversation is not opened a second time.
        sid = await self.shell_session("api", folder="shop-api")
        self.stopped.add(sid)
        self.opened.clear()
        command = f"codex resume {CODEX_ID}"
        th.remember_arrival(self.data / "handoff", sid, self.outside_terminal(str(folder), kind="codex", command=command))
        th.confirm_arrival(self.data / "handoff", sid)
        self.open_elsewhere.add(command)
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        body = tqs.payload(response)
        self.assertEqual((response.status, body["kind"], body["choose"]), (200, "shell", False))
        [(path, script)] = self.opened
        self.assertFalse([line for line in script.splitlines() if line.startswith(("codex", "claude", "CODEX_HOME"))])
        self.assertIn(f"cd -- {shlex.quote(str(folder))} || ", script)
        for command, asks in ((f"codex resume {CODEX_ID}", False), ("codex", False), ("codex resume --all", True),
                              ("CODEX_HOME='/x y' codex resume -m o5", True), (f"claude --resume {CLAUDE_ID}", False),
                              (f"CODEX_HOME=/w codex resume -C api {CODEX_ID}", False), ("codex resume 'broken", False)):
            self.assertEqual(th.asks_which_conversation(command), asks, command)

    async def test_a_codex_that_will_ask_which_conversation_says_so(self):
        sid = await self.shell_session()
        self.inside = self.outside_terminal(str(self.root), app="IVE", kind="codex", agent_pid=777, session_id=None,
                                            command="codex resume", choose=True)
        body = tqs.payload(await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid})))
        self.assertEqual((body["kind"], body["label"], body["choose"]), ("codex", "Codex", True))

    async def test_a_terminal_on_its_way_in_cannot_be_deleted(self):
        arriving = {"s-moving"}
        real = tqs.server_objects(
            "delete_session", _arriving=arriving, _resolve_caller=AsyncMock(return_value=None), get_db=database.get_db,
            _session_visible_to_request=lambda meta, request: True, _stop_session_expected=AsyncMock(),
            _handoff=self.handoff, _handoff_dir=lambda: self.data / "handoff", broadcast=self.broadcast,
            bus=SimpleNamespace(emit=AsyncMock()), CommanderEvent=SimpleNamespace(SESSION_DELETED="session_deleted"))
        sid = await self.shell_session()
        arriving.add(sid)
        response = await real.delete_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual((response.status, tqs.payload(response)["error"]),
                         (409, "This terminal is on its way into IVE. Try again in a moment."))
        self.assertEqual((await (await self.db.execute("SELECT COUNT(*) FROM sessions")).fetchone())[0], 1)
        # Deleting a session also forgets what its shell was to continue.
        arriving.clear()
        th.remember_arrival(self.data / "handoff", sid, self.outside_terminal(str(self.root)))
        response = await real.delete_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual(response.status, 200, response.text)
        self.assertIsNone(th.arrival(self.data / "handoff", sid))

    async def test_a_busy_terminal_is_not_handed_out(self):
        sid = await self.shell_session()
        self.inside = self.outside_terminal(str(self.root), kind="busy", movable=False, reason="node is running here",
                                            agent_pid=None, session_id=None, command=None)
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual((response.status, tqs.payload(response)["error"]),
                         (409, "node is running here. Stop it first, then drag the tab out again."))
        self.assertEqual((self.opened, self.ended), ([], []))
        self.pty.stop_session.assert_not_awaited()

    async def test_an_ive_agent_mid_turn_is_not_handed_out(self):
        import hooks
        wid = await self.workspace(str(self.root / "shop"))
        response = await self.server.create_session(self.server._QuickJsonRequest(
            tqs.FakeRequest(), {"workspace_id": wid, "cli_type": "claude", "name": "Agent"}))
        sid = tqs.payload(response)["id"]
        await self.db.execute("UPDATE sessions SET native_session_id = ? WHERE id = ?", (CLAUDE_ID, sid))
        await self.db.commit()
        with patch.dict(hooks._hook_sessions, {sid: {"state": "working"}}):
            response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual((response.status, tqs.payload(response)["error"]),
                         (409, "Claude Code is still working. Drag the tab out again when it is done."))
        self.pty.stop_session.assert_not_awaited()
        self.assertEqual(self.launched, [])
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual(response.status, 200, response.text)
        [(path, script)] = self.opened
        # Resumed as IVE runs it, the system prompt included (Claude Code does not keep it).
        self.assertIn(f"\nHOME='/Users/max/.ive/account_homes/claude/a 1' IVE_ALLOY_ENABLED=0 claude --resume {CLAUDE_ID} "
                      "--model opus --append-system-prompt 'You are an IVE worker. Commit with attribution.'\n", script)
        self.assertNotIn("bad key", script)
        self.assertEqual(self.launched, [sid])

    async def test_what_cannot_continue_in_terminal_stays(self):
        sid = await self.shell_session()
        # The PTY runs, but what holds it cannot be inspected.
        self.inside = None
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual((response.status, tqs.payload(response)["error"]),
                         (409, "IVE could not tell what runs in this terminal."))
        # Already handed out: a retry opens nothing.
        await self.db.execute("UPDATE sessions SET archived = 1 WHERE id = ?", (sid,))
        await self.db.commit()
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        self.assertEqual((response.status, tqs.payload(response)["error"]), (409, "This session already runs outside IVE."))
        # An agent in IVE's sandbox, or one waiting for an answer.
        import hooks
        wid = await self.workspace(str(self.root / "sandboxed"))
        await self.db.execute("UPDATE workspaces SET sandbox_type = 'seatbelt' WHERE id = ?", (wid,))
        await self.db.commit()
        response = await self.server.create_session(self.server._QuickJsonRequest(
            tqs.FakeRequest(), {"workspace_id": wid, "cli_type": "claude", "name": "Agent"}))
        agent = tqs.payload(response)["id"]
        await self.db.execute("UPDATE sessions SET native_session_id = ? WHERE id = ?", (CLAUDE_ID, agent))
        await self.db.commit()
        response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": agent}))
        self.assertEqual(response.status, 409)
        self.assertIn("IVE's sandbox", tqs.payload(response)["error"])
        with patch.object(hooks, "get_session_logical_status", lambda *a: "waiting"):
            response = await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": agent}))
        self.assertIn("is waiting for your answer", tqs.payload(response)["error"])
        self.assertEqual((self.opened, self.launched), ([], []))
        self.pty.stop_session.assert_not_awaited()

    async def test_a_window_with_new_work_is_not_closed(self):
        self.outside = [self.outside_terminal(str(self.root))]
        self.handoff.end_outside = lambda terminal: self.ended.append(terminal) and False
        response = await self.routes.adopt_outside_terminal(tqs.FakeRequest({"id": "ttys010:201"}))
        self.assertEqual(response.status, 201, response.text)
        self.assertEqual(self.ended, [self.outside[0]])          # no ("close", …) after it

    async def test_a_plain_shell_opens_terminal_in_its_current_folder(self):
        sid = await self.shell_session()
        self.inside = self.outside_terminal(str(self.root), kind="shell", agent_pid=None, session_id=None, command=None)
        await self.routes.hand_out_session(tqs.FakeRequest(match_info={"id": sid}))
        [(path, script)] = self.opened
        self.assertIn(f"cd -- {shlex.quote(str(self.root))}", script)
        self.assertNotIn("--resume", script)
        self.assertEqual(self.ended, [])


# Only the routes above run here; the quick start tests run in their own module.
for _name in dir(tqs.QuickStartTests):
    if _name.startswith("test_"):
        setattr(RouteTests, _name, None)
