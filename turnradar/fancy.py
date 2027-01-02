from collections import Counter

from .dashboard import MARKERS
from .display import STATE_COLORS, clip, job_counts, job_lines, paint, plain, rows, scan_label, url_lines, width
from .lettering import lettering
from .monitor import ATTENTION


ICONS = {
    "waiting_permission": ("  #  ", " ### ", "#####", " ### ", "  #  "),
    "waiting_input": (" ### ", "#   #", "  ## ", "     ", "  #  "),
    "error": ("  #  ", "  #  ", "  #  ", "     ", "  #  "),
    "working": ("#    ", "###  ", "#####", "###  ", "#    "),
    "waiting_background": (" ### ", "# # #", "# ###", "#   #", " ### "),
    "idle": (" ### ", "#   #", "#   #", "#   #", " ### "),
    "unknown": ("  #  ", "#   #", "     ", "#   #", "  #  "),
}


def style(text, code, color):
    return f"\033[{code}m{text}\033[0m" if color and text else text


def badge(text, state, color):
    return style(text, STATE_COLORS[state][1], color)


def state_label(row, t, limit):
    state = row["status"]
    labels = (row["label"], t[state], *t["short_status"].get(state, ()))
    for label in labels:
        if width(label) <= limit:
            return label
    return clip(labels[-1], limit)


def summary(values, fields, limit):
    if not fields:
        return " " * limit
    key = next((k for k in fields if k in ("name", "id")), fields[0])
    if "id" in fields and "name" in fields and limit >= len(values["id"]) + 6:
        short = values["id"]
        name = clip(values["name"], limit - len(short) - 2)
        gap = " " * (limit - len(short) - width(name))
        return short + gap + name if key == "id" else name + gap + short
    text = clip(values[key], limit, suffix=key in ("cwd", "tmux"))
    return text + " " * (limit - width(text))


