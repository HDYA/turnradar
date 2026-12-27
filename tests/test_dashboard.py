from contextlib import redirect_stdout
import io
import os
import re
from threading import Event
import unittest
from unittest.mock import Mock, patch

from turnradar.cli import parse, run
from turnradar.dashboard import render as dashboard
from turnradar.display import catalog, render, width
from turnradar.monitor import Session, Snapshot


STATES = ("waiting_permission", "waiting_input", "error", "working", "waiting_background", "idle", "unknown")
SNAP = Snapshot("2026-12-01T10:04:30.000Z", tuple(
    Session(f"{i:08x}-85f2-452c-bf42-0d4cb59a05b1", f"任务{i}", state, None,
            cwd=f"/example/private/{i}")
    for i, state in enumerate(STATES)))


class DashboardTests(unittest.TestCase):
    def test_dashboard_distinguishes_states_even_when_narrow_or_monochrome(self):
        for lang in ("en", "zh-CN"):
            t = catalog(lang)
            for columns in (20, 40, 100):
                with self.subTest(lang=lang, columns=columns):
                    text = dashboard(SNAP, t, columns=columns)
                    colored = dashboard(SNAP, t, columns=columns, color=True)
                    self.assertNotEqual(text, render(SNAP, t, columns=columns))
                    self.assertEqual(re.sub(r"\033\[[0-9;]+m", "", colored), text)
                    self.assertTrue(all(width(line) <= columns for line in text.splitlines()))
                    self.assertIn(f"3 {t['attention']}", text)
                    markers = set()
                    colors = set()
                    for session in SNAP.sessions:
                        row, = [line for line in colored.splitlines() if session.id[:8] in line]
                        marker = re.search(r"\033\[(\d+|38;5;\d+)m(\S)\033\[0m", row)
                        self.assertIsNotNone(marker)
                        markers.add(marker[2])
                        colors.add(marker[1])
                        if columns == 100:
                            self.assertIn(t[session.status], row)
                    self.assertEqual(len(markers), len(STATES))
                    self.assertEqual(len(colors), len(STATES))

    def test_short_terminal_keeps_session_rows_ahead_of_the_legend(self):
        for lang in ("en", "zh-CN"):
            console = io.StringIO()
            console.isatty = lambda: True
            with self.subTest(lang=lang), redirect_stdout(console), \
                    patch.dict(os.environ, COLUMNS="20", LINES="10"), \
                    patch("turnradar.cli.Collector.collect", return_value=SNAP):
                stop = Event()
                stop.wait = lambda _: stop.set()
                args = parse(["--tui", "--tui-style=dashboard", "--tui-color=off"])
                self.assertEqual(run(args, catalog(lang), stop), 0)
                frame = console.getvalue()
                self.assertIn(f"3 {catalog(lang)['attention']}", frame)
                for session in SNAP.sessions:
                    self.assertIn(session.id[:8], frame)

    def test_dashboard_refresh_with_hidden_fields_and_sort(self):
        first = Snapshot(SNAP.updated_at, (SNAP.sessions[3], SNAP.sessions[0]))
        second = Snapshot(SNAP.updated_at, (SNAP.sessions[3],))
        for tty, flags, color in ((True, [], True), (True, ["--tui-color=off"], False),
                                  (False, [], False)):
            with self.subTest(tty=tty, flags=flags), redirect_stdout(io.StringIO()), \
                    patch("turnradar.cli.Terminal") as terminal, \
                    patch("turnradar.cli.Collector.collect", side_effect=[first, second]), \
                    patch("turnradar.cli.Web") as web:
                terminal.return_value.tty = tty
                terminal.return_value.columns = 48 if tty else None
                terminal.return_value.height = 24 if tty else None
                web.return_value.url = "http://127.0.0.1:43210/"
                stop = Mock()
                stop.is_set.side_effect = [False, False, True]
                args = parse(["--tui", "--tui-style", "dashboard", "--tui-sort=id",
                              "--tui-columns=name", "--web", *flags])
                self.assertEqual(run(args, catalog("zh-CN"), stop), 0)
                before, after = (call.args[0] for call in terminal.return_value.show.call_args_list)
                self.assertEqual("\033[" in before, color)
                self.assertIn("1 需要关注", before)
                self.assertLess(before.index("任务0"), before.index("任务3"))
                self.assertNotIn("00000000", before)
                self.assertNotIn("/example", before)
                self.assertIn(web.return_value.url, before)
                self.assertIn("0 需要关注", after)
                self.assertNotIn("任务0", after)
                self.assertEqual(web.return_value.publish.call_args_list[0].args,
                                 (first, first.encode(), []))

    def test_dashboard_empty_and_invalid_options(self):
        t = catalog("en")
        text = dashboard(Snapshot(SNAP.updated_at, ()), t)
        self.assertIn(t["empty"], text)
        self.assertIn("0 Need attention", text)
        with self.assertRaises(ValueError):
            parse(["--web", "--tui-style=dashboard"])
        with self.assertRaises(ValueError):
            parse(["--tui", "--tui-style=other"])

    def test_dashboard_preserves_url_and_directory_privacy(self):
        url = "http://127.0.0.1:43210/"
        fields = ("name", "cwd")
        for columns in (1, 2, 12, 32, 96):
            with self.subTest(columns=columns):
                text = dashboard(SNAP, catalog("en"), url, columns, fields=fields)
                self.assertTrue(all(width(line) <= columns for line in text.splitlines()))
                self.assertIn(url, text.replace("\n", ""))
                if columns >= 32:
                    self.assertRegex(text, r"任务0 +/example/private/0")
        redirected = dashboard(SNAP, catalog("en"), fields=fields, show_cwd=False)
        self.assertNotIn("/example", redirected)
        self.assertIn("任务0", redirected)
