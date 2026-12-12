"""从现有 CLI 定义生成只读调用契约，不探测安装、凭据或远程状态。"""

from __future__ import annotations

import argparse
from dataclasses import fields
from pathlib import Path

from seatmux import __version__
from seatmux.adapters.registry import AGENTS, ALIASES
from seatmux.models import RunResult
from seatmux.protocol import capabilities

_HINTS = {
    "invalid_arguments": "查看 seatmux schema 或对应子命令 --help；--home 必须放在子命令前。",
    "unknown_agent": "运行 seatmux schema 查看 agent 名称与别名。",
    "model_required": "agy auto 选路需要 --model；使用已确认的官方模型 ID。",
    "unknown_quota_group": "确认模型的官方配额组；agy 支持 gemini 与 3p，不猜测未知模型归属。",
    "prompt_required": "通过 --prompt、--prompt-file 或 stdin 提供非空任务；不要同时使用多个来源。",
    "prompt_file_error": "检查任务文件是否可读且为 UTF-8；也可通过 --prompt 或 stdin 提供任务。",
    "invalid_cwd": "--cwd 必须是存在的项目目录，不得使用根目录、状态目录或凭据目录。",
    "invalid_timeout": "--timeout 的单位为秒，必须是有限正数，包含选号、核验与执行耗时。",
    "account_not_found": "运行 accounts list --agent AGENT --json 查询同一 --home 下的账号 ID。",
    "account_agent_mismatch": "运行 accounts list --agent AGENT --json，选择属于该 agent 的账号 ID。",
    "account_disabled": "查看 accounts list；账号已停用，不自动改用其他账号。",
    "account_busy": "账号达到并发上限或正在维护；不要提升限额绕过维护，也不要重放已开始的任务。",
    "no_eligible_account": "网关已处理内部选号，agy 已处理过期刷新；诊断时查看 accounts list 与 quota show，未知、忙碌不等于耗尽。旧 run CLI 的 CC/Codex 需显式账号。",
    "no_available_account": "按返回的账号核验原因修正官方登录或 profile 配置；不要传入 token 或把认证失败当作额度耗尽。",
    "agent_not_installed": "运行 doctor --agent AGENT --json 查看安装情况；由用户安装官方 CLI，不自动下载。",
    "oauth_profile_required": "使用独立 managed OAuth 账号；通过 accounts add 和 accounts login 走官方授权，不复制凭据。",
    "auth_mode_forbidden": "只允许官方个人订阅 OAuth；不要改用 API key、付费回退或粘贴凭据。",
    "oauth_config_conflict": "请用户修正独立 profile 的认证配置并重新核验；不要注入 token 或绕过检查。",
    "auth_isolation_unavailable": "恢复受支持的账号隔离环境；不要回退宿主登录态或关闭隔离。",
    "permission_required": "本任务未授权该工具或原生代理未提供一次性允许选项；agy 完整任务可用 --allow-tool '*' 授权全部原生工具，也兼容精确名称。模型中继仍须调用方声明工具。不要自动重放已开始任务或跨目标绕过拒绝。",
    "timeout": "任务可能已经产生副作用；检查工作区和原始错误，不盲目自动重派。",
    "auth_required": "所选账号需要官方登录；运行 seatmux accounts login ACCOUNT_ID，再用 seatmux accounts verify ACCOUNT_ID 核验；沿用相同 --home，不复制凭据或自动换号。",
    "native_error": "优先查看 message 中的官方错误原因、退出码或终止信号；检查 CLI 版本和日志。任务可能已有副作用，不自动重放。",
    "invalid_output": "官方 CLI 未输出约定的 JSON；用 doctor --agent AGENT 检查版本和安装路径，不把普通文本或空结果冒充成功。",
    "incomplete_output": "未收到官方成功终态；检查官方日志和工作区实际状态，不因已有部分回复就认定完成或自动重放。",
    "spawn_failed": "检查官方 CLI 路径、可执行权限和 --cwd；运行 doctor --agent AGENT。未能启动不等于账号额度耗尽。",
    "output_limit": "官方输出超过安全上限；缩小单次任务或输出范围，先检查已发生的副作用，不自动重放。",
    "unsupported_protocol_version": "读取 seatmux schema 或 GET /v1/capabilities 协商协议版本；当前支持 v1，不静默降级重放任务。",
    "slow_consumer": "及时消费会话事件；队列满后本次会话会停止并清理，检查副作用后再决定下一步。",
    "command_queue_full": "本条工具结果尚未交付；等待已提交的结果被消费，不重复提交已交付的工具结果。",
    "session_closed": "会话已终止；先检查终态与工作区，不能在已关闭的会话内继续或自动重放。",
}


def error_hint(code):
    return _HINTS.get(code)


def _arguments(command):
    arguments = []
    for action in command._actions:
        if isinstance(action, (argparse._HelpAction, argparse._VersionAction, argparse._SubParsersAction)):
            continue
        item = {
            "name": action.dest,
            "flags": action.option_strings,
            "required": action.required,
            "type": "boolean" if isinstance(action, argparse._StoreTrueAction)
            else "array" if isinstance(action, argparse._AppendAction)
            else {Path: "path", int: "integer", float: "number"}.get(action.type, "string"),
        }
        if action.dest == "cwd":
            item["default"] = "<caller-cwd>"
        elif action.dest == "home":
            item["default"] = "SEATMUX_HOME or XDG_DATA_HOME/seatmux or ~/.local/share/seatmux"
        elif action.default != argparse.SUPPRESS:
            item["default"] = action.default
        if action.help and action.help != argparse.SUPPRESS:
            item["description"] = action.help
        arguments.append(item)
    return arguments


