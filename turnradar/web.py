from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from string import Template
from threading import Thread

from .dashboard import MARKERS
from .display import STATUS_ORDER, catalog, rows
from .monitor import ATTENTION


WEB_MESSAGES = (
    "attention", "sessions", "name", "status", "duration", "pane", "ascending", "descending",
    "settings", "layout", "table", "tile", "large_tile", "per_row", "automatic", "columns", "sort_by", "reset", "done",
    "refresh_interval", "refresh_hint", "job_details", "shell", "agent",
    "enter_fullscreen", "exit_fullscreen", "fullscreen_unavailable",
    "empty", "hint", "demo_hint", "connecting", "live", "offline", "disconnected", "updated",
    "just_now", "show_timestamp", "show_age",
    "days", "hours", "minutes", "seconds", *STATUS_ORDER,
    "no_events", "no_activity", "events_unavailable", "turn_stopped", "background_ended", "shells_gone",
    "demo_notice", "metadata", "scan_error", "home_scan_error", "duplicate_session",
    "storage", "busy", "handoff",
)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        hosts = self.headers.get_all("Host", [])
        host = hosts[0] if len(hosts) == 1 else ""
        # SSH forwards the browser's authority unchanged. HTTP omits the default port.
        authority = host if ":" in host else f"{host}:80"
        if not re.fullmatch(r"(127\.0\.0\.1|localhost)(:\d+)?", host) and authority not in self.server.allowed_hosts:
            self.send_response_only(403)
            self.end_headers()
            return
        page = self.server.pages.get(self.path)
        if page is None:
            self.send_response_only(404)
            self.end_headers()
            return
        mime, data = page
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; connect-src 'self'; "
                         "script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass


class Web:
    def __init__(self, lang, t, interval=1.0, *, port=0, allowed_hosts=(), json_only=False):
        self.t = t
        self.page = None if json_only else self.render_page(lang, interval)
        if not json_only:
            self.lang = lang
            self.interval_ms = round(interval * 1000)
            self.lite = Template(Path(__file__).with_name("lite.html").read_text(encoding="utf-8"))
        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.allowed_hosts = frozenset(allowed_hosts)
        self.url = f"http://127.0.0.1:{self.server.server_port}/"
        self.thread = Thread(target=self.server.serve_forever, daemon=True)

    @staticmethod
    def render_page(lang, interval):
        template = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
        messages = {}
        for code in ("en", "zh-CN"):
            labels = catalog(code)
            messages[code] = {key: labels[key] for key in WEB_MESSAGES}
        template = template.replace("@STATUS_ORDER@", json.dumps(STATUS_ORDER))
        template = template.replace("@MARKERS@", json.dumps(MARKERS))
        template = template.replace("@INTERVAL_MS@", str(round(interval * 1000)))
        return template.replace("@LANG@", lang).replace(
            "@MESSAGES@", json.dumps(messages, ensure_ascii=False)).encode()

    def render_lite(self, view):
        items = view["rows"]
        body = []
        for row in items:
            label = row["label"] + ("\n" + row["counts"] if row["counts"] else "")
            cells = (row["name"] + "\n" + row["short"], label, row["duration"], row["pane"])
            body.append("<tr>" + "".join(f"<td>{escape(cell)}</td>" for cell in cells) + "</tr>")
        return self.lite.substitute(
            self.t, lang=self.lang, interval=self.interval_ms, timestamp=escape(view["updated"]),
            count=len(items), pending=view["attention"], notices=escape("\n".join(view["notices"])),
            empty_text="" if items or view["notices"] else self.t["empty"], rows="".join(body),
        ).encode()

    def publish(self, snapshot, encoded, notices=()):
        status = ("application/json", encoded)
        pages = {"/sessions.json": status}
        if self.page is None:
            pages["/"] = status
        else:
            view = {"updated": snapshot.updated_at, "rows": list(rows(snapshot, self.t)),
                    "notice_keys": notices, "notices": [self.t.get(key, key) for key in notices],
                    "attention": sum(s.status in ATTENTION for s in snapshot.sessions)}
            pages["/"] = ("text/html", self.page)
            pages["/lite"] = ("text/html", self.render_lite(view))
            pages["/view.json"] = ("application/json", json.dumps(view, ensure_ascii=False).encode())
        self.server.pages = pages
        if not self.thread.is_alive():
            self.thread.start()

    def close(self):
        if self.thread.is_alive():
            self.server.shutdown()
            self.thread.join()
        self.server.server_close()
