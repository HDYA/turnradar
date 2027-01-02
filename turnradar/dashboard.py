from collections import Counter

from .display import clip, paint, scan_label, table_lines, url_lines, width
from .monitor import ATTENTION


MARKERS = {"waiting_permission": "◆", "waiting_input": "?", "error": "!",
           "working": "▶", "waiting_background": "◷", "idle": "○", "unknown": "◌"}


def header(snapshot, t, columns, color, spare):
    counts = Counter(s.status for s in snapshot.sessions)
    attention = sum(counts[state] for state in ATTENTION)
    title = "╭─ TurnRadar"
    updated = f"  ·  {t['updated']} {snapshot.updated_at}"
    if width(title + updated) <= columns:
        title += updated
    elif columns >= 23:
        title += "  " + snapshot.updated_at[11:19]
    if width(title + "  ·  " + t["exit"]) <= columns:
        title += "  ·  " + t["exit"]
    totals = f"│ {attention} {t['attention']}"
    live = f"  /  {len(snapshot.sessions)} {t['sessions']}"
    if width(totals + live) <= columns:
        totals += live
    if spare is None or spare >= 3:
        yield clip(title + scan_label(t, columns - width(title)), columns)
    yield clip(totals, columns)

    if columns < 5 or (spare is not None and spare < 5):
        return
    legend = []
    line = []
    used = 2
    for state, marker in MARKERS.items():
        if not counts[state]:
            continue
        label = t["short_status"].get(state, (t[state],))[0]
        chip = clip(f"{marker} {counts[state]} {label}", columns - 2)
        if line and used + width(chip) > columns:
            legend.append("│ " + "  ".join(line))
            line = []
            used = 2
        line.append(paint(chip, state) if color else chip)
        used += width(chip) + 2
    if line:
        legend.append("│ " + "  ".join(line))
    # Reserve the title, totals, divider and column headings before expanding the legend.
    if spare is None or len(legend) + 4 <= spare:
        yield from legend
        yield "├" + "─" * (columns - 1)


def render(snapshot, t, url=None, columns=None, *, show_cwd=True, fields=None, color=False, height=None):
    size = columns or 80
    address = list(url_lines(url, columns)) if url else []
    room = None if height is None else height - len(address)
    extra = sum(len(s.jobs) for s in snapshot.sessions) if t.get("show_jobs") else 0
    spare = None if room is None else room - max(1, len(snapshot.sessions)) - extra
    lines = list(header(snapshot, t, size, color, spare)) if room is None or room > 1 else []
    lines.extend(address)
    if not snapshot.sessions:
        lines.append(clip(t["empty"], size))
    else:
        rail = "│ " if size >= 24 else ""
        gap = " " if size > 1 else ""
        indent = len(rail) + 1 + len(gap)
        available = None if columns is None else columns - indent
        table = table_lines(snapshot, t, available, show_cwd, fields, color)
        heading = next(table)
        if heading and (spare is None or spare >= 2):
            lines.append(rail + " " + gap + heading)
        for session, row in zip(snapshot.sessions, table, strict=True):
            marker = MARKERS[session.status]
            if color:
                marker = paint(marker, session.status)
            lines.append((rail + marker + gap + row).rstrip())
    lines.append("╰" + "─" * (size - 1))
    if any(s.status == "unknown" for s in snapshot.sessions):
        lines.append(clip(t["hint"], size))
    return "\n".join(lines)
