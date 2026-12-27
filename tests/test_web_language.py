import json
import shutil
import subprocess
import unittest
from urllib.request import urlopen

from turnradar.display import catalog
from turnradar.monitor import Session, Snapshot
from turnradar.web import Web


class WebLanguageTests(unittest.TestCase):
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
          const fetch = async () => ({ok:online, json:async () => data});
          const setTimeout = fn => {tick = fn;};
          const clearTimeout = () => {};
        """
        drive = """
          (async () => {
            await new Promise(setImmediate);
            function capture() {
              const [first, second] = nodes.list.children;
              console.log(JSON.stringify([document.documentElement.lang, nodes.signal.textContent,
                nodes.notices.textContent, nodes.head.children[0].textContent,
                first.children[0].textContent, first.children[1].textContent,
                first.children[2].textContent, second.children[1].textContent]));
            }
            nodes.head.children[0].onclick();
            capture();
            nodes.language.value = "zh-CN";
            nodes.language.onchange();
            capture();
            data.updated = "next";
            await tick();
            capture();
            online = false;
            await tick();
            capture();
            nodes.language.value = "en";
            nodes.language.onchange();
            capture();
          })();
        """
        result = subprocess.run(["node", "-"], input=harness + script + drive, text=True,
                                capture_output=True, check=True, timeout=5)
        initial, changed, refreshed, offline, restored = map(json.loads, result.stdout.splitlines())
        self.assertEqual(initial, ["en", "Live", catalog("en")["metadata"], "Session ↑", "Alpha",
                                   "Idle · Main turn ended", "2m", "Unknown · No events yet"])
        self.assertEqual(changed, ["zh-CN", "实时更新", catalog("zh-CN")["metadata"], "会话 ↑", "Alpha",
                                   "空闲 · 主回合已结束", "2分", "未知 · 尚未收到事件"])
        self.assertEqual(refreshed, changed)
        self.assertEqual(offline[1], catalog("zh-CN")["disconnected"])
        initial[1] = catalog("en")["disconnected"]
        self.assertEqual(restored, initial)
