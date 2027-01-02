import argparse
from ipaddress import IPv4Address
import json
from pathlib import Path
import signal
import sys
from threading import Event

from .dashboard import render as render_dashboard
from .demo import Demo
from .discovery import discover_homes
from .display import SORTS, TUI_COLUMNS, Terminal, catalog, clip, help_text, plain, render, sorted_snapshot
from .fancy import render as render_fancy
from .hook import configuration, home
from .keyboard import quit_key, wait_for_refresh
from .monitor import Collector, collect_snapshots, export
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


def web_port(value):
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 65535:
        raise ValueError
    return int(value)


def web_host(value):
    address, _, port = value.partition(":")
    ip = IPv4Address(address)
    if ip.is_unspecified:
        raise ValueError
    return f"{ip}:{web_port(port)}"


def parse(argv):
    parser = Options(add_help=False, allow_abbrev=False)
    parser.add_argument("-h", "--help", action="store_true")
    parser.add_argument("--lang", choices=("en", "zh-CN"), default="en")
    parser.add_argument("--interval", type=interval_seconds, default=1.0)
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--copilot-home", action="append", default=[])
    parser.add_argument("--discover-homes", action="store_true")
    parser.add_argument("--list-homes", action="store_true")
    parser.add_argument("--json-file", type=Path)
    server = parser.add_mutually_exclusive_group()
    server.add_argument("--web", action="store_true")
    server.add_argument("--serve-json", action="store_true")
    parser.add_argument("--web-port", type=web_port)
    parser.add_argument("--web-allow-host", action="append", type=web_host, default=[])
    parser.add_argument("--tui", action="store_true")
    parser.add_argument("--tui-style", choices=TUI_STYLES)
    parser.add_argument("--tui-background", choices=("counts", "details"))
    parser.add_argument("--tui-grid-columns", type=int)
    parser.add_argument("--tui-columns")
    parser.add_argument("--tui-color", choices=("on", "off"))
    order = parser.add_mutually_exclusive_group()
    order.add_argument("--sort", choices=SORTS)
    order.add_argument("--tui-sort", choices=SORTS)
    parser.add_argument("--hook-config", action="store_true")
    args = parser.parse_args(argv)
    serving = args.web or args.serve_json
    home_options = args.copilot_home or args.discover_homes or args.list_homes
    if "" in args.copilot_home or (home_options and (args.demo or args.hook_config)):
        raise ValueError
    if args.list_homes and (args.tui or serving or args.json_file):
        raise ValueError
    if args.serve_json and args.hook_config:
        raise ValueError
    if (args.web_port or args.web_allow_host) and (not serving or args.hook_config):
        raise ValueError
    if args.demo:
        if args.hook_config:
            raise ValueError
        if not (serving or args.json_file):
            args.tui = True
    if args.sort and (not (args.tui or args.web) or args.hook_config):
        raise ValueError
    if not args.tui and (args.tui_style or args.tui_color or args.tui_sort or args.tui_background):
        raise ValueError
    if args.tui_grid_columns is not None and (args.tui_style != "fancy" or args.tui_grid_columns < 1):
        raise ValueError
    if args.tui_columns is not None:
        fields = tuple(key.strip() for key in args.tui_columns.split(","))
        if not args.tui or len(set(fields)) != len(fields) or not set(fields).issubset(TUI_COLUMNS):
            raise ValueError
        args.tui_columns = fields
    if not args.help and not (args.hook_config or args.json_file or args.tui or serving or args.list_homes):
        raise ValueError
    return args


def export_path(path, roots):
    # Atomic replacement writes the directory entry, not a final symlink's target.
    dest = path.parent.resolve() / path.name
    target = dest.resolve(strict=True) if dest.is_symlink() else dest
    reserved = ("session-state", "turnradar", "hooks", "instructions", "agents", "skills",
                "settings.json", "config.json", "providers.json", "mcp-config.json",
                "copilot-instructions.md", "session-store.db", "session-store.db-wal",
                "session-store.db-shm", "session-store.db-journal")
    for root in roots:
        if dest == root or target == root:
            raise PermissionError
        for name in reserved:
            entry = root / name
            real = entry.resolve() if entry.is_symlink() else entry
            if dest.is_relative_to(entry) or dest.is_relative_to(real) or target.is_relative_to(real):
                raise PermissionError
    return dest


