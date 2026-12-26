from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from turnradar.discovery import Location, discover, location
from turnradar.display import catalog, render
from turnradar.hook import configuration, connect, normalize, record
from turnradar.monitor import Collector, iso, reduce_events


SID = "aabbccdd-aaaa-4444-8888-aaaaaaaaaaaa"
OTHER = "aabbccdd-abbb-4444-8888-aaaaaaaaaaaa"
PRIVATE = "SECRET-should-never-escape"
START = 1760000000000


def event(name, offset=0, **data):
    return normalize(name, {"sessionId": SID, "timestamp": START + offset, **data})


class TransitionTests(unittest.TestCase):
    def test_wait_does_not_clear_on_an_unrelated_completion(self):
        prompt = event("userPromptSubmitted")
        wait = event("notification", 10, notification_type="permission_prompt", toolCallId="A")
        unrelated = event("postToolUse", 20, toolName="bash", toolCallId="B")
        done = event("postToolUse", 30, toolName="bash", toolCallId="A")
        self.assertEqual(reduce_events([prompt, unrelated, wait, wait])[:2],
                         ("waiting_permission", iso(START + 10)))
        self.assertEqual(reduce_events([done, prompt, unrelated, wait])[:2],
                         ("working", iso(START + 30)))
        plain = event("notification", 10, notification_type="permission_prompt")
        self.assertEqual(reduce_events([plain, done])[0], "waiting_permission")
        self.assertEqual(reduce_events([plain, done, event("agentStop", 40)])[0], "idle")

    def test_question_and_permission_are_independent(self):
        question = event("notification", 5, notification_type="elicitation_dialog")
        answer = event("postToolUse", 8, toolName="ask_user")
        perm = event("notification", 4, notification_type="permission_prompt")
        self.assertEqual(reduce_events([question])[0], "waiting_input")
        self.assertEqual(reduce_events([question, event("postToolUse", 6, toolName="read")])[0],
                         "waiting_input")
        self.assertEqual(reduce_events([question, answer])[0], "working")
        self.assertEqual(reduce_events([perm, question, answer])[0], "waiting_permission")
        self.assertEqual(reduce_events([perm, event("userPromptSubmitted", 9)])[0], "working")

    def test_no_activity_inferred_from_registration_background_or_errors(self):
        self.assertEqual(reduce_events([event("sessionStart")])[:2], ("unknown", None))
        for kind in ("shell_completed", "shell_detached_completed", "agent_completed", "agent_idle"):
            self.assertIsNone(event("notification", notification_type=kind))
        self.assertIsNone(event("agentStop", agentId="child"))
        self.assertIsNone(event("notification", agent_id="child", notification_type="permission_prompt"))
        self.assertIsNone(event("assistant.turn_end"))
        self.assertIsNone(event("errorOccurred", recoverable=True))
        self.assertIsNone(event("errorOccurred"))
        failure = event("errorOccurred", recoverable=False)
        self.assertEqual(reduce_events([failure, event("agentStop", 10)])[0], "error")
        self.assertEqual(reduce_events([failure, event("userPromptSubmitted", 20)])[0], "working")

    def test_delayed_notification_does_not_reopen_a_turn(self):
        stop = event("agentStop", 30)
        wait = event("notification", 5, notification_type="permission_prompt")
        self.assertEqual(reduce_events([stop, wait, event("agentStop", 40)])[:2],
                         ("idle", iso(START + 30)))
        self.assertEqual(reduce_events([stop, event("sessionEnd", 20)])[0], "ended")
        self.assertEqual(reduce_events([stop, event("sessionEnd", 20),
                                        event("sessionStart", 40)])[:2], ("unknown", None))

    def test_identity_refresh_is_not_an_approval(self):
        wait = event("notification", 10, notification_type="permission_prompt", toolCallId="A")
        refresh = event("sessionStart", 15)._replace(pane="%8")
        self.assertEqual(reduce_events([refresh, wait]), ("waiting_permission", iso(START + 10), "%8"))
        done = event("postToolUse", 10, toolCallId="A")
        self.assertEqual(reduce_events([done, wait])[0], "working")


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.warnings = []
        self.collector = Collector(self.root, self.warnings.append)
        self.addCleanup(self.collector.close)
        alive = patch("turnradar.discovery.process_start", return_value=START / 1000 - 5)
        self.process = alive.start()
        self.addCleanup(alive.stop)

    def lock(self, sid=SID, pid=314, at=START, name="'测试: Alpha'"):
        folder = self.root / "session-state" / sid
        folder.mkdir(parents=True, exist_ok=True)
        lock = folder / f"inuse.{pid}.lock"
        lock.write_text(str(pid))
        os.utime(lock, ns=(at * 10**6, at * 10**6))
        workspace = folder / "workspace.yaml"
        workspace.write_text(f"id: {sid}\nname: {name}\nuser_named: true\nsummary: {PRIVATE}\n")
        return workspace

    def test_only_verified_locks_read_workspace_and_no_transcripts(self):
        self.lock()
        other = self.lock(OTHER, pid=315, at=START - 9000)
        (other.parent / "inuse.316.lock").write_text("316")
        self.process.side_effect = lambda pid: None if pid == 316 else START / 1000 - 1
        from turnradar.discovery import owned_file
        with patch("turnradar.discovery.owned_file", wraps=owned_file) as read:
            live = discover(self.root, self.warnings.append)
        self.assertEqual([s.sid for s in live], [SID])
        self.assertNotIn(other, [call.args[0] for call in read.call_args_list])
        self.assertFalse(self.warnings)
        self.process.side_effect = lambda pid: None
        self.assertEqual(self.collector.collect().data()["sessions"], [])

    def test_names_and_unknown_without_hooks(self):
        workspace = self.lock(name="'it''s here'")
        session, = self.collector.collect().sessions
        self.assertEqual((session.name, session.status, session.status_since), ("it's here", "unknown", None))
        workspace.write_text(f'id: {SID}\nname: "新名字"\nuser_named: true\n')
        self.assertEqual(self.collector.collect().sessions[0].name, "新名字")
        workspace.write_text(f"id: {SID}\nname: {PRIVATE}\nuser_named: false\n")
        snapshot = self.collector.collect()
        self.assertIsNone(snapshot.sessions[0].name)
        self.assertNotIn(PRIVATE.encode(), snapshot.encode())
        self.assertIn("#aabbccdd", render(snapshot, catalog("en")))
        workspace.write_text(f"id: {OTHER}\nname: {PRIVATE}\nuser_named: true\n")
        self.assertIsNone(self.collector.collect().sessions[0].name)
        self.assertIn("metadata", self.warnings)

    def test_shared_pid_unambiguous_ids_priority_and_restart(self):
        self.lock(OTHER)
        self.lock()
        record(self.root, event("userPromptSubmitted", 1, sessionId=OTHER))
        record(self.root, event("notification", 2, sessionId=OTHER, notification_type="elicitation_dialog"))
        before = self.collector.collect()
        self.assertEqual([s.id for s in before.sessions], [OTHER, SID])
        self.assertEqual([s.status for s in before.sessions], ["waiting_input", "unknown"])
        text = render(before, catalog("en"))
        self.assertLess(text.index("aabbccdd-ab"), text.index("aabbccdd-aa"))
        self.collector.close()
        self.assertEqual(self.collector.collect().sessions, before.sessions)

    def test_end_and_resume_with_new_lock_and_different_pane(self):
        self.lock()
        with patch("turnradar.monitor.location", side_effect=lambda p: Location("s", "w", p)):
            record(self.root, event("userPromptSubmitted", 1)._replace(pane="%12"))
            self.assertEqual(self.collector.collect().sessions[0].tmux.pane, "%12")
            record(self.root, event("sessionEnd", 2))
            self.assertFalse(self.collector.collect().sessions)
            self.lock(pid=999, at=START + 300)
            self.assertEqual(self.collector.collect().sessions[0].status, "unknown")
            record(self.root, event("sessionStart", 301)._replace(pane="%17"))
            record(self.root, event("agentStop", 40)._replace(pane="%12"))
            session, = self.collector.collect().sessions
            self.assertEqual((session.id, session.tmux.pane, session.status), (SID, "%17", "unknown"))
        with patch("subprocess.run", side_effect=FileNotFoundError):
            self.assertIsNone(location("%17"))
            self.assertNotIn("tmux", self.collector.collect().data()["sessions"][0])

    def test_concurrent_hooks_keep_only_normalized_data(self):
        self.lock()
        hook = configuration()["hooks"]["notification"][0]
        env = dict(os.environ, COPILOT_HOME=str(self.root), TMUX_PANE=PRIVATE)

        def invoke(i):
            data = dict.fromkeys(("prompt", "cwd", "title", "message", "response", "toolArgs",
                                  "toolResult", "toolName", "toolCallId", "credentials"), PRIVATE)
            data.update(sessionId=SID, timestamp=START + i, notification_type="permission_prompt")
            return subprocess.run([hook["exec"], *hook["args"]], env=env, cwd=self.root,
                                  input=json.dumps(data).encode(), capture_output=True, timeout=3)

        with ThreadPoolExecutor(5) as pool:
            results = list(pool.map(invoke, [1, 3, 2, 2, 4]))
        for proc in results:
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, b"", b""))
        with closing(connect(self.root)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0], 4)
        folder = self.root / "turnradar"
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        for file in folder.iterdir():
            self.assertNotIn(PRIVATE.encode(), file.read_bytes())
            self.assertEqual(file.stat().st_mode & 0o077, 0)
        snap = self.collector.collect()
        self.assertEqual(snap.sessions[0].status_since, iso(START + 1))
        self.assertNotIn(PRIVATE.encode(), snap.encode())
        self.assertNotIn(PRIVATE, render(snap, catalog("zh-CN")))
        self.assertEqual(self.warnings, [])

    def test_broken_state_degrades_without_claiming_idle(self):
        self.lock()
        (self.root / "turnradar").mkdir(mode=0o700)
        database = self.root / "turnradar/state.sqlite3"
        database.write_bytes(b"not SQLite")
        database.chmod(0o600)
        self.assertEqual(self.collector.collect().sessions[0].status, "unknown")
        self.assertIn("handoff", self.warnings)

    def test_non_private_storage_is_rejected(self):
        self.lock()
        record(self.root, event("agentStop"))
        (self.root / "turnradar/state.sqlite3").chmod(0o644)
        self.assertEqual(self.collector.collect().sessions[0].status, "unknown")
        self.assertIn("storage", self.warnings)

    def test_incompatible_handoff_only_degrades_the_affected_row(self):
        self.lock()
        self.lock(OTHER)
        record(self.root, event("agentStop"))
        record(self.root, event("userPromptSubmitted", 2)._replace(kind="future-event"))
        record(self.root, event("notification", 1, sessionId=OTHER,
                                notification_type="permission_prompt"))
        states = {s.id: s.status for s in self.collector.collect().sessions}
        self.assertEqual(states, {SID: "unknown", OTHER: "waiting_permission"})
        self.assertIn("handoff", self.warnings)

    def test_concurrent_writer_does_not_hide_committed_wait(self):
        self.lock()
        record(self.root, event("notification", notification_type="permission_prompt"))
        before = self.collector.collect()
        with closing(connect(self.root)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            writer.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?)", event("agentStop", 20))
            self.assertEqual(self.collector.collect().sessions, before.sessions)
            writer.commit()
        self.assertEqual(self.collector.collect().sessions[0].status, "idle")
        self.assertFalse(self.warnings)
