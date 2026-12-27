from dataclasses import asdict, dataclass, field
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
    cwd: str | None = field(default=None, repr=False)

    def data(self):
        row = {"id": self.id, "name": self.name, "status": self.status,
               "status_since": self.status_since}
        if self.tmux is not None:
            row["tmux"] = asdict(self.tmux)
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
         "background_start", "background_end", "stop", "error", "end")
ATTENTION = {"waiting_permission", "waiting_input", "error"}


def reduce_events(events, lock_since=None):
    status, since, pane = "unknown", None, ""
    blocked = False
    waits = {}
    background = set()
    # Replay in event time, not the order in which asynchronous hooks acquired SQLite.
    events = sorted(events, key=lambda e: (e.at, ORDER.index(e.kind), e.ref))
    prompts = {e.at for e in events if e.kind == "prompt"}
    resumed = (lock_since is not None and any(at > lock_since for at in prompts)
               and any(e.kind == "start" and e.at == lock_since for e in events))
    for event in events:
        kind = event.kind
        # The CLI clock only has millisecond precision. Prefer evidence of the new generation.
        if kind == "end" and resumed and event.at == lock_since:
            continue
        if kind == "stop" and event.at in prompts:
            continue
        if status == "ended" and kind != "start":
            continue
        if kind == "start" or event.pane:
            pane = event.pane
        # Discovery already excludes prior locks. Refreshing this identity is not a response.
        if kind == "start" and status != "ended":
            continue
        if kind in ("background_start", "background_end"):
            if kind == "background_start":
                background.add(event.ref)
            else:
                background.discard(event.ref)
            if status not in ("idle", "waiting_background"):
                continue
            new = "waiting_background" if background else "idle"
        elif kind in ("start", "end", "prompt", "stop", "error"):
            waits.clear()
            if kind in ("start", "end"):
                background.clear()
            if kind != "stop":
                blocked = kind == "error"
            new = {"start": "unknown", "end": "ended", "prompt": "working",
                   "stop": "error" if blocked else "idle", "error": "error"}[kind]
            if new == "idle" and background:
                new = "waiting_background"
        elif kind in ("input", "permission"):
            waits[(kind, event.ref)] = "waiting_" + kind
            new = waits[(kind, event.ref)]
        else:
            # One completion can resolve at most one wait; prefer an exact match.
            if event.ref and ("input", event.ref) in waits:
                del waits["input", event.ref]
            elif event.ref and ("permission", event.ref) in waits:
                del waits["permission", event.ref]
            elif kind == "answer":
                waits.pop(("input", ""), None)
            if waits:
                if status in waits.values():
                    continue
                new = next(reversed(waits.values()))
            else:
                new = "error" if blocked else "working"
        if new != status:
            status, since = new, None if new == "unknown" else iso(event.at)
    return status, since, pane


class Collector:
    def __init__(self, root, warn):
        self.root = root
        self.warn = warn
        self.db = None
        self.cleanup_at = 0
        self.absent_since = {}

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

    def _prune(self, db, live, uncertain, now):
        cutoff = now - 3600_000
        current = {s.sid: s.since for s in live}
        oldest = db.execute("SELECT sid, min(at) FROM events "
                            "WHERE typeof(at)='integer' GROUP BY sid").fetchall()
        absent = {}
        for sid, first in oldest:
            if sid in uncertain:
                continue
            if sid not in current:
                # A quiet session may have been waiting for hours before the first missed scan.
                absent[sid] = self.absent_since.get(sid, now)
                if absent[sid] > cutoff:
                    continue
            before = min(current.get(sid, cutoff), cutoff)
            if first < before:
                db.execute("DELETE FROM events WHERE sid=? AND at<?", (sid, before))
        self.absent_since = absent

    def _events(self, live, now, uncertain):
        if not (self.root / "turnradar").exists():
            return {}
        for session in live:
            self.absent_since.pop(session.sid, None)
        for sid in uncertain:
            self.absent_since.pop(sid, None)
        try:
            if not self.db:
                self.db = connect(self.root, monitor=True)
            with self.db as db:
                if now >= self.cleanup_at:
                    self._prune(db, live, uncertain, now)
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
        uncertain = set()
        live = discover(self.root, self.warn, uncertain)
        now = time.time_ns() // 1_000_000
        events = self._events(live, now, uncertain)
        sessions = []
        panes = {}
        for candidate in live:
            status, since, pane = reduce_events(events.get(candidate.sid, ()), candidate.since)
            if status == "ended":
                continue
            if pane and pane not in panes:
                panes[pane] = location(pane)
            sessions.append(Session(candidate.sid, candidate.name, status, since, panes.get(pane),
                                    cwd=candidate.cwd))
        sessions.sort(key=lambda s: (s.status not in ATTENTION, s.id))
        return Snapshot(iso(now), tuple(sessions))
