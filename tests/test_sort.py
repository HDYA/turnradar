from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
from urllib.request import urlopen

from turnradar.cli import parse, run
from turnradar.discovery import Location
from turnradar.display import catalog
from turnradar.monitor import Session, Snapshot
from turnradar.web import Web


def session(num, name, status, since, cwd, pane):
    return Session(f"{num:08x}-0000-4000-8000-000000000000", name, status,
                   f"2026-12-01T{since}:00.000Z" if since else None,
                   Location("dev", "build", f"%{pane}") if pane else None, cwd)


SNAP = Snapshot("2026-12-01T10:00:00.000Z", (
    session(2, "Delta", "waiting_input", "09:50", None, 10),
    session(4, "Alpha", "waiting_permission", "09:58", "/private/z", 2),
    session(1, "Charlie", "working", None, "/private/b", 5),
    session(3, "Bravo", "working", "08:00", "/private/a", None),
))


class SortTests(unittest.TestCase):
    def test_sort_changes_display_order_but_not_paths_or_snapshot_bytes(self):
        for mode, expected, tui in (("status-duration", "4231", True), ("cwd", "3142", True),
                                    ("id", "1234", False)):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as d, \
                    patch("turnradar.cli.home", return_value=Path(d)), \
                    patch("turnradar.cli.Collector.collect", return_value=SNAP), \
                    redirect_stdout(io.StringIO()) as output:
                stop = Event()
                dest = Path(d) / "out.json"

                def check(_):
                    lines = output.getvalue().splitlines()
                    url = lines[0].split()[-1]
                    with urlopen(url + "view.json", timeout=2) as response:
                        view = response.read()
                    self.assertNotIn(b"/private", view)
                    rows = json.loads(view)["rows"]
                    self.assertEqual("".join(row["id"][7] for row in rows), expected)
                    if tui:
                        self.assertEqual([s.strip() for s in lines[-4:]], [row["name"] for row in rows])
                    with urlopen(url + "sessions.json", timeout=2) as response:
                        self.assertEqual(response.read(), SNAP.encode())
                    self.assertEqual(dest.read_bytes(), SNAP.encode())
                    stop.set()

                stop.wait = check
                flags = ["--tui", "--tui-columns=name"] if tui else []
                args = parse(["--web", "--sort", mode, "--json-file", str(dest), *flags])
                self.assertEqual(run(args, catalog("en"), stop), 0)

    def test_rejects_ambiguous_or_invisible_sort(self):
        for flags in (["--json-file", "out"], ["--tui", "--tui-sort=cwd"], ["--list-homes"]):
            with self.assertRaises(ValueError):
                parse([*flags, "--sort=id"])

    def run_browser(self, drive):
        web = Web("zh-CN", catalog("zh-CN"))
        self.addCleanup(web.close)
        web.publish(SNAP, SNAP.encode())
        with urlopen(web.url + "view.json", timeout=2) as response:
            view = response.read().decode()
        script = web.page.decode().split("<script>")[1].split("</script>")[0]
        harness = """
          const nodes = {};
          function element() {
            return {children: [], append(...items) { this.children.push(...items); },
                    replaceChildren(...items) { this.children = items; }};
          }
          const document = {documentElement:{}, getElementById: id => nodes[id] ??= element(),
                            createElement: element};
          const data = """ + view + """;
          const fetch = async () => ({ok:true, json:async () => data});
          let tick;
          const setInterval = () => {};
          const setTimeout = fn => {tick = fn;};
          const clearTimeout = () => {};
        """
        result = subprocess.run(["node", "-"], input=harness + script + drive, text=True,
                                capture_output=True, check=True, timeout=5)
        return result.stdout.splitlines()

    @unittest.skipUnless(shutil.which("node"), "browser script test requires Node.js")
    def test_header_clicks_sort_live_rows_without_parsing_localized_labels(self):
        result = self.run_browser("""
          (async () => {
            await new Promise(setImmediate);
            function order() {
              console.log(nodes.list.children.map(row => row.children[0].children[0].title[7]).join(""));
            }
            order();
            for (const button of nodes.head.children) {
              button.onclick(); order();
              button.onclick(); order();
            }
            data.updated = "next";
            data.rows = data.rows.slice(1);
            await tick(); order();
          })();
        """)
        self.assertEqual(result, [
            "2413", "4312", "2134", "4213", "1324", "3241", "4231", "4123", "2143", "143"])

    @unittest.skipUnless(shutil.which("node"), "browser script test requires Node.js")
    def test_optional_columns_follow_live_rows_without_changing_the_sort(self):
        result = self.run_browser("""
          (async () => {
            await new Promise(setImmediate);
            function capture() {
              const visible = nodes.head.children.filter(h => !h.hidden).map(h => h.textContent);
              console.log(JSON.stringify([visible, nodes.list.children[0].children.map(c => c.textContent)]));
            }
            function toggle(field) {
              const input = nodes["show-" + field];
              input.checked = !input.checked;
              input.onchange();
            }
            nodes.head.children[3].onclick();
            capture();
            toggle("pane");
            capture();
            toggle("duration");
            nodes.language.value = "en";
            nodes.language.onchange();
            data.updated = "next";
            data.rows = data.rows.filter(r => r.name !== "Alpha");
            await tick();
            capture();
            toggle("pane");
            capture();
          })();
        """)
        self.assertEqual(list(map(json.loads, result)), [
            [["会话 ↕", "状态 ↕", "持续时间 ↕", "窗格 ↑"], ["Alpha", "等待授权", "2分", "dev:build %2"]],
            [["会话 ↕", "状态 ↕", "持续时间 ↕"], ["Alpha", "等待授权", "2分"]],
            [["Session ↕", "Status ↕"], ["Charlie", "Working"]],
            [["Session ↕", "Status ↕", "Pane ↑"], ["Charlie", "Working", "dev:build %5"]],
        ])

    @unittest.skipUnless(os.environ.get("TURNRADAR_BROWSER_TESTS") == "1", "optional Playwright preferences test")
    def test_restore_and_reset_preferences_across_ports(self):
        urls = []
        for lang, interval in (("en", 3), ("zh-CN", 5)):
            web = Web(lang, catalog(lang), interval)
            self.addCleanup(web.close)
            web.publish(SNAP, SNAP.encode())
            urls.append(web.url)
        script = """
          const {chromium} = require("playwright");
          const assert = require("node:assert/strict");
          (async () => {
            const browser = await chromium.launch();
            try {
              const ctx = await browser.newContext();
              const [a, b] = process.argv.slice(2);
              async function visit(url) {
                const page = await ctx.newPage();
                await page.goto(url);
                await page.waitForSelector("#list .row");
                return page;
              }
              async function state(page) {
                return page.evaluate(() => [
                  document.documentElement.lang, document.querySelectorAll("#head button:not([hidden])").length,
                  document.querySelector("#head .active")?.textContent,
                  Array.from(document.querySelectorAll("#list small"), id => id.title[7]).join("")
                ]);
              }
              const first = await visit(a);
              await first.selectOption("#language", "zh-CN");
              await first.click("#head button:first-child");
              await first.click("#head button:first-child");
              await first.click("#settings");
              const refresh = first.getByLabel("刷新间隔（秒）");
              assert.equal(await refresh.getAttribute("placeholder"), "3");
              await refresh.fill("0");
              await first.click("#done");
              assert.ok(await refresh.isVisible());
              await refresh.fill("0.125");
              await first.uncheck("#show-pane");
              await first.close();
              await ctx.clearCookies();
              const reopened = await visit(a);
              assert.deepEqual(await state(reopened), ["zh-CN", 3, "会话 ↓", "2134"]);
              assert.equal(await reopened.inputValue("#refresh"), "0.125");
              await reopened.selectOption("#language", "en");
              const other = await visit(b);
              assert.deepEqual(await state(other), ["en", 3, "Session ↓", "2134"]);
              assert.equal(await other.getByLabel("Refresh interval (s)").inputValue(), "0.125");
              await other.selectOption("#language", "zh-CN");
              await other.click("#settings");
              await other.uncheck("#show-duration");
              const again = await visit(a);
              assert.deepEqual(await state(again), ["zh-CN", 2, "会话 ↓", "2134"]);
              await again.click("#settings");
              await again.click("#reset");
              assert.deepEqual(await state(again), ["en", 4, undefined, "2413"]);
              assert.equal(await again.inputValue("#refresh"), "");
              const reset = await visit(b);
              assert.deepEqual(await state(reset), ["zh-CN", 4, undefined, "2413"]);
              assert.equal(await reset.inputValue("#refresh"), "");
              assert.equal(await reset.getAttribute("#refresh", "placeholder"), "5");
            } finally { await browser.close(); }
          })();
        """
        subprocess.run(["node", "-", *urls], input=script, text=True, check=True, timeout=20)
