from contextlib import redirect_stdout
import io
import os
import signal
from threading import Event
import unittest
from unittest.mock import patch

from turnradar.cli import TUI_STYLES, parse, run
from turnradar.display import Terminal, catalog, render, width
from turnradar.monitor import Snapshot


class TerminalTests(unittest.TestCase):
    def setUp(self):
        self.stream = io.StringIO()
        self.stream.isatty = lambda: True
        output = patch("sys.stdout", self.stream)
        output.start()
        self.addCleanup(output.stop)
        self.terminal = Terminal()
        self.addCleanup(self.terminal.close)

    def draw(self, content, columns=40, lines=10):
        start = self.stream.tell()
        with patch.dict(os.environ, COLUMNS=str(columns), LINES=str(lines)):
            self.terminal.show(content)
        return self.stream.getvalue()[start:]

    def test_only_changed_rows_are_written_including_color_only_changes(self):
        first = "标题\n\033[32mBuild\033[0m\nsteady\nlong text"
        self.assertIn(first, self.draw(first))
        self.assertEqual(self.draw(first), "")
        changed = "标题\n\033[31mBuild\033[0m\nsteady\n短"
        update = self.draw(changed)
        self.assertNotIn("\033[2J", update)
        self.assertNotIn("标题", update)
        self.assertNotIn("steady", update)
        self.assertIn("\033[2;1H\033[2K\033[31mBuild\033[0m", update)
        self.assertIn("\033[4;1H\033[2K短", update)

    def test_removed_rows_are_cleared_and_hidden_rows_are_not_written(self):
        self.draw("first\nsecond\nthird\nhidden", lines=3)
        self.assertEqual(self.draw("first\nsecond\nthird\nnew", lines=3), "")
        update = self.draw("first", lines=3)
        self.assertNotIn("first", update)
        self.assertIn("\033[2;1H\033[2K", update)
        self.assertIn("\033[3;1H\033[2K", update)
        self.assertIn("again", self.draw("first\nagain", lines=3))

    def test_resize_repaints_even_when_visible_text_has_not_changed(self):
        self.draw("first\nsecond", lines=1)
        self.assertIn("first\nsecond", self.draw("first\nsecond", lines=2))
        self.assertIn("first\nsecond", self.draw("first\nsecond", columns=30, lines=2))

    @unittest.skipUnless(hasattr(signal, "SIGWINCH"), "requires terminal resize signals")
    def test_resize_back_to_original_dimensions_between_frames(self):
        self.draw("first\nsecond")
        signal.raise_signal(signal.SIGWINCH)
        self.assertIn("first\nsecond", self.draw("first\nsecond"))
        self.assertEqual(self.draw("first\nsecond"), "")

    def test_resize_before_write_reflows_without_a_second_scan(self):
        snapshot = Snapshot("2026-12-01T10:04:30.000Z", ())
        stop = Event()
        stop.wait = lambda _: stop.set()

        def shrink(*args, **kwargs):
            frame = render(*args, **kwargs)
            os.environ["COLUMNS"] = "38"
            return frame

        with patch.dict(os.environ, COLUMNS="160", LINES="9"), \
                patch.dict(TUI_STYLES, plain=shrink), \
                patch("turnradar.cli.Collector.collect", return_value=snapshot) as collect:
            self.assertEqual(run(parse(["--tui"]), catalog("en"), stop), 0)
        collect.assert_called_once()
        frame = self.stream.getvalue().split("\033[2J")[-1].split("\033[?25h")[0]
        self.assertTrue(all(width(line) <= 38 for line in frame.splitlines()))
        self.assertEqual(frame.splitlines()[1], "No live sessions")

    def test_redirected_output_keeps_complete_snapshots(self):
        with redirect_stdout(io.StringIO()) as stream:
            terminal = Terminal()
            terminal.show("first\nsecond")
            terminal.show("first\nsecond")
            self.assertEqual(stream.getvalue(), "first\nsecond\nfirst\nsecond\n")
