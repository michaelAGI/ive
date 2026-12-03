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
               "-a": True, "--ask-for-approval": True, "-p": True, "--profile": True,
               "-C": True, "--cd": True}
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
    working: bool = False           # its agent is in the middle of a turn
    choose: bool = False            # Codex will ask which conversation to continue
    nested_shells: tuple[int, ...] = field(default_factory=tuple)   # innermost first
    # Every process the scan vetted on this tty, with its start time: ending
    # signals only these, and only while they are still the same processes.
    vetted: dict[int, float] = field(default_factory=dict)

    def public(self) -> dict:
        folder = os.path.basename(self.cwd.rstrip("/")) or self.cwd
        label = AGENTS.get(self.kind) or ("Shell" if self.kind == "shell" else self.busy_with)
        return {"id": self.id, "app": self.app, "cwd": self.cwd, "folder": folder,
                "kind": self.kind, "label": label, "movable": self.movable,
                "reason": self.reason, "tty": self.tty, "choose": self.choose}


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


def _sysctl_procargs(pids: list[int], env_names: Iterable[str] = ()) -> Optional[dict[int, tuple[tuple[str, ...], dict[str, str]]]]:
    """argv, and the named environment variables, of each process the kernel
    lets this user read (its own)."""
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
    wanted = {name.encode() for name in env_names}
    found: dict[int, tuple[tuple[str, ...], dict[str, str]]] = {}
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
        items = rest.split(b"\0")
        env: dict[str, str] = {}
        for item in items[argc:] if wanted else ():
            if not item:
                break                                         # the environment ends here
            name, _, value = item.partition(b"=")
            if name in wanted:
                env[name.decode()] = os.fsdecode(value)
        found[pid] = (tuple(os.fsdecode(item) for item in items[:argc]), env)
    return found


def _sysctl_argv(pids: list[int]) -> Optional[dict[int, tuple[str, ...]]]:
    found = _sysctl_procargs(pids)
    return None if found is None else {pid: argv for pid, (argv, _) in found.items()}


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

    def env(self, pids: Iterable[int], names: Iterable[str]) -> dict[int, dict[str, str]]:
        """The named environment variables each process was started with."""
        pids = sorted(set(pids))
        found = _sysctl_procargs(pids, names) if pids else None
        return {pid: env for pid, (_, env) in (found or {}).items()}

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


# Where an agent keeps its conversations, if it was started with its own place
# for them (a second account, a work profile).
AGENT_HOME_ENV = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}
AGENT_HOME_DEFAULT = {"claude": ".claude", "codex": ".codex"}


def agent_home(kind: str, home: Path, env: Optional[dict[str, str]] = None) -> Path:
    custom = (env or {}).get(AGENT_HOME_ENV[kind])
    return Path(custom).expanduser() if custom else home / AGENT_HOME_DEFAULT[kind]


def _home_assignment(kind: str, home: Path, env: Optional[dict[str, str]]) -> dict[str, str]:
    """The variable the resumed agent needs to find the same conversations."""
    custom = (env or {}).get(AGENT_HOME_ENV[kind])
    if not custom or Path(custom).expanduser() == home / AGENT_HOME_DEFAULT[kind]:
        return {}
    return {AGENT_HOME_ENV[kind]: custom}


def claude_session(proc: Proc, home: Path, *, config_dir: Optional[Path] = None) -> Optional[dict]:
    # Claude Code records every running process in ~/.claude/sessions/<pid>.json,
    # with its conversation and whether a turn is under way ("busy").
    try:
        data = json.loads(((config_dir or home / ".claude") / "sessions" / f"{proc.pid}.json").read_text())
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


def claude_has_transcript(session_id: str, home: Path, *, config_dir: Optional[Path] = None) -> bool:
    # A conversation nobody typed into yet has no transcript, and cannot be resumed.
    return any(((config_dir or home / ".claude") / "projects").glob(f"*/{session_id}.jsonl"))


@dataclass(frozen=True)
class Rollout:
    """One Codex conversation on disk."""
    id: str
    cwd: str
    begun: float
    modified: float
    path: Path


# The first line of a rollout never changes: (id, cwd, begun), or False for a
# conversation no Codex window shows.
_rollout_meta: dict[str, object] = {}


