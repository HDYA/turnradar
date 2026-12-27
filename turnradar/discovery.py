"""Version-sensitive Copilot CLI metadata lives here, not in the reducer."""

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

from .hook import PANE, SESSION_ID


PROC = Path("/proc")


@dataclass(frozen=True)
class Live:
    sid: str
    since: int
    name: str | None
    cwd: str | None = field(default=None, repr=False)
    pid: int | None = field(default=None, repr=False)


def linux_start(fields):
    boot = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
    return boot + int(fields[19]) / os.sysconf("SC_CLK_TCK")


def process_start(pid):
    """Return epoch seconds for an owned live CLI; never rely on kill(pid, 0) alone."""
    if sys.platform == "darwin":
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "uid=,state=,lstart=,comm="],
            env=dict(os.environ, LC_ALL="C"), capture_output=True, text=True, timeout=1)
        if not result.stdout.strip():
            return None
        uid, state, *parts = result.stdout.strip().split(None, 7)
        if int(uid) != os.getuid() or state.startswith("Z"):
            return None
        if len(parts) != 6 or Path(parts[-1]).name != "copilot":
            raise ValueError
        return time.mktime(time.strptime(" ".join(parts[:5]), "%a %b %d %H:%M:%S %Y"))

    proc = PROC / str(pid)
    try:
        if proc.stat().st_uid != os.getuid():
            return None
        fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] in ("Z", "X"):
            return None
        if Path(os.readlink(proc / "exe")).name.removesuffix(" (deleted)") != "copilot":
            raise ValueError
        return linux_start(fields)
    except (FileNotFoundError, ProcessLookupError):
        return None


def shells_gone(session):
    """CLI 1.0.129 launches attached Linux commands as direct children."""
    if not session.pid or sys.platform != "linux":
        return False
    try:
        tasks = PROC / str(session.pid) / "task"
        threads = list(tasks.iterdir())
        if not threads:
            return False
        for thread in threads:
            for child in (thread / "children").read_text().split():
                fields = (PROC / child / "stat").read_bytes().rsplit(b")", 1)[1].split()
                # A later launch can be missing too. Exclude only pre-lock services.
                if linux_start(fields) * 1000 + 20 >= session.since:
                    return False
        return True
    except (OSError, ValueError, IndexError):
        return False


def owned_file(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > limit:
            raise ValueError
        return stream.read(limit + 1).decode("utf-8"), info.st_mtime_ns


def lock_time(path, pid, start):
    body, ns = owned_file(path, 32)
    if body.strip() != str(pid):
        raise ValueError
    # An older incarnation of this PID cannot own the current process.
    return ns if ns / 1e9 + 0.02 >= start else None


def discover_homes(warn):
    """Find native Linux CLI homes from open session holds, not process environments."""
    roots = set()
    try:
        processes = list(PROC.iterdir())
    except OSError:
        warn("home_scan_error")
        return []
    for proc in processes:
        if not proc.name.isdecimal():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            if Path(os.readlink(proc / "exe")).name.removesuffix(" (deleted)") != "copilot":
                continue
        except OSError:
            continue
        try:
            start = process_start(int(proc.name))
            if start is None:
                continue
            for fd in (proc / "fd").iterdir():
                try:
                    path = Path(os.readlink(fd))
                    if not path.is_absolute() or path.name not in (
                            f"inuse.{proc.name}.hold", f"inuse.{proc.name}.lock"):
                        continue
                    if not SESSION_ID.fullmatch(path.parent.name) or path.parent.parent.name != "session-state":
                        continue
                    root = path.parents[2]
                    if root.stat().st_uid != os.getuid() or not path.samefile(fd):
                        continue
                    if lock_time(path.with_suffix(".lock"), proc.name, start) is not None:
                        roots.add(root)
                except FileNotFoundError:
                    continue
                except (OSError, ValueError):
                    warn("home_scan_error")
        except (FileNotFoundError, ProcessLookupError):
            continue
        except (OSError, ValueError, IndexError):
            warn("home_scan_error")
    return sorted(roots)


def scalar(value):
    if value.startswith('"'):
        return json.loads(value)
    if value.startswith("'") and value.endswith("'") and len(value) >= 2:
        return value[1:-1].replace("''", "'")
    if value.startswith(("'", "|", ">", "!", "&", "*", "{", "[")) or " #" in value:
        raise ValueError
    return value


def workspace_fields(path, sid):
    raw, _ = owned_file(path, 256 * 1024)
    fields = {}
    previous = None
    # Unicode separators inside a scalar must not introduce metadata keys.
    for line in re.split(r"\r\n?|\n", raw):
        if line.startswith(" ") and previous == "name":
            fields["name"] += " " + line.strip()
            continue
        key, sep, value = line.partition(":")
        previous = key
        if sep and key == "cwd":
            fields[key] = value.strip() if key not in fields else ""
        elif sep and key in ("name", "id"):
            if key in fields:
                raise ValueError
            fields[key] = value.strip()
    if scalar(fields.get("id", "")) != sid:
        raise ValueError
    return fields


def workspace_cwd(fields):
    try:
        cwd = scalar(fields.get("cwd", ""))
        cwd.encode("utf-8")
        return cwd if cwd.startswith("/") else None
    except ValueError:
        return None


def workspace_name(fields):
    name = scalar(fields.get("name", ""))
    name.encode("utf-8")
    return name or None


def discover(root, warn, uncertain=None):
    def unreadable(sid):
        if uncertain is not None:
            uncertain.add(sid)
        warn("metadata")

    sessions = root / "session-state"
    try:
        folders = list(sessions.iterdir())
    except FileNotFoundError:
        return []
    owners = {}
    live = []
    for folder in folders:
        if not SESSION_ID.fullmatch(folder.name):
            continue
        try:
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                continue
            locks = {}
            for lock in folder.iterdir():
                if not lock.name.startswith("inuse.") or not lock.name.endswith(".lock"):
                    continue
                match = re.fullmatch(r"inuse\.([1-9][0-9]{0,9})\.lock", lock.name)
                if not match:
                    unreadable(folder.name)
                    continue
                pid = int(match[1])
                try:
                    if pid not in owners:
                        owners[pid] = process_start(pid)
                    start = owners[pid]
                    if start is None:
                        continue
                    ns = lock_time(lock, pid, start)
                    if ns is not None:
                        locks[pid] = ns
                except FileNotFoundError:
                    continue
                except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
                    unreadable(folder.name)
            if not locks:
                continue
            name = cwd = None
            try:
                fields = workspace_fields(folder / "workspace.yaml", folder.name)
                cwd = workspace_cwd(fields)
                name = workspace_name(fields)
            except (OSError, ValueError):
                warn("metadata")
            owner = next(iter(locks)) if len(locks) == 1 else None
            live.append(Live(folder.name, max(locks.values()) // 1_000_000, name, cwd, owner))
        except FileNotFoundError:
            continue
        except OSError:
            unreadable(folder.name)
    return live


@dataclass(frozen=True)
class Location:
    session: str
    window: str
    pane: str


def location(pane):
    if not PANE.fullmatch(pane):
        return None
    try:
        result = subprocess.run(
            ["tmux", "display-message", "-p", "-t", pane,
             "#{session_name}\t#{window_name}\t#{pane_id}"],
            capture_output=True, text=True, timeout=0.25, check=True)
        session, window, actual = result.stdout.rstrip("\n").split("\t")
        if actual == pane:
            return Location(session, window, pane)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None
