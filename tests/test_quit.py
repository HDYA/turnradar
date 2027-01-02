import os
import pty
import select
import signal
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from unittest.mock import patch

from turnradar.keyboard import quit_key


class QuitTests(unittest.TestCase):
    def test_live_keys_redraw_without_waiting_or_exporting_again(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)

        def until(marker):
            output = b""
            deadline = time.monotonic() + 3
            while marker not in output:
                self.assertTrue(select.select([master], [], [], max(0, deadline - time.monotonic()))[0])
                output += os.read(master, 8192)

        with tempfile.TemporaryDirectory() as root:
            dest = os.path.join(root, "snapshot.json")
            launch = ("import fcntl, runpy, termios; fcntl.ioctl(0, termios.TIOCSCTTY, 0); "
                      "runpy.run_module('turnradar', run_name='__main__')")
            cmd = [sys.executable, "-B", "-c", launch, "--demo", "--tui", "--interval", "3600",
                   "--json-file", dest, "--tui-style", "fancy", "--tui-grid-columns", "2",
                   "--tui-background", "details"]
            with subprocess.Popen(cmd, stdin=slave, stdout=slave, start_new_session=True,
                                  env=dict(os.environ, COLUMNS="120", LINES="40")) as proc:
                try:
                    until(b"Agent #ace00002")
                    before = os.stat(dest)
                    for key, marker in [(b"m", b"Short ID"), (b"b", "Shell 1 · Agent 1".encode()),
                                        (b"b", b"Shell #ba5e0001"), (b"c", b"\033[33m"),
                                        (b"m", "╭─ TurnRadar".encode()), (b"m", "◈ TurnRadar".encode())]:
                        os.write(master, key)
                        until(marker)
                    self.assertTrue(os.path.samestat(before, os.stat(dest)))
                    os.write(master, b"q")
                    self.assertEqual(proc.wait(timeout=2), 0)
                finally:
                    if proc.poll() is None:
                        proc.kill()

    def test_q_exits_without_enter_and_restores_terminal(self):
        for style, lang in (("plain", "en"), ("dashboard", "zh-CN"), ("fancy", "en")):
            with self.subTest(style=style), tempfile.TemporaryDirectory() as root:
                master, slave = pty.openpty()
                self.addCleanup(os.close, master)
                self.addCleanup(os.close, slave)
                before = termios.tcgetattr(slave)
                env = dict(os.environ, COPILOT_HOME=root, COLUMNS="100", LINES="24")
                # Claim the slave as the child session's controlling terminal, as a shell does.
                launch = ("import fcntl, runpy, termios; fcntl.ioctl(0, termios.TIOCSCTTY, 0); "
                          "runpy.run_module('turnradar', run_name='__main__')")
                cmd = [sys.executable, "-B", "-c", launch, "--tui", "--tui-style", style,
                       "--lang", lang, "--interval", "3600"]
                with subprocess.Popen(cmd, stdin=slave, stdout=slave, env=env, start_new_session=True) as proc:
                    try:
                        output = b""
                        deadline = time.monotonic() + 3
                        while b"TurnRadar" not in output:
                            self.assertTrue(select.select([master], [], [], max(0, deadline - time.monotonic()))[0])
                            output += os.read(master, 4096)
                        os.write(master, b"x")
                        with self.assertRaises(subprocess.TimeoutExpired):
                            proc.wait(timeout=0.1)
                        os.write(master, b"q")
                        self.assertEqual(proc.wait(timeout=2), 0)
                        while select.select([master], [], [], 0)[0]:
                            output += os.read(master, 4096)
                        self.assertIn(b"q", output.split(b"\033[2J")[-1])
                        self.assertTrue(output.endswith(b"\033[?25h\033[?1049l"))
                        self.assertEqual(termios.tcgetattr(slave), before)
                    finally:
                        if proc.poll() is None:
                            proc.send_signal(signal.SIGINT)

    def test_detached_process_does_not_claim_an_inherited_terminal(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        before = termios.tcgetattr(slave)
        with os.fdopen(os.dup(slave), "r") as reader, os.fdopen(os.dup(slave), "w") as writer, \
                patch("sys.stdin", reader), patch("sys.stdout", writer), quit_key(True) as fd:
            self.assertIsNone(fd)
            self.assertEqual(termios.tcgetattr(slave), before)

    def test_redirecting_either_stream_leaves_input_untouched(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        before = termios.tcgetattr(slave)
        reader, writer = os.pipe()
        with os.fdopen(reader, "r") as pipe, os.fdopen(writer, "w") as sink, \
                os.fdopen(os.dup(slave), "r") as tty_in, os.fdopen(os.dup(slave), "w") as tty_out:
            sink.write("q\n")
            sink.flush()
            for stdin, stdout in ((pipe, tty_out), (tty_in, sink)):
                with patch("sys.stdin", stdin), patch("sys.stdout", stdout), quit_key(True) as fd:
                    self.assertIsNone(fd)
                    self.assertEqual(termios.tcgetattr(slave), before)
            sink.close()
            self.assertEqual(pipe.read(), "q\n")
