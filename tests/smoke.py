"""Opt-in Linux smoke check: real Copilot CLI, temporary home, no remote model."""

from contextlib import ExitStack
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pty
import select
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import uuid


class Reply(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.release.wait(20)
        delta, reason = {"role": "assistant", "content": "done"}, "stop"
        if self.server.tool:
            name, args = self.server.tool
            self.server.tool = None
            tool = {"name": name, "arguments": json.dumps(args)}
            delta = {"role": "assistant", "tool_calls": [
                {"index": 0, "id": "call_synthetic", "type": "function", "function": tool}]}
            reason = "tool_calls"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk, finish in [(delta, None), ({}, reason)]:
            data = {"id": "local", "object": "chat.completion.chunk", "model": "local",
                    "choices": [{"index": 0, "delta": chunk, "finish_reason": finish}]}
            self.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


def rpc(proc, index, method, params):
    request = {"jsonrpc": "2.0", "id": index, "method": method, "params": params}
    proc.stdin.write(json.dumps(request).encode() + b"\n")
    proc.stdin.flush()
    while select.select([proc.stdout], [], [], 12)[0]:
        message = json.loads(proc.stdout.readline())
        if message.get("id") == index:
            return message["result"]
    raise TimeoutError(method)


def wait_for(path, check, step):
    until = time.monotonic() + 15
    rows = {}
    while time.monotonic() < until:
        if path.exists():
            rows = {s["id"]: s for s in json.loads(path.read_bytes())["sessions"]}
            if check(rows):
                print("PASS:", step, flush=True)
                return
        time.sleep(0.1)
    raise AssertionError((step, [s["status"] for s in rows.values()]))


def drain(fd):
    try:
        while os.read(fd, 16384):
            pass
    except OSError:
        pass


def finish(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    if proc.stdin:
        proc.stdin.close()
    if proc.stdout:
        proc.stdout.close()


def smoke():
    monitor = [sys.executable, "-m", "turnradar"]
    with ExitStack() as stack:
        folder = stack.enter_context(tempfile.TemporaryDirectory(prefix="turnradar-smoke-"))
        root = Path(folder)
        server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Reply))
        server.release = threading.Event()
        server.tool = None
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        stack.callback(server.release.set)
        env = dict(PATH=os.environ["PATH"], HOME=folder, COPILOT_HOME=folder, LANG="C.UTF-8",
                   TERM="xterm-256color", COPILOT_AUTO_UPDATE="false", COPILOT_OFFLINE="true",
                   COPILOT_PROVIDER_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1",
                   COPILOT_MODEL="local", COPILOT_PROVIDER_WIRE_API="completions")
        subprocess.run(["copilot", "--version"], env=env, cwd=folder, check=True)
        (root / "hooks").mkdir()
        (root / "hooks/turnradar.json").write_bytes(
            subprocess.check_output([*monitor, "--hook-config"]))
        (root / "config.json").write_text(json.dumps({"trustedFolders": [folder]}))
        cli = ["copilot", "--disable-builtin-mcps", "--disable-client-telemetry", "--sync-session=off"]

        def spawn(argv, **kwargs):
            proc = subprocess.Popen(argv, env=env, **kwargs)
            stack.callback(finish, proc)
            return proc

        acp = spawn([*cli, "--acp"], cwd=folder, stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        rpc(acp, 1, "initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        ids = {rpc(acp, i, "session/new", {"cwd": folder, "mcpServers": []})["sessionId"]
               for i in (2, 3)}
        assert len(ids) == 2
        out = root / "snapshot.json"
        watcher = spawn([*monitor, "--json-file", str(out)])
        wait_for(out, lambda rows: rows.keys() == ids and all(
            r["status"] == "unknown" for r in rows.values()), "two existing sessions in one PID")

        def start_interactive(*options):
            master, slave = pty.openpty()
            stack.callback(os.close, master)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 150, 0, 0))
            sid = str(uuid.uuid4())
            proc = spawn([*cli, *options, "--session-id", sid, "--name", "测试: Radar", "-i", "Reply done."],
                         cwd=folder, stdin=slave, stdout=slave, stderr=slave)
            os.close(slave)
            threading.Thread(target=drain, args=(master,), daemon=True).start()
            return sid, proc, master

        sid, interactive, master = start_interactive()
        wait_for(out, lambda rows: rows.keys() == ids | {sid} and rows[sid]["name"] == "测试: Radar"
                 and rows[sid]["status"] == "working", "independent named CLI and prompt hook")
        server.release.set()
        wait_for(out, lambda rows: rows[sid]["status"] == "idle", "main agentStop")
        os.write(master, b"/rename Radar-Renamed\r")
        wait_for(out, lambda rows: rows[sid]["name"] == "Radar-Renamed", "live /rename")
        finish(watcher)
        assert interactive.poll() is None and acp.poll() is None
        second = root / "restart.json"
        spawn([*monitor, "--json-file", str(second)])
        wait_for(second, lambda rows: rows.keys() == ids | {sid} and rows[sid]["status"] == "idle",
                 "monitor restart preserves state and leaves CLI running")
        interactive.kill()
        interactive.wait()
        wait_for(second, lambda rows: rows.keys() == ids, "crash with stale lock")
        acp.stdin.close()
        acp.wait(timeout=10)
        wait_for(second, lambda rows: not rows, "empty after final process exit")

        server.tool = ("bash", {"command": "sleep 5", "mode": "async",
                                "description": "Wait on a synthetic background job"})
        shell, waiting, _ = start_interactive("--allow-tool", "shell(sleep)")
        wait_for(second, lambda rows: shell in rows and rows[shell]["status"] == "waiting_background",
                 "main stop with attached shell still running")
        wait_for(second, lambda rows: shell in rows and rows[shell]["status"] == "idle",
                 "background shell and follow-up turn finished")
        finish(waiting)

        server.tool = ("ask_user", {"message": "Choose a color", "requestedSchema": {"properties": {
            "color": {"type": "string", "enum": ["red", "blue"]}}}})
        question, asking, _ = start_interactive()
        wait_for(second, lambda rows: question in rows and rows[question]["status"] == "waiting_input",
                 "elicitation dialog")
        server.tool = ("bash", {"command": """python3 -c 'print("turnradar-smoke")'""",
                                "description": "Print a local synthetic label"})
        permission, requesting, _ = start_interactive()
        wait_for(second, lambda rows: permission in rows and
                 rows[permission]["status"] == "waiting_permission" and
                 rows[question]["status"] == "waiting_input", "simultaneous permission and question")
        finish(asking)
        finish(requesting)
        wait_for(second, lambda rows: not rows, "dialog processes removed without answering")


if __name__ == "__main__":
    smoke()
