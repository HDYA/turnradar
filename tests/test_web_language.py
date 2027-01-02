import json
import os
import shutil
import subprocess
import unittest
from urllib.request import urlopen

from turnradar.display import catalog
from turnradar.demo import Demo
from turnradar.monitor import Session, Snapshot
from turnradar.web import Web


class WebLanguageTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("TURNRADAR_BROWSER_TESTS") == "1", "optional Playwright job test")
    def test_background_details_toggle_and_tile_spacing(self):
        web = Web("zh-CN", catalog("zh-CN"))
        self.addCleanup(web.close)
        snap = Demo().collect()
        web.publish(snap, snap.encode())
        script = """
          const {chromium} = require("playwright");
          const assert = require("node:assert/strict");
          (async () => {
            const browser = await chromium.launch();
            try {
              const page = await browser.newPage();
              page.setDefaultTimeout(3000);
              await page.goto(process.argv[2]);
              assert.equal(await page.textContent(".jobs"), "进程 1 · 代理 1");
              await page.click("#settings");
              for (const layout of ["tile", "large-tile"]) {
                await page.selectOption("#layout", layout);
                const sizes = await page.locator(".jobs").evaluateAll(nodes =>
                  nodes.map(n => n.getBoundingClientRect().height));
                assert.equal(sizes.length, 7);
                assert.equal(new Set(sizes).size, 1);
                assert.equal(await page.locator(".jobs:empty").count(), 6);
              }
              await page.check("#jobDetails");
              await page.click("#done");
              await page.reload();
              const jobs = page.locator(".waiting_background .jobs");
              assert.match(await jobs.textContent(), /进程 #ba5e0001 · 2分\\n代理 #ace00002 · 1分/);
              await page.selectOption("#language", "en");
              assert.match(await jobs.textContent(), /Agent #ace00002/);
              await page.click("#settings");
              await page.click("#reset");
              assert.equal(await page.textContent(".jobs"), "进程 1 · 代理 1");
            } finally { await browser.close(); }
          })();
        """
        subprocess.run(["node", "-", web.url], input=script, text=True, check=True, timeout=20)

    @unittest.skipUnless(os.environ.get("TURNRADAR_BROWSER_TESTS") == "1", "optional Playwright Lite test")
    def test_lite_fallback_on_broken_dashboard_but_not_network_failure(self):
        web = Web("en", catalog("en"), interval=0.1)
        self.addCleanup(web.close)
        snapshot = Snapshot("initial", (Session("11111111-0000-4000-8000-000000000000", "Build", "working", None),))
        web.publish(snapshot, snapshot.encode())
        script = """
          const {chromium} = require("playwright");
          const assert = require("node:assert/strict");
          (async () => {
            const browser = await chromium.launch();
            const url = process.argv[2];
            try {
              for (const mode of ["disabled", "syntax", "startup", "render"]) {
                const page = await browser.newPage({javaScriptEnabled:mode !== "disabled"});
                page.setDefaultTimeout(3000);
                if (mode === "syntax") {
                  await page.route(url, async route => {
                    const response = await route.fetch();
                    const body = (await response.text()).replace("const languages =", "const =");
                    await route.fulfill({response, body});
                  });
                }
                if (mode === "startup") await page.addInitScript(() => { Intl.RelativeTimeFormat = undefined; });
                if (mode === "render") {
                  await page.addInitScript(() => { Element.prototype.replaceChildren = undefined; });
                  await page.route("**/view.json", route => route.abort(), {times:1});
                }
                await page.goto(url, {waitUntil:"commit"});
                await page.waitForURL(url + "lite");
                assert.match(await page.locator("tbody").innerText(), /Build/);
                await page.close();
              }
              const page = await browser.newPage();
              page.setDefaultTimeout(3000);
              let online = false;
              await page.route("**/view.json", route => online ? route.continue() : route.abort());
              await page.goto(url);
              await page.waitForSelector("#signal.disconnected");
              online = true;
              await page.waitForSelector("#signal.live");
              assert.equal(page.url(), url);
              assert.match(await page.locator("#list").innerText(), /Build/);
            } finally { await browser.close(); }
          })();
        """
        subprocess.run(["node", "-", web.url], input=script, text=True, check=True, timeout=20)

    @unittest.skipUnless(os.environ.get("TURNRADAR_BROWSER_TESTS") == "1", "optional Playwright Lite test")
    def test_lite_updates_changed_cells_and_keeps_last_snapshot_when_offline(self):
        web = Web("zh-CN", catalog("zh-CN"))
        self.addCleanup(web.close)
        snapshot = Snapshot("initial", ())
        web.publish(snapshot, snapshot.encode())
        script = """
          const {chromium} = require("playwright");
          const assert = require("node:assert/strict");
          (async () => {
            const browser = await chromium.launch();
            try {
              const page = await browser.newPage();
              page.setDefaultTimeout(3000);
              await page.clock.install({time:new Date("2026-12-30T14:00:00Z")});
              await page.clock.pauseAt(new Date("2026-12-30T14:00:01Z"));
              const row = {name:"<b>Build</b>", short:"12345678", label:"工作中", duration:"30秒", pane:"—"};
              const view = {updated:"one", attention:0, rows:[row], notices:[]};
              let online = true, requests = 0;
              await page.route("**/view.json", route => {
                requests++;
                return online ? route.fulfill({json:view}) : route.abort();
              });
              await page.goto(process.argv[2] + "lite");
              await page.getByText("没有在线会话").waitFor();
              await page.clock.fastForward(29999);
              assert.equal(requests, 0);
              await page.clock.fastForward(1);
              await page.getByText("<b>Build</b>", {exact:false}).waitFor();
              const name = await page.locator("td").first().elementHandle();
              view.updated = "two";
              row.duration = "1分";
              await page.clock.fastForward(30000);
              await page.getByText("1分").waitFor();
              assert.ok(await name.evaluate(node => node.isConnected));
              online = false;
              for (let i = 0; i < 2; i++) {
                const failed = page.waitForEvent("requestfailed");
                await page.clock.fastForward(30000);
                await failed;
              }
              await page.getByText(/更新中断/).waitFor();
              assert.ok(await name.evaluate(node => node.isConnected));
              online = true;
              view.updated = "three";
              view.rows = [];
              await page.clock.fastForward(30000);
              await page.getByText("没有在线会话").waitFor();
              assert.equal(await page.locator("td").count(), 0);
              assert.ok(await page.getByText(/更新中断/).isHidden());
            } finally { await browser.close(); }
          })();
        """
        subprocess.run(["node", "-", web.url], input=script, text=True, check=True, timeout=20)

    @unittest.skipUnless(os.environ.get("TURNRADAR_BROWSER_TESTS") == "1", "optional Playwright update time test")
    def test_header_update_age_and_timestamp_follow_the_last_snapshot(self):
        web = Web("en", catalog("en"), interval=5)
        self.addCleanup(web.close)
        snapshot = Snapshot("2026-12-30T14:00:00.123Z", ())
        web.publish(snapshot, snapshot.encode())
        script = """
          const {chromium} = require("playwright");
          const assert = require("node:assert/strict");
          (async () => {
            const browser = await chromium.launch();
            try {
              const page = await browser.newPage();
              page.setDefaultTimeout(3000);
              await page.clock.install({time:new Date("2026-12-30T14:00:00Z")});
              await page.clock.pauseAt(new Date("2026-12-30T14:00:58.500Z"));
              await page.goto(process.argv[2]);
              const updated = page.locator("header button#updated");
              await updated.waitFor();
              assert.match(await updated.innerText(), /58s ago/);
              await page.clock.runFor(2000);
              assert.match(await updated.innerText(), /1m ago/);
              await page.selectOption("#language", "zh-CN");
              assert.match(await updated.innerText(), /1分钟前/);
              await updated.click();
              assert.ok((await updated.textContent()).includes("2026-12-30T14:00:00.123Z"));
              await page.clock.runFor(1000);
              assert.ok((await updated.textContent()).includes("2026-12-30T14:00:00.123Z"));
              await updated.press("Enter");
              assert.match(await updated.innerText(), /1分钟前/);
            } finally { await browser.close(); }
          })();
        """
        subprocess.run(["node", "-", web.url], input=script, text=True, check=True, timeout=20)

    @unittest.skipUnless(os.environ.get("TURNRADAR_BROWSER_TESTS") == "1", "optional Playwright header test")
    def test_fullscreen_and_disconnect_keep_the_header_usable(self):
        web = Web("en", catalog("en"), interval=0.1)
        self.addCleanup(web.close)
        snapshot = Snapshot("initial", ())
        web.publish(snapshot, snapshot.encode())
        script = """
          const {chromium} = require("playwright");
          const assert = require("node:assert/strict");
          (async () => {
            const browser = await chromium.launch();
            try {
              const page = await browser.newPage();
              page.setDefaultTimeout(3000);
              let online = true;
              await page.route("**/view.json", route => online
                ? route.fulfill({json:{updated:Date.now(), notices:[], attention:0,
                    rows:["working", "idle"].map(status => ({status, name:status, short:status}))}})
                : route.abort());
              await page.goto(process.argv[2]);
              await page.click("h1 span");
              await page.waitForFunction(() => document.fullscreenElement === document.documentElement);
              await page.getByRole("button", {name:/Exit fullscreen/}).waitFor();
              await page.click("h1 svg");
              await page.waitForFunction(() => !document.fullscreenElement);
              const measure = () => page.evaluate(() => {
                const boxes = ["h1", "#updated", "#signal", "#settings"].map(s =>
                  document.querySelector(s).getBoundingClientRect());
                return [document.querySelector("header").offsetHeight,
                        Math.max(...boxes.map(b => b.top)) < Math.min(...boxes.map(b => b.bottom)),
                        boxes[1].right <= boxes[2].left,
                        document.documentElement.scrollWidth <= innerWidth];
              });
              const overlay = page.locator("#disconnect");
              const filter = () => page.locator("section").evaluate(node => getComputedStyle(node).filter);
              for (const [lang, width, layout] of [["en", 1280, "table"], ["zh-CN", 960, "tile"],
                                                   ["en", 320, "large-tile"], ["zh-CN", 320, "table"]]) {
                await page.setViewportSize({width, height:720});
                await page.selectOption("#language", lang);
                await page.click("#settings");
                await page.selectOption("#layout", layout);
                await page.click("#done");
                await page.waitForSelector("#signal.live");
                const sessions = await page.innerHTML("#list");
                const [height] = await measure();
                online = false;
                await page.waitForSelector("#signal.disconnected");
                assert.equal(await filter(), "grayscale(1)");
                assert.equal(await page.innerHTML("#list"), sessions);
                assert.equal(await overlay.innerText(), lang === "en" ? "Offline" : "连接中断");
                const box = await overlay.boundingBox();
                assert.ok(Math.abs(box.x + box.width / 2 - width / 2) < 1);
                assert.ok(Math.abs(box.y + box.height / 2 - 360) < 1);
                assert.deepEqual(await measure(), [height, true, true, true]);
                await page.click("#updated");
                assert.deepEqual((await measure()).slice(1), [true, true, true]);
                await page.click("#updated");
                await page.focus("#signal");
                assert.match(await page.getAttribute("#signal", "aria-label"), /stale|过期/);
                assert.match(await page.locator("#signal").evaluate(node =>
                  getComputedStyle(node, "::after").content), /stale|过期/);
                online = true;
                await page.waitForSelector("#signal.live");
                assert.equal(await filter(), "none");
                assert.ok(await overlay.isHidden());
                assert.deepEqual(await measure(), [height, true, true, true]);
              }
              await page.click("h1 svg");
              await page.getByRole("button", {name:/退出全屏/}).waitFor();
              await page.evaluate(() => document.exitFullscreen());
              await page.getByRole("button", {name:/进入全屏/}).waitFor();
            } finally { await browser.close(); }
          })();
        """
        subprocess.run(["node", "-", web.url], input=script, text=True, check=True, timeout=20)

    @unittest.skipUnless(os.environ.get("TURNRADAR_BROWSER_TESTS") == "1", "optional Playwright layout test")
    def test_chinese_status_names_stay_together_at_body_size(self):
        snapshot = Snapshot("2026-12-01T10:04:30.000Z", (
            Session("11111111-0000-4000-8000-000000000000", "Build", "working", None),
            Session("22222222-0000-4000-8000-000000000000", "Test", "waiting_background", None),
            Session("33333333-0000-4000-8000-000000000000", "Done", "idle", None, evidence="shells_gone"),
        ))
        web = Web("en", catalog("en"))
        self.addCleanup(web.close)
        web.publish(snapshot, snapshot.encode())
        script = """
          const {chromium} = require("playwright");
          (async () => {
            const browser = await chromium.launch();
            try {
              const page = await browser.newPage({viewport:{width:320, height:800}, isMobile:true});
              await page.goto(process.argv[2]);
              await page.waitForSelector("#list .row");
              await page.selectOption("#language", "zh-CN");
              console.log(JSON.stringify(await page.evaluate(async () => {
                document.documentElement.style.fontSize = "32px";
                await document.fonts.ready;
                return Array.from(document.querySelectorAll("#list .row"), row => {
                  const [name, badge] = row.children;
                  const label = badge.textContent.split(" · ")[0];
                  const range = document.createRange();
                  range.setStart(badge.firstChild, 0);
                  range.setEnd(badge.firstChild, label.length);
                  return [label, range.getClientRects().length,
                          getComputedStyle(name).fontSize === getComputedStyle(badge).fontSize,
                          badge.scrollWidth <= badge.clientWidth && row.scrollWidth <= row.clientWidth];
                });
              })));
              await page.setViewportSize({width:661, height:800});
              console.log(JSON.stringify(await page.evaluate(() => {
                const positions = row => Array.from(row.children, cell => cell.getBoundingClientRect().left);
                const header = positions(document.getElementById("head"));
                return Array.from(document.querySelectorAll("#list .row"), positions)
                  .every(row => row.every((left, i) => Math.abs(left - header[i]) < 1));
              })));
            } finally { await browser.close(); }
          })();
        """
        result = subprocess.run(["node", "-", web.url], input=script, text=True, stdout=subprocess.PIPE,
                                check=True, timeout=20)
        labels, aligned = map(json.loads, result.stdout.splitlines())
        self.assertEqual(labels, [[s, 1, True, True] for s in ("工作中", "等待后台", "空闲")])
        self.assertTrue(aligned, "Rows should line up with headers just above the mobile breakpoint")

    @unittest.skipUnless(shutil.which("node"), "browser script test requires Node.js")
    def test_language_switch_relabels_current_sorted_rows_and_later_updates(self):
        snapshot = Snapshot("2026-12-01T10:04:30.000Z", (
            Session("22222222-0000-4000-8000-000000000000", "Zulu", "unknown", None,
                    evidence="no_events"),
            Session("11111111-0000-4000-8000-000000000000", "Alpha", "idle",
                    "2026-12-01T10:02:30.000Z", evidence="turn_stopped"),
        ))
        web = Web("en", catalog("en"))
        self.addCleanup(web.close)
        web.publish(snapshot, snapshot.encode(), ["metadata"])
        with urlopen(web.url + "view.json", timeout=2) as response:
            view = response.read().decode()
        with urlopen(web.url + "sessions.json", timeout=2) as response:
            self.assertEqual(response.read(), snapshot.encode())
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
          let tick, online = true;
          const setInterval = () => {};
          const fetch = async () => ({ok:online, json:async () => data});
          const setTimeout = fn => {tick = fn;};
          const clearTimeout = () => {};
        """
        drive = """
          (async () => {
            await new Promise(setImmediate);
            function statusText(badge) {
              return badge.textContent + badge.children.map(child => child.textContent).join("");
            }
            function capture() {
              const [first, second] = nodes.list.children;
              console.log(JSON.stringify([document.documentElement.lang, nodes.signal.textContent,
                nodes.notices.textContent, nodes.head.children[0].textContent,
                first.children[0].textContent, statusText(first.children[1]),
                first.children[2].textContent, statusText(second.children[1])]));
            }
            nodes.head.children[0].onclick();
            capture();
            nodes.language.value = "zh-CN";
            nodes.language.onchange();
            capture();
            data.updated = "next";
            await tick();
            capture();
            for (online of [false, true, false, false]) {
              await tick();
              capture();
            }
            nodes.language.value = "en";
            nodes.language.onchange();
            capture();
          })();
        """
        result = subprocess.run(["node", "-"], input=harness + script + drive, text=True,
                                capture_output=True, check=True, timeout=5)
        initial, changed, refreshed, *transient, offline, restored = map(json.loads, result.stdout.splitlines())
        self.assertEqual(initial, ["en", "Live", catalog("en")["metadata"], "Session ↑", "Alpha",
                                   "Idle · Main turn ended", "2m", "Unknown · No events yet"])
        self.assertEqual(changed, ["zh-CN", "实时更新", catalog("zh-CN")["metadata"], "会话 ↑", "Alpha",
                                   "空闲 · 主回合已结束", "2分", "未知 · 尚未收到事件"])
        self.assertEqual(refreshed, changed)
        self.assertEqual(transient, [changed] * 3)
        self.assertEqual(offline[1], catalog("zh-CN")["offline"])
        initial[1] = catalog("en")["offline"]
        self.assertEqual(restored, initial)
