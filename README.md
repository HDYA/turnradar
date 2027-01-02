# TurnRadar

**Know when it's your turn.** Watch local GitHub Copilot CLI sessions from one
terminal, browser tab, JSON file, or HTTP endpoint. No special launcher, tmux, account connection,
or external dashboard is required. TurnRadar cannot answer, approve, resume, or
stop a Copilot session.

## Quick start

Run on the machine that hosts Copilot CLI. Use Python 3.10+ and a native
`copilot` executable. No third-party Python packages are required.

```sh
git clone https://github.com/HDYA/turnradar.git
cd turnradar
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
turnradar --tui
turnradar --tui --tui-color on
```

Alternatively, from the checkout use `python3 -m turnradar` instead of `turnradar`
in any command below, without installing anything. **Without hooks, verified
sessions appear as `unknown`**, not idle. Enable hooks to see activity.

### Checkout launcher / 一键启动

`./start.sh` runs the checkout with Python 3.10+ on Linux or macOS. It defaults
to the TUI, Simplified Chinese and a 10-second interval. Explicit output options
select only those outputs. Relative file paths use your current directory.

`./start.sh` 无需安装，默认启动中文终端界面，每 10 秒刷新。可用 `--lang en`
和 `--interval` 覆盖默认值。指定输出时不会额外启动终端界面。相对路径以当前目录为准。

```sh
./start.sh
./start.sh tui --tui-style dashboard
./start.sh both --tui-style fancy --tui-grid-columns 2
./start.sh web --demo
./start.sh --serve-json
./start.sh --json-file sessions.json
./start.sh --help
```

### Present without showing live sessions

```sh
turnradar --demo
turnradar --demo --tui-style fancy --tui-grid-columns 2 --interval 10 --lang zh-CN
turnradar --demo --web
turnradar --demo --serve-json
```

`--demo` uses seven fictional sessions, one per status. Their names, IDs,
directories and pane labels are built in. The clock and elapsed times advance,
but no live sessions, hooks or tmux panes are queried. No Copilot installation
is needed. The terminal and web page label the demo. With no output selected,
`--demo` starts the TUI. Use `--tui` explicitly when combining it with `--web`,
`--serve-json` or `--json-file PATH`. All outputs share the same synthetic snapshot, and
the JSON format is unchanged. `--demo` cannot be combined with `--hook-config`.

`--demo` 仅使用七个虚构会话，覆盖全部状态。名称、ID、目录和窗格均为预设值，
时间会更新，不探测真实会话、钩子数据或 tmux 窗格，也不需要安装 Copilot。
单独使用时启动终端界面。与网页、JSON 服务或文件同时演示终端时，请显式加 `--tui`。
各输出共享同一份演示数据，JSON 格式不变。不能与 `--hook-config` 同用。

### Opt in to user-level hooks

Use the same OS user for the monitor and Copilot. Run once per Copilot
data directory from the installation you intend to keep, with `COPILOT_HOME`
set as it is for that CLI. This creates a separate file and
refuses to overwrite an existing one. No changes to `settings.json` are needed.

```sh
base="${COPILOT_HOME:-$HOME/.copilot}"
mkdir -p "$base/hooks"
(umask 077; set -C; turnradar --hook-config > "$base/hooks/turnradar.json")
```

Start a new CLI session or resume one yourself for the hooks to load. Existing
processes may not pick up the change. Check `/env` in Copilot to inspect loaded
hooks. The generated configuration references absolute paths to Python and
the installed hook; regenerate it if you move the environment. To remove **only
this integration**, remove the file you created, then restart those CLI processes:

```sh
rm -- "${COPILOT_HOME:-$HOME/.copilot}/hooks/turnradar.json"
```

The monitor never installs hooks automatically. The hook reads JSON on stdin,
returns no output or decision, and does not contact a UI. Policy restrictions,
disabled hooks, a sandbox that disallows local writes, or a missing interpreter
can prevent delivery. A missing event cannot be reconstructed. If a SQLite
writer is busy, the hook leaves the normalized batch for the next monitor scan
instead of waiting for the UI.

**Upgrading for background waits:** if your generated `turnradar.json` predates
`subagentStart` or `shell_completed`, move the old file outside `hooks/` and
repeat the setup above. Restart the monitor and use the new hooks in new or
resumed CLI sessions. Old configurations still track foreground activity only.

**升级后台等待监测：** 如果原来生成的 `turnradar.json` 中没有 `subagentStart`
或 `shell_completed`，将旧文件移出 `hooks/`，按上面的步骤重新生成，并重启
监测器。新开或恢复的 CLI 会话加载新配置后生效，先前漏掉的事件不会补录。

