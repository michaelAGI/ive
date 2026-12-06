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
from dataclasses import dataclass, field, replace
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
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z", re.I)

# Options carried over when an agent resumes: everything that decides what it
# may do and with which model and settings, in both directions. A session that
# ran without permission prompts keeps doing so, and one that was started with
# tools taken away, a tighter sandbox or its own settings does not get them
# back by moving. Everything else (prompts, images, one-off options) belongs
# to the original start only. True: the option has a value (or several).
CLAUDE_FLAGS = {"--dangerously-skip-permissions": False, "--allow-dangerously-skip-permissions": False,
                "--model": True, "--permission-mode": True,
                "--restricted": False, "--safe-mode": False, "--bare": False, "--strict-mcp-config": False,
                "--disable-slash-commands": False, "--settings": True, "--setting-sources": True,
                "--tools": True, "--allowedTools": True, "--allowed-tools": True, "--disallowedTools": True,
                "--disallowed-tools": True, "--mcp-config": True, "--add-dir": True}
CODEX_FLAGS = {"--dangerously-bypass-approvals-and-sandbox": False, "--search": False,
               "--approve-for-me": False, "-m": True, "--model": True, "-s": True, "--sandbox": True,
               "-a": True, "--ask-for-approval": True, "-p": True, "--profile": True,
               "-C": True, "--cd": True, "--add-dir": True, "--oss": False, "--local-provider": True,
               "-c": True, "--config": True, "--enable": True, "--disable": True, "--strict-config": False,
               # what `codex resume` lists, should Codex ask again
               "--all": False, "--include-non-interactive": False}
CODEX_ALIASES = {"--yolo": "--dangerously-bypass-approvals-and-sandbox"}
# How each agent reads its command line (from `codex --help`, `codex resume
# --help` and `claude --help`): the options that are followed by a value,
# those whose value may be left out, and those that take several values.
# Whatever is not listed is a switch.
CODEX_VALUE_FLAGS = frozenset({
    "-c", "--config", "--enable", "--disable", "--remote", "--remote-auth-token-env", "-m", "--model",
    "--local-provider", "-p", "--profile", "-s", "--sandbox", "-C", "--cd", "--add-dir", "-a", "--ask-for-approval"})
CODEX_VARIADIC_FLAGS = frozenset({"-i", "--image"})
CLAUDE_VALUE_FLAGS = frozenset({
    "--agent", "--agents", "--append-system-prompt", "--append-system-prompt-file", "--autocompact", "--debug-file",
    "--effort", "--environment", "--fallback-model", "--input-format", "--json-schema", "--max-budget-usd",
    "--max-thinking-tokens", "--max-turns", "--model", "-n", "--name", "--output-format", "--permission-mode",
    "--permission-prompt-tool", "--permission-prompts", "--plugin-dir", "--plugin-url",
    "--remote-control-session-name-prefix", "--session-id", "--setting-sources", "--settings", "--system-prompt",
    "--system-prompt-file", "--system-prompt-snapshot"})
CLAUDE_OPTIONAL_VALUE_FLAGS = frozenset({"-r", "--resume", "-d", "--debug", "--from-pr", "--remote-control", "--cloud",
                                         "--prompt-suggestions", "--teleport", "-w", "--worktree"})
CLAUDE_VARIADIC_FLAGS = frozenset({"--add-dir", "--allowedTools", "--allowed-tools", "--disallowedTools",
                                   "--disallowed-tools", "--betas", "--file", "--mcp-config", "--tools"})
_OPTION_TABLES = {"codex": (CODEX_VALUE_FLAGS, frozenset(), CODEX_VARIADIC_FLAGS),
                  "claude": (CLAUDE_VALUE_FLAGS, CLAUDE_OPTIONAL_VALUE_FLAGS, CLAUDE_VARIADIC_FLAGS)}


