from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from turnradar.cli import parse, run
from turnradar.display import catalog, render, width
from turnradar.monitor import Session, Snapshot, export
from turnradar.web import Web


NAME = "运行测试 <img src=x onerror=alert(1)>"
SNAP = Snapshot("2026-12-01T10:04:30.000Z", (
    Session("aa790327-85f2-452c-bf42-0d4cb59a05b1", NAME, "waiting_permission",
            "2026-12-01T10:02:15.000Z"),
))


class OutputTests(unittest.TestCase):
    def test_atomic_replace_and_empty_array(self):
        empty = Snapshot(SNAP.updated_at, ()).encode()
        full = SNAP.encode()
        self.assertEqual(json.loads(empty)["sessions"], [])
        self.assertIn(NAME.encode("utf-8"), full)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sessions.json"
            path.write_bytes(empty)
            path.chmod(0o644)
            running = Event()
            done = Event()
            observed = set()

            def reader():
                while not done.is_set():
                    observed.add(path.read_bytes())
                    running.set()

            thread = Thread(target=reader)
            thread.start()
            try:
                self.assertTrue(running.wait(2))
                for _ in range(60):
                    export(path, full)
                    export(path, empty)
            finally:
                done.set()
                thread.join()
            self.assertEqual(observed, {empty, full})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_output_selection_and_same_snapshot(self):
        for flags in (["--json-file", "out"], ["--tui"], ["--web"],
                      ["--web", "--tui", "--json-file", "out"]):
            with self.subTest(flags=flags), patch("turnradar.cli.Web") as web, \
                    patch("turnradar.cli.export") as writer, \
                    patch("turnradar.cli.Collector.collect", return_value=SNAP) as collect, \
                    redirect_stdout(io.StringIO()) as stdout:
                stop = Event()
                stop.wait = lambda _: stop.set()
                web.return_value.url = "http://127.0.0.1:1234/"
                self.assertEqual(run(parse(flags), catalog("en"), stop), 0)
                collect.assert_called_once()
                self.assertEqual(writer.called, "--json-file" in flags)
                if writer.called:
                    self.assertEqual(writer.call_args.args[1], SNAP.encode())
                self.assertEqual(web.called, "--web" in flags)
                if web.called:
                    web.return_value.publish.assert_called_once_with(SNAP, SNAP.encode(), [])
                self.assertEqual(NAME in stdout.getvalue(), "--tui" in flags)
                if "--tui" in flags:
                    self.assertIn("Waiting for permission", stdout.getvalue())
                    self.assertIn("aa790327", stdout.getvalue())

    def test_localized_page_and_read_only_api(self):
        for lang, label, elapsed in (("en", "Waiting for permission", "2m"),
                                     ("zh-CN", "等待授权", "2分")):
            with self.subTest(lang=lang):
                t = catalog(lang)
                web = Web(lang, t)
                self.addCleanup(web.close)
                web.publish(SNAP, SNAP.encode())
                self.assertTrue(web.url.startswith("http://127.0.0.1:"))
                with urlopen(web.url, timeout=2) as response:
                    html = response.read().decode()
                    self.assertIn(f'lang="{lang}"', html)
                    self.assertNotIn(NAME, html)
                    self.assertIn(t["disconnected"], html)
                with urlopen(web.url + "sessions.json", timeout=2) as response:
                    self.assertEqual(response.read(), SNAP.encode())
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                with urlopen(web.url + "view.json", timeout=2) as response:
                    view = json.load(response)
                row, = view["rows"]
                self.assertEqual((row["id"], row["name"], row["status"]),
                                 (SNAP.sessions[0].id, NAME, "waiting_permission"))
                self.assertEqual((row["duration"], row["label"]), (elapsed, label))
                self.assertIn(label, render(SNAP, t))
                self.assertIn(elapsed, render(SNAP, t))
                with self.assertRaises(HTTPError):
                    urlopen(Request(web.url + "sessions.json", method="POST"), timeout=2)
                empty = Snapshot(SNAP.updated_at, ())
                web.publish(empty, empty.encode(), [t["metadata"]])
                with urlopen(web.url + "view.json", timeout=2) as response:
                    view = json.load(response)
                    self.assertEqual(view["rows"], [])
                    self.assertEqual(view["notices"], [t["metadata"]])
                with urlopen(web.url + "sessions.json", timeout=2) as response:
                    self.assertEqual(response.read(), empty.encode())

    def test_tui_preserves_diagnostics_across_refresh_and_exit(self):
        def unavailable(root, warn, uncertain):
            warn("metadata")
            return []

        t = catalog("zh-CN")
        console = io.StringIO()
        console.isatty = lambda: True
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, COPILOT_HOME=d), \
                redirect_stdout(console), redirect_stderr(console):
            stop = Event()
            stop.wait = lambda _: stop.set()
            with patch("turnradar.monitor.discover", unavailable):
                self.assertEqual(run(parse(["--tui"]), t, stop), 0)
            self.assertIn(t["metadata"], console.getvalue().split("\033[2J")[-1])
            self.assertEqual(run(parse(["--tui", "--json-file", d]), t, Event()), 1)
            self.assertIn(t["file_error"], console.getvalue().split("\033[?1049l")[-1])

    def test_cli_help_and_failure_diagnostics(self):
        def cli(*args):
            return subprocess.run([sys.executable, "-m", "turnradar", *args], text=True,
                                  capture_output=True, env=dict(os.environ, COPILOT_HOME=d), timeout=3)

        with tempfile.TemporaryDirectory() as d:
            self.assertIn("Usage:", cli("--help").stdout)
            self.assertIn("用法", cli("--help", "--lang", "zh-CN").stdout)
            self.assertIn("参数无效", cli("--unknown", "--lang=zh-CN").stderr)
            failed = cli("--lang", "zh-CN", "--json-file", d)
            self.assertEqual(failed.returncode, 1)
            self.assertIn("无法写入", failed.stderr)
            self.assertNotIn(d, failed.stderr)
            self.assertIn("Invalid options", cli().stderr)
            loop = Path(d) / "loop"
            loop.symlink_to(loop)
            failed = cli("--json-file", str(loop), "--lang=zh-CN")
            self.assertEqual(failed.returncode, 1)
            self.assertIn("无法写入", failed.stderr)
            self.assertNotIn("Traceback", failed.stderr)
            self.assertNotIn(d, failed.stderr)

    def test_wide_name_does_not_push_other_sessions_off_screen(self):
        sessions = tuple(Session(f"{i:08x}" + SNAP.sessions[0].id[8:], "运行测试" * 35,
                                 "waiting_input", None) for i in range(7))
        text = render(Snapshot(SNAP.updated_at, sessions), catalog("zh-CN"), columns=80)
        self.assertTrue(all(width(line) <= 80 for line in text.splitlines()))
        self.assertIn("运行测试", text)
        self.assertIn("等待回答", text)
        for s in sessions:
            self.assertIn(s.id[:8], text)

    def test_terminal_escapes_controls_without_altering_snapshot(self):
        row = Session(SNAP.sessions[0].id, "测试\033[2J\nX", "unknown", None)
        snapshot = Snapshot(SNAP.updated_at, (row,))
        text = render(snapshot, catalog("zh-CN"))
        self.assertNotIn("\033", text)
        self.assertIn("测试", text)
        self.assertEqual(json.loads(snapshot.encode())["sessions"][0]["name"], row.name)

    def test_export_cannot_replace_cli_state(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, COPILOT_HOME=d):
            root = Path(d)
            (root / "hooks").mkdir()
            original = root / "user.json"
            original.write_text("keep")
            hook = root / "hooks" / "local.json"
            hook.symlink_to(original)
            for path in (root / "settings.json", root / "config.json", root / "session-store.db", hook):
                if not path.is_symlink():
                    path.write_text("keep")
                stop = Event()
                stop.wait = lambda _: stop.set()
                with self.subTest(path=path.name), patch("sys.stderr", new_callable=io.StringIO):
                    result = run(parse(["--json-file", str(path)]), catalog("en"), stop)
                    self.assertEqual(result, 1)
                    self.assertEqual(path.read_text(), "keep")
            self.assertTrue(hook.is_symlink())
