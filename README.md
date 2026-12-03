<div align="center">

# SeatMux

### 多账号，一个入口。

**官方 Agent CLI 的本机账号管理台、真实配额选路与无头任务入口。**

[![Checks](https://github.com/zhouguuyuan/SeatMux/actions/workflows/check.yml/badge.svg)](https://github.com/zhouguuyuan/SeatMux/actions/workflows/check.yml)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)

[快速开始](#快速开始) · [界面预览](#界面预览) · [支持范围](#支持范围) · [命令行](#命令行无头执行) · [安全机制](#安全机制)

</div>

---

SeatMux 在本机提供一个统一入口，用来**登记多个官方 Agent CLI 账号、调起官方登录、刷新真实配额并执行/取消无头任务**，同时也提供给上层脚本或 Agent 调用的 JSON CLI。

它直接调度你本机已安装的官方 CLI，**不做反代、不拦截 OAuth 回调，也不提取或搬运 token**。

> [!IMPORTANT]
> 当前为 **0.1 预览版（面向 Linux）**，只支持 **Antigravity（`agy`）、Claude Code（`cc` / `claude`）、Codex**。安装、官方登录态、远程额度与真实任务成功分别显示，不把其中一项冒充全部验收；边界详见[支持范围](#支持范围)。
>
> 使用 Antigravity 等消费者订阅服务时请遵守厂商服务条款（如 [Antigravity FAQ](https://antigravity.google/docs/faq/) 对第三方包装与自动账号轮换的限制）。进程/目录隔离仅用于本机多账号边界，不改变厂商规则约束。

## 界面预览

石墨灰 / 暖白双主题、并发任务工作台，以及适配手机的账号与历史记录视图。以下截图全部使用合成演示数据，不代表真实账号额度或厂商实机验收。

![SeatMux 多任务工作台](docs/images/tasks-dark.png)

![SeatMux 官方登录页](docs/images/login-dark.png)

<details>
<summary>展开查看账号、浅色主题与移动端</summary>

![SeatMux 账号管理页](docs/images/accounts-dark.png)

![SeatMux 浅色任务工作台](docs/images/tasks-light.png)

![SeatMux 手机运行记录](docs/images/history-mobile.png)

</details>

## 核心特性

| 能力 | 说明 |
| --- | --- |
| **按需管理多账号** | 不限槽位数量，自动生成稳定 ID，支持中文别名、搜索、筛选、分页与批量启停。 |
| **原生官方登录** | 点击提供商卡片「＋」登记账号后，按 Agent 能力拉起官方终端、浏览器认证或本机配置页；Web 端不采集密码、验证码或 token。 |
| **真实配额选路** | 当前由 Antigravity 官方 `/usage` 提供配额窗口选路，明确区分未知、失败、过期、忙碌与 0% 耗尽状态。 |
| **并发工作台** | 默认同时运行 3 项 Web 任务，最多 32 项排队；可逐项取消、筛选状态、查看耗时、复制结果或复用本页输入。 |
| **并行额度刷新** | 跨账号默认 3 路有界查询，显示逐项进度和部分失败；刷新时仍可导航、搜索并执行其他合法任务。 |
| **统一无头执行** | 传入 Agent、模型、账号、工作区与 prompt 即可输出标准 JSON；Web 与 CLI 共享执行和额度操作层。 |
| **状态共享与并发锁** | Web 与 CLI 共用同一份 SQLite 状态与短事务租约，保证并发调度一致。 |
| **清晰失败语义** | 缺少隔离能力、未登录或无可用额度时直接报错返回，不静默回退宿主会话或重放有副作用的任务。 |

## 快速开始

### 1. 环境准备

- **Linux**，已安装 **Git**、**Python 3.11+** 与 **[uv](https://docs.astral.sh/uv/getting-started/installation/)**。
- 按需自行安装官方 Agent CLI（SeatMux 不代下载或隐式调用 `npx -y`）。
- 使用 **Antigravity (`agy`)** 独立账号隔离时，需本机可用的 **`bubblewrap` (`bwrap`)** 与 user namespace。
- Web 端一键打开登录终端需要桌面环境与 `xdg-terminal-exec`；无桌面环境（如 SSH 远程）时会展示可直接复制的 CLI 登录命令及官方指引。

### 2. 安装并启动

推荐使用 uv 的隔离工具环境安装 Web extra；安装完成后，`seatmux` 不带子命令默认执行 `start`：

```bash
uv tool install 'seatmux[web] @ git+https://github.com/zhouguuyuan/SeatMux.git@main'
seatmux start
```

从源码运行时，启动脚本会在首次运行同步锁定依赖；脚本本身也默认执行 `start`：

```bash
git clone https://github.com/zhouguuyuan/SeatMux.git
cd SeatMux
./seatmux.sh
# 等价于：./seatmux.sh start
```

启动后会输出普通本机 URL，例如 `http://127.0.0.1:8765/`，并按需打开浏览器。管理台不使用管理 token；同一 URL 可在多个标签页使用，服务重启后仍可访问（端口未改变）。它只监听 loopback，不应暴露到公网。指定端口或前台无头启动：

```bash
./seatmux.sh ui --port 0 --no-open
```

`ui --port 0` 由系统选择空闲端口，终端会打印实际 URL；需要固定 URL、跨重启使用时请使用固定端口。

### 3. 添加并使用第一个账号

1. 在 **官方登录** 页点击对应 Agent 卡片的 **＋**，填写备注名称，创建独立 OAuth 账号（`managed`）。
2. 点击 **官方登录**，按弹出的官方 CLI 终端或浏览器流程完成授权。
3. 支持配额查询的 Agent 可在 **配额管理** 刷新剩余窗口。
4. 前往 **任务运行** 选择账号（或 `auto`）、模型 ID 与项目工作区，即可提交任务。

已有账号支持随时改名、启停或移除登记（移除仅删本地登记记录，保留官方凭证目录，不会主动执行 logout）。

## 官方登录态验证

登录和验证均委托三家本机官方 CLI，不读取或搬运认证文件：

```bash
./seatmux.sh doctor --json                     # 只检测三家安装与版本
./seatmux.sh accounts verify <账号ID> --json     # 检查明确账号，不生成内容
./seatmux.sh accounts list --json               # 查看共享验证摘要
```

在 **官方登录 / Agent 能力** 页点击“检测本机 CLI”；在 **账号管理** 点击“验证登录态”，检查进入可取消的任务队列。登录进程成功退出后也会核验一次；打开终端或授权页本身不表示登录成功。

- **CC**：只接受独立 `CLAUDE_CONFIG_DIR` 的官方 `claude.ai` 订阅 OAuth、first-party provider 与匹配的 profile；API key、helper、Console/第三方和环境 token 注入均不接受。
- **Codex**：只接受独立 `CODEX_HOME` 的官方 ChatGPT 登录；执行忽略用户 provider 配置、固定官方 provider，不转发可能含掩码密钥的原始状态输出。
- **agy**：官方 ACP 明确选择 `oauth-personal`，在同一进程认证成功后才发送任务；不选择 API/ADC/Cloud 企业按量路径，不使用额外 credits。`/usage` 只用于额度观测，不再作为 OAuth 类型证明。只有 weekly 窗口时保留真实数据，缺失 5h 显示未知，不参与自动额度选路。
- 每次执行在交付业务 prompt 前重新检查实际 OAuth；未知、非 OAuth 或配置冲突会阻止任务，不静默换账号或回退 API。`--allow-env` 不再允许放行认证变量。
- 验证摘要只保存状态、策略、检查时间、方式、退出码与安全错误；5 分钟后显示过期。它只用于展示，不作为任务执行许可证。旧策略成功需重新核验，旧 API 结果不能显示为可用 OAuth。
- 本地 CLI 报告已登录不证明远程凭据仍有效、账号身份归属或真实生成成功。能力页的“最近任务成功”来自运行摘要并附时间，不是永久认证保证；CC/Codex 不伪造剩余额度。
- 旧版本退出支持的 Agent 登记和历史保留可读，凭据不删除；不能再新增、登录或执行这些入口。`cc` 是 `claude` 的别名，不创建第二类账号。

## 并发、额度与任务生命周期

- **Web 运行槽位**：任务执行与额度刷新最多同时运行 3 项 job，额外请求进入最多 32 项的 FIFO 等待队列。等待项不持有账号租约；满队列返回 `queue_full`，不会无限创建进程。
- **额度子进程预算**：一个 Web 服务内的所有手动/自动刷新共享最多 3 路查询；单次 CLI 刷新也默认 3 路。相同账号、相同配额组的同时查询会合并；取消一名消费者不打断其他仍在等待的任务。
- **账号独占仍然有效**：跨账号可以并行，但同一账号受 `max_parallel` 与 SQLite 原子租约约束。三家 OAuth profile 均固定为 1；额度探测、认证和执行仍需竞争该账号的租约。忙碌时跳过本次探测，保留上次真实快照，不把“未查询”写成 0%。
- **排队不是自动重试**：队列只等待本服务的运行槽位，不会等待所有进程中的账号空闲。开始后账号忙碌或没有合格额度会明确失败；有副作用的任务不会静默换账号或重放。
- **取消与关闭**：可以取消排队项和运行项；关闭网页不停止任务，停止服务会取消该服务的任务并回收自有进程。已开始的执行取消后保留摘要；未开始的排队取消不伪造执行记录。
- **结果与隐私**：完整结果只在当前服务内存中保留最近 20 个完成项，运行项和等待项不被淘汰；持久历史不含 prompt/response，重启不恢复或自动重放任务。“复用输入”只使用当前页面内存，填回表单后仍需主动提交。

这些并发预算是**每个服务/CLI 进程**的上限，不是整机限流器；跨进程的账号独占由共享 SQLite 租约保证。其他同机客户端提交的任务会在页面低频同步，活跃时提高刷新频率；隐藏页面暂停轮询，后台执行不受影响。

## 本机服务命令

`seatmux`（或源码目录中的 `./seatmux.sh`）不带子命令默认执行 `start`。服务模式使用 systemd user unit；没有 systemd user manager 时，改用前台 `ui`。

```bash
seatmux start                         # 启动；默认端口 8765，并尝试打开浏览器
seatmux start --port 8766 --no-open   # 固定端口启动且不打开浏览器
seatmux stop
seatmux restart --no-open
seatmux status
seatmux status --json                 # 单行 JSON，适合脚本读取
seatmux logs                          # 查看最近 100 条服务日志
seatmux logs -f                       # 实时跟踪日志，Ctrl-C 结束查看
seatmux open                          # 打开已运行服务的普通 URL

seatmux autostart enable
seatmux autostart disable
seatmux autostart status
seatmux autostart enable --linger     # 明确授权后才请求 loginctl enable-linger
```

`seatmux start` / `restart` 的服务端口必须是 `1–65535`；只有前台 `seatmux ui --port 0 --no-open` 支持让系统选择空闲端口。日志使用系统 journal；`seatmux logs -f` 持续输出，不把跟踪内容累积到内存。

`autostart status` 只表示 unit 是否已启用，不等于已经验证过开机启动；`--linger` 会让用户服务在未登录时也能启动，必须由用户显式授权。管理台可被同机其他程序访问，因此“仅 loopback”不是同机进程之间的安全边界；不应通过反向代理或防火墙规则把它暴露到公网。

## 更新、恢复与数据目录

更新只针对当前安装方式，不会自动重启服务：

```bash
# 源码安装：工作树有修改时会拒绝更新；随后仅允许快进拉取并同步锁定依赖
./seatmux.sh update

# uv tool 安装：更新工具包（也可直接执行下一行）
seatmux update
uv tool upgrade seatmux

# 更新完成后必须显式重启
seatmux restart --no-open
```

源码更新固定执行 `git pull --ff-only` 与 `uv sync`；源码工作树 dirty 时直接拒绝，不会覆盖本地修改。`uv tool upgrade seatmux` 只适用于 uv tool 安装，不会替代源码 checkout 的更新。遇到短暂启动故障时，先查看 `seatmux status --json` 和 `seatmux logs`，再执行 `seatmux restart --no-open`；systemd unit 自带失败重启策略，但这不代替人工检查日志。

如果目标 user unit 已存在且不是 SeatMux 生成的 unit，`start` 默认拒绝覆盖；只有同时明确提供 `--adopt --home PATH --port PORT` 才会接管，并把原 unit 保存为相邻的 `.seatmux-backup*` 文件。需要回滚时先停止服务，将对应备份恢复为原 unit 文件，再执行 `systemctl --user daemon-reload` 和 `systemctl --user start seatmux-local.service`；不要删除备份，直到原服务恢复确认。

源码与账号状态完全分离，升级代码不会影响已有登录态：

| 项目 | 默认位置与说明 |
| --- | --- |
| **状态根目录** | `$XDG_DATA_HOME/seatmux`（默认 `~/.local/share/seatmux`），可通过 `SEATMUX_HOME` 或 `--home PATH` 指定。 |
| **认证数据** | 隔离账号（`managed`）的认证文件存放在状态目录下的 `profiles/` 中，请妥善保管，切勿打包分享或提交到 Git。 |
| **任务记录** | 任务摘要落盘于 SQLite；完整输出正文仅在当次 UI 服务内存中保留最近 20 条。 |
| **退出行为** | 关闭浏览器标签页不影响后台任务；停止 UI 服务会取消并回收该服务启动的任务。 |

## 支持范围

产品公开入口固定为三家；不因 PATH 中安装了其他 CLI 就自动扩大支持范围：

| Agent | 执行方式 | 账号隔离模式 | 官方配额查询 |
| --- | --- | --- | --- |
| **Antigravity (`agy`)** | 官方 ACP + personal OAuth | Linux `bwrap` 隔离（`managed`） | 支持（`/usage`，区分 `gemini` / `3p`） |
| **Claude Code（`cc` / `claude`）** | 原生 print JSON | `CLAUDE_CONFIG_DIR`（`managed`） | 暂不支持（需显式指定账号） |
| **Codex** | 原生 exec JSONL | `CODEX_HOME`（`managed`） | 暂不支持（需显式指定账号） |

这里的“支持”表示入口适配与隔离边界，不表示每个真实账号、模型或 CLI 版本均已验收。登录交互分为两类：

- **浏览器认证**：Claude Code、Codex。SeatMux 只委托官方 CLI，并把通过校验的官方授权 URL 交给浏览器；不伪造 OAuth、不接收密码、验证码、token 或 OAuth code。
- **官方终端 / TUI**：Antigravity；CC/Codex 也保留终端回退。必要确认和认证输入只在官方 CLI 中完成，凭据不搬运到 SeatMux。

Web 登录会话只在当前 UI 服务内存中保留；管理台本身使用普通 loopback URL，可跨标签页访问，服务重启后也可重新打开同一固定端口。

可通过以下命令查看本地环境与各 CLI 的安装检测状态：

```bash
./seatmux.sh agents list --json
./seatmux.sh doctor --agent agy --json
```

### 各 Agent 官方登录与配置入口

创建账号后运行 `./seatmux.sh accounts login <账号ID>`（或在界面点击 **官方登录**），SeatMux 会按下方映射拉起对应官方认证流程：

| Agent | 委托的官方命令 | 认证方式说明 |
| --- | --- | --- |
| **Claude Code** | `claude auth login --claudeai` | 独立 profile 的官方订阅 OAuth，不使用 Console API 计费 |
| **Codex** | `codex login` | 独立 profile 的官方 ChatGPT OAuth |
| **Antigravity** | `agy acp --login` | 使用 SeatMux 私有沙箱保留官方登录流程与认证持久化 |

只支持独立 `managed` OAuth profile。旧 `current` 登记与历史保留可读，但不再登录、查询或执行；不会修改宿主凭据或复制 token。请创建新 OAuth 账号，在官方页面重新授权：

```bash
./seatmux.sh accounts add --agent cc --name cc-oauth
./seatmux.sh accounts login cc-oauth
./seatmux.sh accounts verify cc-oauth --json
# Codex / agy 分别替换 --agent 为 codex / agy，使用各自独立账号名。
```

`oauth_profile_required`：新建独立账号；`auth_mode_forbidden`：认证不是允许的用户 OAuth；`oauth_config_conflict`：独立 profile 有 API/provider/ADC 或额外 credits 配置，需要修正普通配置后重验。缺登录时只在官方界面授权，勿粘贴 token/code 到 SeatMux。

> 已针对 `agy 1.5.20` 验证 Antigravity managed 隔离账号的登录持久化与 `A → B → A` 跨进程配额查询路径；这不代表其他 Agent、其他版本或全部真实账号任务已验收。

## 命令行无头执行

除了 Web 管理台，SeatMux 也可以直接作为上层 Agent 或自动化脚本的统一执行入口：

```bash
# 添加并登录账号
./seatmux.sh accounts add --agent codex --name coding1 --label "工作账号"
./seatmux.sh accounts login coding1

# 指定账号运行任务（返回单个 JSON）
./seatmux.sh run --agent codex --account coding1 --model MODEL_ID \
  --prompt "分析项目结构，不修改文件" --cwd /path/to/project --timeout 120 --json
```

对于支持配额选路的 Antigravity，可以使用 `--account auto` 自动挑选余量充足的可用账号：

```bash
./seatmux.sh quota refresh --agent agy --group gemini --json
./seatmux.sh run --agent agy --account auto --model GEMINI_MODEL_ID \
  --prompt-file task.txt --cwd /path/to/project --json
```

执行规则说明：
- **输入方式**：`--prompt`、`--prompt-file` 与 `stdin` 三者互斥。
- **配额组路由**：Antigravity 中 `gemini*` 模型归入 `gemini` 组，`claude*` / `gpt*` 归入 `3p` 组；按「5 小时窗口与每周窗口中的较小剩余比例」择优选号。
- **并发与故障保护**：默认单账号并发为 1（Antigravity `managed` 锁定为 1，防止认证文件撞写）；任务一旦启动不会中途换号重放，避免对工作区产生重复副作用。
- **标准返回**：`stdout` 仅输出单个 JSON（包含 `response`、`usage`、结构化 `error` 与 `native_exit_code`）。退出码：`0` 成功、`1` 任务失败、`2` 参数错误、`69` 缺少官方 CLI、`130` 用户取消。

> [!NOTE]
> `agy 1.5.20` 的 print 模式要求将任务文本作为命令行参数传入，因此即使通过 `--prompt-file` 或 `stdin` 传参，提示词仍会出现在子进程 `argv` 中，请勿在任务正文中直接粘贴密码或密钥。

## 安全机制

### 进程与凭证隔离

- **Antigravity (`managed`)**：仅靠修改 `HOME` 无法隔离系统 keyring（参见 [Antigravity issue #1610](https://github.com/google-antigravity/antigravity-cli/issues/1610)）。SeatMux 通过 Linux `bubblewrap` 隔离 `HOME`、XDG 目录、临时目录与 D-Bus 会话总线，不转发宿主浏览器或 keyring，确保登录、查配额与执行在同一隔离沙箱中运行；若系统禁用 user namespace 则直接拒绝启动，绝不悄悄回退宿主账号。
- **Claude / Codex (`managed`)**：分别通过官方环境变量 `CLAUDE_CONFIG_DIR` 与 `CODEX_HOME` 隔离配置目录。
- **目录权限**：profile 目录强制 `0700`，隔离子进程使用 `umask 0077`。

### 本机 Web 接口防护

- 服务仅监听 `127.0.0.1`，使用普通 URL，不生成或要求管理 token；校验 `Host`、`Origin` 与请求头，拒绝跨站浏览器请求。无跨域、通用 shell 执行或任意文件读取接口。
- 同机其他程序只要能访问该 loopback 端口即可调用管理 API；因此它不是同机进程隔离或凭据安全边界，绝不能暴露到公网。
- 启用严格 CSP 与纯文本 DOM 渲染，防止任务输出 XSS。
- 默认剥离其他账号认证环境变量与第三方端点覆盖变量，仅保留正常 HTTP(S) 出口代理。
- 禁止将 SeatMux 状态目录、profile、宿主凭证目录或系统根目录选作任务工作区。

> 上述隔离用于保护各账号认证状态不互相串写；执行任务时官方 CLI 仍具备对应工作区读写权限，请注意核查任务内容。

## 开发与测试

技术栈为 Python 3.11+、SQLite、FastAPI / Uvicorn 与原生 HTML/CSS/JavaScript（纯 CLI 模式无需加载 Web 依赖，无 Node 构建链）。

```bash
uv sync --frozen --extra web
.venv/bin/ruff check src tests
bash -n seatmux.sh
node --check src/seatmux/static/app.js
# 测试状态必须位于凭证目录之外；部分 Agent 环境会把 TMPDIR 指向受保护目录
export TMPDIR=/tmp
# 按批验证，避免一次启动整个测试库
.venv/bin/pytest -q tests/test_operations.py tests/test_jobs.py tests/test_verification.py
.venv/bin/pytest -q tests/test_web.py
.venv/bin/pytest -q tests/test_login.py tests/test_browser_login.py
.venv/bin/pytest -q tests/test_service.py tests/test_launcher.py tests/test_cli.py
.venv/bin/pytest -q tests/test_history.py tests/test_store.py tests/test_dynamic_accounts.py
.venv/bin/pytest -q tests/test_lifecycle.py tests/test_native.py tests/test_selector.py
.venv/bin/pytest -q tests/test_agy_isolation.py tests/test_agy_integration.py tests/test_acp.py

# 可选：指定本机 Chromium，使用临时 profile，不影响日常浏览器数据
SEATMUX_BROWSER=/path/to/chromium .venv/bin/pytest -q tests/test_browser.py tests/test_browser_concurrency.py
# 可选：设置 SEATMUX_SCREENSHOTS=/path/to/output 保留多任务流程的截图
```

测试套件使用临时状态目录与本地 fake CLI 进程，不会连接真实厂商接口或消耗模型额度。多任务浏览器流程还会验证排队取消、额度中间进度、复制/复用、慢请求不重叠和手机键盘交互。CI 单独安装 Chromium 并运行这两个浏览器测试；本地不会隐式下载浏览器。开发约定见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 贡献与反馈

欢迎在 [Issues](https://github.com/zhouguuyuan/SeatMux/issues) 提交问题或 PR。反馈 Bug 时请附上操作系统、SeatMux 与官方 CLI 版本以及脱敏后的报错信息，**切勿上传 profile、账号数据库或任何凭据**。

## License

[MIT](LICENSE) © SeatMux contributors

界面分区与视觉风格参考了 CPA 管理台，内部架构围绕官方 CLI 独立实现；本项目与各 Agent 厂商或 CPA 均无官方关联。
