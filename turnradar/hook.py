"""The isolated hook entry point. No imports from the session's working directory."""

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from typing import NamedTuple


SESSION_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
PANE = re.compile(r"%[0-9]{1,10}")
EVENTS = {
    "sessionStart": "start",
    "sessionEnd": "end",
    "userPromptSubmitted": "prompt",
    "agentStop": "stop",
    "errorOccurred": "error",
    "notification": "notice",
    "postToolUse": "progress",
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
            command["matcher"] = "permission_prompt|elicitation_dialog"
        hooks[event] = [command]
    return {"version": 1, "hooks": hooks}


class Event(NamedTuple):
    sid: str
    at: int
    kind: str
    ref: str = ""
    pane: str = ""


def normalize(event, data, pane=""):
    if not isinstance(data, dict) or event not in EVENTS:
        return None
    if any(data.get(k) for k in ("agentId", "agentType", "parentAgentId",
                                 "agent_id", "agent_type", "parent_agent_id")):
        return None
    sid, at = data.get("sessionId"), data.get("timestamp")
    if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
        return None
    if type(at) is not int or not 0 < at < 253402300800000:
        return None
    kind = EVENTS[event]
    if kind == "notice":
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


def record(root, event):
    db = connect(root)
    try:
        with db:
            db.execute("INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?, ?)", event)
    finally:
        db.close()


def main():
    try:
        os.umask(0o077)
        event = normalize(sys.argv[1], json.load(sys.stdin.buffer), os.getenv("TMUX_PANE", ""))
        if event:
            record(home(), event)
    except Exception:
        # Never echo payloads, emit hook decisions, or interfere with a CLI turn.
        pass


if __name__ == "__main__":
    main()
