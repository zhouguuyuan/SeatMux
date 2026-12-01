<div align="center">

# SeatMux

### 多账号，一个入口。

**官方 Agent CLI 的本机账号管理台、真实配额选路与无头任务入口。**

[![Checks](https://github.com/zhouguuyuan/SeatMux/actions/workflows/check.yml/badge.svg)](https://github.com/zhouguuyuan/SeatMux/actions/workflows/check.yml)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)

[快速开始](#快速开始) · [界面预览](#界面预览) · [支持范围](#支持范围) · [命令行](#一条命令执行任务) · [安全边界](#安全边界)

</div>

---

SeatMux 让你在一个本机管理台中**按需登记账号、打开官方登录、查看配额、执行与取消任务**。也能给上层 Agent 一个统一的 JSON 命令入口。

它运行你已安装的官方 CLI，**不把客户端变成反代，不接管 OAuth，不提取或搬运 token**。

> [!IMPORTANT]
> 当前是 **0.1 预览版，面向 Linux**。登记了适配入口，不等于每家服务都经过真实账号验收。请先阅读[支持范围](#支持范围)和[安全边界](#安全边界)。
>
> Antigravity 官方 FAQ 对消费者订阅的第三方包装与自动账号轮换存在限制。使用官方 CLI 和 OS 隔离**不能消除条款风险，也不能保证不封号**。

## 界面预览

深炭灰、分组导航、紧凑卡片，也支持浅色主题与手机布局。以下预览使用本项目自建的合成测试账号，**不是生产账号或真实模型生成验收**。

![SeatMux 官方登录页](docs/images/login-dark.png)

<details>
<summary>展开查看账号管理页</summary>

![SeatMux 账号管理页](docs/images/accounts-dark.png)

</details>

## 为什么用 SeatMux

| 能力 | 实际做什么 |
| --- | --- |
| **按需增加账号** | 没有固定槽位或数量上限，自动生成稳定 ID，支持中文名称、搜索、筛选与分页。 |
| **官方登录入口** | 点击提供商卡片的“＋”登记账号，再明确进入本机官方 CLI 登录；网页不收认证信息。 |
| **真实配额** | 使用官方 CLI 返回的数据，区分未知、查询失败、过期、忙碌和真实 0%，不把任务 token 当余额。 |
| **统一无头执行** | 提供 Agent、模型、账号、工作区和 prompt，返回单个 JSON；也可在页面查看完整结果或取消。 |
| **共享状态与并发控制** | Web 与 CLI 共用 SQLite 账号、配额和短事务租约，不建立两套选号器。 |
| **可解释的失败** | 批量操作逐项显示结果；没有能力、缺认证或无可用额度时明确报错，不悄悄换入口或重放任务。 |

## 快速开始

### 1. 准备环境

- Linux，已安装 **Git、Python 3.11+ 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)**。
- 自行安装想使用的**官方 Agent CLI**。SeatMux 不下载厂商 CLI，也不隐式运行 `npx -y`。
- Antigravity 独立账号还需要可用的 **bubblewrap / user namespace** 和官方 `agy`。Debian/Ubuntu 可自行安装 `bubblewrap`；若系统策略禁止 namespace，SeatMux 会拒绝隔离启动，不回退宿主账号。
- 一键打开官方登录终端需要本机图形会话及 `xdg-terminal-exec`；没有桌面环境时会给出可复制的 CLI 登录命令。

### 2. 拉取并启动

```bash
git clone https://github.com/zhouguuyuan/SeatMux.git
cd SeatMux
./seatmux.sh
```

首次运行安装 `uv.lock` 锁定的 Web 依赖，随后启动界面；以后同一条命令即可。启动脚本不自动下载 Python、浏览器或厂商 CLI，不自动创建账号、登录或提交模型任务。

不使用启动脚本也可以：

```bash
uv sync --frozen --extra web --no-dev
.venv/bin/seatmux ui
```

终端会打印类似 `http://127.0.0.1:8765/#token=…` 的**本次会话管理链接**并尝试打开浏览器。只绑定本机 loopback；链接不是 OAuth token，不要分享。页面读取管理令牌后会清理地址栏。

```bash
# 不自动打开浏览器；端口占用时可另选端口。
./seatmux.sh ui --port 8766 --no-open
```

### 3. 使用你的第一个账号

1. 打开 **官方登录**，点击对应 Agent 卡片的 **＋**。
2. 输入显示名称，确认账号模式；不支持独立隔离时不会默默改成默认会话。
3. 创建后点击 **官方登录**，由你在官方 CLI 的终端／浏览器流程中完成认证。
4. 回到 **配额管理**，明确点击刷新。查询成功代表最近访问可用，**不代表已核实 Google 邮箱身份**。
5. 在 **任务运行** 选择账号、实际模型 ID 与工作区，明确提交任务。

账号按需继续添加。已有账号可改名、启停或移除登记；**移除要确认、忙碌时拒绝、官方凭证保留，不会 logout**。

## 更新、停止与数据位置

```bash
# 先等待正在执行的任务结束，再在运行终端按 Ctrl+C。
git pull --ff-only
./seatmux.sh
```

启动脚本按新锁文件同步本项目依赖。源码和账号数据分离：更新代码不删除或搬迁登录态。

| 内容 | 默认位置／行为 |
| --- | --- |
| 账号状态 | `$XDG_DATA_HOME/seatmux`，未设置时为 `~/.local/share/seatmux`。 |
| 修改状态根 | `SEATMUX_HOME` 或全局参数 `--home PATH`，例如 `./seatmux.sh --home /private/seatmux ui`。 |
| 官方凭证 | managed profile 可能包含官方 CLI 自己保存的认证文件，**整个状态目录都是敏感目录**。 |
| 任务正文 | 完整结果只在本次服务内存中保留最近 20 项，不新增落盘；重启后无法从摘要恢复正文。 |
| 关闭标签页 | 任务继续运行；退出 UI 服务会取消并回收它自己启动的任务，不强行关闭你的官方登录终端。 |
| 卸载 | 停止服务后移除源码／本项目虚拟环境即可；不会自动删除官方账号数据。 |

不要打包分享状态根或 profile，不要把它们提交到 GitHub。源码仓库不含任何用户认证信息。

## 支持范围

**“有入口”“支持独立认证”“已做真实生成验收”是三件不同的事。**

| Agent | 执行方式 | 账号边界 | 剩余额度 |
| --- | --- | --- | --- |
| Antigravity | 官方原生 print JSON | Linux/bwrap managed，或显式 current | 官方 `/usage`，Gemini／3p |
| Claude Code | 官方原生 print JSON | `CLAUDE_CONFIG_DIR`，或 current | 未知，需指定账号执行 |
| Codex | 官方原生 exec JSONL | `CODEX_HOME`，或 current | 未知，需指定账号执行 |
| Gemini CLI、Cursor、Amp | 官方原生 print/exec | 当前仅 current | 未知 |
| Copilot、OpenCode、Qwen、Kimi、Droid、Goose、Kilo、DeepSeek Harness | 官方 ACP stdio + 官方 Python SDK | 当前仅 current | 未知 |

共登记 14 个适配入口，**不代表 14 家真实任务全部验收**。系统页和能力页不会把“存在命令／配置目录”冒充“认证成功”。

当前已在 `agy 1.5.20` 验证：空隔离环境不能复用宿主登录；用户完成两个官方登录后，A→B→A 三个新进程均能查询官方配额。这只证明各 profile 登录态可分别持久化，**不同 Google 身份、真实模型生成与其他厂商账号仍须各自验证**。

```bash
./seatmux.sh agents list --json
./seatmux.sh doctor --agent agy --json
```

`doctor` 只做安装／版本等诊断，不自动登录或执行真实生成。

## 一条命令执行任务

```bash
./seatmux.sh run --agent codex --account coding1 --model MODEL_ID \
  --prompt "分析项目，不修改文件" --cwd /path/to/project --timeout 120 --json
```

先通过界面创建并登录 `coding1`，或通过 CLI：

```bash
./seatmux.sh accounts add --agent codex --name coding1 --label "工作账号"
./seatmux.sh accounts login coding1
```

对于有官方真实配额的 Antigravity：

```bash
./seatmux.sh quota refresh --agent agy --group gemini --json
./seatmux.sh run --agent agy --account auto --model GEMINI_MODEL_ID \
  --prompt-file task.txt --cwd /path/to/project --json
```

- 也支持 stdin，`--prompt`／`--prompt-file`／stdin 为互斥输入方式。
- Gemini 模型对应 `gemini` 组，Claude/GPT 对应 `3p`；以五小时和每周窗口中较小的剩余比例选路。
- `auto` 只选择启用、额度已知且未过期、有并发空位的账号。未知额度不伪造成满额；没有官方额度接口的 Agent 请明确指定账号。
- 默认每账号一个任务；Antigravity managed 固定为 1，login/quota/run 共用占用，防止原生认证文件撞写。
- **任务开始后不会自动换账号重放**，避免重复改文件或造成其它副作用。
- stdout 只输出单个 JSON（交互登录除外），保留 `response`、`usage`、错误分类和原生退出码；未知费用不填成 0。
- 成功退出码 0，失败 1，参数错误 2，缺少程序 69，用户取消 130。

> [!NOTE]
> `agy 1.5.20` 的 print 调用需要将任务文本放进 argv；即使你从文件／stdin 输入，任务仍可能出现在 agy 子进程参数中。不要把密码或 token 放进任务。

## 安全边界

### 官方认证，不自建 OAuth

Antigravity managed 调用隔离环境中的官方 `agy acp --login`；认证输入输出直接交给原生终端。Web 不接收密码、OAuth code、token 或回调，不读取／复制官方凭证，不改机器码或系统 keyring。

仅更换 HOME 不足以隔离 keyring，参见 [Antigravity issue #1610](https://github.com/google-antigravity/antigravity-cli/issues/1610)。SeatMux 的 Linux/bwrap 路径隔离 HOME、XDG、临时目录和会话总线，不转发宿主浏览器/keyring；同一隔离器用于登录、配额和执行。缺隔离能力就失败，不隐式回退。

官方 CLI 在无 Secret Service 时可能采用文件型凭证存储；profile 目录 0700、隔离子进程 umask 0077，**不承诺系统 keyring 级别加密**。没有可靠身份回读时始终标记“身份未核实”。

### 本机管理接口

- 只监听 `127.0.0.1`，每次启动生成临时管理令牌。
- 校验 Host、Origin 和 API 请求头；无跨域、通用 shell、任意文件读取或凭证导入接口。
- CSP 与纯文本 DOM 渲染，账号名和任务输出不会成为 HTML。
- 不默认继承其它账号的认证变量或第三方模型端点覆盖；正常 HTTP(S) 出口代理可以保留。
- 工作区不能与 SeatMux 状态／任何账号 profile、宿主凭证目录或保留系统路径交叠。应选择项目目录，不要选择整个 HOME 或系统根目录。managed Antigravity 的 `.claude` 工作区例外使用下述受控视图，不取消认证隔离。
- `current` 是明确沿用默认会话，**不是独立账号隔离**，同一 Agent 只能登记一个 current 别名。

此隔离边界保护可信官方 CLI 的认证存储，不是运行恶意代码的完整沙箱。任务具备其工作区权限，仍要审查你交给 Agent 的操作。

### `.claude` 工作区（managed Antigravity）

`.claude` **根目录是默认隐藏、只读的合成视图**，不是宿主目录的完整副本。
不加 include 时仍能启动，但看不到宿主文件；通过重复 `--workspace-include` 选择可读写的子项目。
认证、settings 及备份、会话、历史和运行状态入口不能被 include 重新暴露。
在合成根新建文件会失败；请在已选择的子项目中新建文件，写入会持久化到该项目。

```bash
# 路径必须真实存在；模型ID使用本机官方目录中的值。
seatmux --home /path/to/seatmux-state run --agent agy --account auto \
  --model ACTUAL_MODEL_ID --cwd "$HOME/.claude" \
  --workspace-include skills --prompt '检查skills中的任务说明' --json

# 也可以直接选择.claude下的项目，排除其内部含秘密的配置目录。
seatmux --home /path/to/seatmux-state run --agent agy --account auto \
  --model ACTUAL_MODEL_ID --cwd "$HOME/.claude/my-project" \
  --workspace-exclude private-config --prompt '执行项目任务，不访问private-config' --json
```

- `--workspace-include RELPATH` 仅用于 `.claude` 合成根；普通项目直接使用 `--cwd`。
- `--workspace-exclude RELPATH` 可重复，隐藏已暴露项目内的**已存在**文件或目录；根视图中相对于 `.claude`，项目工作区中相对于项目。目录呈现为不可写的空目录，文件不可读或呈现为空，宿主原文件不变。配置目录整体排除可同时隐藏其中 live 配置与备份。
- 两者拒绝绝对路径、`..`、路径组件符号链接、重复/重叠项；exclude 必须落在已经暴露的项目内。缺失路径、敏感入口或不支持的后端/账号模式会返回结构化错误，不会忽略选项或回退未隔离运行。
- 显式暴露的项目内容可被 Agent 读写。此功能**不会自动识别项目中的任意秘密**；调用者必须排除其中敏感目录。子项目的选择不代表授权读取宿主认证或其它会话。
- `.claude` 仍不能作为 SeatMux state/profile 根；其它厂商凭证目录及系统保留路径的保护不变。现有 Web 和普通调用不传新字段即可保持兼容。
- 根目录为空是预期行为，不是文件丢失；先显式选择项目。迁回普通 `--cwd` 并移除 include 即恢复原工作区行为；需要回滚代码时反向提交该变更，不删除账号资料。

### 服务条款与费用

请遵守各厂商条款。尤其 [Antigravity 官方 FAQ](https://antigravity.google/docs/faq/) 对消费者计划的第三方 coding-agent 包装及自动账号轮换存在限制。SeatMux **不承诺安全绕封，不绕过风控，不自动启用收费 API、付费 fallback 或 overage**。

## 开发与验证

```bash
uv sync --frozen --extra web
mkdir -p .tmp
export TMPDIR="$(mktemp -d "$PWD/.tmp/pytest.XXXXXX")"

# 分批运行，每批不超过三个文件。
.venv/bin/pytest -q tests/test_history.py tests/test_store.py tests/test_web.py
.venv/bin/pytest -q tests/test_dynamic_accounts.py tests/test_cli.py
.venv/bin/pytest -q tests/test_selector.py tests/test_lifecycle.py tests/test_native.py
.venv/bin/pytest -q tests/test_agy_isolation.py tests/test_agy_integration.py tests/test_acp.py
.venv/bin/ruff check src tests
node --check src/seatmux/static/app.js

# 使用你已有的Chromium；全新临时profile，不访问默认浏览器账号。
SEATMUX_BROWSER=/path/to/chromium .venv/bin/pytest -q tests/test_browser.py
```

测试使用临时状态、合成配额和真实运行的 fake native/ACP 子进程，**不会登录真实厂商或调用真实模型**。浏览器验收覆盖八页导航、动态添加第六个账号、搜索分页和批量操作、配额、结果、取消及移动布局。CI 运行基础 fake 测试，不自动下载浏览器。

技术栈：Python、SQLite、FastAPI／Uvicorn、原生 HTML/CSS/JavaScript；无 Node 构建链、Docker 或远程 CDN 依赖。Web 为可选 extra，纯 CLI 不强制加载 Web 框架。

## 贡献与反馈

欢迎通过 [Issues](https://github.com/zhouguuyuan/SeatMux/issues) 报告问题或提交 PR。请说明操作系统、SeatMux／官方 CLI 版本、脱敏后的命令和错误；**不要上传 profile、账号数据库、token、完整认证日志或私有任务正文**。

新增适配应同时说明执行入口、认证隔离边界、配额来源和实际验证范围；不把 SDK 事件、命令存在或配置目录差异当成真实账号验收。

## License

[MIT](LICENSE) © SeatMux contributors。

界面布局参考 CPA 管理台的功能分区与视觉风格，代码按 SeatMux 的官方 CLI 架构独立实现；本项目不是 CPA 或任一 Agent 厂商的官方产品，不代表它们背书。
