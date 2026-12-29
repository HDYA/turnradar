"""The isolated hook entry point. No imports from the session's working directory."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import tempfile
from typing import NamedTuple


SESSION_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
PANE = re.compile(r"%[0-9]{1,10}")
AGENT_IDLE_NOTICE = re.compile(
    r'<system_notification>\nAgent "[^"\r\n]+" \([^()\r\n]+\) has finished '
    r'processing and is now idle\.\n</system_notification>')
EVENTS = {
    "sessionStart": "start",
    "sessionEnd": "end",
    "userPromptSubmitted": "prompt",
    "agentStop": "stop",
    "errorOccurred": "error",
    "notification": "notice",
    "postToolUse": "progress",
    "subagentStart": "agent_start",
    "subagentStop": "background_end",
}


def home():
    return Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")


def configuration():
    hooks = {}
    for event in EVENTS:
        command = {
            "type": "command",
            "exec": sys.executable,
            "args": ["-I", str(Path(__file__).resolve()), event],
            "timeoutSec": 2,
        }
        if event == "notification":
            command["matcher"] = "permission_prompt|elicitation_dialog|shell_completed"
        if event == "postToolUse":
            # Older configurations don't subscribe to shell completions.
            command["args"].append("--background")
        hooks[event] = [command]
    return {"version": 1, "hooks": hooks}


class Event(NamedTuple):
    sid: str
    at: int
    kind: str
    ref: str = ""
    pane: str = ""


def background(sid, at, kind, source, identifier):
    if not isinstance(identifier, str) or not identifier:
        return None
    ref = hashlib.sha256(f"{source}:{identifier}".encode()).hexdigest()
    return Event(sid, at, kind, ref)


def shell_event(progress, data):
    """Recognize CLI control markers, not arbitrary lines in command output."""
    tool, args, result = data.get("toolName"), data.get("toolArgs"), data.get("toolResult")
    if tool not in ("bash", "read_bash", "stop_bash"):
        return None
    if not isinstance(args, dict) or not isinstance(result, dict) or result.get("resultType") != "success":
        return None
    text = result.get("textResultForLlm")
    if not isinstance(text, str):
        return None
    tail = text.rstrip().rpartition("\n")[2]
    if tool == "bash" and not args.get("detach"):
        if args.get("mode") == "async":
            match = re.fullmatch(r"<command started in background with shellId: ([^<>\n]+)>", text.strip())
        else:
            match = re.fullmatch(r"<command with shellId: ([^<>]+?) (?:is still running after "
                                 r"\d+ seconds|moved to background for a new user message)\.[^<>]*>", tail)
        if match:
            return background(progress.sid, progress.at, "shell_start", "shell", match[1])
    elif tool in ("read_bash", "stop_bash"):
        shell = args.get("shellId")
        if not isinstance(shell, str) or not shell:
            return None
        if ((tool == "stop_bash" and tail == f"<command with id: {shell} stopped>") or
                (tool == "read_bash" and re.fullmatch(
                    rf"<shellId: {re.escape(shell)} completed with exit code -?\d+>", tail))):
            return background(progress.sid, progress.at, "background_end", "shell", shell)
    return None


def normalize(event, data, pane=""):
    if not isinstance(data, dict) or event not in EVENTS:
        return None
    sid, at = data.get("sessionId"), data.get("timestamp")
    if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
        return None
    if type(at) is not int or not 0 < at < 253402300800000:
        return None
    kind = EVENTS[event]
    if event in ("subagentStart", "subagentStop"):
        if data.get("parentAgentId") != sid:
            return None
        return background(sid, at, kind, "agent", data.get("agentId"))
    if event == "userPromptSubmitted" and data.get("agentId") == sid:
        # A follow-up runs in the child's session without another subagentStart.
        parent = data.get("parentAgentId")
        if isinstance(parent, str) and parent != sid and SESSION_ID.fullmatch(parent):
            return background(parent, at, "agent_start", "agent", sid)
        return None
    if any(data.get(k) for k in ("agentId", "agentType", "parentAgentId",
                                 "agent_id", "agent_type", "parent_agent_id")):
        return None
    if kind == "notice":
        if data.get("notification_type") == "shell_completed":
            message = data.get("message")
            if not isinstance(message, str):
                return None
            # The command description can itself mention an earlier shell ID.
            _, marker, tail = message.rpartition(" (shellId: ")
            match = marker and re.fullmatch(r"(.+)\) has (?:completed successfully|"
                                            r"exited with exit code -?\d+)\.", tail)
            return background(sid, at, "background_end", "shell", match[1]) if match else None
        kind = {"permission_prompt": "permission", "elicitation_dialog": "input"}.get(
            data.get("notification_type"))
        if not kind:
            return None
    elif kind == "error" and data.get("recoverable") is not False:
        return None
    elif kind == "progress" and data.get("toolName") == "ask_user":
        kind = "answer"
    ref = data.get("toolCallId")
    if kind in ("input", "permission", "progress", "answer") and isinstance(ref, str) and ref:
        ref = hashlib.sha256(ref.encode()).hexdigest()
    else:
        ref = ""
    return Event(sid, at, kind, ref, pane if PANE.fullmatch(pane) else "")


def connect(root, *, monitor=False):
    directory = root / "turnradar"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError
    path = directory / "state.sqlite3"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError
    finally:
        os.close(fd)
    db = sqlite3.connect(path, timeout=1 if monitor else 0.25)
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            sid TEXT, at INTEGER, kind TEXT, ref TEXT, pane TEXT,
            PRIMARY KEY (sid, at, kind, ref)
        ) WITHOUT ROWID""")
        if monitor:
            # Only the long-lived reader switches modes, never concurrent startup hooks.
            db.execute("PRAGMA journal_mode=WAL").fetchone()
    except sqlite3.Error:
        db.close()
        raise
    return db


