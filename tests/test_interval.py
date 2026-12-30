from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from turnradar.cli import main, parse, run
from turnradar.discovery import Live
from turnradar.display import catalog
from turnradar.hook import Event as HookEvent, record
from turnradar.web import Web


class IntervalTests(unittest.TestCase):
    def test_invalid_intervals_and_localized_guidance(self):
        for value in ("", "oops", "-1", "0", "0.009", "nan", "inf", "1e999", "2147483.648"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse(["--web", "--interval", value])
        for lang, hint in (("en", "seconds"), ("zh-CN", "秒")):
            for option, status in (("--help", 0), ("--interval=0", 2)):
                with patch("sys.argv", ["turnradar", "--lang", lang, option]), \
                        redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(main(), status)
                    message = (err if status else out).getvalue()
                    self.assertIn("--interval SECONDS", message)
                    self.assertIn(hint, message)

    def test_each_wait_follows_one_shared_snapshot_and_hooks_still_arrive(self):
        sid = "11111111-2222-3333-4444-555555555555"
        for options, seconds in (([], 1), (["--interval", ".125"], .125),
                                 (["--interval=2147483.647"], 2147483.647)):
            with self.subTest(options=options), tempfile.TemporaryDirectory() as d, \
                    patch("turnradar.cli.home", return_value=Path(d)), \
                    patch("turnradar.monitor.discover", return_value=[Live(sid, 1, "Build")]) as scan, \
                    patch("turnradar.cli.Web") as web, redirect_stdout(io.StringIO()) as out:
                web.return_value.url = "http://127.0.0.1:1234/"
                dest = Path(d) / "out.json"
                args = parse(["--json-file", str(dest), "--tui", "--web", *options])
                stop = Event()
                waits = []

                def wait(delay):
                    waits.append(delay)
                    self.assertEqual(scan.call_count, len(waits))
                    self.assertEqual(web.return_value.publish.call_count, len(waits))
                    snapshot, encoded, _ = web.return_value.publish.call_args.args
                    self.assertEqual(dest.read_bytes(), encoded)
                    self.assertEqual(snapshot.encode(), encoded)
                    self.assertIn(snapshot.updated_at, out.getvalue())
                    if len(waits) == 1:
                        self.assertEqual(snapshot.sessions[0].status, "unknown")
                        record(Path(d), HookEvent(sid, 2, "prompt"))
                    else:
                        self.assertEqual(snapshot.sessions[0].status, "working")
                        self.assertIn("Working", out.getvalue())
                        stop.set()

                stop.wait = wait
                self.assertEqual(run(args, catalog("en"), stop), 0)
                self.assertEqual(waits, [seconds, seconds])
                self.assertEqual(web.call_args.args[2], seconds)

    @unittest.skipUnless(shutil.which("node"), "browser script test requires Node.js")
    def test_web_interval_replaces_pending_wait_without_overlapping_requests(self):
        script = Web.render_page("en", 5).decode().split("<script>")[1].split("</script>")[0]
        harness = """
          const nodes = {};
          const document = {
            documentElement: {},
            getElementById: id => nodes[id] ??= {append() {}, replaceChildren() {}},
            createElement: () => ({})
          };
          const timers = new Set();
          const setInterval = () => {};
          const setTimeout = (callback, delay) => {
            const timer = {callback, delay};
            timers.add(timer);
            return timer;
          };
          const clearTimeout = timer => timers.delete(timer);
          let now = 0, respond;
          const performance = {now: () => now};
          const fetch = () => new Promise(resolve => {
            respond = () => resolve({ok:true, json:async () => ({updated:"one", rows:[], notices:[]})});
          });
        """
        drive = """
          (async () => {
            function capture() {
              console.log(nodes.signal.className, ...Array.from(timers, timer => timer.delay));
            }
            function change(value) {
              Object.assign(nodes.refresh, {value, valueAsNumber:Number(value), validity:{valid:true}});
              nodes.refresh.onchange();
            }
            async function tick(duringRequest) {
              const [timer] = timers;
              timers.delete(timer);
              now += timer.delay;
              const request = timer.callback();
              if (duringRequest) duringRequest();
              respond();
              await request;
            }
            respond();
            await new Promise(setImmediate);
            capture();
            change("0.125");
            // Repeated reads of the same snapshot are expected between server scans.
            for (let i = 0; i < 24; i++) await tick();
            capture();
            await tick(() => {
              const pending = [...timers];
              change("2");
              require("node:assert/strict").deepEqual([...timers], pending);
            });
            capture();
            change("");
            capture();
            change("10");
            capture();
            nodes.reset.onclick();
            capture();
          })();
        """
        result = subprocess.run(["node", "-"], input=harness + script + drive, text=True,
                                stdout=subprocess.PIPE, check=True, timeout=5)
        self.assertEqual(result.stdout.splitlines(), [
            "live 5000", "live 125", "live 2000", "live 5000", "live 10000", "live 5000"])

    @unittest.skipUnless(shutil.which("node"), "browser script test requires Node.js")
    def test_browser_polls_and_detects_stalls_at_the_configured_cadence(self):
        harness = """
          const nodes = {};
          const document = {
            documentElement: {},
            getElementById: id => nodes[id] ??= {append() {}, replaceChildren() {}},
            createElement: () => ({})
          };
          let now = 0, next, updated = "first";
          const performance = {now: () => now};
          const setInterval = () => {};
          const fetch = async () => ({ok: true, json: async () => ({updated, rows: [], notices: []})});
          const setTimeout = (callback, delay) => { next = {callback, delay}; };
          const clearTimeout = () => {};
        """
        drive = """
          (async () => {
            await new Promise(setImmediate);
            console.log(next.delay, nodes.signal.className, nodes.empty.hidden);
            async function tick() {
              now += next.delay;
              await next.callback();
              console.log(next.delay, nodes.signal.className, nodes.empty.hidden);
            }
            for (let i = 0; i < 64 && nodes.signal.className === "live"; i++) await tick();
            updated = "recovered";
            await tick();
            console.log(nodes.updated.textContent);
          })();
        """
        for options, delay in (([], 1000), (["--interval", ".125"], 125),
                               (["--interval", "6"], 6000), (["--interval", "2147483.647"], 2147483647)):
            with self.subTest(options=options):
                args = parse(["--web", *options])
                web = Web(args.lang, catalog(args.lang), args.interval)
                self.addCleanup(web.close)
                script = web.page.decode().split("<script>")[1].split("</script>")[0]
                result = subprocess.run(["node", "-"], input=harness + script + drive, text=True,
                                        capture_output=True, check=True, timeout=5)
                *online, stalled, recovered, timestamp = result.stdout.splitlines()
                # Keep the empty view intact through the first stale poll.
                first_stale = (3 * delay + 1500) // delay + 1
                self.assertEqual(online, [f"{delay} live false"] * (first_stale + 1))
                self.assertEqual(stalled, f"{delay} disconnected true")
                self.assertEqual(recovered, f"{delay} live false")
                self.assertIn("recovered", timestamp)
