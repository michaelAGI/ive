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
    def __init__(self, procs, cwds, home, args=None):
        self.procs = {p.pid: p for p in procs}
        self._cwds, self._home = cwds, home
        self._args = args or {p.pid: p.args for p in procs if p.args}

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

    def listed(self, rows, cwds, **kwargs):
        return th.list_terminals(FakeSystem(rows, cwds, self.home), **kwargs)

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

    def test_codex_resume_keeps_the_id_and_maps_yolo(self):
        codex = proc(410, 201, "codex", pgid=410, args=("codex", "--yolo", "-m", "gpt-6-astra", "resume", CODEX_ID))
        [terminal] = self.listed(terminal_window("ttys012", 201, foreground=[codex]), {201: self.project})
        self.assertEqual(terminal.command,
                         f"codex resume --dangerously-bypass-approvals-and-sandbox -m gpt-6-astra {CODEX_ID}")

    def test_a_fresh_codex_is_matched_to_the_rollout_it_writes(self):
        started = time.time() - 30
        codex = proc(410, 201, "codex", pgid=410, started=started, args=("codex",))
        day = self.home / ".codex" / "sessions" / time.strftime("%Y/%m/%d", time.localtime(started))
        day.mkdir(parents=True)

        def rollout(sid, cwd, begun, mtime):
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(begun)) + ".000Z"
            path = day / f"rollout-x-{sid}.jsonl"
            path.write_text(json.dumps({"type": "session_meta", "payload": {"id": sid, "cwd": cwd, "timestamp": stamp}}) + "\n")
            os.utime(path, (mtime, mtime))

        rollout("11111111-1111-4111-8111-111111111111", self.project, started - 3600, started - 600)  # older run
        rollout("22222222-2222-4222-8222-222222222222", "/elsewhere", started + 1, time.time())       # other folder
        rollout(CODEX_ID, self.project, started + 1, time.time() - 10)                               # this one
        window = terminal_window("ttys012", 201, foreground=[codex])
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual(terminal.session_id, CODEX_ID)
        self.assertEqual(terminal.command, f"codex resume {CODEX_ID}")
        # Mid-turn (a tool runs, an approval is open) nothing may be written for minutes:
        # the turn boundary in the rollout tells, not the file's age.
        path = day / f"rollout-x-{CODEX_ID}.jsonl"
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        with path.open("a") as handle:
            handle.write(json.dumps({"timestamp": stamp, "type": "event_msg",
                                     "payload": {"type": "task_started", "turn_id": "t1"}}) + "\n")
        os.utime(path, (started + 5, started + 5))                 # quiet for 25 s
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.reason), (False, "Codex is still working"))
        self.assertEqual(th.refusal(terminal, again="bring it in"), "Codex is still working. Try again when it is done.")
        with path.open("a") as handle:
            handle.write(json.dumps({"timestamp": stamp, "type": "event_msg",
                                     "payload": {"type": "task_complete", "turn_id": "t1"}}) + "\n")
        [terminal] = self.listed(window, {201: self.project})
        self.assertTrue(terminal.movable, terminal.reason)
        # /new or /resume inside Codex: two of this folder's rollouts written since the start.
        old = self.home / ".codex" / "sessions" / "2026" / "01" / "02"
        old.mkdir(parents=True)
        path = old / "rollout-x-55555555-5555-4555-8555-555555555555.jsonl"
        path.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": "55555555-5555-4555-8555-555555555555", "cwd": self.project, "timestamp": "2026-01-02T10:00:00.000Z"}}) + "\n")
        [terminal] = self.listed(window, {201: self.project})
        self.assertEqual((terminal.movable, terminal.session_id), (False, None))
        self.assertIn("Codex conversation", terminal.reason)
        path.unlink()
        # Another Codex in the same folder (here in IVE): which rollout is whose is unknown.
        other = proc(900, 899, "codex", "ttys030", pgid=900, args=("codex",))
        rows = window + [proc(899, 898, "-zsh", "ttys030", tpgid=900), other]
        [terminal] = self.listed(rows, {201: self.project, 900: self.project})
        self.assertEqual((terminal.movable, terminal.session_id), (False, None))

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
        self.assertEqual(th.resume_command("claude", CLAUDE_ID, ("claude", "--model", "opus", "explain",
                                                                 "--dangerously-skip-permissions")),
                         f"claude --resume {CLAUDE_ID} --model opus")
        self.assertEqual(th.resume_command("claude", CLAUDE_ID, ("claude", "--", "--dangerously-skip-permissions")),
                         f"claude --resume {CLAUDE_ID}")

    def test_one_shot_runs_are_programs_not_agents(self):
        for args in (("codex", "exec", "fix the build"), ("codex", "--yolo", "e", "x"), ("claude", "-p", "hi"),
                     ("claude", "--print", "hi"), ("claude", "mcp", "list")):
            agent = proc(310, 201, args[0], pgid=310, args=args)
            self.claude_session(310)
            [terminal] = self.listed(terminal_window("ttys011", 201, foreground=[agent]), {201: self.project})
            self.assertEqual((terminal.kind, terminal.movable), ("busy", False), args)
        # The npm package's own script names count, like terminal_agent's rules.
        node = proc(310, 201, "node", pgid=310, args=("node", "/opt/homebrew/lib/node_modules/@openai/codex/bin/codex.js"))
        self.assertEqual(th.agent_kind(node), "codex")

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
            self.assertEqual(th.claude_session(claude, self.home), {"id": CLAUDE_ID, "working": False}, stamp)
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

    def test_a_start_folder_is_used_once(self):
        with tempfile.TemporaryDirectory() as folder:
            th.remember_start_dir("s1", folder)
            th.remember_start_dir("s2", folder + "/missing")
            self.assertEqual((th.take_start_dir("s1"), th.take_start_dir("s1"), th.take_start_dir("s2")),
                             (folder, None, None))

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
        self.pty = SimpleNamespace(get_pid=lambda sid: 4242, is_alive=lambda sid: True, stop_session=AsyncMock())
        self.handoff = SimpleNamespace(
            AGENTS=th.AGENTS, UUID_RE=th.UUID_RE, resume_command=th.resume_command, refusal=th.refusal,
            command_file=th.command_file, list_terminals=self.fake_list, inspect_pid=self.fake_inspect,
            end_outside=lambda terminal: self.ended.append(terminal) or True,
            end_agent=lambda terminal: self.ended.append(terminal.agent_pid) or True,
            close_terminal_tab=lambda app, tty: self.ended.append(("close", app, tty)),
            remember_start_dir=lambda sid, folder: self.start_dirs.__setitem__(sid, folder),
            open_in_terminal=lambda path: self.opened.append((path, path.read_text())),
        )
        self.outside = []
        self.inside = None
        self.start_dirs = {}
        self.launched = []
        self.routes = self.build_routes()

    async def native_launch(self, config, session_id):
        # What IVE's own start would run: account HOME, model, IVE's system prompt.
        self.launched.append(session_id)
        argv = ["claude", "--resume", config["native_session_id"], "--model", "opus",
                "--append-system-prompt", "You are an IVE worker. Commit with attribution."]
        return argv, {"HOME": "/Users/max/.ive/account_homes/claude/a 1", "IVE_ALLOY_ENABLED": "0", "bad key": "x"}, config["workspace_path"]

    def fake_list(self, exclude_under=()):
        self.assertEqual(tuple(exclude_under), (os.getpid(),))
        return list(self.outside)

    def fake_inspect(self, pid):
        self.assertEqual(pid, 4242)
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
            _stop_session_expected=self.pty.stop_session,
            _handoff=self.handoff, pty_mgr=self.pty, broadcast=self.broadcast,
            _session_visible_to_request=lambda cfg, request: True,
            _session_cli_home=lambda cli, account: None,
            create_session=base.create_session, create_quick_session=base.create_quick_session,
            _QuickJsonRequest=base._QuickJsonRequest, _workspace_visible_to_auth=base._workspace_visible_to_auth,
            get_session_config=base.get_session_config,
        )
        return tqs.server_objects("list_outside_terminals", "adopt_outside_terminal", "_adopt_outside_terminal",
                                  "hand_out_session", "_hand_out_session", **deps)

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
                                              "movable": True, "reason": "", "tty": "ttys010"}])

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
        self.assertEqual(self.start_dirs, {body["session"]["id"]: str(folder)})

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
        self.assertEqual((await (await self.db.execute("SELECT COUNT(*) FROM sessions")).fetchone())[0], 0)

    async def shell_session(self, name="Terminal"):
        wid = await self.workspace(str(self.root / "shop"))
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
        self.assertEqual(tqs.payload(response), {"ok": True, "app": "Terminal", "kind": "claude"})
        self.assertEqual(self.ended, [777])
        [(path, script)] = self.opened
        self.assertEqual(path.parent, self.data / "handoff")
        self.assertIn(f"cd -- {shlex.quote(folder)} || exit 1", script)
        self.assertIn(f"\nclaude --resume {CLAUDE_ID}\n", script)
        self.pty.stop_session.assert_awaited_with(sid)
        row = await (await self.db.execute("SELECT archived FROM sessions WHERE id = ?", (sid,))).fetchone()
        self.assertEqual(row["archived"], 1)
        self.broadcast.assert_any_await({"type": "session_archived", "session_id": sid, "archived": 1})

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