### Checking and combining Copilot data directories

```sh
turnradar --list-homes
turnradar --tui --copilot-home ~/work/copilot --copilot-home ~/other/copilot
turnradar --discover-homes --list-homes
turnradar --discover-homes --tui --interval 5
```

By default, TurnRadar scans only **its own** `COPILOT_HOME` or, if unset or
empty, `$HOME/.copilot`. Use `--copilot-home PATH` to add directories, not
replace the default. Pass the directory containing `session-state`, not a
project working directory. `--list-homes` prints the resolved scan paths
and exits without opening event stores. Give it the same home options as
the monitor. Interactive terminal headers show paths when space permits.
To hide them, select columns without `cwd`, e.g. `--tui-columns id,name,status`.
Redirected TUI output, web views and JSON do not include the scan paths.

On Linux, `--discover-homes` also checks this user's native `copilot`
processes on each refresh. It looks for open session hold or lock files in
`/proc` and verifies the matching lock and process start time, without
reading command lines or environments. This is best effort: add paths
explicitly if process information is hidden or the CLI uses another layout.
Discovery does not install hooks. Each directory keeps its own events.
Repeated paths are scanned once. For a duplicate live session ID, TurnRadar
warns and shows the first copy: default, then explicit paths in order, then
discovered paths in lexical order. Home options cannot be combined with
`--demo` or `--hook-config`.

默认只扫描 **TurnRadar 自身**的 `COPILOT_HOME`，未设置或为空时使用
`$HOME/.copilot`。可多次指定 `--copilot-home 路径`，追加包含 `session-state`
的数据目录，而非项目工作目录。Linux 下加 `--discover-homes`，每轮会根据当前
用户的原生 Copilot 进程持有的会话文件和锁，自动增减扫描目录。不读取进程环境或
命令行；如果进程信息不可见，请显式添加路径。用相同的目录参数配合 `--list-homes`
可列出扫描路径并退出。路径只在交互终端空间足够时显示；用 `--tui-columns`
选列时省略 `cwd` 即可隐藏。路径不写入网页、JSON 或重定向的终端输出。
各目录需要分别启用钩子，事件互不混用。路径会去重；遇到重复在线
会话 ID 时会提示，并按默认、手动追加、自动发现的顺序保留第一条。

## Outputs

```sh
turnradar --help
turnradar --json-file sessions.json
turnradar --serve-json --interval 3
turnradar --tui
turnradar --tui --tui-columns id,status,name,tmux
turnradar --tui --tui-columns name,status,cwd --lang zh-CN
turnradar --web
turnradar --json-file sessions.json --tui --web
turnradar --lang zh-CN --help
turnradar --tui --lang zh-CN
turnradar --web --lang zh-CN
turnradar --json-file sessions.json --tui --web --lang zh-CN
```

Only the requested outputs start. TurnRadar scans immediately, then waits
one second between updates by default. Press **q** (no Enter) in any
interactive TUI, or **Ctrl+C**, to stop TurnRadar and its outputs, not Copilot.
Redirected input or output disables interactive keys.

In an interactive TUI, press `m` to cycle plain → dashboard → fancy and `c`
to toggle color. Both redraw the current snapshot immediately without changing
the refresh interval or other outputs. Press `q` or Ctrl+C to quit.

交互终端按 `m` 循环切换表格、仪表盘和卡片，按 `c` 开关颜色，按 `q` 或 Ctrl+C 退出。
切换立即重绘当前快照，不影响采集周期或其他输出。

### Background work / 后台任务

Each session shows separate counts for attached background shells and direct
subagents (`S` and `A` in compact views). Both zero hides the counts; web tiles
reserve their space. Press `b` in the TUI or start with `--tui-background details`
to see each job's type, short hashed reference and elapsed time. In the web
dashboard, enable **Settings → Show background task details**. The browser
remembers this independently of the TUI. Lite shows counts only.

每个会话分别显示后台进程和直接子代理数（紧凑布局中为 `S` 和 `A`），均为零时
隐藏，网页卡片保留位置。终端按 `b` 切换数量和详情，或启动时指定
`--tui-background details`。网页在**设置 → 显示后台任务详情**中单独切换，
浏览器会记住选择。简版网页仅显示数量。

```sh
./start.sh both --demo --tui-style fancy --tui-background details
```

These are outstanding hook events, not a system process list. Missing hooks
or completion events can make counts incomplete or stale. Detached shells are
excluded. Details use the first eight characters of the hashed reference, not
raw IDs or command text. `/view.json` carries this data for the dashboard;
the v1 JSON export and `/sessions.json` are unchanged.