def typable(value: str) -> bool:
    """A value that can be typed into a shell inside single quotes, whichever
    shell the tab runs. A control character (Ctrl-C, a line break) would act
    on the shell's line editor instead; bytes that are no text cannot be typed
    at all; and fish reads a backslash as an escape even inside single quotes
    (`\\'` would end the quoting early)."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return "\\" not in value and not any(ord(char) < 32 or 127 <= ord(char) < 160 for char in value)


def _read_options(args: Iterable[str], kind: str):
    """A command line as the agent's own parser reads it: ("option", name,
    value), ("word", text, None) for what is neither an option nor a value,
    and ("arg", text, None) for everything behind `--`, in order. The value of
    a switch is None; an option that takes several values gives them as a
    list. Options count wherever they stand, also behind the prompt; a value
    is never mistaken for the prompt or for an option."""
    values, optional, variadic = _OPTION_TABLES[kind]
    tokens = list(args)[1:]
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token == "--":
            for rest in tokens[index:]:
                yield "arg", rest, None          # behind `--`: neither an option nor a subcommand
            return
        if len(token) < 2 or not token.startswith("-"):
            yield "word", token, None
            continue
        name, has_inline, inline = token.partition("=")
        if not token.startswith("--") and len(token) > 2 and token[:2] in values | optional | variadic:
            name, has_inline, inline = token[:2], True, token[2:].removeprefix("=")      # -Capi, -m=o3
        if has_inline:
            yield "option", name, inline
        elif name in variadic:
            several = []
            while index < len(tokens) and not (len(tokens[index]) > 1 and tokens[index].startswith("-")):
                several.append(tokens[index])
                index += 1
            yield "option", name, several or None
        elif name in values:
            yield "option", name, tokens[index] if index < len(tokens) else None
            index += 1
        elif name in optional and index < len(tokens) and not tokens[index].startswith("-"):
            yield "option", name, tokens[index]
            index += 1
        else:
            yield "option", name, None


def _options(args: Iterable[str], kind: str) -> set[str]:
    return {name for what, name, _ in _read_options(args, kind) if what == "option"}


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
    asked: bool = False             # its agent stands at a question to the user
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

    exact_args = True

    def processes(self) -> dict[int, Proc]:
        return parse_ps(_run(["ps", "-axww", "-o", "pid=,ppid=,pgid=,tpgid=,uid=,tty=,lstart=,comm="]))

    def args(self, pids: Iterable[int]) -> dict[int, tuple[str, ...]]:
        pids = sorted(set(pids))
        if not pids:
            return {}
        found = _sysctl_argv(pids)
        if found is not None:
            return found
        # `ps` joins the arguments with spaces: a prompt of several words can no
        # longer be told from options that follow it.
        self.exact_args = False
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

    def drawn(self, tty: str) -> Optional[float]:
        """When the terminal was last written to (what it shows changed)."""
        try:
            return os.stat(f"/dev/{tty}").st_mtime
        except OSError:
            return None

    def home(self) -> Path:
        return Path.home()

    def uid(self) -> int:
        return os.getuid()


# ─── Which agent conversation runs in a process ─────────────────────────

def _codex_command(args: Iterable[str]) -> tuple[Optional[str], list[str]]:
    """(subcommand, what follows it) as Codex dispatches: the first bare word
    that names a subcommand, wherever it stands before `--` (`codex hello exec
    check` runs exec); what follows it, also behind `--`, is its own
    (`codex resume -- <id>` names a conversation)."""
    command, rest = None, []
    for what, text, _ in _read_options(args, "codex"):
        if what == "word" and command is None and text in CODEX_COMMANDS:
            command = text
        elif what != "option" and command is not None:
            rest.append(text)
    return command, rest


def _runner_script(args: list[str]) -> Optional[str]:
    # npm and bun installs: `node …/bin/claude`, `node …/@openai/codex/bin/codex.js`
    return next((arg for arg in args[1:4] if not arg.startswith("-") and "=" not in arg), None)


# Codex has no print mode: its -p names a profile.
_CODEX_ONE_SHOT_FLAGS = _ONE_SHOT_FLAGS - {"-p", "--print", "--prompt", "-v"}
# Subcommands that show no conversation of their own, beyond the ones
# terminal_agent knows (which only labels tabs; here a window may be ended).
_NO_CONVERSATION = {
    "claude": _ONE_SHOT_COMMANDS["claude"] | {"agents", "attach", "auth", "auto-mode", "gateway", "import", "logs",
                                              "plugins", "purge", "respawn", "rm", "stop", "kill"},
    "codex": _ONE_SHOT_COMMANDS["codex"] | {"agents", "plugin", "remote-control", "app", "queue", "archive", "delete",
                                            "unarchive", "migrate-rollouts", "migrate-nfs-db", "exec-server", "help",
                                            # dispatched, though `codex --help` does not list them
                                            "execpolicy", "responses-api-proxy", "cloud-tasks"},
}
CODEX_COMMANDS = _NO_CONVERSATION["codex"] | {"resume", "fork"}


def agent_kind(proc: Proc) -> Optional[str]:
    """Claude Code or Codex at its interactive prompt; None for anything else,
    including one-shot runs (`claude -p`, `codex exec`), which do a task and exit
    (the rules of terminal_agent.classify_command, with each agent's options read
    as it reads them: `codex -m o5 exec …` is a one-shot run, `codex -p work` is not)."""
    args = list(proc.args) or [proc.path]
    kind = proc.name if proc.name in AGENTS else None
    if kind is None and _is_runner(proc.name):
        script = _runner_script(args)
        if script:
            base = os.path.basename(script).lower()
            kind = base if base in AGENTS else next(
                (cli for marker, cli in _PACKAGES if marker in script and cli in AGENTS), None)
            args = args[args.index(script):]
    if kind is None:
        return None
    one_shot = _ONE_SHOT_FLAGS if kind == "claude" else _CODEX_ONE_SHOT_FLAGS
    first = None
    for what, text, _ in _read_options(args, kind):
        if what == "option" and text in one_shot:
            return None
        if what == "word" and first is None:
            first = text
    command = _codex_command(args)[0] if kind == "codex" else first
    return None if command in _NO_CONVERSATION[kind] else kind


def _agent_argv(proc: Proc) -> tuple[str, ...]:
    """The agent's own command line: an npm or bun install runs as
    `node …/codex.js --yolo`, and the options start behind the script."""
    args = tuple(proc.args) or (proc.path,)
    if proc.name in AGENTS or not _is_runner(proc.name):
        return args
    script = _runner_script(list(args))
    return args[args.index(script):] if script else args


def _as_agent(proc: Proc) -> Proc:
    return Proc(**{**proc.__dict__, "args": _agent_argv(proc)})


# Where an agent keeps its conversations, if it was started with its own place
# for them (a second account, a work profile).
AGENT_HOME_ENV = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}
AGENT_HOME_DEFAULT = {"claude": ".claude", "codex": ".codex"}


def agent_home(kind: str, home: Path, env: Optional[dict[str, str]] = None, cwd: str = "") -> Path:
    """Where this agent keeps its conversations. The variable is taken as the
    agent takes it: as written (the shell expanded `~` before), relative to the
    folder the agent was started in. Not tidied up: `link/../x` goes through
    the link, as it does for the agent."""
    custom = (env or {}).get(AGENT_HOME_ENV[kind])
    if not custom:
        # Started with another HOME (a second account kept apart that way), it keeps them there.
        other = (env or {}).get("HOME")
        return (Path(other) if other else home) / AGENT_HOME_DEFAULT[kind]
    return Path(os.path.join(cwd or "/", custom))


def _home_assignment(kind: str, home: Path, env: Optional[dict[str, str]], cwd: str = "") -> dict[str, str]:
    """The variable the resumed agent needs to find the same conversations."""
    if not (env or {}).get(AGENT_HOME_ENV[kind]):
        return {}
    place = str(agent_home(kind, home, env, cwd))
    return {} if _same_folder(place, str(home / AGENT_HOME_DEFAULT[kind])) else {AGENT_HOME_ENV[kind]: place}


def claude_session(proc: Proc, home: Path, *, config_dir: Optional[Path] = None) -> Optional[dict]:
    # Claude Code records every running process in ~/.claude/sessions/<pid>.json,
    # with its conversation and whether a turn is under way ("busy") or stands
    # at a question (status "waiting": a permission request, a dialog).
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
    return {"id": sid, "working": data.get("status") == "busy", "waiting": data.get("status") == "waiting"}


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


# The first line of a rollout never changes: (id, cwd, begun, kind, parent,
# its length). kind is "window" for a conversation a Codex window in a terminal
# shows, "helper" for one a conversation spawned (parent names it), "other"
# for one-shot runs and the desktop app's conversations, "unreadable" when
# the line says nothing IVE can use. Kept per file (path, inode, device).
_rollout_meta: dict[str, tuple] = {}
_UNREADABLE = ("", "", 0.0, "unreadable", None, 0)


def _read_rollout_meta(path: Path) -> Optional[tuple]:
    """None while the first line is not (yet) complete or the file cannot be opened."""
    try:
        with path.open("rb") as handle:
            line = handle.readline()
    except OSError:
        return None
    if not line.endswith(b"\n"):
        return None
    try:
        meta = json.loads(line.decode("utf-8", "replace")).get("payload") or {}
        begun = datetime.fromisoformat(str(meta.get("timestamp", "")).replace("Z", "+00:00")).timestamp()
        sid = str(meta.get("id") or "")
        source = meta.get("source")
        spawn = source.get("subagent") if isinstance(source, dict) else None
        spawn = spawn.get("thread_spawn") if isinstance(spawn, dict) else None
        parent = meta.get("parent_thread_id") or (spawn.get("parent_thread_id") if isinstance(spawn, dict) else None)
        originator = str(meta.get("originator") or "")
        cwd = str(meta.get("cwd") or "")
    except (ValueError, AttributeError, TypeError, OverflowError, RecursionError):
        return (*_UNREADABLE[:5], len(line))
    if not UUID_RE.match(sid):
        return (*_UNREADABLE[:5], len(line))
    if isinstance(source, dict) or parent:
        kind = "helper"
    elif source == "exec" or (originator and ("exec" in originator or not any(mark in originator for mark in ("tui", "cli")))):
        kind = "other"
    else:
        kind = "window"
    return (sid, cwd, begun, kind, str(parent) if parent else None, len(line))


def _codex_files(codex_home: Path, since: float) -> list[tuple[Rollout, str, Optional[str]]]:
    """(rollout, kind, parent) of every conversation written to since `since`,
    of any day (resuming an old conversation inside Codex appends to its old
    file), and of every helper conversation whenever it was written: a helper
    that has been quiet for long still ties its own helpers to their conversation."""
    found = []
    for path in (codex_home / "sessions").glob("*/*/*/rollout-*.jsonl"):
        try:
            stat = path.stat()
        except OSError:
            continue
        key = str(path)
        # The same file as last time, not another one that took its name.
        same = (stat.st_ino, stat.st_dev, getattr(stat, "st_birthtime", 0))
        cached = _rollout_meta.get(key)
        if cached and cached[0] == same:
            meta = cached[1]
        else:
            # Every rollout is read once, also an old one: it may be a helper.
            meta = _read_rollout_meta(path)
            if meta is None:
                meta = _UNREADABLE                     # not cached: it may become readable
            else:
                if len(_rollout_meta) >= 20000:
                    for old in list(_rollout_meta)[:10000]:      # the ones kept longest; never all at once
                        del _rollout_meta[old]
                _rollout_meta[key] = (same, meta)
        sid, cwd, begun, kind, parent, first_line = meta
        if kind != "helper" and stat.st_mtime < since:
            continue
        if kind == "window" and stat.st_size <= first_line:
            # Nothing but its first line: what Codex leaves when a window nobody
            # typed into closes. No window shows it.
            continue
        found.append((Rollout(sid, cwd, begun, stat.st_mtime, path), kind, parent))
    return found


def _same_folder(one: str, other: str) -> bool:
    if not one or not other:
        return False
    try:
        return one == other or os.path.realpath(one) == os.path.realpath(other)
    except (ValueError, OSError):            # a name no file can have (a NUL in it)
        return False


def codex_folders(args: Iterable[str], cwd: str) -> list[str]:
    """The folders a Codex may be working in: where it was started, and every
    `-C <folder>` on its command line (Codex stays in its start folder and
    works in the other)."""
    folders = [cwd] if cwd else []
    for what, name, value in _read_options(args, "codex"):
        if what == "option" and name in ("-C", "--cd") and value:
            folders.append(os.path.join(cwd or "/", value))
    return folders


def _in_folders(folder: str, folders: Iterable[str]) -> bool:
    return any(_same_folder(folder, other) for other in folders)


def _codex_named(args: Iterable[str]) -> Optional[str]:
    """The conversation named on the command line: `codex resume <id>`."""
    command, rest = _codex_command(args)
    return rest[0] if command == "resume" and rest and UUID_RE.match(rest[0]) else None


def _starts_conversation(args: Iterable[str]) -> bool:
    """A Codex started plainly makes its conversation as it starts; `resume`
    and `fork` continue one that is named or picked later."""
    return _codex_command(args)[0] not in ("resume", "fork")


def _codex_anywhere(args: Iterable[str]) -> bool:
    """`codex resume --all` lists every folder's conversations: the one it
    shows need not be of the folder it was started in."""
    return "--all" in _options(args, "codex") and not _starts_conversation(args) and not _codex_named(args)


# Codex creates a conversation as it starts (the file follows with the first
# message, carrying that time): measured 1 to 3 seconds after the process, 5
# on a slow start. Only what begins right with a Codex is taken for its own
# without question; around that (a slow start, a quick /new) IVE asks.
_CODEX_OWN_WINDOW = (-1.0, 6.0)
_CODEX_START_WINDOW = (-2.0, 15.0)


def _begun_with(rollout: Rollout, proc: Proc, window: tuple[float, float] = _CODEX_START_WINDOW) -> bool:
    return window[0] <= rollout.begun - proc.started <= window[1]


def codex_conversation(proc: Proc, folders: "str | Iterable[str]", codex_home: Path, *, peers: Iterable[Proc] = (),
                       claimed: Iterable[str] = ()) -> tuple[str, Optional[str], bool]:
    """Which conversation a Codex window shows: (state, id, working).

    Codex writes its rollouts from a shared app server, so no open file ties a
    rollout to one Codex process. What does tie them: a Codex makes its
    conversation as it starts, or it is told one on the command line. So a
    conversation of this folder that began right with this Codex, and near no
    other Codex's start, is this window's. One that began near another Codex's
    start, is named by it, or is held by a session running in IVE (`claimed`),
    is that one's. Everything else is unexplained. That decides:

    - "certain": exactly this window's conversation, nothing unexplained.
    - "fresh": nothing was typed here yet; Codex starts again.
    - "choose": a conversation was begun or resumed inside some Codex (/new,
      /resume, /fork), two Codex started within seconds of each other, or a
      file cannot be read: IVE does not guess, Codex's own list asks which
      one to continue.

    Guesses that remain: a window nobody typed into, opened within seconds of
    another that was typed into and has been closed since, is taken for that
    one. And a conversation that is another Codex's (or IVE's) by these rules
    but was resumed in this window with /resume is not seen here: an idle
    window then continues its own older conversation (the other one stays in
    Codex's list). A working one is not ended on that guess: see `working`.

    `working` is true while any conversation of these folders that was written
    to since this Codex started, or a helper one of them spawned, is in the
    middle of a turn. That includes one that is another Codex's or IVE's by
    the rules above, because this window may be the one that shows it. The
    price: an idle window does not move while a neighbour in its folder works.
    """
    folders = [folders] if isinstance(folders, str) else list(folders)
    claimed = set(claimed)
    args = list(proc.args)
    named = _codex_named(args)
    resumed = not _starts_conversation(args)
    anywhere = _codex_anywhere(args)
    # `resume --include-non-interactive` lists one-shot runs too.
    shown = {"window", "other"} if resumed and "--include-non-interactive" in _options(args, "codex") else {"window"}
    peers = list(peers)
    peer_named = {peer_id for peer in peers if (peer_id := _codex_named(peer.args))}
    starters = [peer for peer in peers if _starts_conversation(peer.args)]
    since = proc.started + _CODEX_START_WINDOW[0]
    named_rollout: Optional[Rollout] = None
    mine: list[Rollout] = []
    unknown: list[Rollout] = []
    others: list[Rollout] = []            # another Codex's, or held by a session running in IVE
    children: dict[str, list[Rollout]] = {}
    for rollout, kind, parent in _codex_files(codex_home, since):
        if kind == "helper":
            if parent:
                children.setdefault(parent, []).append(rollout)
        elif kind == "unreadable":
            unknown.append(rollout)       # written since this Codex started, and IVE cannot tell whose
        elif kind not in shown:
            continue
        elif rollout.id == named:
            named_rollout = rollout
        elif not (anywhere or _in_folders(rollout.cwd, folders)):
            continue
        elif rollout.id in peer_named:
            others.append(rollout)
        else:
            near_me = not resumed and _begun_with(rollout, proc)
            near_other = any(_begun_with(rollout, peer) for peer in starters)
            held = rollout.id in claimed
            if near_me and _begun_with(rollout, proc, _CODEX_OWN_WINDOW) and not near_other and not held:
                mine.append(rollout)
            elif near_me or not (near_other or held):
                unknown.append(rollout)   # it may be this window's: IVE does not decide
            else:
                others.append(rollout)
    if named and named_rollout is None:
        # Not written to since the start: look it up where this Codex keeps its
        # conversations. Not there at all (another installation): Codex's list decides.
        path = next(iter((codex_home / "sessions").glob(f"*/*/*/rollout-*{named}.jsonl")), None)
        if path is not None:
            named_rollout = Rollout(named, "", 0.0, 0.0, path)
    candidates = [*mine, *unknown, *([named_rollout] if named_rollout else [])]
    if resumed and not named:
        candidates += others              # it picked one from Codex's list: any of them
    # Whose a conversation is can be mistaken (see above), and ending the wrong
    # window would cut a turn off: for "is it working", every conversation of
    # these folders counts, also another Codex's and one a session in IVE holds.
    watched = candidates if resumed and not named else [*candidates, *others]
    # A conversation waits for the helpers it spawned: their turns count too,
    # also behind a helper that has itself been quiet since before this Codex started.
    family, queue = list(watched), [rollout.id for rollout in watched if rollout.id]
    while queue:
        for child in children.pop(queue.pop(), ()):
            queue.append(child.id)
            if child.modified >= since:
                family.append(child)
    working = any(codex_working(rollout.path) for rollout in family)
    if not unknown:
        if named_rollout:
            return "certain", named, working
        if not resumed and len(mine) == 1:
            return "certain", mine[0].id, working
        if not resumed and not mine:
            return "fresh", None, working
    return "choose", None, working


_TURN_KINDS = {"task_started", "task_complete", "turn_aborted"}
_TURN_MARKS = tuple(f'"{kind}"'.encode() for kind in _TURN_KINDS)
_TURN_PROOF = 64
# path → ((inode, device), offset behind the last complete line read, the
# bytes just before that offset, the turn still open)
_turns: dict[str, tuple] = {}


def _turn_boundaries(data: bytes) -> list[tuple[str, str]]:
    """(kind, turn id) of each turn boundary among complete JSONL lines, in order."""
    found = []
    for line in data.split(b"\n"):
        if b'"event_msg"' not in line or not any(mark in line for mark in _TURN_MARKS):
            continue
        try:
            record = json.loads(line.decode("utf-8", "replace"))
            payload = record.get("payload")
            if record.get("type") != "event_msg" or not isinstance(payload, dict):
                continue
            kind, turn = payload.get("type"), payload.get("turn_id")
        except (ValueError, AttributeError, RecursionError):
            continue
        if isinstance(kind, str) and kind in _TURN_KINDS and isinstance(turn, (str, int)) and str(turn):
            found.append((kind, str(turn)))
    return found


def _apply_boundaries(open_turn: Optional[str], boundaries: Iterable[tuple[str, str]]) -> Optional[str]:
    for kind, turn in boundaries:
        if kind == "task_started":
            open_turn = turn
        elif turn == open_turn:
            open_turn = None                 # the end of another, older turn changes nothing
    return open_turn


def _scan_back(handle, size: int) -> tuple[int, Optional[str]]:
    """From the end back to the last task_started, however far that is (a long
    turn writes megabytes): (offset behind the last complete line, open turn)."""
    chunk_size = 1 << 20
    position, carry, later, read_to = size, b"", [], None
    while position > 0:
        start = max(0, position - chunk_size)
        handle.seek(start)
        data = handle.read(position - start) + carry
        if read_to is None:
            # The piece behind the last line break is still being written.
            cut = data.rfind(b"\n") + 1
            if cut == 0 and start > 0:
                position = start
                continue
            read_to = start + cut
            data = data[:cut]
        if start > 0:
            first = data.find(b"\n") + 1
            if first == 0:
                carry, position = data, start       # one line longer than the chunk
                continue
            carry, data = data[:first], data[first:]
        else:
            carry = b""
        found = _turn_boundaries(data)
        starts = [index for index, (kind, _) in enumerate(found) if kind == "task_started"]
        if starts:
            return read_to, _apply_boundaries(found[starts[-1]][1], [*found[starts[-1] + 1:], *later])
        later = [*found, *later]
        position = start
    return (read_to or 0), None


def codex_working(rollout: Optional[Path]) -> bool:
    """Whether the conversation is inside a turn. A turn runs from task_started
    to task_complete (or turn_aborted); a tool call or an open approval sits
    inside it, however long nothing is written and however much was."""
    if rollout is None:
        return False
    key = str(rollout)
    try:
        with rollout.open("rb") as handle:
            stat = os.fstat(handle.fileno())            # of the file that is read, not of its name
            known, state = _turns.get(key), None
            if known and known[0] == (stat.st_ino, stat.st_dev) and known[1] <= stat.st_size:
                handle.seek(known[1] - len(known[2]))
                if handle.read(len(known[2])) == known[2]:      # still what was read: go on from there
                    data = handle.read()
                    cut = data.rfind(b"\n") + 1
                    state = known[1] + cut, _apply_boundaries(known[3], _turn_boundaries(data[:cut]))
            if state is None:
                state = _scan_back(handle, stat.st_size)
            offset, open_turn = state
            handle.seek(max(0, offset - _TURN_PROOF))
            proof = handle.read(offset - max(0, offset - _TURN_PROOF))
    except FileNotFoundError:
        _turns.pop(key, None)
        return False
    except OSError:
        return True                           # unreadable: not known to be idle
    if len(_turns) > 512:
        _turns.clear()
    _turns[key] = ((stat.st_ino, stat.st_dev), offset, proof, open_turn)
    return open_turn is not None


def _carried_flags(args: Iterable[str], kind: str, *, exact: bool = True,
                   untypable: Optional[list[str]] = None) -> list[str]:
    """The options of the original start that the resumed agent keeps. With a
    command line that is not exact (see System.args), nothing behind the prompt
    is read: its words could look like options."""
    allowed, aliases = (CLAUDE_FLAGS, {}) if kind == "claude" else (CODEX_FLAGS, CODEX_ALIASES)
    kept: list[str] = []
    command = named = prompt = False
    for what, name, value in _read_options(args, kind):
        if what != "option":
            if kind == "codex" and what == "word" and not command and name in ("resume", "fork"):
                command = True
            elif command and not named and not prompt and UUID_RE.match(name):
                named = True                 # the conversation it names
            else:
                prompt = True
                if not exact:
                    break
            continue
        name = aliases.get(name, name)
        if name not in allowed:
            continue
        values = value if isinstance(value, list) else [] if value is None else [value]
        if not allowed[name]:
            if name not in kept:
                kept.append(name)
        elif values and all(typable(item) for item in values):
            if len(values) == 1 and values[0].startswith("-"):
                kept.append(f"{name}={values[0]}")       # apart, `-C -api` would read -api as an option
            else:
                kept += [name, *values]
        elif values and untypable is not None:
            untypable.append(name)
    return kept


def _all_typable(args: Iterable[str], kind: str, *, exact: bool = True) -> bool:
    """Whether every carried option can be typed as it was given. One that
    cannot must not be left out silently: it may be what holds the agent back."""
    left_out: list[str] = []
    _carried_flags(args, kind, exact=exact, untypable=left_out)
    return not left_out


def _command(parts: list[str], env: Optional[dict[str, str]]) -> str:
    assignments = [f"{name}={shlex.quote(value)}" for name, value in (env or {}).items()]
    return " ".join([*assignments, shlex.join(parts)])


def start_command(kind: str, original_args: Iterable[str] = (), env: Optional[dict[str, str]] = None,
                  *, exact: bool = True) -> str:
    """The agent started afresh, with the flags it ran with."""
    if kind not in AGENTS:
        raise ValueError(f"cannot start {kind}")
    return _command([kind, *_carried_flags(original_args, kind, exact=exact)], env)


def choose_command(original_args: Iterable[str] = (), env: Optional[dict[str, str]] = None,
                   *, exact: bool = True) -> str:
    """Codex's own list of this folder's conversations: the user picks one."""
    return _command(["codex", "resume", *_carried_flags(original_args, "codex", exact=exact)], env)


def resume_command(kind: str, session_id: str, original_args: Iterable[str] = (),
                   env: Optional[dict[str, str]] = None, *, exact: bool = True) -> str:
    if not UUID_RE.match(session_id or ""):
        raise ValueError("not a session id")
    flags = _carried_flags(original_args, kind, exact=exact) if kind in AGENTS else []
    if kind == "claude":
        parts = ["claude", "--resume", session_id, *flags]
    elif kind == "codex":
        parts = ["codex", "resume", *flags, session_id]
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
    """A shell waiting at its prompt, not one running a script or `-c` command.
    An option that is followed by a value takes it along, so the value is not
    mistaken for a script: the file bash reads as it starts (`--init-file`,
    `--rcfile`: how editors start their terminals), a named option (`-o vi`),
    and what fish runs before its first prompt (`-C`, `--init-command`)."""
    if proc.name not in SHELLS or not args:
        return False
    rest = iter(args[1:])
    for arg in rest:
        if not arg.startswith("-") or arg == "--":
            return False                        # a script (or what follows `--`)
        if arg.startswith("--"):
            if arg == "--command":
                return False
            if arg in ("--init-file", "--rcfile", "--init-command"):
                next(rest, None)
        elif "c" in arg[1:]:
            return False                        # -c, -lc, -ic …
        elif arg.endswith("o") or (arg.endswith("C") and proc.name == "fish"):
            next(rest, None)                    # -o vi, -lo vi; fish -C 'source …' (elsewhere -C takes no value)
    return True


def _ive_wrapper(proc: Proc, args: tuple[str, ...]) -> bool:
    # The .command file IVE hands a terminal out with, while it runs the agent.
    return proc.name in SHELLS and len(args) > 1 and bool(_IVE_WRAPPER.fullmatch(os.path.basename(args[1])))


def _system_env(system, pids: Iterable[int], names: Iterable[str]) -> dict[int, dict[str, str]]:
    reader = getattr(system, "env", None)
    return reader(pids, names) if reader else {}


def _codex_peers(procs: dict[int, Proc], system, agent: Proc, folders: Iterable[str], codex_home: Path) -> list[Proc]:
    """The other Codex windows that may work in the same folder with the same
    conversations, wherever they run (other terminals, IVE's own tabs)."""
    apart = lambda proc: proc.tty not in {agent.tty, "??", "-", ""}      # noqa: E731  a terminal of its own
    # Its launcher and its own binary are this window; a Codex started from
    # inside it in another terminal is a window of its own.
    own = {pid for pid in _subtree(procs, agent.pid) | {p.pid for p in _ancestors(procs, agent.pid)}
           if pid in procs and not apart(procs[pid])}
    candidates = [p.pid for p in procs.values()
                  if p.pid not in own and p.uid == system.uid() and (p.name == "codex" or _is_runner(p.name))]
    if not candidates:
        return []
    argv = system.args(candidates)
    others = [Proc(**{**procs[pid].__dict__, "args": argv.get(pid, ())}) for pid in candidates]
    others = [_as_agent(p) for p in others if agent_kind(p) == "codex"]
    # A launcher and the Codex binary it started are one window.
    pids = {p.pid for p in others}
    others = [p for p in others
              if not any(parent.pid in pids and parent.tty == p.tty for parent in _ancestors(procs, p.pid))]
    cwds = system.cwds([p.pid for p in others])
    envs = _system_env(system, [p.pid for p in others], (AGENT_HOME_ENV["codex"], "HOME"))
    home = system.home()
    folders = list(folders)
    everywhere = _codex_anywhere(agent.args)
    return [p for p in others
            if _same_folder(str(agent_home("codex", home, envs.get(p.pid), cwds.get(p.pid, ""))), str(codex_home))
            and (everywhere or _codex_anywhere(p.args)
                 or any(_in_folders(folder, folders) for folder in codex_folders(p.args, cwds.get(p.pid, ""))))]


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
    if args(shell) and not _interactive_shell(shell, args(shell)):
        # `exec zsh job.zsh`: the shell is the program here, even while it only waits for input.
        name = shell.name.lstrip("-")
        return Terminal(id=tid, tty=shell.tty, shell_pid=shell.pid, app=host, cwd=cwd_by_pid.get(shell.pid) or "",
                        kind="busy", movable=False, busy_with=name, reason=f"{name} is running a script here")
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
    agent = _as_agent(agent)
    agent_cwd = cwd_by_pid.get(agent.pid) or cwd
    base["cwd"] = agent_cwd
    base["agent_pid"] = agent.pid
    home = system.home()
    env = _system_env(system, [agent.pid], (AGENT_HOME_ENV[kind], "HOME")).get(agent.pid, {})
    if env.get("HOME") and not env.get(AGENT_HOME_ENV[kind]) and not _same_folder(env["HOME"], str(home)):
        # Its account and conversations are in that home; resumed from IVE it would use this one.
        return Terminal(**base, kind=kind, movable=False,
                        reason=f"This {AGENTS[kind]} runs with another home folder, which IVE cannot continue")
    place = agent_home(kind, home, env, agent_cwd)      # where this agent keeps its conversations
    carried = _home_assignment(kind, home, env, agent_cwd)
    if not all(typable(value) for value in carried.values()):
        return Terminal(**base, kind=kind, movable=False,
                        reason=f"IVE cannot type the folder this {AGENTS[kind]} keeps its conversations in")
    exact = bool(getattr(system, "exact_args", True))
    if not exact:
        # Arguments joined by spaces: a prompt cannot be told from options, a folder of
        # two words from two arguments. Which conversation and which limits is a guess.
        return Terminal(**base, kind=kind, movable=False,
                        reason=f"IVE cannot read exactly how this {AGENTS[kind]} was started")
    if not _all_typable(agent.args, kind, exact=exact):
        return Terminal(**base, kind=kind, movable=False,
                        reason=f"IVE cannot type an option this {AGENTS[kind]} was started with")
    if kind == "claude":
        info = claude_session(agent, home, config_dir=place)
        if not info:
            return Terminal(**base, kind=kind, movable=False,
                            reason="IVE cannot tell which Claude Code conversation this is")
        if info["working"]:
            # Ending it now would cut the turn off halfway.
            return Terminal(**base, kind=kind, movable=False, session_id=info["id"], working=True,
                            reason="Claude Code is still working")
        if info["waiting"]:
            # A permission request or a dialog is open: ending it now would take the question away unanswered.
            return Terminal(**base, kind=kind, movable=False, session_id=info["id"], asked=True,
                            reason="Claude Code is waiting for your answer")
        resumed = bool(_options(agent.args, kind) & {"--resume", "-r", "--continue", "-c"})
        if not resumed and not claude_has_transcript(info["id"], home, config_dir=place):
            # Nothing typed yet: there is no conversation to resume, so it starts afresh.
            return Terminal(**base, kind=kind, movable=True,
                            command=start_command(kind, agent.args, carried, exact=exact))
        return Terminal(**base, kind=kind, movable=True, session_id=info["id"],
                        command=resume_command(kind, info["id"], agent.args, carried, exact=exact))
    if "--remote" in _options(agent.args, kind):
        # Its conversations are on another machine: nothing here tells which one it shows.
        return Terminal(**base, kind=kind, movable=False,
                        reason="This Codex works through a remote server, which IVE cannot continue")
    if "--worktree" in _options(agent.args, kind):
        # It works in a checkout it made for itself; resumed from here it would work in this one.
        return Terminal(**base, kind=kind, movable=False,
                        reason="This Codex works in a worktree of its own, which IVE cannot continue")
    folders = codex_folders(agent.args, agent_cwd)
    peers = _codex_peers(procs, system, agent, folders, place)
    state, session_id, working = codex_conversation(agent, folders, place, peers=peers, claimed=claimed)
    if working:
        reason = "Codex is still working" if state == "certain" else "Codex may still be working here"
        return Terminal(**base, kind=kind, movable=False, session_id=session_id, working=True, reason=reason)
    if state == "certain":
        return Terminal(**base, kind=kind, movable=True, session_id=session_id,
                        command=resume_command(kind, session_id, agent.args, carried, exact=exact))
    if state == "fresh":
        return Terminal(**base, kind=kind, movable=True,
                        command=start_command(kind, agent.args, carried, exact=exact))
    return Terminal(**base, kind=kind, movable=True, choose=True,
                    command=choose_command(agent.args, carried, exact=exact))


def list_terminals(system: System | None = None, *, exclude_under: Iterable[int] = (),
                   claimed: Iterable[str] = ()) -> list[Terminal]:
    """Terminals outside IVE, newest first. `claimed` names the Codex
    conversations IVE's own sessions hold: they are nobody else's."""
    system = system or System()
    try:
        procs = system.processes()
    except Exception:                                   # the process table cannot be read right now
        return []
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
    terminals = []
    for shell, tty_procs, host in sorted(found, key=lambda item: -item[0].started):
        try:
            terminals.append(_describe(procs, tty_procs, shell, system, args_by_pid, cwd_by_pid, host=host,
                                       claimed=claimed))
        except Exception:                               # one odd terminal does not empty the list
            terminals.append(Terminal(id=f"{shell.tty}:{shell.pid}", tty=shell.tty, shell_pid=shell.pid, app=host,
                                      cwd=cwd_by_pid.get(shell.pid) or "", kind="shell", movable=False,
                                      reason="IVE cannot read what runs here"))
    return _not_while_drawing(system, terminals)


# Which conversation a Codex window shows is worked out from files, and that
# can miss: a conversation of another window resumed in this one, a project
# folder renamed under a running Codex. So the terminal itself is asked as
# well. A Codex in a turn redraws its status line all the time; an idle one
# writes nothing (measured on live terminals: written to within the last
# tenth of a second while an agent worked, not for half an hour and more
# while they sat idle). One redraw alone says nothing (a resize, the window
# losing focus): only a terminal that keeps being drawn to counts.
_DRAWN_LATELY = 2.0
_DRAWING_WATCH = 1.2


def _not_while_drawing(system, terminals: list[Terminal]) -> list[Terminal]:
    """The same terminals, with every Codex that would move but whose terminal
    is being drawn to right now held back as possibly working."""
    reader = getattr(system, "drawn", None)
    if reader is None:
        return terminals
    watched: dict[str, float] = {}
    for terminal in terminals:
        if terminal.kind == "codex" and terminal.movable:
            at = reader(terminal.tty)
            if at is not None and time.time() - at <= _DRAWN_LATELY:
                watched[terminal.tty] = at
    drawing: set[str] = set()
    deadline = time.monotonic() + _DRAWING_WATCH
    while watched and time.monotonic() < deadline:
        time.sleep(0.15)
        for tty, at in list(watched.items()):
            now = reader(tty)
            if now is not None and now > at:
                drawing.add(tty)
                del watched[tty]
    return [replace(terminal, movable=False, working=True, choose=False, command=None,
                    reason="Codex may still be working here") if terminal.tty in drawing else terminal
            for terminal in terminals]


def inspect_pid(shell_pid: int, system: System | None = None, *, claimed: Iterable[str] = ()) -> Optional[Terminal]:
    """The same description for one of IVE's own terminals (by its shell)."""
    system = system or System()
    try:
        procs = system.processes()
    except Exception:
        return None
    shell = procs.get(shell_pid)
    if not shell or shell.tty in {"??", "-", ""}:
        return None
    tty_procs = [p for p in procs.values() if p.tty == shell.tty]
    if shell.name not in SHELLS:
        # `exec vim` replaced the shell: that program holds the terminal now.
        return Terminal(id=f"{shell.tty}:{shell.pid}", tty=shell.tty, shell_pid=shell.pid, app="IVE", cwd="",
                        kind="busy", movable=False, busy_with=shell.name, reason=f"{shell.name} is running here")
    pids = [p.pid for p in tty_procs]
    try:
        described = _describe(procs, tty_procs, shell, system, system.args(pids), system.cwds(pids), host="IVE",
                              claimed=frozenset(claimed))
    except Exception:
        return Terminal(id=f"{shell.tty}:{shell.pid}", tty=shell.tty, shell_pid=shell.pid, app="IVE", cwd="",
                        kind="shell", movable=False, reason="IVE cannot read what runs here")
    return _not_while_drawing(system, [described])[0]


# ─── Where a pulled-in terminal starts ──────────────────────────────────
# The new IVE terminal belongs to the project that holds the folder, but its
# first shell starts in the folder the terminal had outside and, if an agent
# ran there, continues it. That is written down before the terminal outside is
# ended, so a move interrupted halfway (IVE quit, the window reloaded) still
# finishes the next time the tab's shell starts.

_ARRIVAL_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_ARRIVAL_KEPT = 30 * 24 * 3600.0


def _arrival_path(folder: Path, session_id: str) -> Optional[Path]:
    return folder / f"arrival-{session_id}.json" if _ARRIVAL_ID.fullmatch(session_id or "") else None


def remember_arrival(folder: Path, session_id: str, terminal: Terminal) -> None:
    """Before the terminal outside ends: where it was and how it continues."""
    path = _arrival_path(folder, session_id)
    if path is None:
        return
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    for stale in folder.glob("arrival-*.json"):          # tabs that were never opened
        try:
            if time.time() - stale.stat().st_mtime > _ARRIVAL_KEPT:
                stale.unlink()
        except OSError:
            pass
    _write_arrival(path, {"cwd": terminal.cwd, "command": terminal.command, "kind": terminal.kind, "ended": False,
                          "pid": terminal.agent_pid, "started": terminal.vetted.get(terminal.agent_pid or -1)})


def _write_arrival(path: Path, entry: dict) -> None:
    # Whole or not at all: a reader never finds it half written (and takes that for "called off").
    draft = path.with_name(path.name + ".tmp")
    fd = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(entry, handle)
    os.replace(draft, path)


def confirm_arrival(folder: Path, session_id: str) -> None:
    """The terminal outside has ended: its agent may continue here."""
    path = _arrival_path(folder, session_id)
    entry = arrival(folder, session_id)
    if path is None or entry is None:
        return
    entry["ended"], entry["at"] = True, time.time()
    _write_arrival(path, entry)


def arrival(folder: Path, session_id: str) -> Optional[dict]:
    path = _arrival_path(folder, session_id)
    try:
        if path is None or time.time() - path.stat().st_mtime > _ARRIVAL_KEPT:
            return None                      # none, or too old to act on
        entry = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return entry if isinstance(entry, dict) else None


def arrival_command(entry: dict) -> Optional[str]:
    """The command to continue with, once it is certain the agent outside is
    gone. While that process still runs the move never happened: None."""
    command = entry.get("command")
    if not isinstance(command, str) or not command.strip() or not typable(command):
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


def _resumed_by(command: str) -> tuple[Optional[str], Optional[str], dict[str, str]]:
    """(agent, conversation, environment) of a resume command IVE built."""
    try:
        words = shlex.split(command)
    except ValueError:
        return None, None, {}
    env = {}
    while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0], re.S):
        name, _, value = words.pop(0).partition("=")
        env[name] = value
    kind = words[0] if words and words[0] in AGENTS else None
    return kind, (_named_conversation(words, kind) if kind else None), env


