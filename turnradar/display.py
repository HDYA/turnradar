from dataclasses import replace
from datetime import datetime
from itertools import zip_longest
import shutil
import signal
import sys
import threading
import unicodedata


TUI_COLUMNS = ("id", "status", "duration", "name", "cwd", "tmux")
# ANSI foreground and contrasting badge style. Palette entry 121 is mint (#87ffaf).
STATE_COLORS = {
    "working": ("32", "30;102"),
    "waiting_background": ("38;5;121", "30;48;5;121"),
    "idle": ("36", "30;106"),
    "waiting_permission": ("33", "30;103"),
    "waiting_input": ("35", "30;105"),
    "error": ("31", "30;101"),
    "unknown": ("90", "97;100"),
}
STATUS_ORDER = ("waiting_permission", "waiting_input", "error", "working",
                "waiting_background", "idle", "unknown")


def status_duration_key(session):
    # All rows share a refresh time, so the earliest state change is the longest wait.
    since = session.status_since
    return (STATUS_ORDER.index(session.status), not since,
            datetime.fromisoformat(since.replace("Z", "+00:00")) if since else None, session.id)


SORTS = {
    "status-duration": status_duration_key,
    "cwd": lambda s: (not s.cwd, s.cwd or "", s.id),
    "id": lambda s: s.id,
}


def sorted_snapshot(snapshot, mode):
    if mode is None:
        return snapshot
    return replace(snapshot, sessions=tuple(sorted(snapshot.sessions, key=SORTS[mode])))