数量来自已启动但未收到结束事件的任务，不是系统进程总数，不包含分离运行的
Shell。缺少 hook 或结束事件时可能漏计或保留旧任务。详情只显示类型、哈希引用
前八位和已运行时间，不显示原始 ID 或命令。仅网页视图 `/view.json` 增加这些字段，
v1 JSON 文件和 `/sessions.json` 不变。

To keep a tmux pane open after quitting, start a shell with `tmux new -s turnradar`,
then run `turnradar --tui` inside it. Running the monitor as the pane's only
command closes the pane when it exits. To leave the monitor running, detach
with **Ctrl+B**, then **D** (default tmux bindings).

Use `turnradar --interval 0.5 --json-file sessions.json --tui --web` to share
one snapshot across all outputs about twice a second. `--interval SECONDS`
also sets the default browser polling interval (rounded to milliseconds) and
the threshold for stale snapshots. Hooks still record events between scans.
The range is 0.01–2147483.647 seconds to prevent busy polling and browser
timer overflow.

`--interval 0.5` 表示每次刷新后等半秒再采集。启动时立即采集，默认间隔 1 秒；
JSON、终端和网页共享同一快照。网页默认轮询间隔（按毫秒取整）和快照过期判断也随之调整。
间隔限于 0.01–2147483.647 秒，以防忙循环和浏览器计时器溢出。等待期间钩子
照常记录事件，按 Ctrl+C 可立即结束等待。

- **File:** the parent directory must exist. Use a dedicated filename: each
  update replaces it atomically with a private UTF-8 file (mode `0600`).
  Keep exports separate from Copilot's settings, hooks, session data and
  TurnRadar's private database. These destinations are rejected.
  Reopen by name on each read. The last snapshot remains on exit; check
  `updated_at` before treating it as current.
- **Terminal:** by default, requests for attention and blocking errors come first. Short
  IDs grow past eight characters on collisions. An interactive terminal also
  shows **Working dir** (`工作目录`), the `cwd` recorded in each live session's
  `workspace.yaml`, not the process's current directory. Narrow tables drop
  the pane first, preserve session names ahead of paths, and show the end of
  a path when only part fits. `#<short ID>` means unnamed; `—` means
  unavailable. Working directories are omitted from redirected output, JSON
  and the web view. On a TTY all three styles update only changed rows,
  clearing stale text and repainting the screen after a resize. Redirected
  output still contains one complete snapshot per refresh.
- **Web:** open the printed `http://127.0.0.1:PORT/` on the same host. There
  are no remote assets or write endpoints. `/sessions.json` serves the same
  v1 bytes as the file, even if file export is off. The page keeps the last
  good rows and signals failed or stalled updates separately from an empty list.
  On SSH, forward the printed port from your own computer if needed, e.g.
  `ssh -N -L 43123:127.0.0.1:43123 user@host` (replace both ports and the host).

### JSON over HTTP

Use `--serve-json` instead of `--web` to serve the latest v1 snapshot without
the dashboard or `/view.json`. GET the printed URL (`/`) or `/sessions.json`.
Both return the same `application/json` bytes as `--json-file`, without
requiring a file. You can still add `--json-file PATH` or `--tui`.

```sh
turnradar --serve-json --web-port 43857 --interval 3
# In another terminal on the same machine:
curl http://127.0.0.1:43857/
```

`--serve-json` 与 `--web` 二选一。访问启动时打印的地址（`/`）或 `/sessions.json`
即可获取最新的 v1 状态快照，内容与 `--json-file` 一致，无需写文件。此模式不提供网页或
`/view.json`，仍可同时使用 `--json-file PATH` 或 `--tui`。

### TurnRadar Lite

With `--web`, bookmark `/lite` for older browsers and e-ink displays. The
home page redirects there if JavaScript is disabled or the dashboard cannot
start or render its first snapshot. Network failures alone do not switch views.

Lite serves a black-on-white HTML table in the server's language and sort
order. Use **Refresh** for a new snapshot even without JavaScript. With
`XMLHttpRequest` and JSON support, Lite updates changed cells in place every
30 seconds by default. If `--interval` is longer, Lite uses that interval instead.

使用 `--web` 时，老浏览器或墨水屏可直接收藏 `/lite`。禁用 JavaScript、主页脚本
无法启动或首次渲染失败时，主页会自动跳到简版。单纯的网络故障不会触发跳转。

简版由服务端生成白底黑字的表格，沿用 `--lang` 和服务端排序。无需脚本即可阅读，
点击 **刷新** 获取新快照。浏览器支持 `XMLHttpRequest` 和 JSON 时，简版默认每
30 秒自动更新有变化的单元格。若 `--interval` 超过 30 秒，则跟随服务端间隔。

### Web preferences