def _read_rollout_meta(path: Path):
    try:
        with path.open() as handle:
            meta = json.loads(handle.readline()).get("payload") or {}
        begun = datetime.fromisoformat(str(meta.get("timestamp", "")).replace("Z", "+00:00")).timestamp()
    except (OSError, ValueError, AttributeError):
        return None                                   # being written: read it again next time
    sid = str(meta.get("id") or "")
    if not UUID_RE.match(sid):
        return False
    # Helpers a conversation spawned, one-shot runs and the desktop app's
    # conversations are not what a Codex window in a terminal shows.
    if isinstance(meta.get("source"), dict) or meta.get("parent_thread_id") or meta.get("source") == "exec":
        return False
    originator = str(meta.get("originator") or "")
    if originator and ("exec" in originator or not any(mark in originator for mark in ("tui", "cli"))):
        return False
    return sid, str(meta.get("cwd") or ""), begun


def _codex_rollouts(codex_home: Path, since: float) -> list[Rollout]:
    """The terminal conversations written to since `since`, of any day:
    resuming an old conversation inside Codex appends to its old file."""
    found = []
    for path in (codex_home / "sessions").glob("*/*/*/rollout-*.jsonl"):
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        if modified < since:
            continue
        meta = _rollout_meta.get(str(path))
        if meta is None:
            meta = _read_rollout_meta(path)
            if meta is not None:
                _rollout_meta[str(path)] = meta
        if meta:
            found.append(Rollout(meta[0], meta[1], meta[2], modified, path))
    return found


def _same_folder(one: str, other: str) -> bool:
    return bool(one) and bool(other) and (one == other or os.path.realpath(one) == os.path.realpath(other))


def codex_folder(args: Iterable[str], cwd: str) -> str:
    """The folder a Codex works in: where it was started, or `-C <folder>`."""
    tokens = list(args)
    for index, token in enumerate(tokens[1:], start=1):
        if token == "--" or (not token.startswith("-") and token not in ("resume", "fork")):
            break
        name, has_inline, inline = token.partition("=")
        if name in ("-C", "--cd"):
            value = inline if has_inline else (tokens[index + 1] if index + 1 < len(tokens) else "")
            return os.path.normpath(os.path.join(cwd, os.path.expanduser(value))) if value else cwd
    return cwd


def _codex_named(args: Iterable[str]) -> Optional[str]:
    """The conversation named on the command line: `codex resume <id>`."""
    tokens = list(args)
    if "resume" not in tokens:
        return None
    index = tokens.index("resume") + 1
    while index < len(tokens):
        token = tokens[index]
        if UUID_RE.match(token):
            return token
        if not token.startswith("-"):
            return None
        name = CODEX_ALIASES.get(token.partition("=")[0], token.partition("=")[0])
        index += 2 if CODEX_FLAGS.get(name) and "=" not in token else 1
    return None


# Codex creates a conversation as it starts (the file follows with the first
# message, carrying that time): measured 1 to 3 seconds after the process.
_CODEX_START_WINDOW = (-2.0, 15.0)


def _begun_with(rollout: Rollout, proc: Proc) -> bool:
    return _CODEX_START_WINDOW[0] <= rollout.begun - proc.started <= _CODEX_START_WINDOW[1]


