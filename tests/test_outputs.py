from contextlib import redirect_stderr, redirect_stdout
from html import escape
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from turnradar.cli import parse, run
from turnradar.discovery import Location
from turnradar.display import catalog, render, width
from turnradar.monitor import Session, Snapshot, export
from turnradar.web import Web


NAME = "运行测试 <img src=x onerror=alert(1)>"
CWD = "/example/private-worktree"
SNAP = Snapshot("2026-12-01T10:04:30.000Z", (
    Session("aa790327-85f2-452c-bf42-0d4cb59a05b1", NAME, "waiting_permission",
            "2026-12-01T10:02:15.000Z", cwd=CWD),
))


class OutputTests(unittest.TestCase):
    def test_status_colors_preserve_plain_text_and_reset_per_cell(self):
        states = ("working", "waiting_background", "idle", "waiting_permission", "waiting_input",
                  "error", "unknown")
        snap = Snapshot(SNAP.updated_at, tuple(
            Session(f"{i:08x}" + SNAP.sessions[0].id[8:], "编译 \t", state, None, cwd=CWD)
            for i, state in enumerate(states)))
        for lang in ("en", "zh-CN"):
            t = catalog(lang)
            for columns, fields in ((120, None), (34, ("id", "status", "name")), (12, ("name",))):
                with self.subTest(lang=lang, columns=columns):
                    plain = render(snap, t, columns=columns, fields=fields)
                    colored = render(snap, t, columns=columns, fields=fields, color=True)
                    self.assertEqual(re.sub(r"\033\[[0-9;]+m", "", colored), plain)
                    spans = re.findall(r"\033\[([0-9;]+)m([^\033\n]+)\033\[0m", colored)
                    self.assertEqual(len(spans), len(states))
                    self.assertEqual(len({code for code, _ in spans}), len(states))
                    if fields is None:
                        self.assertEqual([label for _, label in spans], [t[state] for state in states])

    def test_color_skips_blank_cells_when_status_is_hidden(self):
        session = Session(SNAP.sessions[0].id, "\t", "idle", None)
        text = render(Snapshot(SNAP.updated_at, (session,)), catalog("en"),
                      fields=("name", "id"), color=True)
        self.assertIn("\033[36maa790327\033[0m", text)

    def test_tui_color_is_opt_in_and_never_redirected(self):
        for flags, tty, colored in (([], True, False), (["--tui-color=off"], True, False),
                                    (["--tui-color", "on"], True, True), (["--tui-color=on"], False, False)):
            with self.subTest(flags=flags, tty=tty), patch("turnradar.cli.Terminal") as terminal, \
                    patch("turnradar.cli.Collector.collect", return_value=SNAP):
                terminal.return_value.tty = tty
                terminal.return_value.columns = 100
                stop = Event()
                stop.wait = lambda _: stop.set()
                self.assertEqual(run(parse(["--tui", *flags]), catalog("en"), stop), 0)
                frame = terminal.return_value.show.call_args.args[0]
                self.assertEqual("\033[" in frame, colored)
                self.assertIn("Waiting for permission", frame)
        with self.assertRaises(ValueError):
            parse(["--web", "--tui-color", "on"])

    def test_color_refresh_does_not_change_other_outputs(self):
        idle = Snapshot(SNAP.updated_at, (Session(SNAP.sessions[0].id, NAME, "idle", None),))
        with patch("turnradar.cli.Collector.collect", side_effect=[SNAP, idle]), \
                patch("turnradar.cli.Terminal") as terminal, patch("turnradar.cli.export") as writer, \
                patch("turnradar.cli.Web") as web, redirect_stdout(io.StringIO()):
            terminal.return_value.tty = True
            terminal.return_value.columns = 100
            stop = Event()
            stop.wait = lambda _: terminal.return_value.show.call_count == 2 and stop.set()
            args = parse(["--tui", "--tui-color=on", "--tui-columns=status", "--web", "--json-file=out"])
            self.assertEqual(run(args, catalog("en"), stop), 0)
            frames = [call.args[0] for call in terminal.return_value.show.call_args_list]
            self.assertIn("\033[33mWaiting for permission\033[0m", frames[0])
            self.assertIn("\033[36mIdle\033[0m", frames[1])
            for i, snap in enumerate((SNAP, idle)):
                self.assertEqual(writer.call_args_list[i].args[1], snap.encode())
                self.assertEqual(web.return_value.publish.call_args_list[i].args, (snap, snap.encode(), []))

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
        for flags in (["--json-file", "out"], ["--tui"], ["--web"], ["--serve-json"],
                      ["--serve-json", "--tui", "--json-file", "out"],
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
                self.assertEqual(web.called, "--web" in flags or "--serve-json" in flags)
                if web.called:
                    web.return_value.publish.assert_called_once_with(SNAP, SNAP.encode(), [])
                self.assertEqual(NAME in stdout.getvalue(), "--tui" in flags)
                self.assertNotIn(CWD, stdout.getvalue())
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
                    self.assertNotIn(CWD, html)
                    self.assertIn(t["disconnected"], html)
                with urlopen(web.url + "sessions.json", timeout=2) as response:
                    encoded = response.read()
                    self.assertEqual(encoded, SNAP.encode())
                    self.assertNotIn("cwd", json.loads(encoded)["sessions"][0])
                    self.assertNotIn(CWD.encode(), encoded)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                with urlopen(web.url + "view.json", timeout=2) as response:
                    view = json.load(response)
                row, = view["rows"]
                self.assertNotIn("cwd", row)
                self.assertNotIn(CWD, json.dumps(view))
                self.assertEqual((row["id"], row["name"], row["status"]),
                                 (SNAP.sessions[0].id, NAME, "waiting_permission"))
                self.assertEqual((row["duration"], row["label"]), (elapsed, label))
                with urlopen(web.url + "lite", timeout=2) as response:
                    self.assertEqual(response.headers.get_content_type(), "text/html")
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    lite = response.read().decode().split("<script>")[0]
                for value in (escape(NAME), row["short"], label, elapsed, SNAP.updated_at, t["refresh"]):
                    self.assertIn(value, lite)
                self.assertNotIn(NAME, lite)
                self.assertNotIn(CWD, lite)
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
                with urlopen(web.url + "lite", timeout=2) as response:
                    lite = response.read().decode().split("<script>")[0]
                    self.assertIn(t["metadata"], lite)
                    self.assertNotIn(escape(NAME), lite)
                    self.assertNotIn(t["empty"], lite)

    def test_serve_json_refreshes_the_raw_snapshot_without_a_dashboard(self):
        empty = Snapshot("2026-12-01T10:04:33.000Z", ())
        forwarded = "192.168.1.23:43857"
        stop = Event()
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()) as out, \
                patch("turnradar.cli.home", return_value=Path(d)), \
                patch("turnradar.cli.Collector.collect", side_effect=[SNAP, empty]):
            dest = Path(d) / "sessions.json"
            snapshots = iter((SNAP, empty))

            def check(_):
                expected = next(snapshots)
                url = out.getvalue().split()[-1]
                self.assertEqual(dest.read_bytes(), expected.encode())
                for path in ("", "sessions.json"):
                    with urlopen(Request(url + path, headers={"Host": forwarded}), timeout=2) as response:
                        self.assertEqual(response.headers.get_content_type(), "application/json")
                        self.assertEqual(response.headers["Cache-Control"], "no-store")
                        self.assertEqual(response.read(), dest.read_bytes())
                for req, status in ((Request(url + "view.json"), 404),
                                    (Request(url + "lite"), 404),
                                    (Request(url, headers={"Host": "192.168.1.23:43858"}), 403)):
                    with self.assertRaises(HTTPError) as error:
                        urlopen(req, timeout=2)
                    self.assertEqual(error.exception.code, status)
                if expected is empty:
                    stop.set()

            stop.wait = check
            args = parse(["--serve-json", "--json-file", str(dest), "--web-allow-host", forwarded])
            self.assertEqual(run(args, catalog("zh-CN"), stop), 0)

    def test_serve_json_demo_does_not_start_a_terminal(self):
        args = parse(["--demo", "--serve-json"])
        self.assertFalse(args.tui)
        for option in ("--web", "--list-homes", "--hook-config"):
            with self.subTest(option=option), self.assertRaises(ValueError):
                parse(["--serve-json", option])

    def test_forwarded_web_host_is_opt_in_and_exact_for_every_endpoint(self):
        forwarded = "192.168.1.23:43857"
        default_http = "192.168.1.25"
        for enabled in (False, True):
            with self.subTest(enabled=enabled), redirect_stdout(io.StringIO()) as out:
                stop = Event()

                def check(_):
                    url = out.getvalue().split()[-1]
                    self.assertTrue(url.startswith("http://127.0.0.1:"))
                    conn = HTTPConnection("127.0.0.1", int(url.rstrip("/").rsplit(":", 1)[1]), timeout=2)
                    self.addCleanup(conn.close)

                    def get(path, *hosts):
                        conn.putrequest("GET", path, skip_host=True)
                        for host in hosts:
                            conn.putheader("Host", host)
                        conn.endheaders()
                        response = conn.getresponse()
                        return response.status, response.read()

                    for path in ("/", "/lite", "/view.json", "/sessions.json"):
                        local = get(path, "localhost:9999")
                        self.assertEqual(local[0], 200)
                        for host in (forwarded, default_http, f"{default_http}:80"):
                            self.assertEqual(get(path, host), local if enabled else (403, b""))
                    for hosts in ((), ("192.168.1.23",), ("192.168.1.23:43858",), ("192.168.1.24:43857",),
                                  ("192.168.1.23.example:43857",), ("localhost", forwarded)):
                        self.assertEqual(get("/sessions.json", *hosts), (403, b""))
                    stop.set()

                stop.wait = check
                flags = ["--web-allow-host", forwarded, "--web-allow-host", f"{default_http}:80"] if enabled else []
                self.assertEqual(run(parse(["--demo", "--web", *flags]), catalog("en"), stop), 0)

    def test_web_port_conflict_fails_instead_of_choosing_another_destination(self):
        t = catalog("en")
        existing = Web("en", t)
        self.addCleanup(existing.close)
        port = str(existing.server.server_port)
        stop = Event()
        stop.wait = lambda _: stop.set()
        with redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()) as out:
            args = parse(["--web", "--demo", "--web-port", port])
            self.assertEqual(run(args, t, stop), 1)
            self.assertIn(t["web_error"], err.getvalue())
            self.assertFalse(out.getvalue())

    def test_web_forward_options_require_web_and_literal_addresses(self):
        for flag in ("--web-port=43857", "--web-allow-host=192.168.1.23:43857"):
            with self.assertRaises(ValueError):
                parse(["--tui", flag])
        for host in ("*", "0.0.0.0:43857", "https://192.168.1.23:43857", "192.168.1.23:0",
                     "192.168.1.23:65536", "192.168.1.23:80/path", "192.168.1.23:"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                parse(["--web", "--web-allow-host", host])
        for port in ("0", "65536", "1.5"):
            with self.assertRaises(ValueError):
                parse(["--web", "--web-port", port])

    def test_tui_columns_select_and_order_only_terminal_fields(self):
        session = Session(SNAP.sessions[0].id, "Build", "working", SNAP.sessions[0].status_since,
                          Location("dev", "build", "%42"), cwd=CWD)
        snap = Snapshot(SNAP.updated_at, (session,))
        for fields, tty, expected in (
                ("name,id,tmux", True, ["Build", "aa790327", "dev:build", "%42"]),
                ("status,name,cwd", True, ["工作中", "Build", CWD]),
                ("duration,name", True, ["2分", "Build"]),
                ("cwd,tmux", True, [CWD, "dev:build", "%42"]),
                ("name,cwd,tmux", False, ["Build", "dev:build", "%42"])):
            with self.subTest(fields=fields, tty=tty), redirect_stdout(io.StringIO()), \
                    patch("turnradar.cli.Web") as web, \
                    patch("turnradar.cli.export") as writer, patch("turnradar.cli.Terminal") as terminal, \
                    patch("turnradar.cli.Collector.collect", return_value=snap):
                terminal.return_value.tty = tty
                terminal.return_value.columns = 120
                web.return_value.url = "http://127.0.0.1:1234/"
                args = parse(["--tui", "--tui-columns", fields, "--web", "--json-file", "out"])
                stop = Event()
                stop.wait = lambda _: stop.set()
                self.assertEqual(run(args, catalog("zh-CN"), stop), 0)
                lines = terminal.return_value.show.call_args.args[0].splitlines()
                self.assertEqual(lines[-1].split(), expected)
                self.assertEqual("工作目录" in lines[-2], CWD in expected)
                self.assertEqual("窗格" in lines[-2], "%42" in expected)
                self.assertEqual(writer.call_args.args[1], snap.encode())
                web.return_value.publish.assert_called_once_with(snap, snap.encode(), [])

    def test_tui_sort_groups_states_by_elapsed_time_and_breaks_ties_by_full_id(self):
        def row(suffix, status, since=None):
            return Session(SNAP.sessions[0].id[:-1] + suffix, suffix, status, since)

        two_hours = "2026-12-01T08:04:30.000Z"
        minutes_59 = "2026-12-01T09:05:30.000Z"
        snap = Snapshot(SNAP.updated_at, (
            row("2", "waiting_input"), row("3", "error", two_hours),
            row("4", "waiting_input", minutes_59), row("5", "waiting_permission", minutes_59),
            row("6", "waiting_input", two_hours), row("7", "waiting_input", two_hours),
            row("1", "unknown"), row("8", "idle", two_hours), row("9", "working", minutes_59),
            row("a", "waiting_background", two_hours),
        ))
        for flags, expected in (([], "234567189a"), (["--tui-sort", "status-duration"], "5674239a81"),
                                (["--tui-sort=id"], "123456789a")):
            with self.subTest(flags=flags), redirect_stdout(io.StringIO()) as stdout, \
                    patch("turnradar.cli.Collector.collect", return_value=snap):
                args = parse(["--tui", "--tui-columns", "name", *flags])
                stop = Event()
                stop.wait = lambda _: stop.set()
                self.assertEqual(run(args, catalog("en"), stop), 0)
                self.assertEqual(stdout.getvalue().splitlines()[2:-1], list(expected))

    def test_tui_sort_by_hidden_directory_refreshes_only_the_terminal(self):
        def row(suffix, cwd):
            return Session(SNAP.sessions[0].id[:-1] + suffix, suffix, "working", None, cwd=cwd)

        shared = "/example/a/project"
        other = "/example/z/project"
        first = Snapshot(SNAP.updated_at, (row("1", None), row("2", other),
                                           row("4", shared), row("3", shared)))
        second = Snapshot(SNAP.updated_at, (row("1", shared), *first.sessions[1:]))
        encoded = [first.encode(), second.encode()]
        for tty, fields, columns in ((True, "name", 80), (True, "name,cwd", 6),
                                     (False, "name,cwd", None)):
            with self.subTest(tty=tty, fields=fields), redirect_stdout(io.StringIO()), \
                    patch("turnradar.cli.Web") as web, patch("turnradar.cli.export") as writer, \
                    patch("turnradar.cli.export_path"), \
                    patch("turnradar.cli.Terminal") as terminal, \
                    patch("turnradar.cli.Collector.collect", side_effect=[first, second]):
                terminal.return_value.tty = tty
                terminal.return_value.columns = columns
                web.return_value.url = "http://127.0.0.1:1234/"
                args = parse(["--web", "--json-file", "out", "--tui", "--tui-columns", fields,
                              "--tui-sort", "cwd", "--tui-color", "on", "--lang", "zh-CN"])
                stop = Mock()
                stop.is_set.side_effect = [False, False, True]
                self.assertEqual(run(args, catalog(args.lang), stop), 0)
                frames = [call.args[0] for call in terminal.return_value.show.call_args_list]
                for frame, order in zip(frames, ("3421", "1342"), strict=True):
                    expected = [f"\033[32m{name}\033[0m" if tty else name for name in order]
                    self.assertEqual(frame.splitlines()[-4:], expected)
                self.assertEqual([call.args[1] for call in writer.call_args_list], encoded)
                self.assertEqual([call.args for call in web.return_value.publish.call_args_list],
                                 [(first, encoded[0], []), (second, encoded[1], [])])
                self.assertEqual([first.encode(), second.encode()], encoded)

    def test_selected_columns_fit_when_optional_fields_are_omitted(self):
        row = Session(SNAP.sessions[0].id, "编译", "waiting_input", None,
                      Location("work" * 12, "test", "%42"), cwd="/example/" * 8 + "项目")
        snap = Snapshot(SNAP.updated_at, (row,))
        for spec, tail in (("name,cwd", "项目"), ("name,tmux", "%42"), ("tmux", "%42")):
            with self.subTest(spec=spec):
                args = parse(["--tui", "--tui-columns", spec])
                text = render(snap, catalog("en"), columns=24, fields=args.tui_columns)
                self.assertTrue(all(width(line) <= 24 for line in text.splitlines()))
                self.assertTrue(text.splitlines()[-1].endswith(tail))
                self.assertEqual("编译" in text, "name" in spec)

    def test_selected_tmux_preserves_distinct_pane_ids_before_path_prefixes(self):
        sessions = tuple(Session(f"{i:08x}" + SNAP.sessions[0].id[8:], "Review", "idle", None,
                                 Location("desk", "repo", f"%{i}"), cwd="/example/work/project")
                         for i in (1011, 2011))
        for lang in ("en", "zh-CN"):
            text = render(Snapshot(SNAP.updated_at, sessions), catalog(lang), columns=32,
                          fields=("name", "cwd", "tmux"))
            for session, row in zip(sessions, text.splitlines()[2:], strict=True):
                self.assertIn("Review", row)
                self.assertIn("project", row)
                self.assertTrue(row.endswith(session.tmux.pane))
                self.assertLessEqual(width(row), 32)
        exact = render(Snapshot(SNAP.updated_at, sessions), catalog("en"), columns=24,
                       fields=("id", "name", "tmux"))
        for session, row in zip(sessions, exact.splitlines()[2:], strict=True):
            self.assertEqual(row.split(), [session.id[:8], "Review", session.tmux.pane])
            self.assertLessEqual(width(row), 24)

    def test_selected_columns_reuse_space_and_distinguish_waits(self):
        sessions = tuple(Session(f"{i:08x}" + SNAP.sessions[0].id[8:], "Build", status, None,
                                 Location("dev", "test", f"%{i}"), cwd=path)
                         for i, (status, path) in enumerate((
                             ("waiting_permission", "/home/project"), ("waiting_input", "/home/object"))))
        snap = Snapshot(SNAP.updated_at, sessions)
        compact = render(snap, catalog("en"), columns=32, fields=("name", "status", "cwd"))
        self.assertIn("/home/project", compact)
        self.assertIn("Permit", compact)
        narrow = render(snap, catalog("en"), columns=17, fields=("name", "cwd", "tmux"))
        self.assertIn("…project", narrow)
        self.assertIn("object", narrow)
        tiny = render(snap, catalog("zh-CN"), columns=4, fields=("status",))
        self.assertEqual(tiny.splitlines()[-2:], ["授权", "回答"])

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
            self.assertIn("--tui-columns", cli("--help").stdout)
            for lang, detail in (("en", "full session ID"), ("zh-CN", "完整会话 ID")):
                help_text = cli("--help", "--lang", lang).stdout
                self.assertIn("--tui-sort", help_text)
                self.assertIn(detail, help_text)
                for flags in (("--tui", "--tui-sort=duration"), ("--web", "--tui-sort", "id"),
                              ("--tui", "--tui-sort")):
                    bad = cli("--lang", lang, *flags)
                    self.assertEqual(bad.returncode, 2)
                    self.assertIn("status-duration", bad.stderr)
                    self.assertIn(detail, bad.stderr)
            for fields in ("", "name,,cwd", "tmux,tmux", "name,unknown"):
                bad = cli("--tui", "--tui-columns", fields, "--lang", "zh-CN")
                self.assertEqual(bad.returncode, 2)
                self.assertIn("--tui-columns", bad.stderr)
                self.assertIn("参数无效", bad.stderr)
            self.assertEqual(cli("--web", "--tui-columns=name,cwd").returncode, 2)
            self.assertEqual(cli("--tui", "--tui-columns=cwd").returncode, 2)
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

    def test_terminal_prioritizes_names_then_directory_suffix_over_pane(self):
        name = "运行测试 Alpha"
        cwd = "/example/" + "目录/" * 12 + "项目"
        row = Session(SNAP.sessions[0].id, name, "waiting_permission",
                      SNAP.sessions[0].status_since, Location("dev", "build", "%2"), cwd=cwd)
        snap = Snapshot(SNAP.updated_at, (row,))
        for lang, title, elapsed in (("en", "Working dir", "2m"), ("zh-CN", "工作目录", "2分")):
            t = catalog(lang)
            with self.subTest(lang=lang):
                wide = render(snap, t, columns=180)
                self.assertIn(title, wide)
                self.assertIn(cwd, wide)
                self.assertIn("dev:build %2", wide)
                medium = render(snap, t, columns=72)
                for value in (row.id[:8], t[row.status], elapsed, name, "…", "/项目"):
                    self.assertIn(value, medium)
                self.assertNotIn("/example", medium)
                self.assertNotIn("dev:build", medium)
                narrow = render(snap, t, columns=54 if lang == "en" else 40)
                self.assertIn(name, narrow)
                self.assertNotIn("项目", narrow)
                for columns in (1, 11, 24, 40, 54, 72, 80, 180):
                    text = render(snap, t, columns=columns)
                    self.assertTrue(all(width(line) <= columns for line in text.splitlines()))

    def test_narrow_wait_labels_remain_distinct(self):
        sessions = tuple(Session(f"{i:08x}" + SNAP.sessions[0].id[8:], "Demo Name", status,
                                 "2026-12-01T09:04:30.000Z")
                         for i, status in enumerate(("waiting_permission", "waiting_input")))
        snap = Snapshot(SNAP.updated_at, sessions)
        for lang, columns, labels in (("en", 34, ("Permit", "Input")),
                                      ("zh-CN", 28, ("待授权", "待回答"))):
            with self.subTest(lang=lang):
                t = catalog(lang)
                narrow = render(snap, t, columns=columns).splitlines()[2:]
                wide = render(snap, t, columns=98).splitlines()[2:]
                for i, session in enumerate(sessions):
                    self.assertIn(labels[i], narrow[i])
                    self.assertLessEqual(width(narrow[i]), columns)
                    self.assertIn(t[session.status], wide[i])

    def test_twenty_columns_preserve_distinct_ids_and_the_web_address(self):
        sessions = tuple(Session(prefix + SNAP.sessions[0].id[10:], "Demo Name",
                                 "waiting_permission", SNAP.sessions[0].status_since, cwd=CWD)
                         for prefix in ("aa790327-8", "aa790327-b"))
        snap = Snapshot(SNAP.updated_at, sessions)
        url = "http://127.0.0.1:43123/"
        for lang in ("en", "zh-CN"):
            with self.subTest(lang=lang):
                lines = render(snap, catalog(lang), url, columns=20).splitlines()
                self.assertTrue(all(width(line) <= 20 for line in lines))
                for session, line in zip(sessions, lines[-2:]):
                    self.assertIn(session.id[:10], line)
                self.assertEqual("".join(lines[1:-3]), url)

    def test_interactive_table_keeps_both_names_and_path_tail_at_98_columns(self):
        first = Session(SNAP.sessions[0].id, "运行测试" * 4 + "项目", "waiting_permission",
                        SNAP.sessions[0].status_since, Location("dev", "build" * 10, "%2"),
                        cwd="/" + "a" * 30 + "/target")
        second = Session("aa790327-b5f2-452c-bf42-0d4cb59a05b1", "review" * 6 + "B",
                         "working", None)
        snap = Snapshot(SNAP.updated_at, (first, second))
        for lang in ("en", "zh-CN"):
            stop = Event()
            stop.wait = lambda _: stop.set()
            with self.subTest(lang=lang), patch("turnradar.cli.Collector.collect", return_value=snap), \
                    patch("turnradar.cli.Terminal") as terminal:
                terminal.return_value.tty = True
                terminal.return_value.columns = 98
                self.assertEqual(run(parse(["--tui"]), catalog(lang), stop), 0)
                lines = terminal.return_value.show.call_args.args[0].splitlines()
                self.assertTrue(all(width(line) <= 98 for line in lines))
                self.assertIn(first.name, lines[2])
                self.assertTrue(lines[2].endswith("/target"))
                self.assertIn(second.name, lines[3])
                self.assertTrue(lines[3].endswith("—"))

    def test_terminal_escapes_controls_without_altering_snapshot(self):
        row = Session(SNAP.sessions[0].id, "测试\033[2J\nX", "unknown", None,
                      cwd="/example/\033[2J\n\u202e项目")
        snapshot = Snapshot(SNAP.updated_at, (row,))
        text = render(snapshot, catalog("zh-CN"))
        self.assertNotIn("\033", text)
        self.assertIn("测试", text)
        self.assertIn("/example/ [2J  项目", text)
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