EN = {
    "usage": ("Usage: turnradar [--demo] [--json-file PATH] [--tui [--tui-style MODE] [--tui-grid-columns N] "
              "[--tui-columns LIST] [--tui-color on|off] [--tui-background counts|details]] [--sort MODE | --tui-sort MODE] "
              "[(--web | --serve-json) [--web-port PORT] [--web-allow-host HOST]...] "
              "[--interval SECONDS] [--lang en|zh-CN]\n"
              "       turnradar [--copilot-home PATH]... [--discover-homes] (--list-homes | OUTPUTS)"),
    "intro": "Know when it's your turn. Monitor local Copilot CLI sessions (read-only).",
    "file_help": "Atomically update a private UTF-8 JSON file.",
    "demo_help": "Use fictional sessions only (defaults to --tui). Cannot combine with --hook-config.",
    "demo_notice": "DEMO · Fictional sessions only",
    "home_help": "Add a Copilot data directory alongside the default. Repeat for more directories.",
    "discover_help": "Also discover this user's native Linux Copilot homes on each refresh.",
    "list_help": "Print resolved scan directories and exit. Home options are for live sessions only.",
    "scan_label": "Scanning",
    "home_scan_unsupported": "Automatic home discovery requires Linux /proc. Use --copilot-home instead.",
    "home_scan_error": "Some Copilot homes could not be discovered. Use --copilot-home to add them.",
    "duplicate_session": "Duplicate live session ID in multiple homes. Showing the first copy only.",
    "demo_hint": "Sample states stay fixed while elapsed times advance.",
    "tui_help": "Refresh in place. Press q in an interactive terminal or Ctrl+C to quit.",
    "style_help": "With --tui, choose plain (default), dashboard (summary) or fancy (session cards).",
    "background_help": "Show background counts (default) or details. Press b to toggle in the TUI.",
    "job_details": "Show background task details",
    "shell": "Shell", "agent": "Agent",
    "grid_help": ("With --tui --tui-style fancy, fit up to N cards per row "
                  "and enlarge them when space allows (N >= 1)."),
    "columns_help": "With --tui, list columns once each, in display order: " + ",".join(TUI_COLUMNS),
    "color_help": "With --tui, color states on interactive terminals only (plain: off, dashboard/fancy: on).",
    "more": "+{} more sessions",
    "tui_sort_help": "Compatibility option for --tui only. Cannot combine with --sort.",
    "ascending": "Ascending",
    "descending": "Descending",
    "sort_help": ("Sort --tui and --web rows (default: attention first, then ID).\n"
                  "    status-duration  Group by status, attention first; longest in state first.\n"
                  "    cwd              Sort by full working directory, missing directories last.\n"
                  "    id               Sort by full session ID.\n"
                  "    Unknown durations sort last within each status. Full ID breaks ties."),
    "cwd_tty": "Working directories require an interactive terminal. Select another column too.",
    "web_help": "Serve an auto-updating page on loopback.",
    "serve_json_help": "Serve only the live JSON snapshot at / and /sessions.json on loopback.",
    "web_port_help": "With --web or --serve-json, set the 127.0.0.1 port (1–65535; default: automatic).",
    "web_host_help": "With --web or --serve-json, accept an extra Host (IPv4:PORT) for SSH forwarding. Repeatable.",
    "interval_help": "Refresh data and all outputs every 0.01–2147483.647 seconds (default: 1).",
    "lang_help": "Select the interface language (default: en).",
    "hook_help": "Print opt-in user hook configuration and exit.",
    "help_help": "Show this help and exit.",
    "args": "Invalid options. Select at least one output or use --help.",
    "unsupported": "Live discovery requires Linux /proc or macOS and the native Copilot CLI.",
    "metadata": "Unrecognized or inaccessible CLI metadata. Some names or sessions may be missing.",
    "handoff": "Cannot read the hook database. Unverified states are shown as unknown.",
    "storage": "Cannot access private hook storage. Check ownership and permissions.",
    "busy": "The hook database is busy. Retrying on the next refresh.",
    "scan_error": "Cannot read the Copilot session directory.",
    "file_error": "Cannot write the JSON export.",
    "web_error": "Cannot start the local web server.",
    "tui_error": "Cannot write to the terminal.",
    "url": "Local view",
    "json_url": "Local JSON",
    "hint": "Unknown: no reliable activity yet. Enable hooks for new turns.",
    "no_events": "No events yet",
    "no_activity": "No main turn activity yet",
    "events_unavailable": "Events unavailable",
    "turn_stopped": "Main turn ended",
    "background_ended": "Background work ended",
    "shells_gone": "Inferred: no shell running",
    "exit": "Ctrl+C to quit",
    "key_exit": "q quit · m mode · c color · b jobs",
    "name": "Session",
    "id": "Short ID",
    "status": "Status",
    "duration": "Time in state",
    "time": "Time",
    "cwd": "Working dir",
    "dir": "Dir",
    "pane": "Pane",
    "settings": "Settings",
    "enter_fullscreen": "Enter fullscreen",
    "exit_fullscreen": "Exit fullscreen",
    "fullscreen_unavailable": "Fullscreen unavailable",
    "layout": "View",
    "table": "Table",
    "tile": "Tile",
    "large_tile": "Large Tile",
    "per_row": "Max tiles per row",
    "refresh": "Refresh",
    "refresh_interval": "Refresh interval (s)",
    "refresh_hint": "Browser only. Leave blank to follow the server.",
    "automatic": "Auto",
    "columns": "Optional fields",
    "sort_by": "Sort by",
    "reset": "Restore defaults",
    "done": "Done",
    "unknown": "Unknown",
    "idle": "Idle",
    "working": "Working",
    "waiting_background": "Waiting for background",
    "waiting_input": "Waiting for input",
    "waiting_permission": "Waiting for permission",
    "short_status": {"waiting_input": ("Input", "Ask"), "waiting_permission": ("Permit", "Perm"),
                     "waiting_background": ("Background", "BG")},
    "error": "Error",
    "empty": "No live sessions",
    "live": "Live",
    "connecting": "Connecting…",
    "offline": "Offline",
    "disconnected": "Updates lost · retrying now. Last known data may be stale.",
    "updated": "Updated",
    "just_now": "Updated just now",
    "show_timestamp": "Show full timestamp",
    "show_age": "Show time since last update",
    "attention": "Need attention",
    "sessions": "Live sessions",
    "seconds": "s", "minutes": "m", "hours": "h", "days": "d",
}
ZH = {
    "usage": ("用法：turnradar [--demo] [--json-file PATH] [--tui [--tui-style MODE] [--tui-grid-columns N] "
              "[--tui-columns LIST] [--tui-color on|off] [--tui-background counts|details]] [--sort MODE | --tui-sort MODE] "
              "[(--web | --serve-json) [--web-port PORT] [--web-allow-host HOST]...] "
              "[--interval SECONDS] [--lang en|zh-CN]\n"
              "      turnradar [--copilot-home PATH]... [--discover-homes] (--list-homes | 输出选项)"),
    "intro": "轮到你时，一目了然。只读监测本机 Copilot CLI 会话。",
    "file_help": "原子更新仅当前用户可读写的 UTF-8 JSON 文件。",
    "demo_help": "仅使用虚构的演示会话（默认开启 --tui），不可与 --hook-config 同用。",
    "demo_notice": "演示模式 · 仅显示虚构会话",
    "home_help": "在默认目录之外追加 Copilot 数据目录，可多次指定。",
    "discover_help": "每轮额外发现当前用户的原生 Linux Copilot 进程使用的数据目录。",
    "list_help": "列出实际扫描目录并退出。目录选项仅用于真实会话。",
    "scan_label": "扫描目录",
    "home_scan_unsupported": "自动发现数据目录需要 Linux /proc，请改用 --copilot-home。",
    "home_scan_error": "部分 Copilot 数据目录无法自动发现，请用 --copilot-home 添加。",
    "duplicate_session": "多个目录中存在相同的在线会话 ID，仅显示第一个目录中的会话。",
    "demo_hint": "演示会话的状态固定，持续时间随刷新增加。",
    "tui_help": "在终端原地刷新。交互式终端按 q 或 Ctrl+C 退出。",
    "style_help": "配合 --tui，选择普通表格 plain（默认）、汇总仪表盘 dashboard 或会话卡片 fancy。",
    "background_help": "显示后台任务数量（默认 counts）或详情（details），终端按 b 切换。",
    "job_details": "显示后台任务详情",
    "shell": "进程", "agent": "代理",
    "grid_help": "配合 --tui --tui-style fancy，每行最多 N 张卡片，空间充足时自动放大（N 为正整数）。",
    "columns_help": "配合 --tui，按显示顺序选择列，不可重复：" + ",".join(TUI_COLUMNS),
    "color_help": "配合 --tui，仅在交互式终端为会话状态着色（plain 默认 off，dashboard 和 fancy 默认 on）。",
    "more": "另有 {} 个会话",
    "tui_sort_help": "兼容旧命令，仅对 --tui 生效。不可与 --sort 同用。",
    "ascending": "升序",
    "descending": "降序",
    "sort_help": ("为 --tui 和 --web 排序（默认需要关注的会话优先，再按 ID 排序）。\n"
                  "    status-duration  按状态分组，需要关注的状态优先，组内持续时间从长到短。\n"
                  "    cwd              按完整工作目录排序。\n"
                  "    id               按完整会话 ID 排序。\n"
                  "    持续时间未知的排在组末，目录缺失的排在最后。并列时按完整 ID 排序。"),
    "cwd_tty": "工作目录只在交互式终端显示。重定向时请至少选择一个其他列。",
    "web_help": "在本机回环地址提供自动刷新的网页。",
    "serve_json_help": "在本机回环地址的 / 和 /sessions.json 仅提供实时 JSON 快照。",
    "web_port_help": "配合 --web 或 --serve-json，指定 127.0.0.1 上的监听端口（1–65535，默认自动选择）。",
    "web_host_help": "配合 --web 或 --serve-json，额外允许 SSH 转发时的精确地址（IPv4:端口），可重复指定。",
    "interval_help": "数据采集及全部输出的刷新间隔，0.01–2147483.647 秒（默认 1 秒）。",
    "lang_help": "选择界面语言（默认 en）。",
    "hook_help": "输出可选的用户级钩子配置并退出。",
    "help_help": "显示帮助并退出。",
    "args": "参数无效。请至少选择一种输出方式，或使用 --help。",
    "unsupported": "实时发现需要 Linux /proc 或 macOS，以及原生 Copilot CLI。",
    "metadata": "无法识别或访问部分 CLI 元数据，可能缺少名称或会话。",
    "handoff": "无法读取钩子数据库，未经确认的状态显示为未知。",
    "storage": "无法访问私有钩子存储，请检查所有者和权限。",
    "busy": "钩子数据库繁忙，将在下次刷新时重试。",
    "scan_error": "无法读取 Copilot 会话目录。",
    "file_error": "无法写入 JSON 文件。",
    "web_error": "无法启动本地网页服务。",
    "tui_error": "无法写入终端。",
    "url": "本地网页",
    "json_url": "本地 JSON",
    "hint": "未知：尚无可靠的活动证据。启用钩子可观察新回合。",
    "no_events": "尚未收到事件",
    "no_activity": "尚无主回合活动",
    "events_unavailable": "无法读取事件",
    "turn_stopped": "主回合已结束",
    "background_ended": "后台任务已结束",
    "shells_gone": "推断：未发现运行中的 Shell",
    "exit": "按 Ctrl+C 退出",
    "key_exit": "q 退出 · m 模式 · c 颜色 · b 后台",
    "name": "会话", "id": "短 ID", "status": "状态", "duration": "持续时间",
    "time": "时长", "cwd": "工作目录", "dir": "目录", "pane": "窗格",
    "settings": "设置", "layout": "视图", "table": "表格", "tile": "卡片", "large_tile": "大卡片",
    "enter_fullscreen": "进入全屏", "exit_fullscreen": "退出全屏", "fullscreen_unavailable": "无法进入全屏",
    "per_row": "每行最多卡片数", "automatic": "自动", "columns": "可选字段",
    "refresh": "刷新", "refresh_interval": "刷新间隔（秒）", "refresh_hint": "仅影响浏览器，留空跟随服务端。",
    "sort_by": "排序", "reset": "恢复默认", "done": "完成",
    "unknown": "未知", "idle": "空闲", "working": "工作中",
    "waiting_background": "等待后台",
    "waiting_input": "等待回答", "waiting_permission": "等待授权", "error": "错误",
    "short_status": {"waiting_input": ("待回答", "回答"), "waiting_permission": ("待授权", "授权"),
                     "waiting_background": ("等后台", "后台")},
    "empty": "没有在线会话", "live": "实时更新", "connecting": "正在连接…",
    "offline": "连接中断",
    "disconnected": "更新中断，正在重试。上次数据可能已过期。",
    "updated": "更新于", "attention": "需要关注", "sessions": "在线会话",
    "just_now": "刚刚更新", "show_timestamp": "显示完整时间戳", "show_age": "显示距上次更新的时间",
    "seconds": "秒", "minutes": "分", "hours": "小时", "days": "天",
}


