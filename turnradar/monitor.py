from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time

from .discovery import Location, discover, location, owned_file, shells_gone
from .hook import Event, PANE, SESSION_ID, busy, connect, insert


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class Job:
    kind: str
    short: str
    since: str


@dataclass(frozen=True)
class Session:
    id: str
    name: str | None
    status: str
    status_since: str | None
    tmux: Location | None = None
    cwd: str | None = field(default=None, repr=False)
    evidence: str | None = None
    jobs: tuple[Job, ...] = ()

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


def collect_snapshots(collectors, warn):
    if len(collectors) == 1:
        return next(iter(collectors.values())).collect()
    sessions = {}
    updated = None
    for collector in collectors.values():
        try:
            snapshot = collector.collect()
        except OSError:
            warn("scan_error")
            continue
        updated = snapshot.updated_at
        for session in snapshot.sessions:
            # A copied home can have the same UUID. Never combine unrelated event streams.
            if session.id in sessions:
                warn("duplicate_session")
                continue
            sessions[session.id] = session
    if updated is None:
        raise OSError
    return Snapshot(updated, tuple(sorted(sessions.values(), key=session_order)))


def session_order(session):
    return session.status not in ATTENTION, session.id


def export(path: Path, contents: bytes):
    temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with temp as f:
            f.write(contents)
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


STARTS = ("background_start", "shell_start", "agent_start")
ORDER = ("start", "prompt", "permission", "input", "progress", "answer",
         *STARTS, "background_end", "stop", "error", "end")
ATTENTION = {"waiting_permission", "waiting_input", "error"}


def valid_event(event):
    return (isinstance(event.sid, str) and SESSION_ID.fullmatch(event.sid)
            and event.kind in ORDER and type(event.at) is int and 0 < event.at < 253402300800000
            and isinstance(event.ref, str) and (not event.ref or re.fullmatch("[0-9a-f]{64}", event.ref))
            and (event.ref or event.kind not in (*STARTS, "background_end"))
            and isinstance(event.pane, str)
            and (not event.pane or PANE.fullmatch(event.pane)))


def reduce_events(events, lock_since=None, *, live=None):
    return replay(events, lock_since, live=live)[:4]


def replay(events, lock_since=None, *, live=None):
    status, since, pane = "unknown", None, ""
    if events is None:
        return status, since, pane, "events_unavailable", ()
    blocked = False
    waits = {}
    background = {}
    # Replay in event time, not the order in which asynchronous hooks acquired SQLite.
    events = sorted(events, key=lambda e: (e.at, ORDER.index(e.kind), e.ref))
    evidence = "no_activity" if events else "no_events"
    prompts = {e.at for e in events if e.kind == "prompt"}
    # Old hooks wrote shell starts with a progress row in the same transaction.
    # Only use a one-to-one match for the legacy format.
    legacy = Counter(e.at for e in events if e.kind == "background_start")
    progress = Counter(e.at for e in events if e.kind == "progress") if legacy else {}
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
        if kind in STARTS or kind == "background_end":
            if kind in STARTS:
                shell = kind == "shell_start" or (
                    kind == "background_start" and legacy[event.at] == progress[event.at] == 1)
                background.setdefault(event.ref, ("shell" if shell else "agent", event.at))
            else:
                background.pop(event.ref, None)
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
            evidence = None
            if status == "idle":
                evidence = "turn_stopped" if kind == "stop" else "background_ended"
            elif status == "unknown":
                evidence = "no_activity"
    jobs = tuple(Job(kind, ref[:8], iso(at)) for ref, (kind, at) in background.items())
    if status == "waiting_background" and live and all(job.kind == "shell" for job in jobs) and shells_gone(live):
        # Absence proves neither success nor the time of completion.
        return "idle", None, pane, "shells_gone", ()
    return status, since, pane, evidence, jobs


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
            if not valid_event(event):
                self.warn("handoff")
                return None
            events.append(event)
        return events

    def _replay_pending(self, db):
        batches = {}
        for path in (self.root / "turnradar").glob("pending-*.json"):
            try:
                raw, _ = owned_file(path, 4096)
                rows = json.loads(raw)
                if (not isinstance(rows, list) or not 1 <= len(rows) <= 2
                        or any(not isinstance(row, list) or len(row) != len(Event._fields) for row in rows)):
                    raise ValueError
                events = [Event(*row) for row in rows]
                if not all(valid_event(e) for e in events):
                    raise ValueError
                batches[path] = events
            except FileNotFoundError:
                continue  # Another monitor committed this batch.
            except (OSError, ValueError, RecursionError):
                self.warn("handoff")
        if not batches:
            return
        try:
            with db:
                for events in batches.values():
                    insert(db, events)
        except sqlite3.OperationalError as error:
            if not busy(error):
                raise
            self.warn("busy")
            return
        # Concurrent monitors and a crash after commit are safe: inserts are idempotent.
        for path in batches:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                self.warn("storage")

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
            return {s.sid: [] for s in live}
        for session in live:
            self.absent_since.pop(session.sid, None)
        for sid in uncertain:
            self.absent_since.pop(sid, None)
        try:
            if not self.db:
                self.db = connect(self.root, monitor=True)
            self._replay_pending(self.db)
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
            elif busy(error):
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
            status, since, pane, evidence, jobs = replay(
                events.get(candidate.sid), candidate.since,
                live=None if candidate.sid in uncertain else candidate)
            if status == "ended":
                continue
            if pane and pane not in panes:
                panes[pane] = location(pane)
            sessions.append(Session(candidate.sid, candidate.name, status, since, panes.get(pane),
                                    cwd=candidate.cwd, evidence=evidence, jobs=jobs))
        sessions.sort(key=session_order)
        return Snapshot(iso(now), tuple(sessions))