def codex_conversation(proc: Proc, cwd: str, codex_home: Path, *, peers: Iterable[Proc] = (),
                       claimed: Iterable[str] = ()) -> tuple[str, Optional[str], bool]:
    """Which conversation a Codex window shows: (state, id, working).

    Codex writes its rollouts from a shared app server, so no open file ties a
    rollout to one Codex process. What does tie them: a conversation is created
    as its Codex starts, or it is named on the command line. So with several
    Codex in one folder, each conversation begun with another one's start, or
    named by it, is that one's. What is left decides:

    - "certain": exactly this window's conversation, nothing unexplained.
    - "fresh": nothing was typed here yet; Codex starts again.
    - "choose": a conversation was begun or resumed inside some Codex (/new,
      /resume, /fork), or two started together: IVE does not guess, Codex's own
      list asks which one to continue.
    """
    peers = list(peers)
    named = _codex_named(proc.args)
    resumed = named or any(word in proc.args[1:] for word in ("resume", "fork"))
    elsewhere = set(claimed) | {peer_named for peer in peers if (peer_named := _codex_named(peer.args))}
    mine: list[Rollout] = []
    unknown: list[Rollout] = []
    named_rollout: Optional[Rollout] = None
    for rollout in _codex_rollouts(codex_home, proc.started + _CODEX_START_WINDOW[0]):
        if rollout.id != named and not _same_folder(rollout.cwd, cwd):
            continue
        if rollout.id == named:
            named_rollout = rollout
        elif rollout.id in elsewhere:
            continue
        else:
            by_me = not resumed and _begun_with(rollout, proc)
            by_peer = any(not _codex_named(peer.args) and _begun_with(rollout, peer) for peer in peers)
            if by_me and not by_peer:
                mine.append(rollout)
            elif not by_peer or by_me:
                unknown.append(rollout)
    if named and named_rollout is None:
        # Not written to since the start: look it up where this Codex keeps its
        # conversations. Not there at all (another installation): Codex's list decides.
        path = next(iter((codex_home / "sessions").glob(f"*/*/*/rollout-*{named}.jsonl")), None)
        if path is not None:
            named_rollout = Rollout(named, cwd, 0.0, 0.0, path)
    candidates = [*mine, *unknown, *([named_rollout] if named_rollout else [])]
    working = any(codex_working(rollout.path) for rollout in candidates)
    if not unknown and not (named and named_rollout is None):
        if named_rollout:
            return "certain", named, working
        if not resumed and len(mine) == 1:
            return "certain", mine[0].id, working
        if not resumed and not mine:
            return "fresh", None, False
    return "choose", None, working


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


def _command(parts: list[str], env: Optional[dict[str, str]]) -> str:
    assignments = [f"{name}={shlex.quote(value)}" for name, value in (env or {}).items()]
    return " ".join([*assignments, shlex.join(parts)])


def start_command(kind: str, original_args: Iterable[str] = (), env: Optional[dict[str, str]] = None) -> str:
    """The agent started afresh, with the flags it ran with."""
    if kind == "claude":
        return _command(["claude", *_carried_flags(original_args, CLAUDE_FLAGS)], env)
    if kind == "codex":
        return _command(["codex", *_carried_flags(original_args, CODEX_FLAGS, CODEX_ALIASES)], env)
    raise ValueError(f"cannot start {kind}")


def choose_command(original_args: Iterable[str] = (), env: Optional[dict[str, str]] = None) -> str:
    """Codex's own list of this folder's conversations: the user picks one."""
    flags = _carried_flags(original_args, CODEX_FLAGS, CODEX_ALIASES, subcommands=("resume", "fork"))
    return _command(["codex", "resume", *flags], env)


def resume_command(kind: str, session_id: str, original_args: Iterable[str] = (),
                   env: Optional[dict[str, str]] = None) -> str:
    if not UUID_RE.match(session_id or ""):
        raise ValueError("not a session id")
    if kind == "claude":
        parts = ["claude", "--resume", session_id, *_carried_flags(original_args, CLAUDE_FLAGS)]
    elif kind == "codex":
        parts = ["codex", "resume", *_carried_flags(original_args, CODEX_FLAGS, CODEX_ALIASES, subcommands=("resume",)),
                 session_id]
    else:
        raise ValueError(f"cannot resume {kind}")
    return _command(parts, env)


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


def _system_env(system, pids: Iterable[int], names: Iterable[str]) -> dict[int, dict[str, str]]:
    reader = getattr(system, "env", None)
    return reader(pids, names) if reader else {}


def _codex_peers(procs: dict[int, Proc], system, agent: Proc, folder: str, codex_home: Path) -> list[Proc]:
    """The other Codex windows working in the same folder with the same
    conversations, wherever they run (other terminals, IVE's own tabs)."""
    candidates = [p.pid for p in procs.values()
                  if p.pid != agent.pid and p.uid == system.uid() and (p.name == "codex" or _is_runner(p.name))]
    if not candidates:
        return []
    argv = system.args(candidates)
    others = [Proc(**{**procs[pid].__dict__, "args": argv.get(pid, ())}) for pid in candidates]
    others = [p for p in others if agent_kind(p) == "codex"]
    cwds = system.cwds([p.pid for p in others])
    envs = _system_env(system, [p.pid for p in others], (AGENT_HOME_ENV["codex"],))
    home = system.home()
    return [p for p in others
            if _same_folder(codex_folder(p.args, cwds.get(p.pid, "")), folder)
            and agent_home("codex", home, envs.get(p.pid)) == codex_home]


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