def catalog(lang):
    return EN | ZH if lang == "zh-CN" else EN.copy()


def help_text(t):
    options = [("--demo", "demo_help"), ("--json-file PATH", "file_help"), ("--tui", "tui_help"),
               ("--copilot-home PATH", "home_help"), ("--discover-homes", "discover_help"),
               ("--list-homes", "list_help"),
               ("--tui-style MODE", "style_help"),
               ("--tui-background MODE", "background_help"),
               ("--tui-grid-columns N", "grid_help"),
               ("--tui-columns LIST", "columns_help"), ("--tui-color on|off", "color_help"),
               ("--sort MODE", "sort_help"), ("--tui-sort MODE", "tui_sort_help"),
               ("--web", "web_help"), ("--serve-json", "serve_json_help"),
               ("--web-port PORT", "web_port_help"), ("--web-allow-host HOST", "web_host_help"),
               ("--interval SECONDS", "interval_help"),
               ("--lang en|zh-CN", "lang_help"), ("--hook-config", "hook_help"),
               ("-h, --help", "help_help")]
    return "\n".join([t["intro"], "", t["usage"], ""] +
                     [f"  {opt:22}{t[key]}" for opt, key in options])


def short_ids(sessions):
    ids = sorted(s.id for s in sessions)
    short = {}
    for i, sid in enumerate(ids):
        n = 8
        for other in ids[max(i - 1, 0):i] + ids[i + 1:i + 2]:
            while n < len(sid) and other.startswith(sid[:n]):
                n += 1
        short[sid] = sid[:n]
    return short


