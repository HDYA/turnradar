from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from .discovery import Location, discover, location
from .hook import Event, PANE, connect


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class Session:
    id: str
    name: str | None
    status: str
    status_since: str | None
    tmux: Location | None = None

    def data(self):
        row = asdict(self)
        if self.tmux is None:
            del row["tmux"]
        return row


@dataclass(frozen=True)
class Snapshot:
    updated_at: str
    sessions: tuple[Session, ...]

    def data(self):
        return {"schema_version": 1, "updated_at": self.updated_at,
                "sessions": [s.data() for s in self.sessions]}

    def encode(self):
        return (json.dumps(self.data(), ensure_ascii=False) + "\n").encode("utf-8")


def export(path: Path, contents: bytes):
    temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with temp as f:
            f.write(contents)
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


ORDER = ("start", "prompt", "permission", "input", "progress", "answer",
         "stop", "error", "end")
ATTENTION = {"waiting_permission", "waiting_input", "error"}


def reduce_events(events):
    status, since, pane = "unknown", None, ""
    waits = {}
    # Replay in event time, not the order in which asynchronous hooks acquired SQLite.
    for event in sorted(events, key=lambda e: (e.at, ORDER.index(e.kind), e.ref)):
        kind = event.kind
        if status == "ended" and kind != "start":
            continue
        if kind == "start" or event.pane:
            pane = event.pane
        # Discovery already excludes prior locks. Refreshing this identity is not a response.
        if kind == "start" and status != "ended":
            continue
        if kind in ("start", "end", "prompt", "stop", "error"):
            waits.clear()
            new = {"start": "unknown", "end": "ended", "prompt": "working",
                   "stop": "error" if status == "error" else "idle", "error": "error"}[kind]
        elif kind in ("input", "permission"):
            waits[(kind, event.ref)] = "waiting_" + kind
            new = waits[(kind, event.ref)]
        else:
            if waits:
                # Uncorrelated parallel completions are not evidence of an approval.
                if event.ref:
                    waits.pop(("permission", event.ref), None)
                    waits.pop(("input", event.ref), None)
                if kind == "answer":
                    waits.pop(("input", ""), None)
                if waits:
                    if status in waits.values():
                        continue
                    new = next(reversed(waits.values()))
                else:
                    new = "working"
            elif status not in ("idle", "error"):
                new = "working"
            else:
                continue
        if new != status:
            status, since = new, None if new == "unknown" else iso(event.at)
    return status, since, pane


class Collector:
    def __init__(self, root, warn):
        self.root = root
        self.warn = warn
        self.db = None
        self.cleanup_at = 0

    def close(self):
        if self.db:
            self.db.close()
            self.db = None

    def _session_events(self, db, session, now):
        rows = db.execute("SELECT sid, at, kind, ref, pane FROM events "
                          "WHERE sid=? AND at>=? AND at<=?", (session.sid, session.since, now))
        events = []
        for row in rows:
            event = Event(*row)
            if (event.kind not in ORDER or type(event.at) is not int
                    or not isinstance(event.ref, str) or not isinstance(event.pane, str)
                    or (event.pane and not PANE.fullmatch(event.pane))):
                self.warn("handoff")
                return []
            events.append(event)
        return events

    def _events(self, live, now):
        if not (self.root / "turnradar").exists():
            return {}
        try:
            if not self.db:
                self.db = connect(self.root, monitor=True)
            with self.db as db:
                if now >= self.cleanup_at:
                    # Keep a grace period for hooks racing lock creation or a scan.
                    cutoff = now - 3600_000
                    current = {s.sid: s.since for s in live}
                    oldest = db.execute("SELECT sid, min(at) FROM events "
                                        "WHERE typeof(at)='integer' GROUP BY sid").fetchall()
                    for sid, first in oldest:
                        before = min(current.get(sid, cutoff), cutoff)
                        if first < before:
                            db.execute("DELETE FROM events WHERE sid=? AND at<?", (sid, before))
                    self.cleanup_at = now + 600_000
                if not db.in_transaction:
                    db.execute("BEGIN")
                return {s.sid: self._session_events(db, s, now) for s in live}
        except (OSError, sqlite3.Error) as error:
            self.close()
            if isinstance(error, OSError):
                self.warn("storage")
            elif str(error) in ("database is locked", "database is busy", "database table is locked"):
                self.warn("busy")
            else:
                self.warn("handoff")
            return {}

    def collect(self):
        live = discover(self.root, self.warn)
        now = time.time_ns() // 1_000_000
        events = self._events(live, now)
        sessions = []
        panes = {}
        for candidate in live:
            status, since, pane = reduce_events(events.get(candidate.sid, ()))
            if status == "ended":
                continue
            if pane and pane not in panes:
                panes[pane] = location(pane)
            sessions.append(Session(candidate.sid, candidate.name, status, since, panes.get(pane)))
        sessions.sort(key=lambda s: (s.status not in ATTENTION, s.id))
        return Snapshot(iso(now), tuple(sessions))