Click the **TurnRadar** title or radar icon to enter fullscreen in supported
browsers. Click again or press **Esc** to exit. A single failed update leaves the
view unchanged. After two consecutive failures, a red **Offline** badge (an **!**
on small screens) replaces the live indicator. Hover over it or focus it for
details. The last snapshot stays visible. A successful update restores the live
indicator and resets the failure count.

The gray time to the left of the connection status shows how long ago the
last snapshot was collected, even when offline. Click it to see the full UTC
timestamp including milliseconds. Click again to return to relative time.

Under **Settings → View**, choose **Tile** for the original compact cards or
**Large Tile** for a large status icon beside a larger session name, like the
terminal dashboard. Saved **Fancy tiles** preferences open in **Tile**.
Both layouts show one card per session with its short ID. Set **Max tiles per row**
to a positive integer or leave it blank for automatic layout. Narrow windows
fit fewer tiles, and short windows use more compact cards. Use **Settings → Sort by**
in any view, or click a column header in the table. No terminal flags are needed.

Set **Settings → Refresh interval (s)** to change how often the browser checks
for updates. Fractional seconds are supported (0.01–2147483.647). Leave it
blank or choose **Restore defaults** to follow `--interval`. Polling faster
does not change how often the server collects data or when a snapshot goes stale.

Use **English / 简体中文** to switch languages. In all three views, **Settings**
can hide **Time in state** and **Pane** without changing the sort or removing
data from the browser response. **Restore defaults** returns to the table,
automatic tile layout, both fields, `--lang` and the server's order (including `--sort`).

The browser remembers your refresh interval, layout, tile limit, language, fields and sort order
for future visits. Already open tabs keep their view until reloaded. Preferences
use `localStorage` and a one-year host-only cookie so changing just the SSH
forwarding port works. Other services on that host can receive the cookie;
it contains only display options, never session data. With cookies blocked,
reuse the same browser address **and port**. A different hostname, IP address
or browser profile has separate preferences. With both stores blocked, changes
last only for the current page.

浏览器支持全屏时，点击 **TurnRadar** 标题或雷达图标进入全屏，再次点击或按 **Esc** 退出。
单次更新失败不改变画面。连续两次更新失败才显示红色的 **连接中断**（窄屏显示 **!**），
悬停或聚焦可查看详情。重试期间保留上次数据，更新成功后立即恢复实时状态并清零失败次数。

连接状态左侧的灰色文字显示距上次快照更新过去了多久，断线后仍会计时。
点击可查看精确到毫秒的完整 UTC 时间戳，再次点击切回相对时间。

在 **设置 → 视图** 中选择 **卡片**，或切换到 **大卡片**，像终端一样用大状态图标和大字号突出会话名。
原先选择 **Fancy 卡片** 的浏览器会自动沿用普通 **卡片**。两种布局都按会话显示卡片和短 ID。
**每行最多卡片数** 填正整数，留空自动排列。窗口变窄时自动减列，高度不足时压缩间距。
所有视图均可在 **设置 → 排序** 中选择排序字段，也可直接点击表格列头，无需添加启动参数。

在 **设置 → 刷新间隔（秒）** 中调整浏览器轮询频率，支持小数（0.01–2147483.647 秒）。
留空或点击 **恢复默认** 即跟随 `--interval`。此设置不改变服务端采集频率或快照过期判断。

通过网页顶部的 **English / 简体中文** 切换语言。三种视图均可在 **设置** 中显示或隐藏
**持续时间** 和 **窗格**。隐藏列不会改变排序或减少发送到浏览器的数据。
**恢复默认** 会切回表格，清空卡片列数限制，显示两个可选字段，并恢复 `--lang` 和服务端顺序（包括 `--sort`）。

浏览器会记住刷新间隔、视图、卡片列数上限、语言、字段选择、排序字段和方向。已打开的其他标签页刷新后才会应用。
偏好保存在 `localStorage` 和有效期一年的主机 Cookie 中，仅改变 SSH 映射端口
也能沿用。同一主机上的其他服务也可能收到该 Cookie，其中只有显示选项，没有会话数据。
禁用 Cookie 时请复用相同的地址和端口。换主机名、IP 或浏览器配置文件后偏好独立；
两种存储都禁用时，更改仅对当前页面生效。

### Sharing the web view through an SSH local forward

By default both `--web` and `--serve-json` listen on `127.0.0.1` with an automatically selected port
and accept only `127.0.0.1` or `localhost` as the HTTP host. SSH preserves the
browser's `Host` header. To open the page from another device on a trusted LAN,
replace `192.168.1.23` below with the **SSH client's** LAN IPv4 address, not
the phone's or server's address.