def in_folder(command: str, folder: str, shell_pid: Optional[int] = None, system: "System | None" = None) -> Optional[str]:
    """The command as it is typed into a shell: with the folder it belongs to
    in front, unless the shell is in that folder. Relative options (`-C api`)
    and Claude Code's lookup of the conversation depend on it, and a shell
    need not be where it was started (a `cd` in the login files, a folder that
    is gone and was replaced by another). None: the folder cannot be typed."""
    if not folder:
        return command
    if shell_pid:
        try:
            here = (system or System()).cwds([shell_pid]).get(shell_pid)
        except Exception:
            here = None
        if here and _same_folder(here, folder):
            return command
    if not typable(folder):
        return None
    return f"cd -- {shlex.quote(folder)} && {command}"


def asks_which_conversation(command: str) -> bool:
    """Whether a command IVE built is Codex's own list (`codex resume` without a conversation)."""
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0], re.S):
        words.pop(0)
    return words[:1] == ["codex"] and not _starts_conversation(words) and not _codex_named(words)


def _named_conversation(args: Iterable[str], kind: str) -> Optional[str]:
    """The conversation a command line names: `codex resume <id>`, `claude --resume <id>`."""
    if kind == "codex":
        return _codex_named(args)
    return next((value for what, name, value in _read_options(args, kind)
                 if what == "option" and name in ("--resume", "-r", "--session-id") and value and UUID_RE.match(value)),
                None)


