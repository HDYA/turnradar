from contextlib import redirect_stderr, redirect_stdout
import io
import os
import re
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, PropertyMock, patch

from turnradar.cli import parse, run
from turnradar.discovery import Location
from turnradar.display import catalog, width
from turnradar.fancy import render
from turnradar.lettering import lettering
from turnradar.monitor import Session, Snapshot
from turnradar.web import Web


STATES = ("waiting_permission", "waiting_input", "error", "working", "idle", "unknown")
SNAP = Snapshot("2026-12-01T10:04:30.000Z", tuple(
    Session(f"{i:08x}-85f2-452c-bf42-0d4cb59a05b1", f"编译{i}", state,
            "2026-12-01T09:55:00.000Z" if i < 5 else None,
            Location("dev", "window" * 10, f"%{i + 100}"), "/example/" * 10 + f"project{i}")
    for i, state in enumerate(STATES)))


class FancyTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("TURNRADAR_BROWSER_TESTS") == "1", "optional Playwright tile test")
    def test_large_tile_details_do_not_shift_the_title_or_neighbor(self):
        snapshot = Snapshot(SNAP.updated_at, tuple(
            Session(session.id, "Build", "idle" if evidence else "working", session.status_since,
                    evidence=evidence)
            for session, evidence in zip(SNAP.sessions, (None, "turn_stopped", None, None))
        ))
        web = Web("zh-CN", catalog("zh-CN"))
        self.addCleanup(web.close)
        web.publish(snapshot, snapshot.encode())
        script = """
          const {chromium} = require("playwright");
          const assert = require("node:assert/strict");
          (async () => {
            const browser = await chromium.launch();
            try {
              const page = await browser.newPage();
              await page.goto(process.argv[2]);
              await page.click("#settings");
              await page.selectOption("#layout", "large-tile");
              await page.fill("#limit", "2");
              await page.click("#done");
              await page.waitForSelector("article.idle");
              for (const width of [1280, 860]) {
                await page.setViewportSize({width, height:800});
                const cards = await page.locator("article").evaluateAll(items => items.map(item => {
                  const box = s => item.querySelector(s).getBoundingClientRect();
                  const top = box(".tile-top"), bottom = box(".tile-meta");
                  const marker = box(".marker"), title = box("h2");
                  return {height:item.getBoundingClientRect().height, above:marker.top - top.bottom,
                          below:bottom.top - marker.bottom, title:title.top - top.bottom};
                }));
                assert.deepEqual(cards[0], cards[2]);
                for (const card of cards) assert.ok(Math.abs(card.above - card.below) < 1);
                assert.equal(cards[0].title, cards[1].title);
              }
              assert.equal(await page.textContent("article.idle .tile-top .evidence"), "主回合已结束");
              await page.selectOption("#language", "en");
              await page.setViewportSize({width:320, height:640});
              assert.equal(await page.textContent("article.idle .evidence"), "Main turn ended");
              assert.ok(await page.locator("article.idle").evaluate(tile =>
                tile.scrollWidth <= tile.clientWidth && tile.querySelector(".duration").offsetWidth > 0));
            } finally { await browser.close(); }
          })();
        """
        subprocess.run(["node", "-", web.url], input=script, text=True, check=True, timeout=20)

    @unittest.skipUnless(os.environ.get("TURNRADAR_BROWSER_TESTS") == "1", "optional Playwright tile test")
    def test_web_tiles_resize_and_remember_layout_without_changing_sort(self):
        web = Web("en", catalog("en"))
        self.addCleanup(web.close)
        web.publish(SNAP, SNAP.encode())
        script = """
          const {chromium} = require("playwright");
          const assert = require("node:assert/strict");
          (async () => {
            const browser = await chromium.launch();
            try {
              const page = await browser.newPage({viewport:{width:1280, height:800}});
              const ids = () => page.locator("#list small").allTextContents();
              const sameRow = (...selectors) => page.evaluate(selectors => {
                const boxes = selectors.map(s => document.querySelector(s).getBoundingClientRect());
                return Math.max(...boxes.map(b => b.top)) < Math.min(...boxes.map(b => b.bottom));
              }, selectors);
              const across = () => page.locator("#list article").evaluateAll(tiles => {
                const tops = tiles.map(tile => tile.getBoundingClientRect().top);
                return tops.filter(y => y === tops[0]).length;
              });
              const sizes = () => page.locator("article.working").evaluate(tile =>
                [".marker", "h2"].map(selector => parseFloat(getComputedStyle(tile.querySelector(selector)).fontSize)));
              const statusSizes = () => page.locator("#list .badge").first().evaluate(badge =>
                [badge, badge.parentElement.querySelector(".duration")].map(node =>
                  parseFloat(getComputedStyle(node).fontSize)));
              await page.goto(process.argv[2]);
              await page.evaluate(() => localStorage.setItem("turnradar.web.v1", JSON.stringify({layout:"fancy"})));
              await page.reload();
              await page.waitForSelector("#list > *");
              assert.equal(await page.inputValue("#layout"), "tile");
              assert.ok(await sameRow("h1", "#attention", "#total", "#signal", "#language", "#settings"));
              assert.equal(await page.locator("#head button:visible, #sortOptions button:visible").count(), 0);
              assert.ok(await across() > 2);
              const compact = await statusSizes();
              await page.click("#settings");
              await page.click("#sortOptions button:first-child");
              await page.click("#sortOptions button:first-child");
              const order = await ids();
              await page.fill("#limit", "2");
              await page.uncheck("#show-pane");
              const roomy = await statusSizes();
              assert.ok(roomy.every((size, i) => size > compact[i] && size <= compact[i] * 1.125));
              const [marker, name] = await sizes();
              await page.selectOption("#layout", {label:"Large Tile"});
              assert.deepEqual(await statusSizes(), roomy);
              const [largeMarker, largeName] = await sizes();
              assert.ok(largeMarker > marker && largeName > name);
              await page.click("#done");
              assert.equal(await across(), 2);
              await page.reload();
              await page.waitForSelector("#list article");
              assert.deepEqual(await sizes(), [largeMarker, largeName]);
              assert.deepEqual(await ids(), order);
              assert.equal(await across(), 2);
              assert.equal(await page.locator("#list .pane").count(), 0);
              await page.setViewportSize({width:320, height:640});
              await page.selectOption("#language", "zh-CN");
              assert.equal(await page.locator("#layout option:checked").textContent(), "大卡片");
              assert.ok(await sameRow("h1", "#attention", "#total", "#language", "#settings"));
              assert.equal(await across(), 1);
              assert.deepEqual(await statusSizes(), compact);
              assert.match(await page.locator(".working").innerText(), /工作中/);
              await page.click("#settings");
              assert.equal(await page.textContent("#sortOptions .active"), "会话 ↓");
              await page.click("#sortOptions button:first-child");
              const ascending = [...order].reverse();
              assert.deepEqual(await ids(), ascending);
              await page.fill("#limit", "");
              await page.check("#show-pane");
              await page.click("#done");
              assert.ok(await page.locator(".pane").count() > 0);
              assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
              await page.setViewportSize({width:1280, height:800});
              assert.ok(await across() > 2);
              await page.click("#settings");
              await page.selectOption("#layout", {label:"卡片"});
              assert.deepEqual(await ids(), ascending);
              await page.click("#reset");
              assert.equal(await page.locator("#list .row").count(), order.length);
              assert.deepEqual(await statusSizes(), roomy);
              assert.ok(await sameRow("h1", "#attention", "#total", "#language", "#settings"));
              assert.ok(!await sameRow("h1", "#head button"));
              assert.ok(await page.isHidden("#limit"));
            } finally { await browser.close(); }
          })();
        """
        subprocess.run(["node", "-", web.url], input=script, text=True, check=True, timeout=20)

    def test_grid_columns_require_fancy_and_a_positive_count(self):
        for flags in (["--tui"], ["--web"], ["--tui", "--tui-style=dashboard"],
                      ["--tui", "--tui-style=plain"], ["--tui-style=fancy"]):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                parse([*flags, "--tui-grid-columns=2"])
        for value in ("", "0", "-1", "1.5", "auto"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse(["--tui", "--tui-style=fancy", "--tui-grid-columns", value])

    def test_grid_resizes_without_displacing_sessions_or_changing_fields(self):
        args = parse(["--tui", "--tui-style=fancy", "--tui-grid-columns", "2",
                      "--tui-columns=id,name", "--tui-color=off"])
        sizes = [(120, 36), (240, 36), (40, 36), (240, 10)]
        stop = Mock()
        stop.is_set.side_effect = [False] * len(sizes) + [True]
        with patch("turnradar.cli.Collector.collect", return_value=SNAP), \
                patch("turnradar.cli.Terminal") as terminal:
            tty = terminal.return_value
            tty.tty = True
            type(tty).columns = PropertyMock(side_effect=[w for w, _ in sizes])
            type(tty).height = PropertyMock(side_effect=[h for _, h in sizes])
            self.assertEqual(run(args, catalog("zh-CN"), stop), 0)
            frames = [call.args[0] for call in tty.show.call_args_list]
        self.assertEqual(len(frames), len(sizes))
        for frame, (w, h) in zip(frames, sizes):
            lines = frame.splitlines()
            self.assertEqual(lines[1].count("╭"), 1 if w == 40 else 2)
            self.assertEqual(frame.count("╯"), 6)
            self.assertTrue(all(width(line) <= w for line in lines))
            self.assertLessEqual(len(lines), h)
            self.assertNotIn("\033", frame)
            self.assertNotIn("project", frame)
            self.assertNotIn("等待授权", frame)
            for s in SNAP.sessions:
                self.assertLess(frame.index(s.id[:8]), frame.index(s.name))
        self.assertGreater(len(frames[1].splitlines()), len(frames[0].splitlines()))
        self.assertIn("█", frames[1])
        self.assertNotIn("█", frames[-1])

    def test_large_badges_and_copyable_text_with_or_without_system_fonts(self):
        for lang in ("zh-CN", "en"):
            t = catalog(lang)
            with patch("turnradar.fancy.lettering", return_value=()):
                fallback = render(SNAP, t, columns=200, height=36, grid_columns=2)
                self.assertIn("█", fallback)
                self.assertNotRegex(fallback, "[⠁-⣿]")
            colored = render(SNAP, t, columns=200, height=36, grid_columns=2, color=True)
            text = render(SNAP, t, columns=200, height=36, grid_columns=2)
            self.assertEqual(re.sub(r"\033\[[0-9;]+m", "", colored), text)
            blocks = re.findall(r"\033\[\d+;(10\d)m[ ▀▄█]*[▀▄█]", colored)
            self.assertEqual(len(set(blocks)), 6)
            for s in SNAP.sessions:
                for frame in (fallback, text):
                    self.assertIn(s.name, frame)
                    self.assertIn(t[s.status], frame)
                    self.assertIn(s.id[:8], frame)

    def test_grid_does_not_reformat_redirected_output(self):
        def capture(*flags):
            stop = Mock()
            stop.is_set.side_effect = [False, True]
            args = parse(["--tui", "--tui-style=fancy", *flags])
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(run(args, catalog("en"), stop), 0)
            return output.getvalue()

        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, COPILOT_HOME=root), \
                patch("turnradar.cli.Collector.collect", return_value=SNAP):
            redirected = capture("--tui-grid-columns=1")
            self.assertEqual(redirected, capture())
            self.assertNotIn("project", redirected)
            self.assertNotRegex(redirected, "[⠁-⣿█]")

    def test_system_lettering_fits_an_odd_cell_width(self):
        if not lettering("Build", 41, 4):
            self.skipTest("No local font renderer")
        for title in ("Build", "A very long title " * 10):
            art = lettering(title, 41, 4)
            self.assertEqual(len(art), 4)
            self.assertRegex("".join(art), "[⠁-⣿]")
            self.assertTrue(all(width(line) <= 41 for line in art))

    def test_distinct_status_blocks_and_monochrome_grid(self):
        for lang in ("en", "zh-CN"):
            t = catalog(lang)
            for columns, across in ((40, 1), (98, 2), (124, 3)):
                with self.subTest(lang=lang, columns=columns):
                    color = render(SNAP, t, columns=columns, color=True)
                    text = render(SNAP, t, columns=columns)
                    self.assertEqual(re.sub(r"\033\[[0-9;]+m", "", color), text)
                    self.assertEqual(text.splitlines()[1].count("╭"), across)
                    self.assertEqual(text.count("╯"), 6)
                    self.assertIn(f"3 {t['attention']}", text)
                    self.assertTrue(all(width(line) == columns or width(line) == columns - 1
                                        for line in text.splitlines()[1:]))
                    backgrounds = set()
                    for i, session in enumerate(SNAP.sessions):
                        label = t[session.status]
                        block = re.search(r"\033\[\d+;(10\d)m[^\033\n]*" + re.escape(label), color)
                        self.assertIsNotNone(block)
                        backgrounds.add(block[1])
                        for value in (session.name, f"%{i + 100}", f"project{i}", session.id[:8]):
                            self.assertIn(value, text)
                    self.assertEqual(len(backgrounds), 6)

    def test_background_wait_has_a_distinct_badge_without_requesting_attention(self):
        snap = Snapshot(SNAP.updated_at, (
            SNAP.sessions[3], Session("00112233", "Build", "waiting_background", None), SNAP.sessions[4]))
        for lang, label in (("en", "Waiting for background"), ("zh-CN", "等待后台")):
            t = catalog(lang)
            text = render(snap, t, columns=144, height=28, color=True, grid_columns=2)
            self.assertIn(f"0 {t['attention']}", text)
            self.assertIn(f"◷ {label}", text)
            self.assertIn(f"○ {t['idle']}", text)
            blocks = re.findall(r"\033\[\d+;(10\d|48;5;\d+)m[ ▀▄█]*[▀▄█]", text)
            self.assertEqual(len(set(blocks)), 3)

    def test_compact_cards_keep_identities_and_report_overflow(self):
        for columns, height in ((20, 10), (80, 8), (80, 11), (98, 13)):
            text = render(SNAP, catalog("en"), columns=columns, height=height)
            self.assertLessEqual(len(text.splitlines()), height)
            self.assertEqual(text.count("╭"), text.count("╯"))
            for session in SNAP.sessions:
                self.assertIn(session.name, text)
                self.assertIn(session.id[:8], text)
            self.assertTrue(all(width(line) <= columns for line in text.splitlines()))
        overflow = render(SNAP, catalog("en"), columns=24, height=5)
        self.assertIn("+3 more sessions", overflow)
        self.assertIn("9m", render(SNAP, catalog("en"), columns=12, fields=("duration",)))

    def test_selected_fields_and_untrusted_text(self):
        item = Session(SNAP.sessions[0].id, "Demo\033[2J\njob", "error", None, cwd="/private/目录")
        snap = Snapshot(SNAP.updated_at, (item,))
        text = render(snap, catalog("zh-CN"), columns=40, fields=("cwd", "name", "status"))
        self.assertLess(text.index("目录"), text.index("Demo"))
        self.assertLess(text.index("Demo"), text.index("错误"))
        self.assertNotIn("\033", text)
        self.assertNotIn(item.id[:8], text)
        self.assertIn("没有在线会话", render(Snapshot(snap.updated_at, ()), catalog("zh-CN")))

    def test_compact_identity_respects_both_field_orders(self):
        for fields in (("id", "name"), ("name", "id")):
            text = render(SNAP, catalog("en"), columns=95, height=10, fields=fields)
            for session in SNAP.sessions:
                values = {"id": session.id[:8], "name": session.name}
                self.assertLess(text.index(values[fields[0]]), text.index(values[fields[1]]))

    def test_web_address_takes_priority_over_title(self):
        url = "http://127.0.0.1:43210/"
        tiny = render(SNAP, catalog("en"), url, columns=20, height=2)
        self.assertIn(url, "".join(tiny.splitlines()[:2]))

    def test_notices_fit_one_row_without_truncating_stderr(self):
        t = catalog("en")

        def discover(root, warn, uncertain):
            warn("metadata")
            return []

        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, COPILOT_HOME=root), \
                patch("turnradar.monitor.discover", discover), patch("turnradar.cli.Terminal") as terminal, \
                redirect_stderr(io.StringIO()) as diagnostics:
            terminal.return_value.tty = True
            terminal.return_value.columns = 40
            terminal.return_value.height = 7
            stop = Mock()
            stop.is_set.side_effect = [False, True]
            self.assertEqual(run(parse(["--tui", "--tui-style=fancy"]), t, stop), 0)
            frame = terminal.return_value.show.call_args.args[0]
            self.assertIn(t["metadata"], diagnostics.getvalue())
            visible = re.sub(r"\033\[[0-9;]+m", "", frame)
            self.assertIn(t["metadata"][:15], visible)
            self.assertTrue(all(width(line) <= 40 for line in visible.splitlines()))
            self.assertIn(t["empty"], frame)

    def test_refresh_sorts_only_cards_and_keeps_paths_private(self):
        first = Snapshot(SNAP.updated_at, (SNAP.sessions[4], SNAP.sessions[0]))
        second = Snapshot(SNAP.updated_at, (SNAP.sessions[4],))
        for tty, flags, color in ((True, [], True), (True, ["--tui-color=off"], False),
                                  (False, [], False)):
            with self.subTest(tty=tty, flags=flags), redirect_stdout(io.StringIO()), \
                    patch("turnradar.cli.Collector.collect", side_effect=[first, second]), \
                    patch("turnradar.cli.Terminal") as terminal, patch("turnradar.cli.Web") as web, \
                    patch("turnradar.cli.export") as writer:
                terminal.return_value.tty = tty
                terminal.return_value.columns = 98 if tty else None
                terminal.return_value.height = 24
                web.return_value.url = "http://127.0.0.1:43210/"
                stop = Mock()
                stop.is_set.side_effect = [False, False, True]
                args = parse(["--tui", "--tui-style=fancy", "--tui-columns=name,cwd", "--tui-sort=cwd",
                              "--web", "--json-file=out", "--interval=0.25", *flags])
                self.assertEqual(run(args, catalog("en"), stop), 0)
                before, after = (call.args[0] for call in terminal.return_value.show.call_args_list)
                self.assertEqual("\033" in before, color)
                self.assertEqual("project0" in before, tty)
                self.assertIn(web.return_value.url, before)
                self.assertNotIn("00000000", before)
                self.assertLess(before.index("编译0"), before.index("编译4"))
                self.assertIn("0 Need attention", after)
                self.assertNotIn("编译0", after)
                self.assertEqual(web.return_value.publish.call_args_list[0].args, (first, first.encode(), []))
                self.assertEqual(writer.call_args_list[0].args[1], first.encode())