def _describe(procs, tty_procs, shell, system, args_by_pid, cwd_by_pid, *, host: str,
              claimed: Iterable[str] = ()) -> Terminal:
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
    base["agent_pid"] = agent.pid
    home = system.home()
    env = _system_env(system, [agent.pid], (AGENT_HOME_ENV[kind],)).get(agent.pid, {})
    place = agent_home(kind, home, env)                 # where this agent keeps its conversations
    carried = _home_assignment(kind, home, env)
    if kind == "claude":
        info = claude_session(agent, home, config_dir=place)
        if not info:
            return Terminal(**base, kind=kind, movable=False,
                            reason="IVE cannot tell which Claude Code conversation this is")
        if info["working"]:
            # Ending it now would cut the turn off halfway.
            return Terminal(**base, kind=kind, movable=False, session_id=info["id"], working=True,
                            reason="Claude Code is still working")
        resumed = any(arg in ("--resume", "-r", "--continue", "-c") for arg in agent.args[1:])
        if not resumed and not claude_has_transcript(info["id"], home, config_dir=place):
            # Nothing typed yet: there is no conversation to resume, so it starts afresh.
            return Terminal(**base, kind=kind, movable=True, command=start_command(kind, agent.args, carried))
        return Terminal(**base, kind=kind, movable=True, session_id=info["id"],
                        command=resume_command(kind, info["id"], agent.args, carried))
    folder = codex_folder(agent.args, agent_cwd)
    peers = _codex_peers(procs, system, agent, folder, place)
    state, session_id, working = codex_conversation(agent, folder, place, peers=peers, claimed=claimed)
    if working:
        reason = "Codex is still working" if state == "certain" else "Codex may still be working here"
        return Terminal(**base, kind=kind, movable=False, session_id=session_id, working=True, reason=reason)
    if state == "certain":
        return Terminal(**base, kind=kind, movable=True, session_id=session_id,
                        command=resume_command(kind, session_id, agent.args, carried))
    if state == "fresh":
        return Terminal(**base, kind=kind, movable=True, command=start_command(kind, agent.args, carried))
    return Terminal(**base, kind=kind, movable=True, choose=True, command=choose_command(agent.args, carried))


def list_terminals(system: System | None = None, *, exclude_under: Iterable[int] = (),
                   claimed: Iterable[str] = ()) -> list[Terminal]:
    """Terminals outside IVE, newest first. `claimed` names the Codex
    conversations IVE's own sessions hold: they are nobody else's."""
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
    claimed = frozenset(claimed)
    terminals = [_describe(procs, tty_procs, shell, system, args_by_pid, cwd_by_pid, host=host, claimed=claimed)
                 for shell, tty_procs, host in sorted(found, key=lambda item: -item[0].started)]
    return terminals


def inspect_pid(shell_pid: int, system: System | None = None, *, claimed: Iterable[str] = ()) -> Optional[Terminal]:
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
    return _describe(procs, tty_procs, shell, system, system.args(pids), system.cwds(pids), host="IVE",
                     claimed=frozenset(claimed))


# ─── Where a pulled-in terminal starts ──────────────────────────────────
# The new IVE terminal belongs to the project that holds the folder, but its
# first shell starts in the folder the terminal had outside and, if an agent
# ran there, continues it. That is written down before the terminal outside is
# ended, so a move interrupted halfway (IVE quit, the window reloaded) still
# finishes the next time the tab's shell starts.

_ARRIVAL_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")


def _arrival_path(folder: Path, session_id: str) -> Optional[Path]:
    return folder / f"arrival-{session_id}.json" if _ARRIVAL_ID.fullmatch(session_id or "") else None


def remember_arrival(folder: Path, session_id: str, terminal: Terminal) -> None:
    """Before the terminal outside ends: where it was and how it continues."""
    path = _arrival_path(folder, session_id)
    if path is None:
        return
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    entry = {"cwd": terminal.cwd, "command": terminal.command, "ended": False,
             "pid": terminal.agent_pid, "started": terminal.vetted.get(terminal.agent_pid or -1)}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(entry, handle)