```sh
# Remote machine running Copilot
turnradar --web --web-port 43857 --web-allow-host 192.168.1.23:8080

# Local computer on the LAN
ssh -NT -g -o ExitOnForwardFailure=yes -L 192.168.1.23:8080:127.0.0.1:43857 user@host
```

Open `http://192.168.1.23:8080/` on the other device. `--web-port` fixes the
remote loopback port; an occupied port is an error. `--web-allow-host` adds
one exact browser `IPv4:PORT` per occurrence (use `:80` for default HTTP).
It does not change the bind address or authenticate clients. Anyone who can
reach the forward can read the page and JSON. Limit the local firewall to
trusted devices and stop the tunnel with Ctrl+C when finished.

在远端启动 TurnRadar（只需要 JSON 时把 `--web` 换成 `--serve-json`），在本地电脑运行 SSH。
把两条命令中的 `192.168.1.23`
都换成本地电脑的局域网 IPv4 地址。手机访问 `http://本地电脑IP:8080/`。
`--web-port` 固定远端回环端口；`--web-allow-host` 精确匹配浏览器地址栏中的
IPv4 和端口，可重复指定。远端仍然只监听 `127.0.0.1`。这不是身份认证，
请在本地防火墙中只允许可信设备访问转发端口。按 Ctrl+C 结束 SSH 转发。

### Terminal dashboard

```sh
turnradar --tui --tui-style dashboard
turnradar --tui --tui-style dashboard --tui-color off --tui-columns name,status --lang zh-CN
```

Use `--tui-style dashboard` for an attention count, a color-coded legend and
a symbol beside each row. **◆** means a permission request, **?** a question
and **!** a blocking error. **▶** means working, **◷** waiting for background
work, **○** idle and **◌** unknown.
The symbols remain visible even when the status column is hidden. On short
screens the legend gives way to session rows. Column
selection and row sorting work just as in the plain table. The dashboard uses
color on interactive terminals unless you pass `--tui-color off`. Omit the
style option or use `--tui-style plain` for the original table.

`--tui --tui-style dashboard` 在顶部汇总需要关注的会话和各状态数量。
**◆** 等待授权、**?** 等待回答、**!** 错误、**▶** 工作中、**◷** 等待后台、**○** 空闲、
**◌** 未知。隐藏状态列后仍可通过符号辨认状态。终端高度不足时，优先显示会话行，
收起图例。选列和排序与普通表格一致。
交互式终端默认使用彩色；加 `--tui-color off` 可关闭颜色。
省略样式选项或指定 `--tui-style plain` 即使用原来的表格。

### Session cards

```sh
turnradar --tui --tui-style fancy
turnradar --tui --tui-style fancy --tui-grid-columns 2 --interval 3
turnradar --tui --tui-style fancy --sort status-duration --interval 3 --lang zh-CN
turnradar --tui --tui-style fancy --tui-columns status,name,cwd --tui-color off
```

`fancy` shows one card per session. A colored tab carries the dashboard's
state symbol and label, with time in state on the right. The name, short ID,
pane and directory follow. Cards flow left to right in the selected sort
order. Resize the terminal to change the grid. Short screens compact cards
around the session name or ID and report how many sessions do not fit.
`--tui-columns` selects and orders the fields; the state symbol stays on
each card even if the text label is hidden. `--tui-color off` keeps the
symbols and borders without color.

On a wide screen, `--tui-grid-columns 2` limits the grid to two cards per
row instead of adding more columns. Use any positive integer with `fancy`.
Cards grow to fill the width and use spare rows for bigger status blocks
and a large session name (or the first selected field if the name is hidden).
Resizing or adding sessions shrinks the decoration first. Narrow windows
can show fewer columns. Omit the option for the original automatic grid.

The large lettering uses Unicode Braille cells, not terminal font settings,
so it works inside tmux. It uses system PangoCairo and local fonts on Linux
when available. Without them you still get larger state icons. The ordinary
text remains selectable either way. Redirected output ignores `--tui-grid-columns`.

`--tui-style fancy` 把每个会话显示为一张卡片。顶部色块标出状态和符号，
右侧是持续时间，下方显示会话名、短 ID、窗格和工作目录。卡片按指定顺序
从左到右排列，窗口变窄时自动减少列数，高度不足时优先保留名称或 ID，
并提示未显示的会话数。可用 `--tui-columns` 选字段并调整顺序。
隐藏状态文字或用 `--tui-color off` 关闭颜色后，仍可用符号识别状态。