def _commands(root):
    wanted = {
        "schema", "gateway", "run", "agents list", "doctor", "accounts list",
        "quota show", "quota refresh", "model-session",
    }
    commands = {}

    def visit(command, path=""):
        if path in wanted:
            item = {"arguments": _arguments(command)}
            if command.description:
                item["description"] = command.description
            groups = [
                {"required": group.required, "arguments": [a.dest for a in group._group_actions]}
                for group in command._mutually_exclusive_groups
            ]
            if groups:
                item["mutually_exclusive"] = groups
            commands[path] = item
        for action in command._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, child in action.choices.items():
                    visit(child, f"{path} {name}".strip())

    visit(root)
    return commands


def build_schema(root):
    return {
        "schema_version": 1,
        "version": __version__,
        "scope": "静态调用契约；不探测安装、账号、额度或模型可用性。",
        "integration": capabilities(),
        "workflow": ["schema", "gateway", "POST /v1/tasks or /v1/chat/completions"],
        "gateway": {
            "base_url": "http://127.0.0.1:8765/v1",
            "tasks": {"path": "/v1/tasks", "required": ["prompt", "cwd"],
                      "optional": ["agent", "model", "timeout", "allowed_tools"],
                      "result": "一次请求等待 RunResult 终态；内部处理账号、配额和租约，不需轮询",
                      "agents": list(AGENTS),
                      "permissions": "agy 可选 allowed_tools：精确名称或 ['*']（本任务全部原生工具）；只选择原生 allow_once，不改永久权限，默认未授权时仍拒绝。任何原生拒绝或隔离限制保持有效。",
                      "example": {"prompt": "分析项目结构，不修改文件", "cwd": "/path/to/project"}},
            "chat": {"path": "/v1/chat/completions", "required": ["model", "messages"],
                     "model": "agy/官方模型ID", "backend": "antigravity",
                     "optional": ["tools", "tool_choice(auto/none)", "stream", "stream_options", "n=1", "timeout"],
                     "result": "Chat Completions JSON/SSE；调用方执行 tools，完整历史随每次请求传入",
                     "unsupported": ["max_tokens", "max_completion_tokens", "multimodal", "strict",
                                     "response_format", "sampling controls", "forced tools", "native CC/Codex"],
                     "affinity": "无粘滞：每请求新会话并回收；不执行或重放历史工具",
                     "example": {"model": "agy/MODEL_ID", "messages": [{"role": "user", "content": "你好"}]}},
            "http": {"200": "真实成功；tool_calls 仅表示模型让出控制权",
                     "400": "输入或能力不支持", "429": "账号忙或队列满", "503": "账号/认证/依赖不可用",
                     "504": "总超时", "502": "执行失败", "sse": "流中 error 后不追加 [DONE]"},
            "management": "账号需预先由用户完成官方 OAuth；正常调用不先查/刷新/选择账号。默认总时限300秒，排队计入总时限。",
        },
        "global_arguments": _arguments(root),
        "agents": [
            {
                "name": spec.name,
                "aliases": [alias for alias, name in ALIASES.items() if name == spec.name],
                "backend": spec.backend,
                "quota_supported": spec.quota_supported,
                "account_selection": "auto 刷新过期官方配额并原子选号；需要明确模型，也可指定账号"
                if spec.quota_supported else "网关内部按认证与并发空位自动选号，不虚构余额；旧 run CLI 需显式指定账号",
            }
            for spec in AGENTS.values()
        ],
        "commands": _commands(root),
        "run": {
            "input": "--prompt / --prompt-file(UTF-8) / stdin；三选一，无显式参数时读取非终端 stdin",
            "model_routing": "agy：gemini* → gemini 配额组，claude*/gpt* → 3p 配额组；不猜测其他前缀归属",
            "output": "stdout 恰好一个 JSON；--json 是兼容开关，省略也返回 JSON",
            "fields": [field.name for field in fields(RunResult)],
            "success": "进程 exit 0 且 status=success；不要仅凭 response 非空判断成功",
            "native_success": "原生任务 native_exit_code=0；未知字段保持 null",
            "acp_success": "stop_reason=end_turn、auth_method=oauth-personal、无错误或权限拒绝；process_cleanup=exited/native_exit_code=0 或受控 terminated/-15",
            "error": {"code": "稳定错误码", "message": "安全诊断", "hint": "可选修正指引"},
            "exit_codes": {"0": "成功", "1": "任务或本地运行失败", "2": "输入错误",
                           "69": "缺少官方 CLI/依赖", "130": "用户取消"},
        },
        "model-session": "高级 agy 网关专用：stdin/stdout NDJSON，start → ready/text/tool/usage/done/error；tool_result/cancel 由调用方发送，工具权限归调用方，不是普通 run 的前置步骤。",
        "safety": "仅官方 OAuth 与独立 profile；未知/过期/忙碌不等于额度耗尽；启动后失败不自动换号、切模型或重放；不保存 prompt/response 到数据库。",
        "guide": "docs/AGENT.md",
    }
