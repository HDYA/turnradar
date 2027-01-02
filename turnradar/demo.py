"""Fictional sessions for presentations, independent of local CLI state."""

from time import time_ns

from .discovery import Location
from .monitor import Job, Session, Snapshot, iso


SAMPLES = (
    ("a71a5001", "Atlas UI", "waiting_permission", 135),
    ("bea20002", "Beacon docs", "waiting_input", 48),
    ("c0de0003", "Comet tests", "error", 302),
    ("d00d0004", "Lunar API", "working", 24),
    ("db070007", "Nova build", "waiting_background", 96),
    ("ea570005", "Orbit CLI", "idle", 4210),
    ("fade0006", "Polaris", "unknown", None),
)


class Demo:
    def __init__(self):
        start = time_ns() // 1_000_000
        self.sessions = tuple(
            Session(f"{short}-0000-4000-8000-000000000000", name, status,
                    iso(start - seconds * 1000) if seconds is not None else None,
                    Location("demo", name.split()[0].lower(), f"%{i}"),
                    "/demo/" + name.lower().replace(" ", "-"),
                    jobs=(Job("shell", "ba5e0001", iso(start - 125000)),
                          Job("agent", "ace00002", iso(start - 110000)))
                    if status == "waiting_background" else ())
            for i, (short, name, status, seconds) in enumerate(SAMPLES, 1)
        )

    def collect(self):
        return Snapshot(iso(time_ns() // 1_000_000), self.sessions)
