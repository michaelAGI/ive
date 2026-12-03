"""Move terminals between IVE and the Mac's own terminal apps.

Pulling in: a terminal window outside IVE (Terminal, iTerm2, Ghostty, an
editor's terminal …) that sits at its shell prompt, or runs Claude Code or
Codex in the foreground. IVE ends it there and continues it in a new IVE
terminal: same folder, and the agent resumed with its conversation.

Handing out: the reverse. The IVE terminal ends and a new Terminal window
opens in the same folder, resuming the agent that ran in it.

A running process cannot change its terminal on macOS, so a move is always
"end there, resume here". That is safe for a shell at its prompt and for the
agents, whose conversations live in files and resume by id. Anything else in
the foreground (a dev server, an editor, a build) or in the background would be
lost, so such terminals are listed but not moved.
"""
from __future__ import annotations

import calendar
import ctypes
import json
import os
import re
import shlex
import signal
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional

import codex_turn_state
from terminal_agent import _ONE_SHOT_COMMANDS, _ONE_SHOT_FLAGS, _PACKAGES, _is_runner

SHELLS = {"zsh", "bash", "fish", "sh", "ksh", "tcsh", "csh", "dash", "nu", "xonsh"}
AGENTS = {"claude": "Claude Code", "codex": "Codex"}
# Terminals hosted by these are remote or multiplexed: ending the shell would
# not move anything the user sees, so they are left alone.
FOREIGN_HOSTS = {"sshd", "sshd-session", "tmux", "screen", "mosh-server", "zellij"}
IVE_BACKENDS = {"ive-backend"}
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)

# Flags carried over when an agent resumes, so a session that ran without
# permission prompts (or on a chosen model) keeps doing so. Everything else
# (prompts, files, one-off options) belongs to the original start only.
CLAUDE_FLAGS = {"--dangerously-skip-permissions": False, "--allow-dangerously-skip-permissions": False,
                "--model": True, "--permission-mode": True}
CODEX_FLAGS = {"--dangerously-bypass-approvals-and-sandbox": False, "--search": False,
               "--approve-for-me": False, "-m": True, "--model": True, "-s": True, "--sandbox": True,
               "-a": True, "--ask-for-approval": True, "-p": True, "--profile": True}
CODEX_ALIASES = {"--yolo": "--dangerously-bypass-approvals-and-sandbox"}


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    pgid: int
    tpgid: int
    uid: int
    tty: str
    started: float
    path: str
    args: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        return os.path.basename(self.path).lstrip("-")


@dataclass
class Terminal:
    """One terminal (a tty with a shell) and what runs in its foreground."""
    id: str
    tty: str
    shell_pid: int
    app: str
    cwd: str
    kind: str                       # "shell", "claude", "codex" or "busy"
    movable: bool
    reason: str = ""
    agent_pid: Optional[int] = None
    session_id: Optional[str] = None
    command: Optional[str] = None   # how the agent resumes; None for a shell
    busy_with: str = ""
    nested_shells: tuple[int, ...] = field(default_factory=tuple)   # innermost first
    # Every process the scan vetted on this tty, with its start time: ending
    # signals only these, and only while they are still the same processes.
    vetted: dict[int, float] = field(default_factory=dict)

    def public(self) -> dict:
        folder = os.path.basename(self.cwd.rstrip("/")) or self.cwd
        label = AGENTS.get(self.kind) or ("Shell" if self.kind == "shell" else self.busy_with)
        return {"id": self.id, "app": self.app, "cwd": self.cwd, "folder": folder,
                "kind": self.kind, "label": label, "movable": self.movable,
                "reason": self.reason, "tty": self.tty}


# ─── Reading the process table ──────────────────────────────────────────

def _run(args: list[str], timeout: float = 5.0) -> str:
    env = {**os.environ, "LC_ALL": "C", "LANG": "C"}
    result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="surrogateescape",
                            timeout=timeout, env=env)
    return result.stdout


