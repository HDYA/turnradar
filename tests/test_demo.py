from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
from urllib.request import urlopen

from turnradar.cli import main, parse, run
from turnradar.display import catalog


class DemoTests(unittest.TestCase):
    def test_demo_alone_uses_only_sample_sessions_in_all_styles(self):
        for lang in ("en", "zh-CN"):
            for style in ([], ["--tui-style=dashboard"], ["--tui-style=fancy", "--tui-grid-columns=2"]):
                with self.subTest(lang=lang, style=style), \
                        patch("turnradar.cli.home", side_effect=AssertionError("consulted Copilot home")), \
                        patch("turnradar.cli.Collector", side_effect=AssertionError("live collector")), \
                        patch("turnradar.cli.Web", side_effect=AssertionError("unexpected server")), \
                        redirect_stdout(io.StringIO()) as out:
                    stop = Event()
                    stop.wait = lambda _: stop.set()
                    t = catalog(lang)
                    self.assertEqual(run(parse(["--demo", *style]), t, stop), 0)
                    text = out.getvalue()
                    self.assertIn(t["demo_notice"], text)
                    self.assertIn("Atlas UI", text)
                    self.assertIn("Polaris", text)
                    self.assertNotIn("/demo/", text)
                    self.assertNotIn(t["hint"], text)

    def test_combined_outputs_share_only_demo_rows_and_advance_time(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, COPILOT_HOME=d, TMUX_PANE="%9999"), \
                patch("turnradar.monitor.discover", side_effect=AssertionError("live discovery")), \
                patch("turnradar.monitor.connect", side_effect=AssertionError("hook database")), \
                patch("turnradar.monitor.location", side_effect=AssertionError("tmux lookup")), \
                patch("turnradar.demo.time_ns", side_effect=[s * 10**9 for s in (10000, 10001, 10011)]), \
                redirect_stdout(io.StringIO()) as out:
            stop = Event()
            dest = Path(d) / "sessions.json"
            args = parse(["--demo", "--tui", "--tui-columns=name,tmux", "--tui-sort=id",
                          "--web", "--json-file", str(dest), "--interval=10"])
            samples = []

            def check(seconds):
                self.assertEqual(seconds, 10)
                url = out.getvalue().splitlines()[0].split()[-1]
                with urlopen(url + "sessions.json", timeout=2) as response:
                    self.assertEqual(response.read(), dest.read_bytes())
                with urlopen(url + "view.json", timeout=2) as response:
                    view = json.load(response)
                snapshot = json.loads(dest.read_bytes())
                self.assertEqual(view["updated"], snapshot["updated_at"])
                self.assertIn(catalog("en")["demo_notice"], view["notices"])
                self.assertEqual(view["attention"], 3)
                self.assertEqual(len(view["rows"]), 7)
                self.assertIn("waiting_background", {r["status"] for r in view["rows"]})
                for row, session in zip(view["rows"], snapshot["sessions"], strict=True):
                    self.assertEqual((row["id"], row["status"]), (session["id"], session["status"]))
                    self.assertEqual(session["tmux"]["session"], "demo")
                    self.assertIn(session["name"], out.getvalue())
                    self.assertNotIn("cwd", session)
                self.assertNotIn("%9999", out.getvalue())
                samples.append(snapshot)
                if len(samples) == 2:
                    stop.set()

            stop.wait = check
            self.assertEqual(run(args, catalog("en"), stop), 0)
            self.assertNotEqual(samples[0]["updated_at"], samples[1]["updated_at"])
            self.assertEqual(samples[0]["sessions"], samples[1]["sessions"])
            self.assertEqual(list(Path(d).iterdir()), [dest])

    def test_demo_file_only_preserves_protected_paths_and_starts_no_ui(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, COPILOT_HOME=d), \
                patch("turnradar.cli.Terminal") as tui, patch("turnradar.cli.Web") as web, \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            settings = Path(d) / "settings.json"
            settings.write_text("PRIVATE")
            stop = Event()
            stop.wait = lambda _: stop.set()
            self.assertEqual(run(parse(["--demo", "--json-file", str(settings)]), catalog("en"), stop), 1)
            self.assertEqual(settings.read_text(), "PRIVATE")
            self.assertNotIn(d, err.getvalue())
            dest = Path(d) / "demo.json"
            self.assertEqual(run(parse(["--demo", "--json-file", str(dest)]), catalog("en"), stop), 0)
            self.assertIn("Atlas UI", dest.read_text())
            self.assertEqual(out.getvalue(), "")
            tui.assert_not_called()
            web.assert_not_called()

    def test_demo_rejects_hook_config_without_printing_local_paths(self):
        with patch("sys.argv", ["turnradar", "--demo", "--hook-config", "--lang=zh-CN"]), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(), 2)
            self.assertEqual(out.getvalue(), "")
            self.assertIn(catalog("zh-CN")["demo_help"], err.getvalue())