def duration_parts(start, end):
    if not start:
        return None
    delta = datetime.fromisoformat(end.replace("Z", "+00:00")) - datetime.fromisoformat(
        start.replace("Z", "+00:00"))
    seconds = max(0, int(delta.total_seconds()))
    for unit, size in (("days", 86400), ("hours", 3600), ("minutes", 60), ("seconds", 1)):
        if seconds >= size or size == 1:
            return seconds // size, unit


def job_counts(jobs, t, compact=False):
    if not jobs:
        return ""
    shells = sum(job.kind == "shell" for job in jobs)
    if compact:
        return f"S{shells} A{len(jobs) - shells}"
    return f"{t['shell']} {shells} · {t['agent']} {len(jobs) - shells}"


def job_lines(session, updated, t):
    for job in session.jobs:
        value, unit = duration_parts(job.since, updated)
        yield f"{t[job.kind]} #{job.short} · {value}{t[unit]}"


def rows(snapshot, t):
    ids = short_ids(snapshot.sessions)
    for s in snapshot.sessions:
        pane = s.tmux
        label = t[s.status]
        if s.evidence:
            label += " · " + t[s.evidence]
        elapsed = duration_parts(s.status_since, snapshot.updated_at)
        yield {
            "id": s.id, "short": ids[s.id], "name": s.name or "#" + ids[s.id],
            "status": s.status, "label": label,
            "status_since": s.status_since,
            "counts": job_counts(s.jobs, t),
            "jobs": [{"kind": job.kind, "short": job.short, "elapsed": duration_parts(job.since, snapshot.updated_at)}
                     for job in s.jobs],
            "evidence": s.evidence, "elapsed": elapsed,
            "duration": f"{elapsed[0]}{t[elapsed[1]]}" if elapsed else "—",
            "pane": f"{pane.session}:{pane.window} {pane.pane}" if pane else "—",
        }