def runs_already(command: str, system: "System | None" = None) -> bool:
    """Whether the conversation a resume command names is open in some Claude
    Code or Codex of this user right now: a tab that was left over from an
    interrupted move must not open it a second time. Claude Code says which
    conversation it shows; a Codex is known by the one it was started with."""
    kind, wanted, env = _resumed_by(command)
    if not kind or not wanted:
        return False
    system = system or System()
    procs = system.processes()
    mine = [p.pid for p in procs.values() if p.uid == system.uid() and (p.name in AGENTS or _is_runner(p.name))]
    argv = system.args(mine)
    home = system.home()
    place = agent_home(kind, home, env, "/")
    for pid in mine:
        proc = Proc(**{**procs[pid].__dict__, "args": argv.get(pid, ())})
        if agent_kind(proc) != kind:
            continue
        proc = _as_agent(proc)
        info = claude_session(proc, home, config_dir=place) if kind == "claude" else None
        shown = info["id"] if info else _named_conversation(proc.args, kind)
        if shown and shown.lower() == wanted.lower():
            return True
    return False


def may_run_already(command: str, folder: str, since: Optional[float], system: "System | None" = None) -> bool:
    """Whether a Codex that may show the conversation this command resumes was
    started since `since` (when the terminal it came from ended): one started
    with `codex resume` and no conversation named (`--last`, or a pick from the
    list), with the same place for conversations, in this folder. Which one it
    shows cannot be read from it, so a tab left over from an interrupted move
    does not open the conversation by itself next to it."""
    kind, wanted, env = _resumed_by(command)
    if kind != "codex" or not wanted or not since:
        return False
    system = system or System()
    procs = system.processes()
    mine = [p.pid for p in procs.values()
            # start times are whole seconds: one from the same second counts
            if p.uid == system.uid() and p.started >= since - 1 and (p.name == "codex" or _is_runner(p.name))]
    if not mine:
        return False
    argv = system.args(mine)
    later = [Proc(**{**procs[pid].__dict__, "args": argv.get(pid, ())}) for pid in mine]
    later = [_as_agent(p) for p in later if agent_kind(p) == "codex"]
    later = [p for p in later if not _starts_conversation(p.args) and not _codex_named(p.args)]
    if not later:
        return False
    cwds = system.cwds([p.pid for p in later])
    envs = _system_env(system, [p.pid for p in later], (AGENT_HOME_ENV["codex"], "HOME"))
    home = system.home()
    place = str(agent_home("codex", home, env, folder))
    return any(_same_folder(str(agent_home("codex", home, envs.get(p.pid), cwds.get(p.pid, ""))), place)
               and (_codex_anywhere(p.args) or _in_folders(folder, codex_folders(p.args, cwds.get(p.pid, ""))))
               for p in later)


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
    if terminal.asked:
        return f"{reason}. Answer it first, then {again} again."
    return f"{reason}."