def scan_roots(configured, auto, warn):
    extra = discover_homes(warn) if auto else ()
    roots = {}
    for path in (*configured, *extra):
        try:
            roots[path.resolve()] = None
        except (OSError, RuntimeError):  # Symlink loops raise RuntimeError before Python 3.13.
            warn("scan_error")
    if configured and not roots:
        raise OSError
    return tuple(roots)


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
    if args.discover_homes and sys.platform != "linux":
        report("home_scan_unsupported")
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

    demo = Demo() if args.demo else None
    collectors = {}
    failure = None
    try:
        phase = "scan_error"
        configured = () if demo else (home(), *(Path(p).expanduser() for p in args.copilot_home))
        if args.list_homes:
            for path in scan_roots(configured, args.discover_homes, warn):
                print(plain(str(path)))
            return 0
        if args.web or args.serve_json:
            phase = "web_error"
            web = Web(args.lang, t, args.interval, port=args.web_port or 0,
                      allowed_hosts=args.web_allow_host, json_only=args.serve_json)
        if args.tui:
            phase = "tui_error"
            terminal = Terminal()
            style = args.tui_style or "plain"
            styles = tuple(TUI_STYLES)
            color = args.tui_color
            show_jobs = args.tui_background == "details"
            tui_text = t | {"exit": t["key_exit"]} if key_fd is not None else t

            def colored():
                return color == "on" if color else style != "plain"

            def redraw():
                options = dict(show_cwd=terminal.tty, fields=args.tui_columns,
                               color=terminal.tty and colored())
                if terminal.tty and style == "fancy":
                    options["grid_columns"] = args.tui_grid_columns
                for _ in range(2):
                    columns, height = terminal.columns, terminal.height
                    messages = [t[key] for key in notice_keys] if terminal.tty or args.demo else []
                    if terminal.tty:
                        messages = [clip(message, columns) for message in messages]
                        if style != "plain":
                            options["height"] = height - len(messages)
                    frame = TUI_STYLES[style](view, labels | {"show_jobs": show_jobs},
                                              web.url if web else None, columns, **options)
                    if terminal.show("\n".join([*messages, frame]), layout_size=(columns, height)):
                        break

            def on_keys(keys):
                nonlocal style, color, show_jobs
                for key in keys:
                    if key == ord("m"):
                        style = styles[(styles.index(style) + 1) % len(styles)]
                    elif key == ord("c"):
                        color = "off" if colored() else "on"
                    elif key == ord("b"):
                        show_jobs = not show_jobs
                if any(key in b"mcb" for key in keys):
                    redraw()
        first = True
        while not stop.is_set():
            phase = "scan_error"
            notices.clear()
            roots = scan_roots(configured, args.discover_homes, warn)
            if args.json_file:
                phase = "file_error"
                dest = export_path(args.json_file, (home().resolve(),) if demo else roots)
            phase = "scan_error"
            for root in collectors.keys() - set(roots):
                collectors.pop(root).close()
            collectors = {root: collectors.get(root) or Collector(root, warn) for root in roots}
            snapshot = demo.collect() if demo else collect_snapshots(collectors, warn)
            notice_keys = ["demo_notice"] if args.demo else sorted(notices)
            encoded = snapshot.encode()
            if args.json_file:
                phase = "file_error"
                export(dest, encoded)
            view = sorted_snapshot(snapshot, args.sort)
            if web:
                phase = "web_error"
                web.publish(view, encoded, notice_keys)
                if first:
                    label = t["json_url"] if args.serve_json else t["url"]
                    print(f"{label}: {web.url}", flush=True)
            if terminal:
                phase = "tui_error"
                if args.tui_sort:
                    view = sorted_snapshot(snapshot, args.tui_sort)
                labels = tui_text
                if terminal.tty and roots and (not args.tui_columns or "cwd" in args.tui_columns):
                    labels = tui_text | {"scan_paths": " · ".join(plain(str(root)) for root in roots)}
                redraw()
            first = False
            wait_for_refresh(stop, args.interval, key_fd, on_keys if terminal else None)
    except (OSError, UnicodeError, RuntimeError) as error:
        failure = (phase, error if isinstance(error, OSError) else None)
    finally:
        for collector in collectors.values():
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
        if any(arg.split("=", 1)[0] in ("--web-port", "--web-allow-host") for arg in argv):
            print(t["web_port_help"], t["web_host_help"], sep="\n", file=sys.stderr)
        if "--demo" in argv:
            print(t["demo_help"], file=sys.stderr)
        if any(arg.split("=", 1)[0] == "--tui-columns" for arg in argv):
            print(t["columns_help"], file=sys.stderr)
        if any(arg.split("=", 1)[0] == "--tui-color" for arg in argv):
            print(t["color_help"], file=sys.stderr)
        if any(arg.split("=", 1)[0] in ("--sort", "--tui-sort") for arg in argv):
            print(t["sort_help"], file=sys.stderr)
            print(t["tui_sort_help"], file=sys.stderr)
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
