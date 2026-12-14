# Agent 一键调用 SeatMux

正常业务只调用一个本机网关；额度刷新、账号检查、选号、认证核验和租约在内部处理。账号应预先由用户完成官方 OAuth，**不要求每次任务先查账号或配额**。需要接入其他开源项目、使用公共 Python SDK 或安装 Orchestra 进程内插件时，参见[公共协议与插件指南](INTEGRATION.md)。

## 1. 启动一次，选择一种调用方式

```bash
seatmux gateway --port 8765       # 不打开浏览器；源码用 ./seatmux.sh gateway
seatmux schema                    # 可选：只读契约，不联网或创建状态
```

已有 `seatmux start` / `ui` 使用同一服务，也提供下述接口，不要重复占用端口。独立状态用 `seatmux --home STATE_DIR gateway`；所有入口共享该状态，不改全局客户端 base_url 或登录态。

源码入口 `./seatmux.sh` 通过本 checkout 的虚拟环境 Python 启动，不再依赖入口脚本里写死的旧解释器路径。首次运行、显式 `install` 或发现环境失效时才执行 `uv sync`；搬迁后会重新同步可编辑安装。正常命令不要求安装 uv，`--help` 可离线查看。同步失败保留真实退出码并说明 Python、网络/代理或权限检查方向；同步后仍不可用则提示手动重建 `.venv`，不自动删除环境，也不重放业务任务。回归：`.venv/bin/python -m pytest -q tests/test_launcher.py`。

| 目的 | 一次请求 | 工具由谁执行 |
| --- | --- | --- |
| 完整子任务 | `POST /v1/tasks` | 选定的官方 harness 在指定项目中执行 |
| 模型/工具轮 | `POST /v1/chat/completions` | 调用方执行自己声明的工具，携完整历史继续请求 |

## 2. 完整子任务：提交后直接拿终态

```bash
curl -4 -sS http://127.0.0.1:8765/v1/tasks \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"分析项目结构，不修改文件","cwd":"/path/to/project"}'
```

必需 `prompt/cwd`；可选 `agent/model/timeout`。默认 agy 及现有默认模型、300秒总时限；CC/Codex 传 `"agent":"cc"` / `"agent":"codex"`。**不传 account 或认证参数，不轮询 job**。总时限包含排队、额度、认证和执行。

agy 使用真实官方额度刷新过期数据并原子选号；CC/Codex 不虚构额度，按可用 profile/租约选择并检查官方 OAuth。只在业务 prompt 交付前考察候选，执行后失败不换号重放。`cwd` 必须是安全的项目目录，不能是根、HOME、状态/凭据目录或与其重叠。

成功是 HTTP 200 且 `status=success`；返回 `response/usage/account/native_exit_code/protocol/stop_reason/process_cleanup` 等真实 `RunResult` 字段。不是 job 外壳。ACP 的受控 `terminated/-15` 可以是成功，不能把任意负退出或仅正文非空当成功。

**原生工具整任务授权**：调用方已授权 agy 完成完整任务时，HTTP 传 `"allowed_tools":["*"]`，或 CLI 用 `seatmux run --agent agy --model MODEL --cwd PROJECT --allow-tool '*'`。这覆盖 agy 上报的原生工具，不再逐个补 `read_file/edit_file/run_command` 名称，也无需随厂商工具升级维护白名单。SeatMux 只选择该次 ACP 请求实际提供的 `allow_once`，不接受永久许可、不写全局设置；官方拒绝、OAuth/账号隔离、任务范围及启动后不重放规则不变。省略授权保持交互/拒绝的兼容默认行为，精确名称仍可用于主动收窄单次任务。本策略只针对完整 agy 任务，不放宽下一节的模型 MCP 中继或 CC/Codex 权限。