def busy(error):
    return str(error) in ("database is locked", "database is busy", "database table is locked")


def insert(db, events):
    db.executemany("INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?, ?)", events)


def known_agent(root, event):
    # Foreground-only hook configurations receive prompts but never subagentStop.
    with closing(connect(root)) as db:
        return db.execute("""SELECT 1 FROM events WHERE sid=? AND at<=? AND ref=?
                             AND kind IN ('agent_start', 'background_start')
                             ORDER BY at DESC LIMIT 1""", (event.sid, event.at, event.ref)).fetchone()


def delayed_agent_notice(root, event, prompt):
    if not isinstance(prompt, str) or not AGENT_IDLE_NOTICE.fullmatch(prompt):
        return False
    # A queued idle notice can outlive its stop. A newer completion could be
    # waking the foreground legitimately, so only suppress an unambiguous replay.
    with closing(connect(root)) as db:
        last = db.execute("""SELECT at, ref FROM events WHERE sid=? AND at<=?
                             AND kind='background_end' ORDER BY at DESC LIMIT 1""",
                          (event.sid, event.at)).fetchone()
        if not last:
            return False
        return db.execute("""SELECT 1 FROM events WHERE sid=? AND at>? AND at<=?
                             AND ref=? AND kind='agent_start' LIMIT 1""",
                          (event.sid, last[0], event.at, last[1])).fetchone() is not None


def record(root, event, *additional):
    events = (event, *additional)
    try:
        with closing(connect(root)) as db, db:
            insert(db, events)
    except sqlite3.OperationalError as error:
        if not busy(error):
            raise
        # Keep the hook bounded. Publish the whole normalized batch or none of it.
        temp = tempfile.NamedTemporaryFile(dir=root / "turnradar", prefix="pending-", delete=False)
        try:
            with temp:
                temp.write(json.dumps(events).encode())
            os.replace(temp.name, temp.name + ".json")
        finally:
            Path(temp.name).unlink(missing_ok=True)


def main():
    try:
        os.umask(0o077)
        data = json.load(sys.stdin.buffer)
        event = normalize(sys.argv[1], data, os.getenv("TMUX_PANE", ""))
        if event:
            if sys.argv[1] == "userPromptSubmitted" and event.kind == "agent_start":
                if not known_agent(home(), event):
                    return
            if event.kind == "prompt" and delayed_agent_notice(home(), event, data.get("prompt")):
                return
            if event.kind == "progress" and sys.argv[2:] == ["--background"]:
                shell = shell_event(event, data)
                if shell:
                    record(home(), event, shell)
                    return
            record(home(), event)
    except Exception:
        # Never echo payloads, emit hook decisions, or interfere with a CLI turn.
        pass


if __name__ == "__main__":
    main()
