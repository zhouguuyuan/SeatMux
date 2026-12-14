<div align="center">

# SeatMux

**让账号连接、额度与任务，在一处清晰呈现。**

面向官方 Agent CLI 的本机账号与任务工作台，共享 Web 和 JSON 接口。

[![Checks](https://github.com/zhouguuyuan/SeatMux/actions/workflows/check.yml/badge.svg)](https://github.com/zhouguuyuan/SeatMux/actions/workflows/check.yml)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)

[快速开始](#快速开始) · [支持范围](#支持范围) · [Agent 接入](docs/AGENT.md) · [使用指南](docs/usage.zh-CN.md) · [English](README.md)

</div>

SeatMux 为 Linux 开发者提供统一的本机入口：通过官方流程连接独立账号，检查认证与受支持的额度信息，执行、查看和取消任务。Web 与 JSON CLI 共享账号登记、观测状态和执行层。

## 为什么选择 SeatMux

- **连接过程看得见。** 从官方浏览器授权开始，用清晰备注区分账号，分别查看连接、额度和任务状态。
- **额度有来源，也有时效。** 明确区分最新读数、过期观测、未知值与真实耗尽。
- **输入与结果在同一页。** 工作台直接展示回复，支持取消、复制和重新编辑；脚本可以调用相同执行层。
- **账号状态各自独立。** 官方客户端在独立 profile 中管理认证，租约协调并发访问。
- **结果可以交给程序。** JSON 保留回复、已报告用量、结构化错误与原生退出信息。

## 界面预览

![SeatMux 深色工作台与同页回复](docs/images/ux-workbench-dark.png)

*截图使用合成演示数据，展示界面布局，不代表真实账号额度或厂商实机验收。*

<details>
<summary>查看浅色主题、账号连接与手机布局</summary>

![浅色工作台](docs/images/ux-workbench-light.png)
![账号连接](docs/images/ux-connected.png)
![手机布局](docs/images/ux-mobile.png)

</details>

## 快速开始

准备 **Linux、Git、Python 3.11+ 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)**，并单独安装目标官方 CLI。Antigravity 的独立账号隔离还需要可用的 **bubblewrap（`bwrap`）与 user namespace**。

```bash
git clone https://github.com/zhouguuyuan/SeatMux.git
cd SeatMux
./seatmux.sh ui --port 0 --no-open
```

启动器首次运行会同步锁定依赖，并以前台模式提供控制台。打开终端输出的**实际本机 URL**：

1. 点击 **连接账号**，选择 Agent，在同一台机器的浏览器完成官方授权。
2. 等待登录态核验；受支持的额度查询单独更新。
3. 在工作台选择账号、可用模型和工作区，检查任务内容后发送，回复会显示在同一页。

登录与 MFA 由官方客户端处理。真实任务可能读写选定工作区并消耗模型额度，请核对原生权限。按 `Ctrl+C` 停止前台服务并取消该服务管理的任务。

需要持久服务时，可在支持 systemd 用户服务的主机使用 `./seatmux.sh start`。安装方式、状态目录、更新与回滚统一见[部署指南](docs/deployment.md)。

## 支持范围

当前为 **面向 Linux 的 0.1 预览版**；适配器支持范围与每个账号、模型和 CLI 版本的真实兼容性需分别确认。

| 客户端 | 执行方式 | profile 隔离 | 额度信息 |
| --- | --- | --- | --- |
| Antigravity（`agy`） | 官方 ACP + personal OAuth | Linux bubblewrap | 支持官方观测，区分 `gemini` / `3p` |
| Claude Code（`cc` / `claude`） | 原生 print JSON | `CLAUDE_CONFIG_DIR` | 剩余额度当前不可读 |
| Codex | 原生 exec JSONL | `CODEX_HOME` | 剩余额度当前不可读 |

安装、登录、额度查询和实际任务完成分别记录。版本相关的实测范围见[详细支持说明](docs/usage.zh-CN.md#支持范围)。

## 接入脚本与 Agent

已有获准使用的账号后，可检查登记与接口契约：

```bash
./seatmux.sh accounts list --json
./seatmux.sh schema
```

真实执行需提供实际的账号、模型与项目路径，示例和 HTTP 契约见[Agent 接入指南](docs/AGENT.md)。通过 `seatmux gateway` 启动的入口继续复用同一服务与账号操作层。

## 隐私、权限与限制

- **服务留在本机。** 只监听 loopback；同机进程仍可访问管理接口，请勿暴露到公网。
- **认证沿用官方流程。** 回调、凭据交换与刷新由官方客户端处理，网页不接收 token 或授权码。
- **额度传输方式明确。** Antigravity 默认快速路径只在内存中读取所选 profile 的 access token，查询官方额度；可切回仅官方 CLI 模式。上游接口兼容性需持续确认。
- **工作区范围由调用者选择。** profile 隔离保护认证边界；真实任务的文件操作仍需授权。managed Antigravity 还支持[显式工作区挂载](docs/workspace-isolation.md)。
- **避免重复副作用。** 已开始的任务不会静默换账号重放，取消不能撤销已完成修改。完整正文仅在当前服务的有界内存中保留。

厂商条款始终适用，包括 [Antigravity 对第三方包装与自动账号轮换的限制](https://antigravity.google/docs/faq/)。SeatMux 由社区独立维护。详细登录策略、并发与额度语义见[使用指南](docs/usage.zh-CN.md)。

## 一起改善首次使用体验

欢迎改进连接说明、补充可复现的状态夹具，或完善界面可访问性。[贡献指南](CONTRIBUTING.md)说明开发检查，[共建建议](docs/community.md)提供小范围起点。

[报告问题或提出建议](https://github.com/zhouguuyuan/SeatMux/issues/new/choose)时，请只提供脱敏版本与复现步骤，保留账号 profile、数据库、凭据和私人任务的隐私。

## 许可证

源码采用 [MIT](LICENSE)。界面信息组织参考 CPA 管理台，官方 CLI 执行架构独立实现。