def plain(value):
    return "".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") else c
                   for c in value)


def width(value):
    return sum(0 if unicodedata.combining(c) else
               2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in value)


def clip(value, limit, *, suffix=False):
    if limit <= 0:
        return ""
    if width(value) <= limit:
        return value
    used = 0
    for i, c in enumerate(reversed(value) if suffix else value):
        used += width(c)
        if used >= limit:
            if suffix:
                start = len(value) - i
                while start < len(value) and unicodedata.combining(value[start]):
                    start += 1
                return "…" + value[start:]
            return value[:i] + "…"
    return value


def table_widths(table, columns, t, *, automatic):
    sizes = {key: max(width(row[key]) for row in table) for key in table[0]}

    def overflow():
        return sum(sizes.values()) + 2 * (len(sizes) - 1) - columns

    def compact_waits(limit):
        for row in table[1:]:
            if width(row["status"]) > limit:
                for label in t["short_status"].get(row["state"], ()):
                    row["status"] = label
                    if width(label) <= limit:
                        break
        return max(width(row["status"]) for row in table)

    if columns is None or overflow() <= 0:
        return sizes

    if "status" in sizes:
        for row in table[1:]:
            row["status"] = t[row["state"]]
        sizes["status"] = max(width(row["status"]) for row in table)
        if overflow() <= 0:
            return sizes
    if automatic:
        del sizes["tmux"]
    if "duration" in sizes and overflow() > 0:
        table[0]["duration"] = t["time"]
        sizes["duration"] = max(width(row["duration"]) for row in table)
    if not automatic and "status" in sizes and overflow() > 0:
        sizes["status"] = compact_waits(min(columns, 6))
    if "tmux" in sizes and overflow() > 0:
        # At the minimum width show the pane ID alone, without an ellipsis.
        minimum = max(len(row["pane_id"]) for row in table[1:])
        sizes["tmux"] = max(width(t["pane"]), minimum, sizes["tmux"] - overflow())
        cwd_savings = max(0, sizes.get("cwd", 0) - width(t["dir"]))
        if len(sizes) > 1 and overflow() > cwd_savings:
            del sizes["tmux"]
        elif sizes["tmux"] == minimum:
            for row in table[1:]:
                row["tmux"] = row["pane_id"] or "—"
    if "cwd" in sizes and overflow() > 0:
        sizes["cwd"] -= overflow()
        if sizes["cwd"] < width(t["dir"]) and len(sizes) > 1:
            del sizes["cwd"]
        elif sizes["cwd"] < width(t["cwd"]):
            table[0]["cwd"] = t["dir"]

    # Avoid clipping both wait labels to the same prefix.
    name_width = sizes.get("name", 0)
    if "name" in sizes:
        sizes["name"] = min(name_width, 8)
    if "status" in sizes and overflow() > 0:
        limit = max(6, sizes["status"] - overflow())
        sizes["status"] = min(limit, compact_waits(limit))
    if "name" in sizes:
        sizes["name"] = min(name_width, 4)
    if "counts" in sizes and overflow() > 0:
        for row in table[1:]:
            row["counts"] = row["compact"]
        sizes["counts"] = max(width(row["counts"]) for row in table)
        if overflow() > 0:
            del sizes["counts"]
    for key in ("duration", "name", "status"):
        if len(sizes) > 1 and overflow() > 0:
            sizes.pop(key, None)
    if "name" in sizes:
        sizes["name"] = min(name_width, sizes["name"] - overflow())
    return {key: min(size, columns) for key, size in sizes.items()}


def paint(text, state):
    return f"\033[{STATE_COLORS[state][0]}m{text}\033[0m"


def scan_label(t, available):
    if "scan_paths" not in t:
        return ""
    label = f"  ·  {t['scan_label']}: {t['scan_paths']}"
    if available is None or width(label) <= available:
        return label
    hint = f"  ·  {t['scan_label']}: --list-homes"
    return hint if width(hint) <= available else ""