宽屏可用 `--tui-grid-columns 2` 限制每行最多两张卡片，数字可换成任意正整数，
仅适用于 `fancy`。卡片会随窗口变宽，用多余的行放大状态色块和会话名（隐藏名称时
放大第一个选中字段）。高度不足时先收起装饰，宽度不足时自动减列。不指定则保持原布局。
Linux 上如有系统 PangoCairo 和对应字体，会用点阵字符绘制大字，在 tmux 里也能使用，
无需调整终端字号。缺少支持时仍会放大状态图标，原文始终保留，方便复制。
重定向输出时忽略 `--tui-grid-columns`。

### Choosing terminal columns

Use `--tui-columns` with `--tui` to select and order columns. Choose any
nonempty subset of `id,status,duration,name,cwd,tmux`, separated by commas
with no duplicates. For example, `id,status,name` hides both locations;
`name,cwd,tmux` shows both. Omit the option to keep the automatic layout.
The selection affects only the terminal, not JSON or the web view.

On narrow screens, selected locations are shortened from the left to retain
the directory suffix or pane ID. Columns may still be dropped if they cannot
fit. Redirected output always omits `cwd`; selecting only `cwd` requires a TTY.

The table is monochrome by default (`--tui-color off`). Use `--tui-color on`
to color the status label, or the first nonblank cell if the status column
is hidden. Permission requests are yellow, questions magenta, errors red,
working green, background waits mint green, idle cyan and unknown gray.
Redirected output stays plain.

默认英文；指定 `--lang zh-CN` 可切换帮助、诊断、终端和网页。请在运行 Copilot
的机器上启动监测器。未启用钩子时，在线会话显示为“未知”；启用后新开或自行恢复
会话即可接收状态。所有交互式终端界面都可按 `q`（无需回车）或 Ctrl+C 退出
TurnRadar，不影响 Copilot。重定向输入或输出时不监听 `q`。语言不影响 JSON。
使用 tmux 时，先执行 `tmux new -s turnradar`，再在其中运行 `turnradar --tui`，
退出后就会返回 shell。若只想离开并保留监测器，默认按 Ctrl+B 再按 `d`。
`--tui --tui-columns id,status,name,tmux` 按顺序显示短 ID、状态、会话名和窗格。
将 `tmux` 换成 `cwd` 可改为显示工作目录。重定向时不输出工作目录。
表格默认单色（`--tui-color off`）。`--tui --tui-color on` 为状态文字着色；
状态列隐藏时，改为首个非空白单元格着色。黄色表示等待授权，紫色表示等待回答，
红色表示错误，绿色表示工作中，薄荷绿表示等待后台，青色表示空闲，灰色表示未知。重定向时不着色。

### Sorting terminal and web rows

Use `--sort` with `--tui`, `--web`, or both. Omit it to keep attention first,
then full ID within each group. For example:

```sh
turnradar --tui --sort cwd --tui-columns id,name
turnradar --web --sort status-duration
turnradar --tui --web --sort id
```

- `status-duration`: group by status in this order: `waiting_permission`,
  `waiting_input`, `error`, `working`, `waiting_background`, `idle`, `unknown`. Within each group,
  show the longest time in the current state first, unknown durations last.
- `cwd`: sort by the full recorded working directory, missing directories last.
- `id`: sort by the full Copilot session ID, not the displayed prefix.

Paths and IDs sort in ascending, case-sensitive order. The full ID breaks all
ties. Sorting runs on each refresh, even if a column is hidden or shortened.
Working directories are sorted on the server, never included in the web view.
Neither `--json-file` nor `/sessions.json` changes order. Existing `--tui-sort`
commands still sort only the terminal. Use one flag or the other, not both.

In **Settings → Sort by** or the table header, click **Session**, **Status**, **Time in state** or **Pane**
to sort that field. Click again to reverse the arrow. Durations start longest
first; missing durations and panes stay last. Status uses the priority above.
This choice survives live updates and is restored on the next visit.

`--sort` 对 `--tui` 和 `--web` 同时生效，也可以只启用其中一种界面。
省略排序选项时，默认需要关注的会话优先，两组内各按完整 ID 排序。

- `status-duration`：依次按等待授权、等待回答、错误、工作中、等待后台、空闲、未知分组。
  组内按当前状态持续时间从长到短排列，时长未知的排在组末。
- `cwd`：按记录的完整工作目录排序，缺失目录的排在最后。
- `id`：按完整 Copilot 会话 ID 排序，不使用显示的短 ID。

路径和 ID 区分大小写，按升序排列。并列时按完整 ID 排序。每次刷新都会排序，
即使排序列被隐藏或缩短。工作目录仅在服务端用于排序，不发送到网页。
文件和 `/sessions.json` 顺序不变。旧选项 `--tui-sort` 仍只影响终端，不能与 `--sort` 同用。

