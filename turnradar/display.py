from datetime import datetime
import shutil
import sys
import unicodedata


EN = {
    "usage": "Usage: turnradar [--json-file PATH] [--tui] [--web] [--lang en|zh-CN]",
    "intro": "Know when it's your turn. Monitor local Copilot CLI sessions (read-only).",
    "file_help": "Atomically update a private UTF-8 JSON file.",
    "tui_help": "Refresh the terminal in place. Ctrl+C stops only TurnRadar.",
    "web_help": "Serve an auto-updating page on loopback.",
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
    "hint": "Unknown: no reliable activity yet. Enable hooks for new turns.",
    "exit": "Ctrl+C to quit",
    "name": "Session",
    "id": "Short ID",
    "status": "Status",
    "duration": "Time in state",
    "pane": "Pane",
    "unknown": "Unknown",
    "idle": "Idle",
    "working": "Working",
    "waiting_input": "Waiting for input",
    "waiting_permission": "Waiting for permission",
    "error": "Error",
    "empty": "No live sessions",
    "live": "Live",
    "connecting": "Connecting…",
    "disconnected": "Updates lost · retrying now. Last known data may be stale.",
    "updated": "Updated",
    "attention": "Need attention",
    "sessions": "Live sessions",
    "seconds": "s", "minutes": "m", "hours": "h", "days": "d",
}
ZH = {
    "usage": "用法：turnradar [--json-file PATH] [--tui] [--web] [--lang en|zh-CN]",
    "intro": "轮到你时，一目了然。只读监测本机 Copilot CLI 会话。",
    "file_help": "原子更新仅当前用户可读写的 UTF-8 JSON 文件。",
    "tui_help": "在终端原地刷新。Ctrl+C 只退出 TurnRadar。",
    "web_help": "在本机回环地址提供自动刷新的网页。",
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
    "hint": "未知：尚无可靠的活动证据。启用钩子可观察新回合。",
    "exit": "按 Ctrl+C 退出",
    "name": "会话", "id": "短 ID", "status": "状态", "duration": "持续时间", "pane": "窗格",
    "unknown": "未知", "idle": "空闲", "working": "工作中",
    "waiting_input": "等待回答", "waiting_permission": "等待授权", "error": "错误",
    "empty": "没有在线会话", "live": "实时更新", "connecting": "正在连接…",
    "disconnected": "更新中断，正在重试。上次数据可能已过期。",
    "updated": "更新于", "attention": "需要关注", "sessions": "在线会话",
    "seconds": "秒", "minutes": "分", "hours": "小时", "days": "天",
}


def catalog(lang):
    return EN | ZH if lang == "zh-CN" else EN.copy()


def help_text(t):
    options = [("--json-file PATH", "file_help"), ("--tui", "tui_help"), ("--web", "web_help"),
               ("--lang en|zh-CN", "lang_help"), ("--hook-config", "hook_help"),
               ("-h, --help", "help_help")]
    return "\n".join([t["intro"], "", t["usage"], ""] +
                     [f"  {opt:20}{t[key]}" for opt, key in options])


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


def duration(start, end, t):
    if not start:
        return "—"
    delta = datetime.fromisoformat(end.replace("Z", "+00:00")) - datetime.fromisoformat(
        start.replace("Z", "+00:00"))
    seconds = max(0, int(delta.total_seconds()))
    for unit, size in (("days", 86400), ("hours", 3600), ("minutes", 60), ("seconds", 1)):
        if seconds >= size or size == 1:
            return f"{seconds // size}{t[unit]}"


def rows(snapshot, t):
    ids = short_ids(snapshot.sessions)
    for s in snapshot.sessions:
        pane = s.tmux
        yield {
            "id": s.id, "short": ids[s.id], "name": s.name or "#" + ids[s.id],
            "status": s.status, "label": t[s.status],
            "duration": duration(s.status_since, snapshot.updated_at, t),
            "pane": f"{pane.session}:{pane.window} {pane.pane}" if pane else "—",
        }


def plain(value):
    return "".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") else c
                   for c in value)


def width(value):
    return sum(0 if unicodedata.combining(c) else
               2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in value)


def clip(value, limit):
    if width(value) <= limit:
        return value
    used = 0
    for i, c in enumerate(value):
        used += width(c)
        if used >= limit:
            return value[:i] + "…"
    return value


def render(snapshot, t, url=None, columns=None):
    lines = [f"TurnRadar  ·  {t['updated']} {snapshot.updated_at}  ·  {t['exit']}"]
    if url:
        lines.append(url)
    table = [(t["id"], t["status"], t["duration"], t["name"], t["pane"])]
    for row in rows(snapshot, t):
        table.append((row["short"], row["label"], row["duration"],
                      plain(row["name"]), plain(row["pane"])))
    if not snapshot.sessions:
        lines.append(t["empty"])
    else:
        widths = [max(map(width, column)) for column in zip(*table)]
        if columns:
            # Keep identity, status and duration intact; drop the optional pane before the name.
            available = columns - sum(widths[:3]) - 6
            if available < widths[4] + 2 + min(12, widths[3]):
                widths.pop()
            else:
                available -= widths[4] + 2
            widths[3] = min(widths[3], max(1, available))
        for row in table:
            cells = [clip(c, size) for c, size in zip(row, widths)]
            lines.append("  ".join(c + " " * (size - width(c))
                                   for size, c in zip(widths, cells)).rstrip())
        if any(s.status == "unknown" for s in snapshot.sessions):
            lines.append(t["hint"])
    return "\n".join(lines)


class Terminal:
    def __init__(self):
        self.tty = sys.stdout.isatty()
        if self.tty:
            print("\033[?1049h\033[?25l", end="", flush=True)

    @property
    def columns(self):
        return shutil.get_terminal_size().columns if self.tty else None

    def show(self, content):
        if self.tty:
            height = shutil.get_terminal_size().lines
            content = "\n".join(content.splitlines()[:height])
            print("\033[H\033[2J" + content, end="", flush=True)
        else:
            print(content, flush=True)

    def close(self):
        if self.tty:
            print("\033[?25h\033[?1049l", end="", flush=True)
