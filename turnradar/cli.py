import argparse
import json
from pathlib import Path
import signal
import sys
from threading import Event

from .dashboard import render as render_dashboard
from .demo import Demo
from .display import TUI_COLUMNS, TUI_SORTS, Terminal, catalog, clip, help_text, render, sorted_snapshot
from .fancy import render as render_fancy
from .hook import configuration, home
from .keyboard import quit_key, wait_for_refresh
from .monitor import Collector, export
from .web import Web


TUI_STYLES = {"plain": render, "dashboard": render_dashboard, "fancy": render_fancy}


class Options(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError


def interval_seconds(value):
    seconds = float(value)
    # Avoid busy polling and keep browser timers within signed 32-bit milliseconds.
    if not 0.01 <= seconds <= 2_147_483.647:
        raise ValueError
    return seconds


def parse(argv):
    parser = Options(add_help=False, allow_abbrev=False)
    parser.add_argument("-h", "--help", action="store_true")
    parser.add_argument("--lang", choices=("en", "zh-CN"), default="en")
    parser.add_argument("--interval", type=interval_seconds, default=1.0)
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--json-file", type=Path)
    parser.add_argument("--web", action="store_true")
    parser.add_argument("--tui", action="store_true")
    parser.add_argument("--tui-style", choices=TUI_STYLES)
    parser.add_argument("--tui-grid-columns", type=int)
    parser.add_argument("--tui-columns")
    parser.add_argument("--tui-color", choices=("on", "off"))
    parser.add_argument("--tui-sort", choices=TUI_SORTS)
    parser.add_argument("--hook-config", action="store_true")
    args = parser.parse_args(argv)
    if args.demo:
        if args.hook_config:
            raise ValueError
        if not (args.web or args.json_file):
            args.tui = True
    if not args.tui and (args.tui_style or args.tui_color or args.tui_sort):
        raise ValueError
    if args.tui_grid_columns is not None and (args.tui_style != "fancy" or args.tui_grid_columns < 1):
        raise ValueError
    if args.tui_columns is not None:
        fields = tuple(key.strip() for key in args.tui_columns.split(","))
        if not args.tui or len(set(fields)) != len(fields) or not set(fields).issubset(TUI_COLUMNS):
            raise ValueError
        args.tui_columns = fields
    if not args.help and not (args.hook_config or args.json_file or args.tui or args.web):
        raise ValueError
    return args


def export_path(path, root):
    # Atomic replacement writes the directory entry, not a final symlink's target.
    dest = path.parent.resolve() / path.name
    target = dest.resolve(strict=True) if dest.is_symlink() else dest
    root = root.resolve()
    reserved = ("session-state", "turnradar", "hooks", "instructions", "agents", "skills",
                "settings.json", "config.json", "providers.json", "mcp-config.json",
                "copilot-instructions.md", "session-store.db", "session-store.db-wal",
                "session-store.db-shm", "session-store.db-journal")
    for name in reserved:
        entry = root / name
        real = entry.resolve() if entry.is_symlink() else entry
        if dest.is_relative_to(entry) or dest.is_relative_to(real) or target.is_relative_to(real):
            raise PermissionError
    return dest


def run(args, t, stop, key_fd=None):
    if args.demo:
        t = t | {"hint": t["demo_hint"]}
    if args.tui_columns == ("cwd",) and not sys.stdout.isatty():
        print(t["cwd_tty"], file=sys.stderr)
        return 2

    def report(key, error=None):
        suffix = f" (errno {error.errno})" if error and error.errno else ""
        print(f"TurnRadar: {t[key]}{suffix}", file=sys.stderr, flush=True)

    if not args.demo and sys.platform != "darwin" and not (
            sys.platform == "linux" and Path("/proc/self").exists()):
        report("unsupported")
        return 1
    warned = set()
    notices = set()
    web = terminal = None

    def warn(key):
        notices.add(key)
        if key not in warned:
            report(key)
            if terminal and sys.stderr.isatty():
                # A diagnostic on the same screen may have moved or scrolled it.
                terminal.invalidate()
            warned.add(key)

    collector = Demo() if args.demo else Collector(home(), warn)
    failure = None
    try:
        if args.json_file:
            phase = "file_error"
            try:
                dest = export_path(args.json_file, home() if args.demo else collector.root)
            except RuntimeError:  # Path.resolve() reports symlink loops this way before Python 3.13.
                report(phase)
                return 1
        if args.web:
            phase = "web_error"
            web = Web(args.lang, t, args.interval)
        if args.tui:
            phase = "tui_error"
            terminal = Terminal()
            style = args.tui_style or "plain"
            render_tui = TUI_STYLES[style]
            dashboard = style != "plain"
            tui_text = t | {"exit": t["key_exit"]} if key_fd is not None else t
            color = terminal.tty and (args.tui_color == "on" if args.tui_color else dashboard)
            options = dict(show_cwd=terminal.tty, fields=args.tui_columns, color=color)
            if terminal.tty and args.tui_grid_columns is not None:
                options["grid_columns"] = args.tui_grid_columns
        first = True
        while not stop.is_set():
            phase = "scan_error"
            notices.clear()
            snapshot = collector.collect()
            messages = [t["demo_notice"]] if args.demo else [t[key] for key in sorted(notices)]
            encoded = snapshot.encode()
            if args.json_file:
                phase = "file_error"
                export(dest, encoded)
            if web:
                phase = "web_error"
                web.publish(snapshot, encoded, messages)
                if first:
                    print(f"{t['url']}: {web.url}", flush=True)
            if terminal:
                phase = "tui_error"
                view = sorted_snapshot(snapshot, args.tui_sort)
                # Retry layout once if the viewport changed while rendering.
                for _ in range(2):
                    columns, height = terminal.columns, terminal.height
                    tui_messages = messages if args.demo else []
                    if terminal.tty:
                        tui_messages = [clip(message, columns) for message in messages]
                    if dashboard and terminal.tty:
                        options["height"] = height - len(tui_messages)
                    frame = render_tui(view, tui_text, web.url if web else None, columns, **options)
                    if terminal.show("\n".join([*tui_messages, frame]), layout_size=(columns, height)):
                        break
            first = False
            wait_for_refresh(stop, args.interval, key_fd)
    except (OSError, UnicodeError) as error:
        failure = (phase, error if isinstance(error, OSError) else None)
    finally:
        if not args.demo:
            collector.close()
        if web:
            web.close()
        if terminal:
            terminal.close()
    if failure:
        # Report on the restored screen, not on the discarded alternate screen.
        report(*failure)
        return 1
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
        if any(arg.split("=", 1)[0] == "--interval" for arg in argv):
            print(t["interval_help"], file=sys.stderr)
        if "--demo" in argv:
            print(t["demo_help"], file=sys.stderr)
        if any(arg.split("=", 1)[0] == "--tui-columns" for arg in argv):
            print(t["columns_help"], file=sys.stderr)
        if any(arg.split("=", 1)[0] == "--tui-color" for arg in argv):
            print(t["color_help"], file=sys.stderr)
        if any(arg.split("=", 1)[0] == "--tui-sort" for arg in argv):
            print(t["sort_help"], file=sys.stderr)
        if any(arg.split("=", 1)[0] == "--tui-style" for arg in argv):
            print(t["style_help"], file=sys.stderr)
        if any(arg.split("=", 1)[0] == "--tui-grid-columns" for arg in argv):
            print(t["grid_help"], file=sys.stderr)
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
    with quit_key(args.tui) as key_fd:
        return run(args, t, stop, key_fd)
