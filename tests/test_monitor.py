from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Barrier
import time
import unittest
from unittest.mock import patch

from turnradar import dashboard, fancy
from turnradar.discovery import Location, discover, location, owned_file
from turnradar.display import catalog, render, rows
from turnradar.hook import background, configuration, connect, normalize, record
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
        self.assertEqual(reduce_events([refresh, wait]), ("waiting_permission", iso(START + 10), "%8", None))
        done = event("postToolUse", 10, toolCallId="A")
        self.assertEqual(reduce_events([done, wait])[0], "working")

    def test_answer_consumes_only_one_matching_question(self):
        named = event("notification", 1, notification_type="elicitation_dialog", toolCallId="A")
        anonymous = event("notification", 2, notification_type="elicitation_dialog")
        done = event("postToolUse", 3, toolName="ask_user", toolCallId="A")
        self.assertEqual(reduce_events([done, anonymous, named])[0], "waiting_input")
        other = event("postToolUse", 4, toolName="ask_user", toolCallId="B")
        self.assertEqual(reduce_events([named, anonymous, done, other])[0], "working")

    def test_blocking_error_survives_dialog_and_turn_end(self):
        events = [event("errorOccurred", recoverable=False),
                  event("notification", 2, notification_type="elicitation_dialog"),
                  event("postToolUse", 3, toolName="ask_user"), event("agentStop", 4)]
        self.assertEqual(reduce_events(events[:3])[0], "error")
        self.assertEqual(reduce_events(events)[0], "error")
        self.assertEqual(reduce_events(events + [event("userPromptSubmitted", 5)])[0], "working")

    def test_new_main_activity_after_stop(self):
        stop = event("agentStop", 10)
        for activity in (event("postToolUse", 11, toolName="read"), event("userPromptSubmitted", 10)):
            with self.subTest(activity=activity.kind):
                self.assertEqual(reduce_events([activity, stop])[:2], ("working", iso(activity.at)))
        self.assertEqual(reduce_events([event("postToolUse", 9), stop])[0], "idle")

    def test_only_direct_agents_pending_after_main_stop_count_as_background(self):
        child = dict(agentId=OTHER, parentAgentId=SID, agentType="explore")
        start = event("subagentStart", 2, **child)
        done = event("subagentStop", 9, **child)
        self.assertIsNotNone(start)
        self.assertIsNone(event("subagentStart", 1, agentId="nested", parentAgentId=OTHER))
        self.assertIsNone(event("agentStop", 5, sessionId=OTHER, **child))
        events = [event("userPromptSubmitted"), start, event("agentStop", 4)]
        self.assertEqual(reduce_events(events[:2])[0], "working")
        self.assertEqual(reduce_events(events[::-1])[:2], ("waiting_background", iso(START + 4)))
        self.assertEqual(reduce_events(events + [done])[:2], ("idle", iso(START + 9)))
        for wait, expected in ((event("userPromptSubmitted", 6), "working"),
                               (event("notification", 6, notification_type="permission_prompt"),
                                "waiting_permission"),
                               (event("errorOccurred", 6, recoverable=False), "error")):
            self.assertEqual(reduce_events(events + [wait, done])[0], expected)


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
        workspace = self.lock()
        other = self.lock(OTHER, pid=315, at=START - 9000)
        (other.parent / "inuse.316.lock").write_text("316")
        self.process.side_effect = lambda pid: None if pid == 316 else START / 1000 - 1
        with patch("turnradar.discovery.owned_file", wraps=owned_file) as read:
            live = discover(self.root, self.warnings.append)
        self.assertEqual([s.sid for s in live], [SID])
        reads = [call.args[0] for call in read.call_args_list]
        self.assertEqual(reads.count(workspace), 1)
        self.assertNotIn(other, reads)
        self.assertFalse(self.warnings)
        self.process.side_effect = lambda pid: None
        self.assertEqual(self.collector.collect().data()["sessions"], [])

    def test_working_directories_follow_workspace_ids_not_shared_pid_or_name(self):
        first = self.lock()
        second = self.lock(OTHER)
        first.write_text(f'id: {SID}\ncwd: "/example/中文 项目"\nuser_named: false\n')
        second.write_text(f"id: {OTHER}\ncwd: /example/other\n")
        snapshot = self.collector.collect()
        self.assertEqual({s.id: s.cwd for s in snapshot.sessions},
                         {SID: "/example/中文 项目", OTHER: "/example/other"})
        self.assertNotIn(b"/example", snapshot.encode())
        first.write_text(f"id: {OTHER}\ncwd: /example/wrong\n")
        self.assertNotIn("/example/wrong", render(self.collector.collect(), catalog("en")))

    def test_invalid_optional_directory_keeps_the_name(self):
        workspace = self.lock()
        original = workspace.read_text()
        for field in ("", "cwd: |", 'cwd: "/bad\\ud800"', "cwd: /one\ncwd: /two",
                      "summary: note\u2028cwd: /example/not-a-field"):
            with self.subTest(field=field):
                workspace.write_text(original + field)
                session, = self.collector.collect().sessions
                self.assertEqual((session.name, session.cwd), ("测试: Alpha", None))

    def test_names_and_unknown_without_hooks(self):
        workspace = self.lock(name="'it''s here'")
        session, = self.collector.collect().sessions
        self.assertEqual((session.name, session.status, session.status_since), ("it's here", "unknown", None))
        workspace.write_text(f'id: {SID}\nname: "新名字"\nuser_named: true\n')
        self.assertEqual(self.collector.collect().sessions[0].name, "新名字")
        workspace.write_text(f"id: {SID}\nsummary: {PRIVATE}\nuser_named: false\n")
        snapshot = self.collector.collect()
        self.assertIsNone(snapshot.sessions[0].name)
        self.assertNotIn(PRIVATE.encode(), snapshot.encode())
        self.assertIn("#aabbccdd", render(snapshot, catalog("en")))
        workspace.write_text(f"id: {OTHER}\nname: {PRIVATE}\nuser_named: true\n")
        self.assertIsNone(self.collector.collect().sessions[0].name)
        self.assertIn("metadata", self.warnings)

    def test_status_evidence_survives_restart_but_not_a_new_turn(self):
        self.lock()

        def check(en, zh):
            snap = self.collector.collect()
            for lang, label in (("en", en), ("zh-CN", zh)):
                t = catalog(lang)
                self.assertEqual(next(rows(snap, t))["label"], label)
                for view in (render, dashboard.render, fancy.render):
                    self.assertIn(label, view(snap, t, columns=140))
                self.assertIn(label, fancy.render(snap, t, columns=90, fields=("duration", "status")))
            self.assertEqual(set(snap.data()["sessions"][0]), {"id", "name", "status", "status_since"})

        check("Unknown · No events yet", "未知 · 尚未收到事件")
        record(self.root, event("sessionStart", 1))
        check("Unknown · No main turn activity yet", "未知 · 尚无主回合活动")
        record(self.root, event("agentStop", 2))
        check("Idle · Main turn ended", "空闲 · 主回合已结束")
        record(self.root, event("subagentStart", 3, agentId=OTHER, parentAgentId=SID))
        record(self.root, event("subagentStop", 4, agentId=OTHER, parentAgentId=SID))
        self.collector.close()
        check("Idle · Background work ended", "空闲 · 后台任务已结束")
        snap = self.collector.collect()
        for view in (render, dashboard.render, fancy.render):
            narrow = view(snap, catalog("en"), columns=24, fields=("status",))
            self.assertIn("Idle", narrow)
            self.assertNotIn("Background work", narrow)
        self.assertNotIn("Idle ·", fancy.render(snap, catalog("en"), columns=24, fields=("duration", "status")))
        record(self.root, event("userPromptSubmitted", 5))
        check("Working", "工作中")

    def test_generated_name_is_visible_until_renamed(self):
        workspace = self.lock()
        for flag in ("user_named: false\n", ""):
            with self.subTest(flag=flag):
                workspace.write_text(
                    f"id: {SID}\nname: 'Review: 构建'\n{flag}summary: {PRIVATE}\n")
                snapshot = self.collector.collect()
                self.assertEqual(json.loads(snapshot.encode())["sessions"][0]["name"], "Review: 构建")
                self.assertIn("Review: 构建", render(snapshot, catalog("zh-CN")))
                self.assertNotIn(PRIVATE.encode(), snapshot.encode())
        workspace.write_text(f"id: {SID}\nname: My review\nuser_named: true\n")
        self.assertEqual(self.collector.collect().sessions[0].name, "My review")

    def test_unicode_separators_in_summary_do_not_create_a_name(self):
        workspace = self.lock()
        for separator in ("\u2028", "\u2029", "\u0085"):
            with self.subTest(separator=repr(separator)):
                workspace.write_text(
                    f'id: {SID}\r\nuser_named: false\r\n'
                    f'summary: "a{separator}name: {PRIVATE}{separator}b"\r\n')
                snapshot = self.collector.collect()
                self.assertIsNone(snapshot.sessions[0].name)
                self.assertNotIn(PRIVATE.encode(), snapshot.encode())

    def test_carriage_return_terminates_name_before_summary(self):
        workspace = self.lock()
        workspace.write_text(f"id: {SID}\r\nname: Review\rsummary: {PRIVATE}\nuser_named: true\n")
        snapshot = self.collector.collect()
        self.assertEqual(snapshot.sessions[0].name, "Review")
        self.assertNotIn(PRIVATE.encode(), snapshot.encode())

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

    def send_hook(self, name, offset, **data):
        hook = configuration()["hooks"][name][0]
        payload = {"sessionId": SID, "timestamp": START + offset, **data}
        if "matcher" in hook:
            self.assertIn(data["notification_type"], hook["matcher"].split("|"))
        result = subprocess.run([hook["exec"], *hook["args"]], cwd=self.root,
                                env=dict(os.environ, COPILOT_HOME=str(self.root), TMUX_PANE=""),
                                input=json.dumps(payload).encode(), capture_output=True, timeout=3)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))

    @patch("turnradar.monitor.shells_gone", lambda _: True)
    def test_resumed_agent_keeps_parent_waiting_despite_stale_shell(self):
        self.lock()
        child = dict(agentId=OTHER, parentAgentId=SID, agentType="general-purpose")
        record(self.root, background(SID, START, "shell_start", "shell", "old"))
        self.send_hook("subagentStart", 1, **child)
        self.send_hook("subagentStop", 2, **child)
        self.send_hook("userPromptSubmitted", 3)
        self.send_hook("userPromptSubmitted", 4, sessionId=OTHER, prompt=PRIVATE, **child)
        self.assertEqual(self.collector.collect().sessions[0].status, "working")
        self.send_hook("agentStop", 6)
        self.send_hook("userPromptSubmitted", 5, sessionId=OTHER, prompt=PRIVATE, **child)
        self.collector.close()
        session, = self.collector.collect().sessions
        self.assertEqual((session.status, session.status_since), ("waiting_background", iso(START + 6)))
        self.send_hook("subagentStop", 7, **child)
        self.assertEqual(self.collector.collect().sessions[0].status, "idle")
        for file in (self.root / "turnradar").iterdir():
            self.assertNotIn(PRIVATE.encode(), file.read_bytes())
            self.assertNotIn(OTHER.encode(), file.read_bytes())

    def test_child_prompt_without_a_tracked_agent_does_not_open_a_wait(self):
        self.lock()
        self.send_hook("agentStop", 1)
        self.send_hook("userPromptSubmitted", 2, sessionId=OTHER, agentId=OTHER, parentAgentId=SID)
        self.assertEqual(self.collector.collect().sessions[0].status, "idle")

    def test_delayed_agent_idle_notice_does_not_restart_the_foreground(self):
        self.lock()
        child = dict(agentId=OTHER, parentAgentId=SID)
        notice = ('<system_notification>\nAgent "worker" (general-purpose) has finished '
                  'processing and is now idle.\n</system_notification>')
        self.send_hook("subagentStart", 1, **child)
        self.send_hook("subagentStop", 2, **child)
        self.send_hook("userPromptSubmitted", 3, sessionId=OTHER, **child)
        self.send_hook("agentStop", 4)
        self.send_hook("userPromptSubmitted", 5, prompt=notice)
        session, = self.collector.collect().sessions
        self.assertEqual((session.status, session.status_since), ("waiting_background", iso(START + 4)))
        self.send_hook("userPromptSubmitted", 6, prompt=notice + "\nExplain this.")
        self.assertEqual(self.collector.collect().sessions[0].status, "working")
        self.send_hook("subagentStop", 7, **child)
        self.send_hook("agentStop", 8)
        self.send_hook("userPromptSubmitted", 9, prompt=notice)
        self.assertEqual(self.collector.collect().sessions[0].status, "working")

    @patch("turnradar.monitor.shells_gone", lambda _: False)
    def test_background_hooks_track_concurrent_work_across_turns_but_not_locks(self):
        self.lock()
        self.lock(OTHER)
        send = self.send_hook

        def shell(offset, text, tool="bash", **args):
            send("postToolUse", offset, toolName=tool, toolArgs=args, toolCallId=PRIVATE,
                 toolResult={"resultType": "success", "textResultForLlm": text})

        def state():
            rows = {s.id: s for s in self.collector.collect().sessions}
            self.assertEqual(rows[OTHER].status, "idle")
            return rows[SID].status, rows[SID].status_since

        send("agentStop", 1, sessionId=OTHER)
        shell(2, f"<command started in detached background with shellId: {PRIVATE}>",
              mode="async", detach=True)
        send("agentStop", 3)
        self.assertEqual(state()[0], "idle")
        shell(4, f"<command started in background with shellId: {PRIVATE}>", mode="async")
        shell(5, "<command with shellId: 0 is still running after 30 seconds. More details.>")
        send("agentStop", 7)
        self.assertEqual(state(), ("waiting_background", iso(START + 7)))
        send("subagentStart", 6, agentId=OTHER, parentAgentId=SID)
        self.assertEqual(state(), ("waiting_background", iso(START + 7)))
        send("notification", 8, notification_type="shell_completed",
             message=f'Shell command "{PRIVATE}" (shellId: {PRIVATE}) has exited with exit code 1.')
        send("subagentStop", 9, agentId=OTHER, parentAgentId=SID)
        self.collector.close()
        self.assertEqual(state(), ("waiting_background", iso(START + 7)))
        send("userPromptSubmitted", 10)
        self.assertEqual(state()[0], "working")
        send("agentStop", 11)
        self.assertEqual(state(), ("waiting_background", iso(START + 11)))
        send("notification", 12, notification_type="shell_completed",
             message='Shell command "retry (shellId: old)" (shellId: 0) has completed successfully.')
        self.assertEqual(state(), ("idle", iso(START + 12)))
        for at, tool, result in ((13, "read_bash", f"{PRIVATE}\n<shellId: 0 completed with exit code 0>"),
                                 (16, "stop_bash", "<command with id: 0 stopped>")):
            shell(at, "<command started in background with shellId: 0>", mode="async")
            shell(at + 1, result, tool, shellId="0")
            send("agentStop", at + 2)
            self.assertEqual(state()[0], "idle")
        shell(19, "<command started in background with shellId: 0>", mode="async")
        send("agentStop", 20)
        self.assertEqual(state()[0], "waiting_background")
        self.lock(pid=999, at=START + 21)
        send("agentStop", 22)
        self.assertEqual(state()[0], "idle")
        for file in (self.root / "turnradar").iterdir():
            self.assertNotIn(PRIVATE.encode(), file.read_bytes())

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

    def test_jobs_follow_live_events_not_foreground_status_or_export(self):
        self.lock()
        shell = background(SID, START + 1, "shell_start", "shell", PRIVATE)
        agent = background(SID, START + 2, "agent_start", "agent", OTHER)
        record(self.root, event("userPromptSubmitted"), shell)
        record(self.root, agent, agent._replace(at=START + 3))
        snap = self.collector.collect()
        session, = snap.sessions
        self.assertEqual(session.status, "working")
        self.assertEqual([(j.kind, j.since) for j in session.jobs],
                         [("shell", iso(START + 1)), ("agent", iso(START + 2))])
        self.assertNotIn("jobs", snap.data()["sessions"][0])
        for height in (1, 3):
            compact = fancy.render(snap, catalog("en"), columns=40, height=height)
            self.assertIn("S1 A1", compact)
        for renderer in (render, dashboard.render, fancy.render):
            t = catalog("zh-CN")
            counts = renderer(snap, t, columns=120)
            self.assertIn("进程 1 · 代理 1", counts)
            self.assertNotIn(shell.ref[:8], counts)
            detail = renderer(snap, t | {"show_jobs": True}, columns=120)
            self.assertIn("进程 #" + shell.ref[:8], detail)
            self.assertIn("代理 #" + agent.ref[:8], detail)
            self.assertNotIn(PRIVATE, detail)
            self.assertNotIn(OTHER, detail)
        record(self.root, event("agentStop", 4), shell._replace(at=START + 5, kind="background_end"))
        waiting, = self.collector.collect().sessions
        self.assertEqual(waiting.status, "waiting_background")
        self.assertEqual(waiting.jobs, session.jobs[1:])
        record(self.root, agent._replace(at=START + 6, kind="background_end"))
        idle, = self.collector.collect().sessions
        self.assertEqual((idle.status, idle.jobs), ("idle", ()))

    def test_lost_legacy_shell_end_does_not_hold_an_idle_session_forever(self):
        self.lock()
        self.lock(OTHER)
        launch = background(SID, START + 1, "background_start", "shell", "synthetic")
        record(self.root, event("postToolUse", 1), launch)
        record(self.root, event("agentStop", 10))
        # Even in the same millisecond, unrelated progress cannot turn a new agent into a shell.
        agent = event("subagentStart", 1, sessionId=OTHER, agentId=SID, parentAgentId=OTHER)
        record(self.root, event("postToolUse", 1, sessionId=OTHER), agent)
        record(self.root, event("agentStop", 10, sessionId=OTHER))
        with patch("turnradar.monitor.shells_gone") as gone:
            gone.return_value = False
            self.assertEqual([s.status for s in self.collector.collect().sessions],
                             ["waiting_background", "waiting_background"])
            gone.return_value = True
            rows = {s.id: s for s in self.collector.collect().sessions}
            self.assertEqual((rows[SID].status, rows[SID].status_since), ("idle", None))
            self.assertFalse(rows[SID].jobs)
            self.assertIn("空闲 · 推断：未发现运行中的 Shell", fancy.render(
                self.collector.collect(), catalog("zh-CN"), columns=160))
            self.assertEqual(rows[OTHER].status, "waiting_background")
            self.collector.close()
            self.assertEqual({s.id: s for s in self.collector.collect().sessions}, rows)
            record(self.root, launch._replace(kind="background_end", at=START + 12))
            self.assertEqual(self.collector.collect().sessions[0].status_since, iso(START + 12))

    @unittest.skipUnless(sys.platform == "linux", "requires Linux child process metadata")
    def test_live_child_keeps_wait_until_exit_without_a_completion_hook(self):
        since = time.time_ns() // 1_000_000 - 1000
        self.lock(pid=os.getpid(), at=since)
        self.lock(OTHER, pid=os.getpid(), at=since)
        with subprocess.Popen([sys.executable, "-I", "-c", "input()"], stdin=subprocess.PIPE) as child:
            try:
                now = time.time_ns() // 1_000_000
                # The first completion and a later launch can both be missing.
                record(self.root, background(SID, since + 1, "shell_start", "shell", "synthetic"))
                record(self.root, event("agentStop", since + 2 - START))
                record(self.root, event("agentStop", now - START, sessionId=OTHER))
                self.assertEqual({s.id: s.status for s in self.collector.collect().sessions},
                                 {SID: "waiting_background", OTHER: "idle"})
            finally:
                child.communicate(b"\n", timeout=3)
        with patch.object(Path, "read_text", side_effect=PermissionError):
            self.assertEqual(self.collector.collect().sessions[0].status, "waiting_background")
        self.collector.close()
        self.assertEqual(self.collector.collect().sessions[0].status, "idle")

    def test_resume_at_same_millisecond_as_old_end(self):
        self.lock()
        record(self.root, event("sessionStart"))
        record(self.root, event("sessionEnd"))
        self.assertFalse(self.collector.collect().sessions)
        record(self.root, event("userPromptSubmitted", 1))
        record(self.root, event("notification", 2, notification_type="permission_prompt"))
        self.assertEqual([s.status for s in self.collector.collect().sessions], ["waiting_permission"])
        record(self.root, event("sessionEnd", 3))
        self.assertFalse(self.collector.collect().sessions)

    def test_missing_one_scan_does_not_expire_a_long_wait(self):
        self.lock()
        record(self.root, event("notification", notification_type="permission_prompt", toolCallId="A"))
        record(self.root, event("postToolUse", 3600_000, toolCallId="B"))
        with patch("turnradar.monitor.time.time_ns") as clock:
            clock.return_value = (START + 3700_000) * 10**6
            self.process.return_value = None
            self.assertFalse(self.collector.collect().sessions)
            self.process.return_value = START / 1000 - 1
            self.assertEqual(self.collector.collect().sessions[0].status, "waiting_permission")
            self.process.return_value = None
            clock.return_value += 700_000 * 10**6
            self.collector.collect()
            self.process.side_effect = PermissionError
            clock.return_value += 3700_000 * 10**6
            self.collector.collect()
            self.process.side_effect = None
            self.process.return_value = START / 1000 - 1
            self.assertEqual(self.collector.collect().sessions[0].status, "waiting_permission")
            self.process.return_value = None
            clock.return_value += 700_000 * 10**6
            self.collector.collect()
            clock.return_value += 3700_000 * 10**6
            self.collector.collect()
            with closing(connect(self.root)) as db:
                self.assertIsNone(db.execute("SELECT 1 FROM events").fetchone())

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
        snapshot = self.collector.collect()
        self.assertEqual(snapshot.sessions[0].status, "unknown")
        self.assertIn("Unknown · Events unavailable", render(snapshot, catalog("en")))
        self.assertNotIn("尚未收到事件", render(snapshot, catalog("zh-CN")))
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

    @patch("turnradar.monitor.shells_gone", lambda _: False)
    def test_busy_database_does_not_lose_shell_completion_on_restart(self):
        self.lock()
        hook = configuration()["hooks"]["postToolUse"][0]

        def run(offset, tool, args, text):
            data = dict(sessionId=SID, timestamp=START + offset, toolName=tool, toolArgs=args,
                        toolCallId=PRIVATE, toolResult=dict(resultType="success", textResultForLlm=text))
            result = subprocess.run([hook["exec"], *hook["args"]], cwd=self.root,
                                    env=dict(os.environ, COPILOT_HOME=str(self.root), TMUX_PANE=""),
                                    input=json.dumps(data).encode(), capture_output=True, timeout=2)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))

        run(1, "bash", {"mode": "async"}, f"<command started in background with shellId: {PRIVATE}>")
        record(self.root, event("agentStop", 2))
        self.assertEqual(self.collector.collect().sessions[0].status, "waiting_background")
        with closing(connect(self.root)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            run(3, "read_bash", {"shellId": PRIVATE}, f"{PRIVATE}\n<shellId: {PRIVATE} completed with exit code 0>")
            for file in (self.root / "turnradar").iterdir():
                self.assertNotIn(PRIVATE.encode(), file.read_bytes())
                self.assertEqual(file.stat().st_mode & 0o077, 0)
            pending, = (self.root / "turnradar").glob("pending-*.json")
            self.collector.db.execute("PRAGMA busy_timeout=20")
            self.assertEqual(self.collector.collect().sessions[0].status, "waiting_background")
            self.assertTrue(pending.exists())
            self.assertEqual(self.warnings.pop(), "busy")
            writer.rollback()
        record(self.root, event("agentStop", 4))
        self.collector.close()
        with patch.object(Path, "unlink", side_effect=PermissionError):
            self.assertEqual(self.collector.collect().sessions[0].status, "idle")
        self.assertEqual(self.warnings.pop(), "storage")
        self.collector.close()
        session, = self.collector.collect().sessions
        self.assertEqual((session.status, session.status_since), ("idle", iso(START + 4)))
        self.assertFalse(pending.exists())
        self.collector.close()
        self.assertEqual(self.collector.collect().sessions, (session,))
        self.assertFalse(self.warnings)

    def test_invalid_pending_batches_do_not_corrupt_committed_state(self):
        self.lock()
        record(self.root, event("userPromptSubmitted"))
        folder = self.root / "turnradar"
        stop = event("agentStop", 3)
        for i, payload in enumerate(("[", "[" * 2000, " " * 4097, json.dumps([stop] * 3),
                                     json.dumps([stop, stop._replace(ref=PRIVATE)]))):
            (folder / f"pending-{i}.json").write_text(payload)
        (folder / "unfinished").write_text(json.dumps([stop]))
        (folder / "pending-link.json").symlink_to(folder / "unfinished")
        self.assertEqual(self.collector.collect().sessions[0].status, "working")
        self.assertIn("handoff", self.warnings)

    def test_two_monitors_can_replay_the_same_completion(self):
        self.lock()
        record(self.root, event("userPromptSubmitted"))
        self.collector.collect()
        pending = self.root / "turnradar/pending-concurrent.json"
        pending.write_text(json.dumps([event("agentStop", 5)]))
        pending.chmod(0o600)
        ready = Barrier(2, timeout=5)

        def read(path, limit):
            batch = owned_file(path, limit)
            ready.wait()
            return batch

        def scan():
            with closing(Collector(self.root, self.warnings.append)) as observer:
                return observer.collect().sessions

        with patch("turnradar.monitor.owned_file", side_effect=read), ThreadPoolExecutor(2) as pool:
            observations = [pool.submit(scan) for _ in range(2)]
            for observation in observations:
                session, = observation.result()
                self.assertEqual((session.status, session.status_since), ("idle", iso(START + 5)))
        self.assertFalse(pending.exists())
        self.assertFalse(self.warnings)