def parse_ps(text: str) -> dict[int, Proc]:
    """Parse `ps -axww -o pid=,ppid=,pgid=,tpgid=,uid=,tty=,lstart=,comm=`."""
    procs: dict[int, Proc] = {}
    for line in text.splitlines():
        parts = line.split(None, 11)
        if len(parts) < 12:
            continue
        try:
            pid, ppid, pgid, tpgid, uid = (int(value) for value in parts[:5])
            started = time.mktime(time.strptime(" ".join(parts[6:11]), "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            continue
        procs[pid] = Proc(pid, ppid, pgid, tpgid, uid, parts[5], started, parts[11].strip())
    return procs


def parse_args(text: str) -> dict[int, tuple[str, ...]]:
    found: dict[int, tuple[str, ...]] = {}
    for line in text.splitlines():
        head, _, rest = line.strip().partition(" ")
        if head.isdigit():
            found[int(head)] = tuple(rest.split())
    return found


_LSOF_ESCAPES = {"\\": b"\\", "t": b"\t", "n": b"\n", "r": b"\r", "b": b"\b", "f": b"\f"}


def _lsof_unescape(name: str) -> str:
    # lsof writes a backslash as \\, control characters as \t … and, under
    # LC_ALL=C, every byte past ASCII as \xHH ("Ü" arrives as \xc3\x9c).
    out, index = bytearray(), 0
    while index < len(name):
        char = name[index]
        if char == "\\" and name[index + 1:index + 2] == "x" and re.fullmatch(r"[0-9a-fA-F]{2}", name[index + 2:index + 4]):
            out.append(int(name[index + 2:index + 4], 16))
            index += 4
        elif char == "\\" and name[index + 1:index + 2] in _LSOF_ESCAPES:
            out += _LSOF_ESCAPES[name[index + 1]]
            index += 2
        else:
            out += char.encode("utf-8", "surrogateescape")
            index += 1
    return os.fsdecode(bytes(out))


def parse_lsof_cwd(text: str) -> dict[int, str]:
    found: dict[int, str] = {}
    pid = None
    for line in text.splitlines():
        if line.startswith("p") and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith("n") and pid is not None:
            found[pid] = _lsof_unescape(line[1:])
    return found


# proc_pidinfo(PROC_PIDVNODEPATHINFO) fills a struct proc_vnodepathinfo:
# 2352 bytes, the working directory's path at 152 (sys/proc_info.h).
_VNODEPATHINFO, _VNODEPATHINFO_SIZE, _CWD_OFFSET, _MAXPATHLEN = 9, 2352, 152, 1024


_proc_pidinfo: Optional[Callable] = None


def _libproc_cwds(pids: list[int]) -> Optional[dict[int, str]]:
    global _proc_pidinfo
    if _proc_pidinfo is None:
        try:
            function = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
        except (OSError, AttributeError):
            return None
        function.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
        function.restype = ctypes.c_int
        _proc_pidinfo = function
    buffer = ctypes.create_string_buffer(_VNODEPATHINFO_SIZE)
    found: dict[int, str] = {}
    for pid in pids:
        if _proc_pidinfo(pid, _VNODEPATHINFO, 0, buffer, _VNODEPATHINFO_SIZE) != _VNODEPATHINFO_SIZE:
            continue
        path = buffer.raw[_CWD_OFFSET:_CWD_OFFSET + _MAXPATHLEN].split(b"\0", 1)[0]
        if path:
            found[pid] = os.fsdecode(path)
    return found


# sysctl(KERN_PROCARGS2) returns a process's argv exactly as it was started:
# `ps args` joins it with spaces, so a quoted prompt reads like options.
_CTL_KERN, _KERN_ARGMAX, _KERN_PROCARGS2 = 1, 8, 49
_sysctl: Optional[Callable] = None
_argmax = 0


def _sysctl_argv(pids: list[int]) -> Optional[dict[int, tuple[str, ...]]]:
    global _sysctl, _argmax
    if _sysctl is None:
        try:
            function = ctypes.CDLL("/usr/lib/libc.dylib").sysctl
        except (OSError, AttributeError):
            return None
        function.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                             ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
        function.restype = ctypes.c_int
        value, size = ctypes.c_int(), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
        if function((ctypes.c_int * 2)(_CTL_KERN, _KERN_ARGMAX), 2, ctypes.byref(value), ctypes.byref(size), None, 0):
            return None
        _sysctl, _argmax = function, value.value
    found: dict[int, tuple[str, ...]] = {}
    buffer = ctypes.create_string_buffer(_argmax)
    for pid in pids:
        size = ctypes.c_size_t(_argmax)
        if _sysctl((ctypes.c_int * 3)(_CTL_KERN, _KERN_PROCARGS2, pid), 3, buffer, ctypes.byref(size), None, 0):
            continue
        data = buffer.raw[:size.value]
        if len(data) < 4:
            continue
        argc = int.from_bytes(data[:4], "little")
        rest = data[4:]
        rest = rest[rest.find(b"\0"):].lstrip(b"\0")          # skip the executable path
        found[pid] = tuple(os.fsdecode(item) for item in rest.split(b"\0")[:argc])
    return found


class System:
    """The live Mac. Tests replace it with recorded process tables."""

    def processes(self) -> dict[int, Proc]:
        return parse_ps(_run(["ps", "-axww", "-o", "pid=,ppid=,pgid=,tpgid=,uid=,tty=,lstart=,comm="]))

    def args(self, pids: Iterable[int]) -> dict[int, tuple[str, ...]]:
        pids = sorted(set(pids))
        if not pids:
            return {}
        found = _sysctl_argv(pids)
        if found is not None:
            return found
        return parse_args(_run(["ps", "-ww", "-o", "pid=,args=", "-p", ",".join(map(str, pids))]))

    def cwds(self, pids: Iterable[int]) -> dict[int, str]:
        pids = sorted(set(pids))
        if not pids:
            return {}
        found = _libproc_cwds(pids)
        if found is not None:
            return found
        return parse_lsof_cwd(_run(["lsof", "-w", "-a", "-d", "cwd", "-Fn", "-p", ",".join(map(str, pids))]))

    def home(self) -> Path:
        return Path.home()

    def uid(self) -> int:
        return os.getuid()


# ─── Which agent conversation runs in a process ─────────────────────────

def agent_kind(proc: Proc) -> Optional[str]:
    """Claude Code or Codex at its interactive prompt; None for anything else,
    including one-shot runs (`claude -p`, `codex exec`), which do a task and exit
    (the same rules as terminal_agent.classify_command)."""
    args = list(proc.args) or [proc.path]
    kind, rest = (proc.name if proc.name in AGENTS else None), args[1:]
    if kind is None and _is_runner(proc.name):
        # npm and bun installs: `node …/bin/claude`, `node …/@openai/codex/bin/codex.js`
        script = next((arg for arg in args[1:4] if not arg.startswith("-") and "=" not in arg), None)
        if script:
            base = os.path.basename(script).lower()
            kind = base if base in AGENTS else next(
                (cli for marker, cli in _PACKAGES if marker in script and cli in AGENTS), None)
            rest = args[args.index(script) + 1:]
    if kind is None:
        return None
    if any(arg in _ONE_SHOT_FLAGS for arg in rest):
        return None
    command = next((arg for arg in rest if not arg.startswith("-")), "")
    if command in _ONE_SHOT_COMMANDS.get(kind, ()):
        return None
    return kind


def claude_session(proc: Proc, home: Path) -> Optional[dict]:
    # Claude Code records every running process in ~/.claude/sessions/<pid>.json,
    # with its conversation and whether a turn is under way ("busy").
    try:
        data = json.loads((home / ".claude" / "sessions" / f"{proc.pid}.json").read_text())
    except (OSError, ValueError):
        return None
    sid = data.get("sessionId") if isinstance(data, dict) else None
    if not isinstance(sid, str) or not UUID_RE.match(sid) or data.get("pid") != proc.pid:
        return None
    # A file left behind by an earlier process with the same pid does not count.
    # Claude Code writes procStart in UTC (seen on 2.1.x); local time is accepted too.
    try:
        parsed = time.strptime(" ".join(str(data["procStart"]).split()), "%a %b %d %H:%M:%S %Y")
        recorded = (calendar.timegm(parsed), time.mktime(parsed))
    except (KeyError, ValueError, OverflowError):
        recorded = None
    if recorded is not None and all(abs(stamp - proc.started) > 1 for stamp in recorded):
        return None
    if data.get("kind") not in (None, "interactive"):
        return None
    return {"id": sid, "working": data.get("status") == "busy"}


def claude_session_id(proc: Proc, home: Path) -> Optional[str]:
    info = claude_session(proc, home)
    return info["id"] if info else None


def claude_has_transcript(session_id: str, home: Path) -> bool:
    # A conversation nobody typed into yet has no transcript, and cannot be resumed.
    return any((home / ".claude" / "projects").glob(f"*/{session_id}.jsonl"))


def _codex_rollouts_since(home: Path, since: float) -> list[tuple[str, str, Path]]:
    """(id, cwd, path) of every rollout written to since `since`, of any day:
    resuming an old conversation inside Codex appends to that old file."""
    found = []
    for rollout in (home / ".codex" / "sessions").glob("*/*/*/rollout-*.jsonl"):
        try:
            if rollout.stat().st_mtime < since:
                continue
            with rollout.open() as handle:
                meta = json.loads(handle.readline()).get("payload") or {}
        except (OSError, ValueError, AttributeError):
            continue
        sid = str(meta.get("id") or "")
        if UUID_RE.match(sid):
            found.append((sid, str(meta.get("cwd") or ""), rollout))
    return found


def codex_session(proc: Proc, cwd: str, home: Path, *, others_here: int = 0) -> Optional[tuple[str, Optional[Path]]]:
    """The conversation a Codex process shows, or None when that is not certain.

    Codex writes its rollouts from a shared app server, so no open file ties a
    rollout to one Codex process. It is the one rollout of this folder written
    to since the process started; any doubt (another Codex in the folder, /new
    or /resume inside Codex, two rollouts) means IVE does not guess.
    """
    args = list(proc.args)
    named = None
    if "resume" in args:
        for token in args[args.index("resume") + 1:]:
            if UUID_RE.match(token):
                named = token
                break
            if not token.startswith("-"):
                break
    touched = [(sid, path) for sid, folder, path in _codex_rollouts_since(home, proc.started - 2) if folder == cwd]
    if named:
        if any(sid != named for sid, _ in touched):
            return None
        path = next((path for sid, path in touched if sid == named), None) or next(
            iter((home / ".codex" / "sessions").glob(f"*/*/*/rollout-*{named}.jsonl")), None)
        return named, path
    if others_here or len(touched) != 1:
        return None
    return touched[0]


def codex_session_id(proc: Proc, cwd: str, home: Path) -> Optional[str]:
    found = codex_session(proc, cwd, home)
    return found[0] if found else None


def codex_working(rollout: Optional[Path]) -> bool:
    # A turn runs from task_started to task_complete (or turn_aborted); a tool
    # call or an open approval sits inside it, however long nothing is written.
    if rollout is None:
        return False
    boundary = codex_turn_state.read_turn_boundary(rollout)
    return bool(boundary) and boundary[0] == "task_started"


def _carried_flags(args: Iterable[str], allowed: dict[str, bool], aliases: dict[str, str] | None = None,
                   *, subcommands: Iterable[str] = ()) -> list[str]:
    tokens = list(args)[1:]
    kept: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            break
        if not token.startswith("-"):
            # The prompt (or an option's value IVE does not know): what follows is
            # not read as options, so prompt text never turns into a flag.
            if token in subcommands:
                index += 1
                continue
            break
        name, has_inline, inline = token.partition("=")
        name = (aliases or {}).get(name, name)
        if name in allowed:
            if not allowed[name]:
                if name not in kept:
                    kept.append(name)
            elif has_inline:
                kept += [name, inline]
            elif index + 1 < len(tokens):
                kept += [name, tokens[index + 1]]
                index += 1
        index += 1
    return kept


def start_command(kind: str, original_args: Iterable[str] = ()) -> str:
    """The agent started afresh, with the flags it ran with."""
    if kind == "claude":
        return shlex.join(["claude", *_carried_flags(original_args, CLAUDE_FLAGS)])
    raise ValueError(f"cannot start {kind}")


def resume_command(kind: str, session_id: str, original_args: Iterable[str] = ()) -> str:
    if not UUID_RE.match(session_id or ""):
        raise ValueError("not a session id")
    if kind == "claude":
        parts = ["claude", "--resume", session_id, *_carried_flags(original_args, CLAUDE_FLAGS)]
    elif kind == "codex":
        parts = ["codex", "resume", *_carried_flags(original_args, CODEX_FLAGS, CODEX_ALIASES, subcommands=("resume",)),
                 session_id]
    else:
        raise ValueError(f"cannot resume {kind}")
    return shlex.join(parts)


# ─── Finding terminals ──────────────────────────────────────────────────

def _ancestors(procs: dict[int, Proc], pid: int) -> list[Proc]:
    chain, seen = [], set()
    current = procs.get(procs[pid].ppid) if pid in procs else None
    while current and current.pid not in seen and current.pid > 1:
        seen.add(current.pid)
        chain.append(current)
        current = procs.get(current.ppid)
    return chain


def _host_app(chain: list[Proc], tty: str) -> Optional[str]:
    # The terminal app must own the tty itself: the first process above it that
    # is not on the tty (Terminal, iTerm's per-session server, Ghostty …). A tty
    # opened by anything else (an IVE backend run from source, a multiplexer,
    # sshd) belongs to that program, not to the window around it.
    outer = next((proc for proc in chain if proc.tty != tty), None)
    if outer is None:
        return None
    if ".app/Contents/" in outer.path:
        return os.path.basename(outer.path.split(".app/Contents/")[0])
    if outer.name.startswith("iTermServer"):
        return "iTerm"
    return None


_IVE_WRAPPER = re.compile(r"ive-handoff-[0-9a-f]{12}\.command")


def _interactive_shell(proc: Proc, args: tuple[str, ...]) -> bool:
    """A shell waiting at its prompt, not one running a script or `-c` command."""
    if proc.name not in SHELLS or not args:
        return False
    for arg in args[1:]:
        if not arg.startswith("-") or arg == "--":
            return False                        # a script (or what follows `--`)
        if arg.startswith("--"):
            if arg in ("--command", "--init-command"):
                return False
        elif "c" in arg[1:]:
            return False                        # -c, -lc, -ic …
    return True


def _ive_wrapper(proc: Proc, args: tuple[str, ...]) -> bool:
    # The .command file IVE hands a terminal out with, while it runs the agent.
    return proc.name in SHELLS and len(args) > 1 and bool(_IVE_WRAPPER.fullmatch(os.path.basename(args[1])))


def _agent_cwds(procs: dict[int, Proc], system, kind: str, *, exclude: int) -> dict[int, str]:
    """Folders of the other running `kind` agents, wherever they run."""
    candidates = [p.pid for p in procs.values()
                  if p.pid != exclude and p.uid == system.uid() and (p.name == kind or _is_runner(p.name))]
    if not candidates:
        return {}
    argv = system.args(candidates)
    pids = [pid for pid in candidates if agent_kind(Proc(**{**procs[pid].__dict__, "args": argv.get(pid, ())})) == kind]
    return system.cwds(pids)


def _subtree(procs: dict[int, Proc], root: int) -> set[int]:
    children: dict[int, list[int]] = {}
    for proc in procs.values():
        children.setdefault(proc.ppid, []).append(proc.pid)
    found, stack = set(), [root]
    while stack:
        pid = stack.pop()
        if pid in found:
            continue
        found.add(pid)
        stack.extend(children.get(pid, ()))
    return found


def _describe(procs, tty_procs, shell, system, args_by_pid, cwd_by_pid, *, host: str) -> Terminal:
    tid = f"{shell.tty}:{shell.pid}"
    args = lambda proc: args_by_pid.get(proc.pid, ())          # noqa: E731
    with_args = lambda proc: Proc(**{**proc.__dict__, "args": args(proc)})   # noqa: E731
    keep = {shell.pid} | {p.pid for p in _ancestors(procs, shell.pid)}
    foreground = [p for p in tty_procs if p.pgid == shell.tpgid]
    leader = (procs.get(shell.tpgid) or (foreground[0] if foreground else None)) if shell.tpgid != shell.pgid else None
    # A shell started from the shell (a .command window, `bash` typed at the
    # prompt) is where the user works: its folder and its foreground job count.
    nested: list[Proc] = []
    agent: Optional[Proc] = None
    if leader:
        between = []
        for proc in _ancestors(procs, leader.pid):
            if proc.pid == shell.pid:
                break
            between.append(proc)
        else:
            between = None
        if between is not None and all(p.tty == shell.tty and _interactive_shell(p, args(p)) for p in between):
            if _interactive_shell(leader, args(leader)):
                nested, leader = [leader, *between], None
            elif agent_kind(with_args(leader)):
                nested = between
            elif _ive_wrapper(leader, args(leader)):
                # IVE's own hand-out: the agent runs as a child of the script.
                children = [p for p in foreground if p.ppid == leader.pid and agent_kind(with_args(p))]
                if len(children) == 1:
                    nested, leader = [leader, *between], children[0]
    inner = nested[0] if nested else shell
    keep |= {p.pid for p in nested}
    cwd = cwd_by_pid.get(inner.pid) or ""
    base = dict(id=tid, tty=shell.tty, shell_pid=shell.pid, app=host, cwd=cwd,
                nested_shells=tuple(p.pid for p in nested))
    if leader:
        leader = with_args(leader)
        if not agent_kind(leader):
            return Terminal(**base, kind="busy", movable=False, busy_with=leader.name,
                            reason=f"{leader.name} is running here")
        agent = leader
        keep |= _subtree(procs, leader.pid)
    # Every process on the tty, whoever owns it, must be accounted for.
    others = [p for p in tty_procs if p.pid not in keep]
    base["vetted"] = {pid: procs[pid].started for pid in keep if pid in procs and procs[pid].tty == shell.tty}
    if others:
        names = ", ".join(sorted({p.name for p in others}))
        return Terminal(**base, kind="busy", movable=False, busy_with=names,
                        reason=f"{names} still running in the background")
    if not agent:
        if not cwd:
            return Terminal(**base, kind="shell", movable=False, reason="Its folder is not readable")
        return Terminal(**base, kind="shell", movable=True)
    kind = agent_kind(agent)
    agent_cwd = cwd_by_pid.get(agent.pid) or cwd
    base["cwd"] = agent_cwd
    home = system.home()
    if kind == "claude":
        info = claude_session(agent, home)
        session_id, working = (info["id"], info["working"]) if info else (None, False)
    else:
        others_here = sum(1 for pid, folder in _agent_cwds(procs, system, "codex", exclude=agent.pid).items()
                          if folder == agent_cwd)
        found = codex_session(agent, agent_cwd, home, others_here=others_here)
        session_id, working = (found[0], codex_working(found[1])) if found else (None, False)
    if not session_id:
        return Terminal(**base, kind=kind, movable=False, agent_pid=agent.pid,
                        reason=f"IVE cannot tell which {AGENTS[kind]} conversation this is")
    if working:
        # Ending it now would cut the turn off halfway.
        return Terminal(**base, kind=kind, movable=False, agent_pid=agent.pid, session_id=session_id,
                        reason=f"{AGENTS[kind]} is still working")
    resumed = any(arg in ("--resume", "-r", "--continue", "-c") for arg in agent.args[1:])
    if kind == "claude" and not resumed and not claude_has_transcript(session_id, home):
        # Nothing typed yet: there is no conversation to resume, so it starts afresh.
        return Terminal(**base, kind=kind, movable=True, agent_pid=agent.pid, session_id=None,
                        command=start_command(kind, agent.args))
    return Terminal(**base, kind=kind, movable=True, agent_pid=agent.pid, session_id=session_id,
                    command=resume_command(kind, session_id, agent.args))


def list_terminals(system: System | None = None, *, exclude_under: Iterable[int] = ()) -> list[Terminal]:
    """Terminals outside IVE, newest first."""
    system = system or System()
    procs = system.processes()
    uid = system.uid()
    skip_roots = set(exclude_under)
    by_tty: dict[str, list[Proc]] = {}
    for proc in procs.values():
        if proc.tty not in {"??", "-", ""}:
            by_tty.setdefault(proc.tty, []).append(proc)
    found: list[tuple[Proc, list[Proc], str]] = []
    for tty, tty_procs in by_tty.items():
        shells = [p for p in tty_procs if p.uid == uid and p.name in SHELLS
                  and not any(q.tty == tty and q.name in SHELLS for q in _ancestors(procs, p.pid))]
        if len(shells) != 1:
            continue
        shell = shells[0]
        chain = _ancestors(procs, shell.pid)
        names = {p.name for p in chain}
        if names & (IVE_BACKENDS | FOREIGN_HOSTS) or any(p.pid in skip_roots for p in chain):
            continue
        host = _host_app(chain, tty)
        if not host or host in {"IVE", "Agentario"}:
            continue
        found.append((shell, tty_procs, host))
    pids = {p.pid for _, tty_procs, _ in found for p in tty_procs}
    args_by_pid = system.args(pids)
    cwd_by_pid = system.cwds(pids)
    terminals = [_describe(procs, tty_procs, shell, system, args_by_pid, cwd_by_pid, host=host)
                 for shell, tty_procs, host in sorted(found, key=lambda item: -item[0].started)]
    return terminals


def inspect_pid(shell_pid: int, system: System | None = None) -> Optional[Terminal]:
    """The same description for one of IVE's own terminals (by its shell)."""
    system = system or System()
    procs = system.processes()
    shell = procs.get(shell_pid)
    if not shell or shell.tty in {"??", "-", ""}:
        return None
    tty_procs = [p for p in procs.values() if p.tty == shell.tty]
    if shell.name not in SHELLS:
        # `exec vim` replaced the shell: that program holds the terminal now.
        return Terminal(id=f"{shell.tty}:{shell.pid}", tty=shell.tty, shell_pid=shell.pid, app="IVE", cwd="",
                        kind="busy", movable=False, busy_with=shell.name, reason=f"{shell.name} is running here")
    pids = [p.pid for p in tty_procs]
    return _describe(procs, tty_procs, shell, system, system.args(pids), system.cwds(pids), host="IVE")


# ─── Where a pulled-in terminal starts ──────────────────────────────────
# The new IVE terminal belongs to the project that holds the folder, but its
# shell starts once in the folder the terminal had outside.

_start_dirs: dict[str, str] = {}


def remember_start_dir(session_id: str, folder: str) -> None:
    if os.path.isdir(folder):
        _start_dirs[session_id] = folder


def take_start_dir(session_id: str) -> Optional[str]:
    return _start_dirs.pop(session_id, None)


# ─── Ending a terminal ──────────────────────────────────────────────────

def _state(pid: int) -> Optional[tuple[str, float]]:
    """(ps stat, start time) of a live process, None once it is gone."""
    try:
        out = _run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], timeout=2).strip()
    except (OSError, subprocess.SubprocessError):
        return ("?", 0.0)
    parts = out.split(None, 1)
    if len(parts) < 2 or "Z" in parts[0]:
        return None                    # gone, or exited and not yet collected
    try:
        return parts[0], time.mktime(time.strptime(" ".join(parts[1].split()), "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return parts[0], 0.0


def _alive(pid: int, started: Optional[float] = None) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    state = _state(pid)
    if state is None:
        return False
    # Another process that got the same pid is not the one we meant.
    return started is None or not state[1] or abs(state[1] - started) <= 1


def end_process(pid: int, timeout: float = 6.0, sig: int = signal.SIGTERM, *,
                started: Optional[float] = None, force: bool = True) -> bool:
    """Ask a process to quit and wait. With `started`, only that very process
    (same start time) is signalled. Forced only when `force` allows it."""
    if not _alive(pid, started):
        return True
    try:
        os.kill(pid, sig)
    except ProcessLookupError:
        return True
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _alive(pid, started):
            return True
        time.sleep(0.05)
    if not force or not _alive(pid, started):
        return not _alive(pid, started)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return True
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if not _alive(pid, started):
            return True
        time.sleep(0.05)
    return not _alive(pid, started)


def _settled(terminal: Terminal, system: "System", wait: float = 1.5) -> bool:
    """After the agent quit: only vetted processes remain on the tty, and every
    nested shell is back at its prompt (IVE's wrapper script execs a shell)."""
    deadline = time.monotonic() + wait
    while True:
        procs = system.processes()
        members = [p for p in procs.values() if p.tty == terminal.tty]
        unknown = [p for p in members if abs(terminal.vetted.get(p.pid, -10) - p.started) > 1]
        nested = [procs[pid] for pid in terminal.nested_shells if pid in procs]
        argv = system.args([p.pid for p in nested])
        if not unknown and all(_interactive_shell(p, argv.get(p.pid, ())) for p in nested):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


def write_notice(tty: str, text: str) -> None:
    if not re.fullmatch(r"ttys?\d+", tty or ""):
        return
    try:
        fd = os.open(f"/dev/{tty}", os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        return
    try:
        os.write(fd, f"\r\n\x1b[2m{text}\x1b[0m\r\n".encode())
    except OSError:
        pass
    finally:
        os.close(fd)


def refusal(terminal: Terminal, *, again: str) -> str:
    """Why a terminal stays where it is, and what would let it move."""
    reason = terminal.reason or "This terminal cannot move"
    if terminal.kind == "busy":
        return f"{reason}. Stop it first, then {again} again."
    if terminal.agent_pid and terminal.session_id:
        return f"{reason}. Try again when it is done."
    return f"{reason}."


def end_agent(terminal: Terminal) -> bool:
    """Ask the agent to quit, and wait for it: it saves its conversation on the
    way out. Never forced: an agent that does not quit stays where it is."""
    if not terminal.agent_pid:
        return True
    return end_process(terminal.agent_pid, timeout=8.0, started=terminal.vetted.get(terminal.agent_pid), force=False)


def end_outside(terminal: Terminal, system: "System | None" = None) -> bool:
    """End a listed terminal: its agent first, then the shell. Returns whether
    the window was ended; a program started there meanwhile keeps it open."""
    if not end_agent(terminal):
        raise RuntimeError(f"{AGENTS.get(terminal.kind, 'The program')} did not quit")
    if not _settled(terminal, system or System()):
        write_notice(terminal.tty, "↘ The conversation moved to IVE")
        return False
    write_notice(terminal.tty, "↘ Moved to IVE")
    # An interactive shell ignores SIGTERM; hang-up is how a closed window ends it.
    for pid in (*terminal.nested_shells, terminal.shell_pid):
        end_process(pid, timeout=2.0, sig=signal.SIGHUP, started=terminal.vetted.get(pid))
    return True


def close_terminal_tab(app: str, tty: str) -> None:
    """Best effort: close the Terminal tab whose shell just ended."""
    if app != "Terminal" or not re.fullmatch(r"ttys?\d+", tty or ""):
        return
    # `try` per window: Terminal can list a window without tabs, and reading
    # its tabs fails, which would end the loop before the right window.
    script = (f'tell application "Terminal" to repeat with w in windows\n'
              f'try\n'
              f'repeat with t in tabs of w\n'
              f'if tty of t is "/dev/{tty}" and not busy of t then\n'
              f'if (count of tabs of w) is 1 then\nclose w\nelse\nclose t\nend if\nreturn\nend if\n'
              f'end repeat\n'
              f'end try\n'
              f'end repeat')
    try:
        subprocess.Popen(["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        pass


# ─── Opening a terminal outside ─────────────────────────────────────────

def command_file(folder: Path, cwd: str, command: Optional[str], title: str) -> Path:
    """A self-deleting .command file: Terminal runs it in a new window."""
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    # A file Terminal never ran (it can carry an account's key) does not stay.
    for stale in folder.glob("ive-handoff-*.command"):
        try:
            if time.time() - stale.stat().st_mtime > 120:
                stale.unlink()
        except OSError:
            pass
    lines = ["#!/bin/sh", 'rm -f -- "$0"', f"cd -- {shlex.quote(cwd)} || exit 1",
             f"printf '\\033]0;%s\\007' {shlex.quote(title)}", "clear"]
    if command:
        lines.append(command)
    lines.append('exec "${SHELL:-/bin/zsh}" -l')
    path = folder / f"ive-handoff-{os.urandom(6).hex()}.command"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
    with os.fdopen(fd, "w") as handle:
        handle.write("\n".join(lines) + "\n")
    return path


def open_in_terminal(path: Path, opener: Callable[[list[str]], object] | None = None) -> None:
    run = opener or (lambda args: subprocess.run(args, check=True, timeout=15, capture_output=True))
    run(["open", "-a", "Terminal", str(path)])