def confirm_arrival(folder: Path, session_id: str) -> None:
    """The terminal outside has ended: its agent may continue here."""
    path = _arrival_path(folder, session_id)
    entry = arrival(folder, session_id)
    if path is None or entry is None:
        return
    entry["ended"] = True
    path.write_text(json.dumps(entry))


def arrival(folder: Path, session_id: str) -> Optional[dict]:
    path = _arrival_path(folder, session_id)
    try:
        entry = json.loads(path.read_text()) if path else None
    except (OSError, ValueError):
        return None
    return entry if isinstance(entry, dict) else None


def arrival_command(entry: dict) -> Optional[str]:
    """The command to continue with, once it is certain the agent outside is
    gone. While that process still runs the move never happened: None."""
    command = entry.get("command")
    if not isinstance(command, str) or not command.strip():
        return None
    if entry.get("ended"):
        return command
    pid, started = entry.get("pid"), entry.get("started")
    if isinstance(pid, int) and _alive(pid, started if isinstance(started, (int, float)) else None):
        return None
    return command


def forget_arrival(folder: Path, session_id: str) -> None:
    path = _arrival_path(folder, session_id)
    if path is not None:
        path.unlink(missing_ok=True)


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
    if terminal.working:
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
    """A self-deleting .command file: Terminal runs it in a new window. It
    reports into `<file>.ack` (see await_start) that it ran, and if the
    command ended, with which status."""
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    # A file Terminal never ran (it can carry an account's key) does not stay.
    for stale in (*folder.glob("ive-handoff-*.command"), *folder.glob("ive-handoff-*.ack")):
        try:
            if time.time() - stale.stat().st_mtime > 120:
                stale.unlink()
        except OSError:
            pass
    path = folder / f"ive-handoff-{os.urandom(6).hex()}.command"
    ack = shlex.quote(str(ack_file(path)))
    lines = ["#!/bin/sh", 'rm -f -- "$0"',
             f"cd -- {shlex.quote(cwd)} || {{ printf 'failed\\n' > {ack}; exit 1; }}",
             f"printf '\\033]0;%s\\007' {shlex.quote(title)}", "clear",
             f"printf 'started\\n' > {ack}"]
    if command:
        # Only while IVE still waits for the answer: later the file is gone.
        lines += [command, "ive_status=$?", f"[ -f {ack} ] && printf 'exited %s\\n' \"$ive_status\" >> {ack}"]
    lines.append('exec "${SHELL:-/bin/zsh}" -l')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
    with os.fdopen(fd, "w") as handle:
        handle.write("\n".join(lines) + "\n")
    return path


def ack_file(path: Path) -> Path:
    return path.with_suffix(".ack")


def await_start(path: Path, *, has_command: bool, wait: float = 20.0, settle: float = 3.0) -> Optional[str]:
    """Wait until Terminal has run the command file. None when it started and,
    with a command, that command was still running `settle` seconds later;
    otherwise what went wrong ("not started", "folder" or "exited <status>")."""
    ack = ack_file(path)
    deadline = time.monotonic() + wait
    while not ack.exists():
        if time.monotonic() >= deadline:
            try:
                path.unlink()                     # Terminal never ran it: take it back
                return "not started"
            except FileNotFoundError:
                pass                              # it runs this very moment
            grace = time.monotonic() + 3
            while not ack.exists() and time.monotonic() < grace:
                time.sleep(0.1)
            if not ack.exists():
                return "not started"
            break
        time.sleep(0.1)

    def report() -> str:
        try:
            return ack.read_text()
        except OSError:
            return ""

    try:
        if report().startswith("failed"):
            return "folder"
        until = time.monotonic() + (settle if has_command else 0)
        while True:
            ended = re.search(r"exited (\d+)", report())
            if ended:
                return f"exited {ended.group(1)}"
            if time.monotonic() >= until:
                return None
            time.sleep(0.1)
    finally:
        ack.unlink(missing_ok=True)


def open_in_terminal(path: Path, opener: Callable[[list[str]], object] | None = None) -> None:
    run = opener or (lambda args: subprocess.run(args, check=True, timeout=15, capture_output=True))
    run(["open", "-a", "Terminal", str(path)])
