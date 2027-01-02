import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest


LAUNCHER = Path(__file__).resolve().parents[1] / "start.sh"


@unittest.skipUnless(os.name == "posix", "requires a POSIX shell")
class LauncherTests(unittest.TestCase):
    def test_output_selection_and_relative_path_from_another_directory(self):
        with tempfile.TemporaryDirectory() as cwd:
            dest = Path(cwd) / "demo sessions.json"
            for options, tui in [([], False), (["tui", "--tui-style", "fancy"], True)]:
                with self.subTest(options=options):
                    command = [LAUNCHER, *options, "--demo", f"--json-file={dest.name}"]
                    with subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE, text=True) as process:
                        try:
                            deadline = time.monotonic() + 5
                            while not dest.exists() and process.poll() is None and time.monotonic() < deadline:
                                time.sleep(0.02)
                        finally:
                            process.terminate()
                            out, err = process.communicate(timeout=5)
                    self.assertEqual(process.returncode, 0, err)
                    self.assertTrue(json.loads(dest.read_text(encoding="utf-8"))["sessions"])
                    self.assertEqual("Atlas UI" in out, tui)
                    dest.unlink()