def end_agent(terminal: Terminal) -> bool:
    """Ask the agent to quit, and wait for it: it saves its conversation on the
    way out. Never forced: an agent that does not quit stays where it is."""
    if not terminal.agent_pid:
        return True
    return end_process(terminal.agent_pid, timeout=8.0, started=terminal.vetted.get(terminal.agent_pid), force=False)


def agent_gone(terminal: Terminal) -> Optional[bool]:
    """Whether the agent a terminal ran has ended. None: it ran none, or it cannot be told."""
    if not terminal.agent_pid:
        return None
    try:
        return not _alive(terminal.agent_pid, terminal.vetted.get(terminal.agent_pid))
    except Exception:
        return None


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
    for stale in (*folder.glob("ive-handoff-*.command"), *folder.glob("ive-handoff-*.ack*")):
        try:
            if time.time() - stale.stat().st_mtime > 120:
                stale.unlink()
        except OSError:
            pass
    path = folder / f"ive-handoff-{os.urandom(6).hex()}.command"
    ack = shlex.quote(str(ack_file(path)))
    draft = shlex.quote(str(ack_file(path)) + ".tmp")
    # The report appears whole (written aside, then renamed), and names the
    # process that runs here: a window closed right after is not taken for a start.
    lines = ["#!/bin/sh", 'rm -f -- "$0"',
             f"cd -- {shlex.quote(cwd)} || {{ printf 'failed\\n' > {draft} && mv -f {draft} {ack}; exit 1; }}",
             f"printf '\\033]0;%s\\007' {shlex.quote(title)}", "clear",
             f"printf 'started %s\\n' \"$$\" > {draft} && mv -f {draft} {ack}"]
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
    otherwise what went wrong ("not started", also when its report does not
    say what runs there, "folder", "exited <status>", or "closed" when the
    window was gone again)."""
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
        until = time.monotonic() + (settle if has_command else 0)
        while True:
            text = report()
            if text.startswith("failed"):
                return "folder"
            ended = re.search(r"exited (\d+)", text)
            if ended:
                return f"exited {ended.group(1)}"
            if time.monotonic() >= until:
                runner = re.search(r"started (\d+)", text)
                if not runner:
                    # Empty, unreadable or without the process that runs there: it says
                    # nothing about a start, and the session does not leave IVE on it.
                    return "not started"
                if not _alive(int(runner.group(1))):
                    return "closed"                   # the window was closed before anything ran in it
                return None
            time.sleep(0.1)
    finally:
        ack.unlink(missing_ok=True)


def open_in_terminal(path: Path, opener: Callable[[list[str]], object] | None = None) -> None:
    run = opener or (lambda args: subprocess.run(args, check=True, timeout=15, capture_output=True))
    run(["open", "-a", "Terminal", str(path)])
