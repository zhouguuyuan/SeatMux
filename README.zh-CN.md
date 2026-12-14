<div align="center">

# SeatMux

### 多账号，一个入口。

**官方 Agent CLI 的本机账号管理台、真实配额选路与无头任务入口。**

[![Checks](https://github.com/zhouguuyuan/SeatMux/actions/workflows/check.yml/badge.svg)](https://github.com/zhouguuyuan/SeatMux/actions/workflows/check.yml)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)

[快速开始](#快速开始) · [界面预览](#界面预览) · [Agent 接入](docs/AGENT.md) · [部署与维护](docs/deployment.md) · [参与共建](docs/community.md) · [支持范围](#支持范围) · [English](README.md)

</div>

---

SeatMux 在本机提供一个统一入口，用来**登记多个官方 Agent CLI 账号、调起官方登录、刷新真实配额并执行/取消无头任务**，同时也提供给上层脚本或 Agent 调用的 JSON CLI。

生成任务直接交给本机官方 CLI，认证、OAuth 回调与凭据刷新沿用官方流程。额度默认通过独立只读快速路径查询：仅在进程内读取所选账号的官方 access token，访问对应官方服务；也可切换为完全由官方 CLI 读取凭据的兼容模式。

**供调度 agent 一键调用**：`seatmux gateway`（源码用 `./seatmux.sh gateway`）启动同一个本机服务；完整子任务调用 `POST /v1/tasks`，模型/函数工具轮调用 `POST /v1/chat/completions`。账号可用性、额度刷新、选号和租约封装在内部，外部不必先查询或轮询，也不维护复杂粘滞。原有 JSON CLI 保留；能力与支持边界见 `seatmux schema` 和 [Agent 接入指南](docs/AGENT.md)。

> [!IMPORTANT]
> 当前为 **0.1 预览版（面向 Linux）**，只支持 **Antigravity（`agy`）、Claude Code（`cc` / `claude`）、Codex**。安装、官方登录态、远程额度与真实任务成功分别显示，不把其中一项冒充全部验收；边界详见[支持范围](#支持范围)。
>
> 使用 Antigravity 等消费者订阅服务时请遵守厂商服务条款（如 [Antigravity FAQ](https://antigravity.google/docs/faq/) 对第三方包装与自动账号轮换的限制）。进程/目录隔离仅用于本机多账号边界，不改变厂商规则约束。

## 界面预览

工作台直接呈现输入与回复，账号通过浏览器连接，额度在后台逐项更新。支持深浅主题与手机布局。以下截图全部使用合成演示数据，不代表真实账号额度或厂商实机验收。

![SeatMux 工作台直接显示回复](docs/images/ux-workbench-dark.png)

![SeatMux 浏览器连接完成](docs/images/ux-connected.png)

<details>
<summary>展开查看并行额度、浅色主题与移动端</summary>

![SeatMux 额度逐项更新：前三项完成、后三项仍在查询](docs/images/ux-quota-progress.png)

![SeatMux 浅色工作台](docs/images/ux-workbench-light.png)

![SeatMux 手机工作台](docs/images/ux-mobile.png)

</details>

## 核心特性

| 能力 | 说明 |
| --- | --- |
| **按需管理多账号** | 不限槽位数量，自动生成稳定 ID，支持中文别名、搜索、筛选、分页与批量启停。 |
| **浏览器连接账号** | 点击「连接账号」自动创建独立账号并打开官方授权页，授权后自动核验并显示已连接；无需复制命令、授权码或 token。 |
| **真实配额选路** | Antigravity 官方分组摘要快速直查，兼容官方 CLI `/usage`；明确区分未知、失败、过期、忙碌与 0% 耗尽状态。 |
| **同页输入与回复** | 多行输入、Enter 换行、Ctrl/Cmd+Enter 发送；回复正文自动显示，可停止、复制或重新编辑，不必打开任务详情。默认 8 路生成并行、最多 32 项生成排队，检查预算独立可调。 |
| **自动并行额度** | 先显示缓存，缺失或过期时后台自动查询；跨账号默认 3 路，完成一项即更新一项，不让慢账号挡住其它结果。 |
| **统一无头执行** | 传入 Agent、模型、账号、工作区与 prompt 即可输出标准 JSON；Web 与 CLI 共享执行和额度操作层。 |
| **状态共享与并发锁** | Web 与 CLI 共用同一份 SQLite 状态与短事务租约，保证并发调度一致。 |
| **清晰失败语义** | 缺少隔离能力、未登录或无可用额度时直接报错返回，不静默回退宿主会话或重放有副作用的任务。 |

## 快速开始

### 1. 环境准备

- **Linux**，已安装 **Git**、**Python 3.11+** 与 **[uv](https://docs.astral.sh/uv/getting-started/installation/)**。
- 按需自行安装官方 Agent CLI（SeatMux 不代下载或隐式调用 `npx -y`）。
- 使用 **Antigravity (`agy`)** 独立账号隔离时，需本机可用的 **`bubblewrap` (`bwrap`)** 与 user namespace。
- 默认在本机浏览器完成官方 OAuth 授权，无需打开终端或复制授权码。浏览器需与 SeatMux 在同一台机器，以便官方 loopback 回调到达客户端；仅高级备用终端流程需要 `xdg-terminal-exec`。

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

1. 点击 **连接账号**，选择 Agent，可选填一个方便辨认的备注，然后点击连接。
2. 在自动打开的官方授权页选择账号并同意；页面会自动检查连接并显示 **已连接**。不需要复制命令、授权码或凭证。若浏览器阻止弹窗，点击向导中的 **打开授权页面** 即可继续。
3. **额度** 会先显示已有读数，再在后台并行更新缺失或过期的数据，各账号完成后立即更新。**刷新全部** 可随时强制重查；查询失败、尚未查询与真实零余额分别显示。
4. 在 **工作台** 选择账号和模型，输入多行内容后点击 **发送**，或按 `Ctrl/Cmd+Enter`。`Enter` 只换行，正文会直接显示在输入区下方，无需再打开任务详情。工作区与超时设置可在更多选项中调整。

授权页中的官方登录、同意和 MFA 仍由你完成。SeatMux 只跟踪本次官方登录会话，凭证由官方客户端保存在独立账号目录中，后续刷新沿用官方机制；网页不接收或显示 token，也不读取其它浏览器账号的 cookie。

已有账号支持随时改名、启停或移除登记（移除仅删本地登记记录，保留官方凭证目录，不会主动执行 logout）。

## 官方登录态验证

登录和验证均委托三家本机官方 CLI，不读取或搬运认证文件：

```bash
./seatmux.sh doctor --json                     # 只检测三家安装与版本
./seatmux.sh accounts verify <账号ID> --json     # 检查明确账号，不生成内容
./seatmux.sh accounts list --json               # 查看共享验证摘要
```

在 **系统** 页点击“检测官方 CLI”；在 **账号** 页点击“验证登录态”，结果自动同步到账号卡片。浏览器授权完成后也会自动核验；只有核验通过才显示已连接，打开授权页本身不表示登录成功。

- **CC**：只接受独立 `CLAUDE_CONFIG_DIR` 的官方 `claude.ai` 订阅 OAuth、first-party provider 与匹配的 profile；API key、helper、Console/第三方和环境 token 注入均不接受。
- **Codex**：只接受独立 `CODEX_HOME` 的官方 ChatGPT 登录；执行忽略用户 provider 配置、固定官方 provider，不转发可能含掩码密钥的原始状态输出。
- **agy**：官方 ACP 明确选择 `oauth-personal`，在同一进程认证成功后才发送任务；不选择 API/ADC/Cloud 企业按量路径，不使用额外 credits。`/usage` 只用于额度观测，不再作为 OAuth 类型证明。新版 `/usage` 明确以 `window` 声明账号只有 weekly 窗口时，按实际声明选路，不虚构 5h；旧格式没有完整窗口声明时仍保留残缺数据并拒绝自动选路。
- 每次执行在交付业务 prompt 前重新检查实际 OAuth；未知、非 OAuth 或配置冲突会阻止任务，不静默换账号或回退 API。`--allow-env` 不再允许放行认证变量。
- 验证摘要只保存状态、策略、检查时间、方式、退出码与安全错误；5 分钟后显示过期。它只用于展示，不作为任务执行许可证。旧策略成功需重新核验，旧 API 结果不能显示为可用 OAuth。
- 本地 CLI 报告已登录不证明远程凭据仍有效、账号身份归属或真实生成成功。能力页的“最近任务成功”来自运行摘要并附时间，不是永久认证保证；CC/Codex 不伪造剩余额度。
- 旧版本退出支持的 Agent 登记和历史保留可读，凭据不删除；不能再新增、登录或执行这些入口。`cc` 是 `claude` 的别名，不创建第二类账号。

## 并发、额度与任务生命周期

- **独立运行预算**：默认 8 路生成、32 项生成排队；检查独立默认 3 路、64 项检查排队。生成占满不阻止核验或查额度；每类 FIFO，满队列返回 `queue_full`。系统页可持久化调整预算，没有写死的 3/8 路上限；请按主机内存与官方限流配置，不表示可以无限拉起进程。降低预算不杀在途任务。
- **共享额度观测**：同账号 Gemini/3P 查询共享一次官方额度观测（快速 HTTP 或 CLI `/usage`），同时更新两组缓存；相同账号核验也合并在途检查。手动、周期和任务选路复用检查预算；取消一名消费者不打断其他仍在等待的任务。官方未返回某组时显示 `quota_group_unavailable`，不是 0%。失败保留上次窗口并标注检查错误，不伪造新的有效观测；查询到 0% 是查询成功、额度耗尽。
- **账号任务并发与维护互斥**：agy 新账号默认 `max_parallel=0`（unlimited）；正整数为显式限额。账号详情或 `seatmux --home <state> accounts set-parallel NAME unlimited` 可修改，旧账号不静默改值。agy 核验、CLI 额度和生成使用私有会话视图并行，HTTP 额度直查仅只读所选 profile；检查不消耗生成槽，真正的 `auth` 登录仍独占。Claude/Codex profile 保持单进程。CLI 凭证原位挂载、直查凭据不复制，账号状态代际阻止旧检查覆盖重登录结果；忙碌或未查询不等于耗尽。
- **服务端周期检查**：默认每 30 秒扫描到期摘要（核验 TTL 5 分钟，额度 TTL 2 分钟），关闭网页仍有效；异常退避，未登录/缺失 profile 不反复探测额度、不弹 OAuth 浏览器。只有显式登录操作开启授权页。批量栏支持核验所选、刷新所选，账号页可核验全部。
- **快速只读额度**：默认 `quota_transport=auto`，对有效 consumer OAuth 直接查询与 CLI 对照过的官方 `daily-cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary`，跳过完整 CLI 启动；使用原有代理，固定端点、禁止重定向和拒绝后重试，返回来源为 `official-quota-http`。只读所选账号的规范凭据文件，不读取宿主账号、不复制凭据、不使用 refresh token、不记录请求 headers 或原始响应。过期/不兼容凭据交回官方 CLI 兼容查询及维护，缺少凭据不自动弹登录；401/403/429、安全拒绝和未知响应明确报错，不切身份/主机碰运气。不能用另一个服务返回的默认 100% 代替真实额度。
- **延迟口径与回滚**：列表缓存响应不是新查询成绩，手动刷新等待新的官方观测；网络波动仍可能超过 1 秒，不承诺固定延迟。系统页可选择「仅官方 CLI」，或使用下面的 settings 命令回滚；CLI 模式下 SeatMux 完全不读取 token。CLI 额度子进程保留 `AGY_CLI_DISABLE_AUTO_UPDATE=true` 减负，不修改全局配置、普通生成或显式更新。该接口不是稳定公开 API，目前对照验证的是 `agy 1.5.20` 的 consumer 协议；上游变更或未知结构须保持失败/未知，不保证长期兼容。接口依据见 [CPA 分组摘要讨论](https://github.com/router-for-me/CLIProxyAPI/issues/3876)，并发设计参考 [CPA 自动刷新](https://github.com/router-for-me/CLIProxyAPI/blob/main/sdk/cliproxy/auth/auto_refresh_loop.go)；不引入 CPA 的凭据导入或生成代理。

```bash
# 与服务使用同一状态目录；运行中的服务下次扫描加载 CLI 设置，系统页保存则立即生效。
seatmux --home <state> settings --task-parallelism 12 --check-parallelism 4 --health-interval 30
seatmux --home <state> settings --json
# 禁用凭据读取：只通过官方 CLI 查询额度（速度取决于官方 CLI 冷启动）。
seatmux --home <state> settings --quota-transport cli
# 恢复快速只读额度查询：
seatmux --home <state> settings --quota-transport auto
# 恢复默认预算：task_parallelism=8、check_parallelism=3、task_queue_limit=32、check_queue_limit=64。
```
- **排队不是自动重试**：队列只等待本服务的运行槽位，不会等待所有进程中的账号空闲。开始后账号忙碌或没有合格额度会明确失败；有副作用的任务不会静默换账号或重放。
- **工具权限**：agy ACP 在 Web 工作台请求工具权限时，任务卡片显示完整请求和「仅允许这一次 / 拒绝」，决定后继续同一会话，不重放任务。等待授权也计入任务超时，可以直接停止。CLI 无交互时默认不授权；可用 `seatmux run --agent agy … --allow-tool web_search` 显式允许本次任务使用精确工具名（以权限错误的 `tool` 字段为准，可重复传入，不支持通配符）。HTTP `/v1/tasks` 对应可选 `allowed_tools: ["web_search"]`，同样只作用于本次 agy 任务。不会自动放行未知工具或改成永久授权。模型消息接口只允许调用方声明的 MCP 中继，原生文件/终端权限仍拒绝。
- **取消与关闭**：可以取消排队项和运行项；关闭网页不停止任务，停止服务会取消该服务的任务并回收自有进程。已开始的执行取消后保留摘要；未开始的排队取消不伪造执行记录。
- **结果与隐私**：完整结果只在当前服务内存中保留最近 20 个完成项，运行项和等待项不被淘汰；持久历史不含 prompt/response，重启不恢复或自动重放任务。“重新编辑”只使用当前页面内存，填回表单后仍需主动发送，不会自动重放请求。
- **断线恢复**：页面恢复连接后会自动补齐缺失的账号、Agent 与工作区信息，并重新读取选中任务尚未取得的回复，不覆盖正在编辑的输入。若显示“发送状态未确认”，先检查本次会话记录或刷新状态；请求可能已被接受，再次发送可能重复执行。服务重启或记录淘汰后，尚未读取的正文不能从历史恢复。

Web/额度查询预算是**每个服务/CLI 进程**的上限，不是整机限流器，也不是默认 `gw.sh sub` 的总并发上限；共享 SQLite 租约统一账号限额与维护互斥。unlimited 不等于无界拉起进程，调用方仍按现场 CPU/RAM/swap 和官方额度决定实际批次。其他同机客户端提交的任务会在页面低频同步，活跃时提高刷新频率；隐藏页面暂停轮询，后台执行不受影响。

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
| **Antigravity (`agy`)** | 官方 ACP + personal OAuth | Linux `bwrap` 隔离（`managed`） | 支持（只读直查 / CLI `/usage`，区分 `gemini` / `3p`） |
| **Claude Code（`cc` / `claude`）** | 原生 print JSON | `CLAUDE_CONFIG_DIR`（`managed`） | 暂不支持（网关按认证与空位自动选号，不虚构额度） |
| **Codex** | 原生 exec JSONL | `CODEX_HOME`（`managed`） | 暂不支持（网关按认证与空位自动选号，不虚构额度） |

这里的“支持”表示入口适配与隔离边界，不表示每个真实账号、模型或 CLI 版本均已验收。登录交互分为两类：

- **默认浏览器认证**：Antigravity、Claude Code、Codex。SeatMux 委托官方 CLI，将通过校验的官方授权 URL 交给浏览器；回调与凭证交换仍由官方客户端处理，不伪造 OAuth，不向 Web 返回密码、验证码、token 或 OAuth code。
- **备用官方终端**：保留在连接向导的高级选项中；仅在浏览器流程不可用时使用。必要确认和认证输入只在官方 CLI 中完成，凭据不搬运到 SeatMux。

Web 登录会话只在当前 UI 服务内存中保留；管理台本身使用普通 loopback URL，可跨标签页访问，服务重启后也可重新打开同一固定端口。登录响应丢失时，页面会通过 `GET /api/accounts/{name}/login` 找回该账号的活动会话；刷新页面后再次点击浏览器认证也会复用已有会话，不重复启动进程。已结束或服务重启前的会话不会作为活动会话恢复。备用终端在启动器仍运行时按账号去重，认证互斥继续由官方 CLI 入口的账号租约负责。

Antigravity 1.5.x 会先检查 `DISPLAY`，再调用 `xdg-open`（[上游问题 #1580](https://github.com/google-antigravity/antigravity-cli/issues/1580)）。SeatMux 仅在挂载私有浏览器交接助手的登录进程中设置专用 `DISPLAY` 标记，让官方授权地址交给同机浏览器；不挂载显示 socket、不暴露宿主桌面或 keyring，普通任务不设置此标记。复用现有助手即可保留官方 loopback 回调，无需采用[终端授权码中继方案](https://github.com/pingdotgg/t3code/pull/38386)。若再次出现 `No browser is available here`，请重启加载旧代码的 SeatMux 服务后重新连接。此路径已用 `agy 1.5.27` 验证授权地址与取消清理；账号授权成功仍须由用户完成官方页面并通过登录态检查。

可通过以下命令查看本地环境与各 CLI 的安装检测状态：

```bash
./seatmux.sh agents list --json
./seatmux.sh doctor --agent agy --json
```

### 各 Agent 官方登录与配置入口

Web 端点击 **连接账号** 即自动创建并登录；已有账号可在卡片上点击 **浏览器认证**。CLI 仍可使用 `./seatmux.sh accounts login <账号ID>`。默认浏览器流程委托如下：

| Agent | 委托的官方命令 | 认证方式说明 |
| --- | --- | --- |
| **Claude Code** | `claude auth login --claudeai` | 独立 profile 的官方订阅 OAuth，不使用 Console API 计费 |
| **Codex** | `codex login` | 独立 profile 的官方 ChatGPT OAuth |
| **Antigravity** | `agy acp` → `initialize` → `authenticate(oauth-personal)` | 官方浏览器 OAuth；凭证持久化到该独立账号目录，不发送业务 prompt；`acp --login` 仅作终端备用 |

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

对于支持配额选路的 Antigravity，可以使用 `--account auto` 自动刷新过期配额并挑选余量充足的可用账号，无需先手动刷新：

```bash
./seatmux.sh run --agent agy --account auto --model GEMINI_MODEL_ID \
  --prompt-file task.txt --cwd /path/to/project --json
# 可选诊断，而非每次执行的前置步骤：
./seatmux.sh quota show --agent agy --group gemini --json
```

执行规则说明：
- **输入方式**：`--prompt`、`--prompt-file` 与 `stdin` 三者互斥。
- **配额组路由**：Antigravity 中 `gemini*` 模型归入 `gemini` 组，`claude*` / `gpt*` 归入 `3p` 组；按官方实际声明的额度窗口中的最小剩余比例择优选号；传统双窗口格式仍要求完整，只有明确声明的单 weekly 套餐可单窗口准入。
- **并发与故障保护**：agy 新账号默认 unlimited，现有账号由持久化 `max_parallel` 决定；私有会话视图隔离 conversations/恢复/daemon，所选账号认证存储原位挂载，不读取或复制 token，安装身份与静态配置保持。登录维护独占；任务一旦启动不会中途换号重放，避免重复副作用。
- **标准返回**：`stdout` 仅输出单个 JSON（包含 `response`、`usage`、结构化 `error` 与 `native_exit_code`）。退出码：`0` 成功、`1` 任务失败、`2` 参数错误、`69` 缺少官方 CLI、`130` 用户取消。

> [!NOTE]
> agy 生成走官方 ACP，在同一进程 `initialize → authenticate(oauth-personal) → new_session → prompt`，不回退 print/API。官方 ACP 将 `gemini-4-hydrogen-medium` 表示为 `model=gemini-4-hydrogen` 与 `thought_level=medium`；只有两项均被声明且设置回执确认时才发送 prompt，实际设置保留在 `model_config`，不会换成其它模型或默认 high。结果保留 `protocol/stop_reason/auth_method/process_cleanup/native_exit_code`：仅正常 `end_turn`、无错误/权限拒绝且子进程已回收才成功。自然退出记录 `exited/0`；确需受控 SIGTERM 时记录 `terminated/-15`，不伪造成 0。任意负退出、崩溃、超时或缺少完成证据均不算成功。任务正文仍不得粘贴密码或密钥。

### 网关原生模型会话

`seatmux --home <state> model-session` 是网关使用的交互式 NDJSON 接口，不另起常驻服务：

- stdin 首条 `start` 提供 `model/prompt/tools/timeout`；之后只接受带原工具 ID 的 `tool_result` 或 `cancel`。
- stdout 输出 `ready/text/tool/usage/done/error` 事件，stderr 仅诊断。`tool` 挂起等待调用方执行结果；不会自行运行调用方的文件或 Shell 工具。
- 官方 ACP 与 MCP 中继复用现有官方额度刷新、原子租约、personal OAuth 和进程隔离。桥接仅挂载本次私有临时目录，不挂载用户项目；只允许连接本进程注册的 MCP 中继，其他原生工具权限仍拒绝。真正业务操作必须经过调用方的原生权限系统。
- 工具轮保持同一账号/会话；EOF、取消、超时或终态均回收本次进程并释放租约，执行后失败不换号重放。终态保留真实原生退出码与清理事实。

SeatMux 的离线协议与权限测试位于 `tests/test_messages_bridge.py`；请使用 `/tmp` 下的临时状态，避免将 OAuth fixture 写入宿主凭据目录。外部调度器的消费与端到端结果须在对应集成中单独验证，协议替身测试仅说明本项目的接口行为。

## 安全机制

需要精确选择项目可见范围时，managed Antigravity 的 CLI 支持 `--workspace-include` 与 `--workspace-exclude`，OAuth ACP 执行沿用相同挂载限制。`.claude` 根目录默认呈现隐藏、只读的合成视图；项目须显式选择，敏感配置与会话入口保持保护。参数、路径限制和示例见[工作区挂载指南](docs/workspace-isolation.md)。

### 进程与凭证隔离

- **Antigravity (`managed`)**：仅靠修改 `HOME` 无法隔离系统 keyring（参见 [Antigravity issue #1610](https://github.com/google-antigravity/antigravity-cli/issues/1610)）。SeatMux 通过 Linux `bubblewrap` 隔离 `HOME`、XDG 目录、临时目录与 D-Bus 会话总线，不转发宿主浏览器或 keyring，确保官方 CLI 的登录、额度查询与执行在同一隔离沙箱中运行；快速额度直查在 SeatMux 进程内只读所选规范 profile，保留账号/配置/路径检查，不启动或绕过沙箱。CLI 若被系统禁止 user namespace 则直接拒绝启动，绝不悄悄回退宿主账号。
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