def url_lines(url, columns):
    # The loopback URL is ASCII. Wrap rather than elide the port.
    chunk = columns or len(url)
    return (url[i:i + chunk] for i in range(0, len(url), chunk))


def table_lines(snapshot, t, columns, show_cwd, fields, color):
    headings = {key: t["pane" if key == "tmux" else key] for key in fields or TUI_COLUMNS
                if key != "cwd" or show_cwd}
    if not t.get("show_jobs") and any(s.jobs for s in snapshot.sessions):
        headings["counts"] = ""
    table = [headings]
    for session, row in zip(snapshot.sessions, rows(snapshot, t)):
        table.append({"id": row["short"], "state": row["status"], "status": row["label"],
                      "duration": row["duration"],
                      "counts": row["counts"], "compact": job_counts(session.jobs, t, compact=True),
                      "name": plain(row["name"]), "tmux": plain(row["pane"]),
                      "pane_id": plain(session.tmux.pane) if session.tmux else "",
                      "cwd": plain(session.cwd or "—") if show_cwd else ""})
    widths = table_widths(table, columns, t, automatic=fields is None)
    for index, row in enumerate(table):
        cells = []
        color_key = "status" if "status" in widths else next(
            (key for key in widths if row[key].strip()), None)
        for key, size in widths.items():
            cell = clip(row[key], size, suffix=key in ("cwd", "tmux") and row is not headings)
            if key == next(reversed(widths)):
                cell = cell.rstrip()
            padding = size - width(cell)
            if color and cell and row is not headings and key == color_key:
                cell = paint(cell, row["state"])
            cells.append(cell + " " * padding)
        line = "  ".join(cells).rstrip()
        if index and t.get("show_jobs"):
            details = ["  " + job for job in job_lines(snapshot.sessions[index - 1], snapshot.updated_at, t)]
            if columns is not None:
                details = [clip(job, columns) for job in details]
            line = "\n".join([line, *details])
        yield line


def render(snapshot, t, url=None, columns=None, *, show_cwd=True, fields=None, color=False):
    def fit(line):
        return clip(line, columns) if columns is not None else line

    title = f"TurnRadar  ·  {t['updated']} {snapshot.updated_at}  ·  {t['exit']}"
    lines = [fit(title + scan_label(t, columns - width(title) if columns else None))]
    if url:
        lines.extend(url_lines(url, columns))
    if not snapshot.sessions:
        lines.append(fit(t["empty"]))
    else:
        lines.extend(table_lines(snapshot, t, columns, show_cwd, fields, color))
        if any(s.status == "unknown" for s in snapshot.sessions):
            lines.append(fit(t["hint"]))
    return "\n".join(lines)


class Terminal:
    def __init__(self):
        self.tty = sys.stdout.isatty()
        self._size = None
        self._lines = []
        self._winch = None
        if self.tty:
            print("\033[?1049h\033[?25l", end="", flush=True)
            # A pane may shrink and grow back to the same size between refreshes.
            if hasattr(signal, "SIGWINCH") and threading.current_thread() is threading.main_thread():
                self._winch = signal.signal(signal.SIGWINCH, lambda *_: self.invalidate())

    @property
    def columns(self):
        return shutil.get_terminal_size().columns if self.tty else None

    @property
    def height(self):
        return shutil.get_terminal_size().lines if self.tty else None

    def invalidate(self):
        self._size = None

    def show(self, content, *, layout_size=None):
        if not self.tty:
            print(content, flush=True)
            return True

        size = shutil.get_terminal_size()
        if layout_size is not None and size != layout_size:
            self.invalidate()
            return False
        lines = content.splitlines()[:size.lines]
        if self._size != size:
            self._size = size
            output = "\033[H\033[2J" + "\n".join(lines)
        else:
            # Address physical rows, not character offsets: ANSI and wide glyphs
            # are already included in each self-contained rendered line.
            pairs = zip_longest(self._lines, lines, fillvalue="")
            output = "".join(f"\033[{row};1H\033[2K{new}"
                             for row, (old, new) in enumerate(pairs, 1) if old != new)
        if output:
            print(output, end="", flush=True)
        self._lines = lines
        return True

    def close(self):
        if self._winch is not None:
            signal.signal(signal.SIGWINCH, self._winch)
            self._winch = None
        if self.tty:
            print("\033[?25h\033[?1049l", end="", flush=True)
