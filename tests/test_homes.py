from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
from urllib.request import urlopen

from turnradar.cli import parse, run
from turnradar.display import catalog
from turnradar.hook import Event as HookEvent, record


FIRST = "aaaaaaaa-aaaa-4444-8888-aaaaaaaaaaaa"
SECOND = "bbbbbbbb-bbbb-4444-8888-bbbbbbbbbbbb"


class HomeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.primary = self.root / "primary"
        self.other = self.root / "second home"
        self.proc = self.root / "proc"
        self.proc.mkdir()
        self.output = self.root / "snapshot.json"
        for mock in (patch.dict(os.environ, COPILOT_HOME=str(self.primary)),
                     patch("turnradar.discovery.PROC", self.proc)):
            mock.start()
            self.addCleanup(mock.stop)

    def session(self, root, sid, pid, kind):
        folder = root / "session-state" / sid
        folder.mkdir(parents=True)
        lock = folder / f"inuse.{pid}.lock"
        lock.write_text(str(pid))
        (folder / "workspace.yaml").write_text(f"id: {sid}\nname: Project {pid}\n")
        record(root, HookEvent(sid, lock.stat().st_mtime_ns // 1000000, kind))
        return lock

    def once(self, *args):
        stop = Event()
        stop.wait = lambda _: stop.set()
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            result = run(parse(args), catalog("en"), stop)
        return result, out.getvalue(), err.getvalue()

    def test_additive_roots_preserve_identity_and_do_not_publish_paths(self):
        self.session(self.primary, FIRST, 42, "stop")
        self.session(self.other, SECOND, 43, "permission")
        self.session(self.other, FIRST, 44, "prompt")
        alias = self.root / "alias"
        alias.symlink_to(self.other)
        flags = ["--copilot-home", str(alias), "--copilot-home", str(self.other)]
        self.assertEqual(self.once("--list-homes")[1].splitlines(), [str(self.primary)])
        self.assertEqual(self.once("--list-homes", *flags)[1].splitlines(),
                         [str(self.primary), str(self.other)])
        with patch("turnradar.discovery.process_start", return_value=1):
            code, text, err = self.once("--tui", "--json-file", str(self.output), *flags)
        self.assertEqual(code, 0)
        self.assertIn("Duplicate live session ID", err)
        data = self.output.read_text()
        self.assertNotIn(str(self.root), text + data + err)
        sessions = json.loads(data)["sessions"]
        self.assertEqual([(s["id"], s["status"]) for s in sessions],
                         [(SECOND, "waiting_permission"), (FIRST, "idle")])
        self.assertEqual(sessions[1]["name"], "Project 42")
        self.assertIn("Idle · Main turn ended", text)

    @unittest.skipUnless(sys.platform == "linux", "native Linux process metadata")
    def test_auto_tracks_open_holds_and_validates_companion_locks_each_refresh(self):
        lock = self.session(self.other, SECOND, 42, "stop")
        hold = lock.with_suffix(".hold")
        hold.touch()
        process = self.proc / "42"
        (process / "fd").mkdir(parents=True)
        (process / "exe").symlink_to("/example/copilot")
        (process / "stat").write_text("42 (copilot) S " + "0 " * 18 + "1")
        fd = process / "fd/3"
        fd.symlink_to(hold)
        os.utime(lock, (1, 1))
        self.assertNotIn(str(self.other), self.once("--list-homes", "--discover-homes")[1])
        lock.write_text("43")
        self.assertNotIn(str(self.other), self.once("--list-homes", "--discover-homes")[1])
        lock.write_text("42")
        (process / "stat").write_text("42 (copilot) Z " + "0 " * 18 + "1")
        self.assertNotIn(str(self.other), self.once("--list-homes", "--discover-homes")[1])
        (process / "stat").write_text("42 (copilot) S " + "0 " * 18 + "1")
        record(self.other, HookEvent(SECOND, lock.stat().st_mtime_ns // 1000000, "prompt"))
        self.assertEqual(self.once("--list-homes", "--discover-homes")[1].splitlines(),
                         [str(self.primary), str(self.other)])
        fd.unlink()
        samples = []
        stop = Event()

        def refresh(_):
            samples.append([s["status"] for s in json.loads(self.output.read_bytes())["sessions"]])
            if len(samples) == 1:
                fd.symlink_to(hold)
            elif len(samples) == 2:
                fd.unlink()
            else:
                stop.set()

        stop.wait = refresh
        args = parse(["--discover-homes", "--tui", "--json-file", str(self.output)])
        with patch("turnradar.cli.Terminal") as terminal:
            tty = terminal.return_value
            tty.tty, tty.columns, tty.height = True, 300, 20
            self.assertEqual(run(args, catalog("en"), stop), 0)
            headers = [call.args[0].splitlines()[0] for call in tty.show.call_args_list]
        self.assertEqual([str(self.other) in header for header in headers], [False, True, False])
        self.assertEqual(samples, [[], ["working"], []])

    def test_unreadable_session_directory_does_not_hide_other_live_sessions(self):
        self.session(self.primary, FIRST, 42, "prompt")
        self.other.mkdir()
        (self.other / "session-state").write_text("not a directory")
        loop = self.root / "loop"
        loop.symlink_to(loop)
        for path in (self.other, loop):
            with self.subTest(path=path), patch("turnradar.discovery.process_start", return_value=1):
                code, text, err = self.once("--tui", "--copilot-home", str(path))
                self.assertEqual(code, 0)
                self.assertIn("Project 42", text)
                self.assertIn(catalog("en")["scan_error"], err)
                self.assertNotIn(str(self.root), text + err)

    @unittest.skipUnless(sys.platform == "linux", "native Linux process metadata")
    def test_failed_process_listing_preserves_configured_homes(self):
        self.proc.rmdir()
        self.session(self.other, SECOND, 43, "prompt")
        with patch("turnradar.discovery.process_start", return_value=1):
            code, text, err = self.once("--tui", "--discover-homes", "--copilot-home", str(self.other))
        self.assertEqual(code, 0)
        self.assertIn("Project 43", text)
        self.assertIn(catalog("en")["home_scan_error"], err)
        self.assertNotIn(str(self.root), text + err)

    def test_auto_discovery_is_linux_only_but_explicit_paths_are_portable(self):
        with patch("sys.platform", "darwin"):
            code, text, err = self.once("--list-homes", "--discover-homes")
            self.assertEqual((code, text), (1, ""))
            self.assertIn("--copilot-home", err)
            self.assertIn(str(self.other), self.once("--list-homes", "--copilot-home", str(self.other))[1])

    def test_exports_cannot_replace_state_in_any_home(self):
        self.other.mkdir()
        target = self.other / "settings.json"
        target.write_text("keep")
        link = self.root / "export"
        link.symlink_to(target)
        alias = self.root / "alias"
        alias.symlink_to(self.other)
        for dest in (target, link, alias):
            code, _, err = self.once("--json-file", str(dest), "--copilot-home", str(alias))
            self.assertEqual(code, 1)
            self.assertNotIn(str(self.other), err)
            self.assertEqual(target.read_text(), "keep")
            self.assertTrue(link.is_symlink())
            self.assertTrue(alias.is_symlink())

    @unittest.skipUnless(sys.platform == "linux", "native Linux process metadata")
    def test_export_is_rechecked_when_new_home_appears(self):
        self.other.mkdir()
        target = self.other / "config.json"
        stop = Event()

        def refresh(_):
            target.write_text("keep")

        stop.wait = refresh
        with patch("turnradar.cli.discover_homes", side_effect=[[], [self.other]]), \
                redirect_stderr(io.StringIO()) as err:
            args = parse(["--discover-homes", "--json-file", str(target)])
            self.assertEqual(run(args, catalog("en"), stop), 1)
        self.assertNotIn(str(self.other), err.getvalue())
        self.assertEqual(target.read_text(), "keep")

    def test_home_options_are_not_used_with_demo_or_hook_configuration(self):
        for mode in ("--demo", "--hook-config"):
            for flag in ("--discover-homes", "--copilot-home=extra", "--list-homes"):
                with self.assertRaises(ValueError):
                    parse([mode, flag])
        with self.assertRaises(ValueError):
            parse(["--tui", "--list-homes"])

    def test_paths_are_only_in_the_interactive_header(self):
        for style in ("plain", "dashboard", "fancy"):
            with patch("turnradar.cli.Terminal") as terminal:
                tty = terminal.return_value
                tty.tty, tty.columns, tty.height = True, 300, 20
                code, _, _ = self.once("--tui", "--tui-style", style, "--copilot-home", str(self.other))
                self.assertEqual(code, 0)
                header = tty.show.call_args.args[0].splitlines()[0]
                self.assertIn(str(self.primary), header)
                self.assertIn(str(self.other), header)
                code, _, _ = self.once("--tui", "--tui-style", style, "--tui-columns", "id,name")
                self.assertEqual(code, 0)
                self.assertNotIn(str(self.primary), tty.show.call_args.args[0])
        with redirect_stdout(io.StringIO()) as out:
            stop = Event()

            def check(_):
                url = out.getvalue().splitlines()[0].split()[-1]
                for path in ("", "view.json", "sessions.json"):
                    with urlopen(url + path, timeout=2) as response:
                        self.assertNotIn(str(self.root).encode(), response.read())
                stop.set()

            stop.wait = check
            args = parse(["--tui", "--web", "--copilot-home", str(self.other)])
            self.assertEqual(run(args, catalog("en"), stop), 0)
            self.assertNotIn(str(self.root), out.getvalue())
