from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from threading import Thread

from .display import rows
from .monitor import ATTENTION


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if not re.fullmatch(r"(127\.0\.0\.1|localhost)(:\d+)?", self.headers.get("Host", "")):
            self.send_response_only(403)
            self.end_headers()
            return
        data = self.server.pages.get(self.path)
        if data is None:
            self.send_response_only(404)
            self.end_headers()
            return
        self.send_response(200)
        mime = "text/html" if self.path == "/" else "application/json"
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
    def __init__(self, lang, t, interval=1.0):
        self.t = t
        template = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
        messages = {k: v for k, v in t.items() if k not in ("cwd", "dir", "time", "short_status")}
        template = template.replace("@INTERVAL_MS@", str(round(interval * 1000)))
        self.page = template.replace("@LANG@", lang).replace(
            "@MESSAGES@", json.dumps(messages, ensure_ascii=False)).encode()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/"
        self.thread = Thread(target=self.server.serve_forever, daemon=True)

    def publish(self, snapshot, encoded, notices=()):
        view = {"updated": snapshot.updated_at, "rows": list(rows(snapshot, self.t)),
                "notices": notices,
                "attention": sum(s.status in ATTENTION for s in snapshot.sessions)}
        self.server.pages = {"/": self.page, "/sessions.json": encoded,
                             "/view.json": json.dumps(view, ensure_ascii=False).encode()}
        if not self.thread.is_alive():
            self.thread.start()

    def close(self):
        if self.thread.is_alive():
            self.server.shutdown()
            self.thread.join()
        self.server.server_close()
