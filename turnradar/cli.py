import argparse
import json
from pathlib import Path
import signal
import sys
from threading import Event

from .display import Terminal, catalog, help_text, render
from .hook import configuration, home
from .monitor import Collector, export
from .web import Web


class Options(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError


def parse(argv):
    parser = Options(add_help=False, allow_abbrev=False)
    parser.add_argument("-h", "--help", action="store_true")
    parser.add_argument("--lang", choices=("en", "zh-CN"), default="en")
    parser.add_argument("--json-file", type=Path)
    parser.add_argument("--web", action="store_true")
    parser.add_argument("--tui", action="store_true")
    parser.add_argument("--hook-config", action="store_true")
    args = parser.parse_args(argv)
    if not args.help and not (args.hook_config or args.json_file or args.tui or args.web):
        raise ValueError
    return args


def run(args, t, stop):
    def report(key, error=None):
        suffix = f" (errno {error.errno})" if error and error.errno else ""
        print(f"TurnRadar: {t[key]}{suffix}", file=sys.stderr, flush=True)

    if sys.platform != "darwin" and not (sys.platform == "linux" and Path("/proc/self").exists()):
        report("unsupported")
        return 1
    warned = set()

    def warn(key):
        if key not in warned:
            report(key)
            warned.add(key)

    collector = Collector(home(), warn)
    web = terminal = None
    try:
        if args.json_file:
            phase = "file_error"
            dest = args.json_file.resolve()
            for folder in ("session-state", "turnradar", "hooks"):
                if dest.is_relative_to((home() / folder).resolve()):
                    report(phase)
                    return 1
        if args.web:
            phase = "web_error"
            web = Web(args.lang, t)
        if args.tui:
            phase = "tui_error"
            terminal = Terminal()
        first = True
        while not stop.is_set():
            phase = "scan_error"
            snapshot = collector.collect()
            encoded = snapshot.encode()
            if args.json_file:
                phase = "file_error"
                export(args.json_file, encoded)
            if web:
                phase = "web_error"
                web.publish(snapshot, encoded)
                if first:
                    print(f"{t['url']}: {web.url}", flush=True)
            if terminal:
                phase = "tui_error"
                terminal.show(render(snapshot, t, web.url if web else None))
            first = False
            stop.wait(1)
    except (OSError, UnicodeError) as error:
        report(phase, error if isinstance(error, OSError) else None)
        return 1
    finally:
        collector.close()
        if web:
            web.close()
        if terminal:
            terminal.close()
    return 0


def main():
    argv = sys.argv[1:]
    try:
        args = parse(argv)
    except ValueError:
        zh = "--lang=zh-CN" in argv or any(argv[i:i + 2] == ["--lang", "zh-CN"]
                                          for i in range(len(argv)))
        t = catalog("zh-CN" if zh else "en")
        print(t["args"], t["usage"], sep="\n", file=sys.stderr)
        return 2
    t = catalog(args.lang)
    if args.help:
        print(help_text(t))
        return 0
    if args.hook_config:
        print(json.dumps(configuration(), indent=2))
        return 0
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    return run(args, t, stop)