在网页的 **设置 → 排序** 或表格列头中点击会话、状态、持续时间或窗格即可按该列排序，再点一次反转方向。
持续时间默认从长到短，未知时长和缺失的窗格始终排在最后。
自动更新时保留选择，下次打开页面时自动恢复。

## Snapshot v1

```json
{
  "schema_version": 1,
  "updated_at": "2026-12-01T10:04:30.000Z",
  "sessions": [
    {
      "id": "aa790327-85f2-452c-bf42-0d4cb59a05b1",
      "name": "运行测试",
      "status": "waiting_permission",
      "status_since": "2026-12-01T10:02:15.000Z",
      "tmux": {"session": "work", "window": "review", "pane": "%12"}
    }
  ]
}
```

Key by the **full session ID**, not row position, PID, name, or pane. No live
sessions means `"sessions": []`. `name` and `status_since` can be `null`.
`tmux` is omitted unless a hook reports `TMUX_PANE` and a targeted
`tmux display-message` can resolve it on the monitor's server. Times are
UTC ISO 8601. `status_since` is the time of the last state change, not the
last refresh. Localization never changes this contract.

### Evidence and limits

In the terminal and web view, `Unknown` distinguishes no events since the
current lock, no main-turn activity yet, and unreadable events. `Idle` shows
whether the main turn stopped, background work ended, or Linux process
metadata suggests no shell remains. Inferred idle has no known start time.
Narrow terminals drop the explanation before shortening the status. These
labels do not change the JSON v1 snapshot or indicate success.

终端和网页在“未知”旁区分本次会话尚未收到事件、尚无主回合活动和无法读取事件。
“空闲”会注明主回合已结束、后台任务已结束，或根据进程信息推断已无运行中的
Shell。推断空闲不显示持续时间。窄屏优先保留状态名，JSON v1 格式不变。

| Evidence | Interpretation |
| --- | --- |
| Verified lock, no activity evidence | `unknown`, not proof of work |
| `sessionStart` on an already live lock | Refresh identity without clearing a wait |
| `userPromptSubmitted` or main tool activity without a pending wait | `working` |
| `notification` / `permission_prompt` | `waiting_permission` |
| `notification` / `elicitation_dialog` | `waiting_input` |
| Successful `ask_user` completion or matching tool-call reference | Clear the corresponding wait; retain other pending waits |
| Main `agentStop` | `error` if blocked, `waiting_background` if attached work remains, otherwise `idle`; **not** proof of success |
| Last tracked background job ends | `waiting_background` becomes `idle`; a new main turn is `working` |
| `errorOccurred` with `recoverable: false` | `error` until a new turn or session |
| `sessionEnd`, disappearance of the live lock, or process death | Remove the row |

Hook timestamps, not arrival order, determine transitions. A fresh prompt starts
a new turn and takes precedence over a stop in the same millisecond. If a new
lock, start and end coincide, only a later prompt confirms the resumed turn.
An answer clears at most one request. Resolving a dialog does not cancel a
blocking error. Version 1.0.129 did not supply a tool-call ID on the permission
notification in our smoke check. In that case a parallel tool completion cannot
prove approval: the wait can stay visible until a new prompt, main stop, failure,
or exit. Uncorrelated simultaneous requests of the same type cannot be counted
individually. Subagent activity, background shell/agent notifications, recoverable
errors, silence, and `assistant.turn_end` are not requests for attention.

`waiting_background` means the foreground has stopped but at least one
attached shell or direct subagent is still outstanding. It does **not** count
as needing attention. Starting a new turn does not forget pending jobs.
TurnRadar pairs `subagentStart` / `subagentStop` by agent ID. When `write_agent`
wakes a previously tracked direct agent without a new `subagentStart`, the
child's `userPromptSubmitted` reopens its wait on the parent. Multiple prompts
for the same agent still need just one stop. TurnRadar also recognizes
Copilot CLI 1.0.129's shell ID markers in `postToolUse` and `shell_completed`
(including `read_bash` and `stop_bash` results). Detached shells do not count.
These markers are version-dependent: a missing start can look idle.

On Linux, when **only shells** are outstanding after a main stop, TurnRadar
checks the verified CLI's direct children across all threads. If none could
have started since the current session lock, it shows `idle` with
`status_since: null` until better evidence arrives.
This does not invent a completion event or imply success. There is no age
timeout. A possible child (even a later job or one from a shared CLI), unreadable process
metadata, multiple owners or a pending agent keeps the wait. Other platforms
rely on hooks. New hooks label shell and agent starts separately. For older
records, one untyped start paired with one tool progress event in the same
millisecond is treated as a shell; unrelated simultaneous events can coincide.
Restart the monitor when upgrading. Existing background-aware hook
configurations at the same installation path do not need regeneration.