依据：[官方 ACP 权限说明](https://antigravity.google/docs/ide/extensions/acp/) 与 [原生权限优先级](https://antigravity.google/docs/permissions.md)。这里复用原生一次性选项，不使用 `--dangerously-skip-permissions` 绕过厂商策略。回归：`.venv/bin/python -m pytest -q tests/test_native_tool_policy.py tests/test_bugfixes.py tests/test_messages_bridge.py`。

## 3. 模型接口：标准文本或函数工具轮

```bash
curl -4 -sS http://127.0.0.1:8765/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"agy/MODEL_ID","messages":[{"role":"user","content":"用一句话解释原子租约"}]}'
```

把 `MODEL_ID` 换成已确认的官方模型 ID。返回 Chat Completions 的 `choices[].message/finish_reason`；`stream:true` 返回 SSE，正常终态后才有 `[DONE]`。也可将支持 Chat Completions 的客户端指向 `http://127.0.0.1:8765/v1`，省略 API token 上限参数。

已有 OpenAI Python 客户端时，最小文本调用如下（本机不需要真实 API key，示例占位值不参与认证）：

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8765/v1", api_key="local-unused")
reply = client.chat.completions.create(
    model="agy/MODEL_ID", messages=[{"role": "user", "content": "你好"}])
print(reply.choices[0].message.content)
```

每次模型请求新建私有 ACP 会话，完整历史以带角色/工具ID的结构化消息重建上下文；返回后回收进程、MCP 和租约。已预留账号的失败或取消尝试同样写入现有最小运行摘要，保留状态、原生退出码与耗时，不保存提示词或响应正文；具体错误仍通过调用协议返回，不把失败任务从历史中丢弃。**无粘滞ID、会话表或跨任务持久映射**。模型通道不挂载用户项目，不执行调用方的文件/Shell工具。

ACP 中继兼容旧式 `mcp_seatmux_tN` 和 agy 1.5.26 起的惰性 `call_mcp_tool`（[官方 MCP 文档](https://antigravity.google/docs/mcp/)、[CLI 变更说明](https://github.com/google-antigravity/antigravity-cli/blob/main/CHANGELOG.md)）。后者只接受恰好包含 `ServerName/ToolName/Arguments` 的结构化 `rawInput`：服务器必须是本会话注册的 `seatmux`、工具必须属于本会话声明集合、参数必须是对象，且只能选择 `allow_once`。这只放行中继传输，真正业务工具仍等待调用方权限检查及 `tool_result`；其他服务器、未知工具、原生命令或字段不明时保持拒绝，不从标题猜测权限。遇到 `permission_required` 应核对实际工具身份和声明，不修改全局权限来消除错误。模型桥接的拒绝诊断只保留工具 `name/kind`，不回显可能包含命令参数或凭据的 `title/raw_input`；JSON 与 SSE 错误遵循同一约定。回归入口：`.venv/bin/python -m pytest -q tests/test_messages_bridge.py tests/test_model_api.py`。

为避免惰性工具发现依赖被禁止的原生文件读取，中继额外预加载两个小型入口：`tool_catalog` 只返回本次调用方声明的名称、描述或指定工具的完整 schema；`tool_dispatch` 按原始工具名转发调用，仍等待调用方的权限判断和结果。原来的 `tN` MCP 工具保持兼容，业务 schema 不全部强制 eager，避免大工具集被 agy 的 customization 预算截断。两个入口使用官方 [1.5.26 发布说明](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.26) 支持的 `_meta["antigravity/alwaysLoad"]`，不放宽原生文件/Shell 权限。未知名称或非法参数返回 MCP `isError`，可在同一会话修正，不以断线或换模型重放处理。回归：`.venv/bin/python -m pytest -q tests/test_tool_discovery.py tests/test_messages_bridge.py tests/test_model_api.py`。

直接调用 `model-session` 时，每行必须为 JSON 对象；首条 `start` 的 `prompt` 须为字符串，`model` 须为非空字符串，后续 `tool_result.id` 须为本次待处理调用的非空字符串 ID。工具目录须为列表，名称唯一且为非空字符串，描述须为字符串，提供的 `input_schema` 须为对象；该校验在账号预留和原生进程启动前完成，省略描述/schema 的兼容默认值保留。非法协议消息会返回结构化 `error` 并结束会话；若任务已经启动，先清理 MCP、原生进程和租约，不自动重放，也不承诺在已结束的 NDJSON 会话内重试。正常业务工具失败应交回合法的 `tool_result` 并设置 `is_error`。回归：`.venv/bin/python -m pytest -q tests/test_messages_bridge.py tests/test_model_api.py`。

原生 NDJSON 桥接接受调用方 `ToolSearch` 返回的标准 `tool_reference` 内容块（字段 `tool_name`），并在返回 MCP 前展开为文本形式的名称、完整 schema 与中继入口信息；普通文本内容和 `is_error` 保留。引用只能指向启动时 `tools` 中已经声明的工具，未知/格式错误的引用明确报错，不从搜索结果注册新工具，也不修改调用方的历史。协议依据：[自定义 tool search](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-search-tool#custom-tool-search-implementation)、[MCP 工具结果内容类型](https://modelcontextprotocol.io/specification/2025-06-18/server/tools#tool-result)。

原生 NDJSON 的 `tool_result` 也会将客户端 `image.source` 内联 base64 图片转换为 MCP 的 `image.data/mimeType`（PNG、JPEG、GIF、WebP）；文本顺序、错误标志和图片 annotations 保留，已经是 MCP 格式的图片不改写。URL source 或缺少有效字段时明确报错，不自动访问外部 URL，也不把该能力扩展为 Chat Completions 入站多模态支持。回归：`.venv/bin/python -m pytest -q tests/test_tool_result_images.py`。

最小无副作用工具循环示例（纯 echo 由调用方执行；真实工具仍需调用方自己的权限检查）：

```python
import json
from urllib.request import ProxyHandler, Request, build_opener

url = "http://127.0.0.1:8765/v1/chat/completions"
messages = [{"role": "user", "content": "调用 echo 返回你好，然后解释结果"}]
tools = [{"type": "function", "function": {"name": "echo", "parameters": {
    "type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]}}}]
http = build_opener(ProxyHandler({}))
for _ in range(30):
    data = json.dumps({"model": "agy/MODEL_ID", "messages": messages, "tools": tools}).encode()
    with http.open(Request(url, data=data, headers={"Content-Type": "application/json"}), timeout=310) as r:
        choice = json.load(r)["choices"][0]
    message = choice["message"]
    if choice["finish_reason"] != "tool_calls":
        print(message["content"])
        break
    messages.append(message)
    for call in message["tool_calls"]:
        assert call["function"]["name"] == "echo"
        args = json.loads(call["function"]["arguments"])
        assert isinstance(args.get("value"), str)
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": args["value"]})
else:
    raise RuntimeError("调用方轮数预算已到，停止；不自动重放")
```

调用方必须保留每条 assistant `tool_calls` 和相同 ID 的 tool 结果，完整回传；未知、重复或缺失 ID 在启动前拒绝。`finish_reason=tool_calls` 只表示模型让出控制权，不是完整任务成功；原始 ACP `stop_reason` 不伪造成 end_turn。

**当前模型能力**：agy ACP、文本、函数工具、`tool_choice:auto/none`、`n=1`、JSON/SSE。CC/Codex 目前仅提供完整任务模式；模型入口明确返回 `unsupported_backend`。多模态、强制工具、strict schema、结构化输出、采样控制等返回 `unsupported_parameter`。ACP 没有通用可强制 token 上限，显式 `max_tokens/max_completion_tokens` 会被拒绝，不静默忽略；仍有总超时与输出体积限制。不是全量 OpenAI/Anthropic API 实现。

## 4. 失败与诊断

- 根据 HTTP 状态与 `error.code/message`（可选 `hint`）判断：输入400、队列/账号忙429、资源或认证不可用503、总超时504、执行失败502。流开始后的错误为 SSE error，不追加伪成功 `[DONE]`。
- 原生 CC/Codex 失败优先返回官方 JSON 中的 `error.message` / `errors` / 错误结果，合并有用的 stderr，而不是只返回 `exit code xxx`。原生退出码、会话 ID 与已收到的 usage 保留；信号终止显示如 `SIGTERM` 的名称。诊断文本有长度上限并脱敏，不回显完整事件或工具参数；常见错误附带 `hint`。权限拒绝、登录失效、取消、超时和输出超限分别处理，非零退出不因已有回复而冒充成功。
- 超时、断开、错误可能已有副作用，先检查工作区，不盲目重派。断开和关闭服务会取消自有请求并等待回收；不会取消其他任务。
- 需要诊断时才用 `accounts list`、`doctor --json`、`quota show`；未知、过期、刷新失败或忙碌不等于额度耗尽。缺账号时由用户 `accounts add` / `accounts login` 完成官方认证，不传 token/code 到业务接口。
- 结果中未知 usage/served model 保持未知，不从请求模型或账号配置推断。prompt/response 不入数据库，调用方自行保存所需结果。
- 原有 `run` CLI（stdout 一个 JSON）与高级 `model-session` NDJSON 协议保留；后者供旧网关使用，不是新模型 HTTP 调用的前置步骤。

原生诊断实现参考 [cloud-init 的 ProcessExecutionError](https://github.com/canonical/cloud-init/blob/main/cloudinit/subp.py) 对退出码、stdout/stderr 与原因分开保留的做法；沿用现有标准库进程监督，不引入新的执行框架。回归入口：`.venv/bin/python -m pytest -q tests/test_native_diagnostics.py tests/test_native.py tests/test_agent_cli.py`。

仅 loopback；同机进程可访问，不是本机进程间安全隔离。不要反代公网，不启用跨域或把凭据传给此接口。