def banner(text, state, inner, height, color, *, suffix):
    # A half block is roughly square. Sample both axes around the icon's center.
    side = max(5, 2 * height - 1)
    axis = [(2 * i + 1) * 5 // (2 * side) for i in range(side)]
    vertical = axis if height >= 3 else (0, 2, 3, 4)
    icon = [ICONS[state][i] for i in vertical] + ["     "]
    art = lettering(text, inner - side - 6, height, suffix=suffix) if text else ()
    for row in range(height):
        upper, lower = icon[2 * row:2 * row + 2]
        pixels = "".join(" ▀▄█"[(upper[x] == "#") + 2 * (lower[x] == "#")] for x in axis)
        block = badge(f"  {pixels}  ", state, color)
        if art:
            yield block + "  " + style(art[row], "1", color) + " " * (inner - side - 6 - len(art[row]))
        else:
            gap = inner - side - 4
            yield " " * (gap // 2) + block + " " * (gap - gap // 2)


def card(session, row, t, size, top, detail, color, depth, combine_pane, zoom):
    state = session.status
    marker = MARKERS[state]
    values = {"id": row["short"], "name": plain(row["name"]), "duration": row["duration"],
              "tmux": plain(row["pane"]), "status": t[state]}
    if "cwd" in detail:
        values["cwd"] = plain(session.cwd or "—")
    if depth <= 3 and session.evidence:
        values["status"] = state_label(row, t, size - (2 if depth == 1 else 4))
    compact = job_counts(session.jobs, t, compact=True)
    if depth == 1:
        prefix = compact + " " if compact and size >= len(compact) + 4 else ""
        text = " " + prefix + summary(values, top + detail, size - 2 - len(prefix)) if size > 1 else ""
        return [badge(marker, state, color) + text]

    def edge(text):
        return paint(text, state) if color else text

    inner = size - 4
    elapsed = ""
    if "duration" in top:
        elapsed = " " + clip(values["duration"], inner - (10 if "status" in top else 5)) + " "
    label = state_label(row, t, inner - width(elapsed) - 4) if "status" in top else ""
    tab = f" {marker} {label} " if label else f" {marker} "
    bar = "─" * (inner - width(tab) - width(elapsed))
    lines = [edge("╭─") + badge(tab, state, color) + edge(bar) + elapsed + edge("─╮")]

    if depth in (2, 3) and detail:
        prefix = compact + " " if depth == 2 and compact and inner >= len(compact) + 2 else ""
        text = prefix + summary(values, detail, inner - len(prefix))
        if depth == 2:
            lines.append(edge("╰ ") + text + edge(" ╯"))
            return lines
        lines.append(edge("│ ") + style(text, "1", color) + edge(" │"))
        detail = []
    for key in detail:
        text = clip(values[key], inner, suffix=key in ("cwd", "tmux"))
        if key == "status":
            text = state_label(row, t, inner)
        padding = " " * (inner - width(text))
        if key == "id" and combine_pane and session.tmux and len(padding) >= len(session.tmux.pane) + 2:
            limit = len(padding) - 2
            pane = (plain(session.tmux.pane) if limit == len(session.tmux.pane)
                    else clip(values["tmux"], limit, suffix=True))
            padding = " " * (len(padding) - width(pane)) + style(pane, "2", color)
        elif key == "name":
            text = style(text, "1", color)
        elif key == "status":
            text = badge(text, state, color)
        elif key != "id":
            text = style(text, "2", color)
        lines.append(edge("│ ") + text + padding + edge(" │"))
    if zoom:
        primary = "name" if "name" in detail else next(iter(top + detail), None)
        at = 1 + (detail.index(primary) if primary in detail else 0)
        suffix = primary in ("cwd", "tmux")
        title = clip(values.get(primary, ""), min(inner, 256), suffix=suffix)
        lines[at:at] = [edge("│ ") + line + edge(" │")
                        for line in banner(title, state, inner, zoom, color, suffix=suffix)]
    counts = row["counts"]
    if width(counts) > inner:
        counts = compact
    label = " " + clip(counts, inner) + " " if counts else ""
    lines.append(edge("╰" + label + "─" * (size - 2 - width(label)) + "╯"))
    return lines


def header(snapshot, t, size, color):
    counts = Counter(s.status for s in snapshot.sessions)
    attention = sum(counts[state] for state in ATTENTION)
    title = f"◈ TurnRadar   {attention} {t['attention']}  /  {len(snapshot.sessions)} {t['sessions']}"
    if width(title) > size:
        title = f"◈ {attention} {t['attention']}"
    right = t["exit"]
    space = size - width(title) - width(right)
    left = style(clip(title, size), "1", color)
    if space < 2:
        return left
    chips = [(state, f" {mark} {counts[state]} ") for state, mark in MARKERS.items() if counts[state]]
    used = sum(width(chip) for _, chip in chips)
    if chips and used + 4 <= space:
        left += "  " + "".join(badge(chip, state, color) for state, chip in chips)
        space -= used + 2
    clock = snapshot.updated_at[11:19] + " UTC  ·  "
    if width(clock) + 2 <= space:
        right = clock + right
        space -= width(clock)
    paths = scan_label(t, space - 2)
    return left + paths + " " * (space - width(paths)) + right


def render(snapshot, t, url=None, columns=None, *, show_cwd=True, fields=None, color=False,
           height=None, grid_columns=None):
    size = columns or 80
    sessions = snapshot.sessions
    count = len(sessions)
    lines = list(url_lines(url, columns)) if url else []
    if height is not None and height <= len(lines):
        return "\n".join(lines[-height:]) if height > 0 else ""
    if height is None or height > len(lines) + 1:
        lines.insert(0, header(snapshot, t, size, color))
    if not sessions:
        lines.append(clip(t["empty"], size))
        return "\n".join(lines)

    across = min(count, grid_columns or count, max(1, (size + 2) // 40))
    span = (size + 2) // across - 2
    room = None if height is None else height - len(lines)
    groups = (count + across - 1) // across
    # Only promote leading fields to the border, preserving an explicit column order.
    detail = [k for k in (fields or ("status", "duration", "name", "id", "cwd"))
              if show_cwd or k != "cwd"]
    top = []
    if detail and detail[0] == "status":
        top.append(detail.pop(0))
    if detail and detail[0] == "duration" and (not top or span >= 18):
        top.append(detail.pop(0))
    depth = 2 + len(detail)
    zoom = 0
    if grid_columns and columns is not None and span >= 44:
        zoom = min(6, max(3, span // 18))
    if room is not None:
        extra = sum(max(len(s.jobs) for s in sessions[i:i + across])
                    for i in range(0, count, across)) if t.get("show_jobs") else 0
        budget = max(0, room - extra) // groups
        zoom = min(zoom, budget - depth) if budget >= depth + 2 else 0
        depth = min(depth, budget)
    depth += zoom
    if span < 12 or depth < 2:
        depth = 1
    elif 3 < depth < 2 + len(detail):
        keep = sorted(detail, key=lambda k: k not in ("name", "id"))[:depth - 2]
        detail = [key for key in detail if key in keep]
    items = iter(rows(snapshot, t))
    for start in range(0, count, across):
        if room is not None and (room < depth or (room == depth and start + across < count)):
            lines.append(clip(t["more"].format(count - start), size))
            break
        group = sessions[start:start + across]
        blocks = [card(session, next(items), t, span, top, detail, color, depth, fields is None, zoom)
                  for session in group]
        extra = max(len(s.jobs) for s in group) if t.get("show_jobs") else 0
        if extra:
            if room is not None:
                extra = min(extra, max(0, room - depth - (start + across < count)))
            for block, session in zip(blocks, group):
                jobs = list(job_lines(session, snapshot.updated_at, t))
                for i in range(extra):
                    text = clip(jobs[i], span) if i < len(jobs) else ""
                    block.append(text + " " * (span - width(text)))
        for band in zip(*blocks, strict=True):
            lines.append("  ".join(band))
        if room is not None:
            room -= depth + extra
    return "\n".join(lines)