主回合停止后，如果仍有未结束的附着式 Shell 或直接子 Agent，显示为
`waiting_background`（等待后台），不计入“需要关注”。主回合继续时恢复“工作中”。
`write_agent` 唤醒已跟踪的直接子 Agent 时，即使没有新的 `subagentStart`，
也会根据子 Agent 的 `userPromptSubmitted` 恢复等待。同一 Agent 多次收到消息只计一次。
独立运行的 `detach` 进程不计入等待。Linux 下仅剩 Shell 等待时，若已核实的 CLI
在对应时间范围内已无可能匹配的子进程，则显示空闲，持续时间未知。不按时长清除，
不补写结束事件。仍有子 Agent、进程信息不可读或归属不明时保留等待。旧版记录
按同一毫秒内一对一的工具进度和启动事件识别 Shell，可能受时间碰撞影响。
不会读取终端或对话历史。原路径升级只需重启监测器，已启用后台监测的 CLI 无需重启。

Discovery uses **observations, not a stable CLI API**: under
`$COPILOT_HOME/session-state` (default `~/.copilot/session-state`), it checks
UUID directories, owned `inuse.<PID>.lock` files containing the PID, the
process owner, executable, live state and start time against lock time. A new
lock excludes old events on resume. Only live candidates' `workspace.yaml`
metadata is consulted. The parser handles the CLI's plain and quoted scalar
forms, not arbitrary YAML. TurnRadar displays the workspace `name` whether
Copilot generated it or you set it with `/rename`. A missing name stays
unnamed; TurnRadar never substitutes a prompt or summary. Incompatible
metadata may produce a warning, an unnamed row or no row.
Linux with `/proc` is tested; macOS uses `ps` with second-resolution start
times and is unverified. Windows, Node-wrapped CLIs and hidden process metadata
are not supported. Use local storage, not a network share.

### Privacy

Session names (including generated ones) and tmux labels are visible to
readers of the output. Use `/rename` to replace sensitive names before
sharing. Loopback is **not** per-user authentication: other
users on a shared machine can reach the web port. Prefer the private file or
terminal there. No transcripts (`events.jsonl`), historical messages, terminal
contents, or CLI credentials are read for discovery.

Only the session ID, event time, normalized transition, optional hashed tool,
shell or agent reference and optional pane ID enter the SQLite handoff. No raw hook payloads,
prompts, responses, tool arguments/results, commands or working paths are
logged or saved. `$COPILOT_HOME/turnradar/` is private (`0700`), the database
and temporary `pending-*.json` batches are `0600`. Pending batches contain
only the same normalized fields. The monitor replays them in event time and
removes them only after commit; repeated imports are safe. The monitor
prunes old records for absent sessions only after an
hour of observed absence, not an hour of inactivity. Inaccessible locks do not
count as evidence of absence. With no monitor running, events accumulate
until the next cleanup.
To discard the handoff after disabling hooks and stopping the monitor, remove
`state.sqlite3`, its SQLite sidecars and any `pending-*` batches in that
directory. Exports are separate.

## Verification

```sh
python3 -m unittest discover -s tests -v
python3 tests/smoke.py
```

The first command uses synthetic fixtures only. The optional Linux smoke
check requires Copilot CLI with ACP and offline provider support. It creates
a temporary home, uses a loopback server with fixed replies (no cloud inference),
runs independent CLI processes, and cleans up only its own processes and files.
It does not approve or answer the test dialogs.

With Node.js, Playwright and its Chromium browser available, run
`TURNRADAR_BROWSER_TESTS=1 python3 -m unittest discover -s tests`
to also check narrow-screen status wrapping, responsive tiles and restoring
and resetting preferences across two loopback ports.

**Initial version `d111b1a` · 2026-12-26 · Linux · Python 3.10.12 · GitHub Copilot CLI 1.0.129:** observed
two pre-existing ACP sessions in one PID (`unknown`), a third named session in
another PID (`working` then `idle`), live `/rename`, monitor restart, crash
with stale lock and final empty list. A second pair showed `waiting_input`
and `waiting_permission` at the same time. The reducer's blocking-error,
correlated continuation, delayed delivery, PID reuse and pane-resume cases
use synthetic events/metadata. Firefox 162 also showed literal HTML-like names,
stalled updates, recovery and disconnection with the last rows intact.

References: [Copilot hooks](https://docs.github.com/en/copilot/reference/hooks-reference)
and [multiple CLI sessions](https://docs.github.com/en/copilot/how-tos/copilot-cli/use-copilot-cli/work-with-multiple-sessions).
