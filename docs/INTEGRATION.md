# 公共协议与 Orchestra 插件

SeatMux 的账号、官方 OAuth、额度、租约与原生进程隔离只保留一套实现。对外协议不依赖 Orchestra；Orchestra 可以显式选择同进程插件，复用其已有的路由、会话、工具循环、IR 和成功验收，而不为每个会话再启动一次 SeatMux CLI。

## 选择最短的接入路径

| 宿主 | 接口 | 适用范围 |
| --- | --- | --- |
| 任意语言/开源项目 | `GET /v1/capabilities`，`POST /v1/tasks`，`POST /v1/chat/completions` | HTTP 能力发现、完整任务、文本/函数工具轮 |
| 已有 NDJSON 子进程集成 | `seatmux model-session` | 保留旧调用，不要求迁移或安装宿主依赖 |
| Python asyncio 项目 | `seatmux.sdk.ModelSession` / `run_task` | 对象事件、调用方工具、取消与完整任务 |
| Orchestra | `orchestra.backends:seatmux` entry point | 同一 NativeMessages 逻辑中的可选进程内 transport |

HTTP/NDJSON 不改成私有 Orchestra 消息格式，也不宣称兼容所有厂商 API。HTTP 模型入口的实际限制见 [Agent 指南](AGENT.md)。Python 接口的结构化类型为 `seatmux.protocol.ModelSessionProtocol`。

## 版本与能力发现

```bash
seatmux schema
curl -4 --noproxy '*' --fail --silent --show-error http://127.0.0.1:8765/v1/capabilities
```

发现是静态、只读操作，不探测账号、读取凭据或生成内容。当前 `protocol_version=1`、插件 `api_version=1`。`start` 可以显式携带版本；旧 NDJSON 省略时仍按 v1 处理。未知版本在执行前返回 `unsupported_protocol_version`，不静默降级或重放。`ready` 事件确认实际协议版本。

## Python 会话：工具执行仍归调用方

在宿主自己的环境安装 SeatMux，不需要安装 Orchestra。下面的状态目录必须是用户已经完成官方 OAuth 的独立 SeatMux 状态目录，不复制宿主凭据。

```python
import asyncio
from seatmux.sdk import ModelSession

async def main():
    async with ModelSession(home="/absolute/path/to/seatmux-state") as session:
        await session.send({
            "type": "start", "protocol_version": 1,
            "model": "OFFICIAL_MODEL_ID", "prompt": "使用 echo 返回你好", "timeout": 60,
            "tools": [{"name": "echo", "description": "仅原样返回文本", "input_schema": {
                "type": "object", "properties": {"value": {"type": "string"}},
                "required": ["value"]}}],
        })
        terminal = None
        while event := await session.receive():
            if event["type"] == "text":
                print(event["text"], end="", flush=True)
            elif event["type"] == "tool":
                # 示例仅执行无副作用 echo；真实工具须由宿主先检查权限。
                if event["name"] != "echo":
                    await session.send({"type": "tool_result", "id": event["id"],
                                        "content": "工具未授权", "is_error": True})
                else:
                    await session.send({"type": "tool_result", "id": event["id"],
                                        "content": event["input"]["value"]})
            elif event["type"] in ("done", "error"):
                terminal = event
        await session.wait()
        if not session.completion_success:
            raise RuntimeError(terminal)

asyncio.run(main())
```

`send(start)` 之后只能发送 `tool_result/cancel`。单会话只有一个事件消费者；不同会话可并发，各自拥有 Store、队列、MCP、租约和原生进程组。`receive()` 在终态事件耗尽后返回 `None`；`wait()` 等待 runner 完成，`close()` 幂等且等待资源清理，重复取消也不跳过清理。库不安装宿主信号处理器、不读取宿主 stdin，也不向 stdout 写协议。

事件/命令队列有界（默认 128/32 项）。消费过慢返回 `slow_consumer`，取消并清理本次会话；终态保留独立槽位，不把事件丢失伪装成功。命令队列满时返回 `command_queue_full`，该条尚未交付。错误包含脱敏诊断和适用的修复建议。未知实际模型与 usage 保持未知。

完整任务可以复用现有自动选号与校验管线：

```python
from seatmux.models import RunRequest
from seatmux.sdk import run_task

result = await run_task(
    RunRequest(agent="codex", prompt="只分析项目结构", cwd="/absolute/project", timeout=60),
    home="/absolute/path/to/seatmux-state",
)
```

不自动批准未授权的业务工具，不自动换号重放已经开始的任务。

## 安装到 Orchestra

插件是标准 Python entry point，不复制 SeatMux 源码进 Orchestra，也不让 Orchestra 成为 SeatMux 的强制依赖。

```bash
# ORCHESTRA_PY 必须是现有实例实际使用的解释器，不是另一个 shell 的 Python。
uv pip install --python "$ORCHESTRA_PY" /path/to/seatmux-0.1.0-py3-none-any.whl
"$ORCHESTRA_PY" -c 'from importlib.metadata import entry_points; print(list(entry_points(group="orchestra.backends", name="seatmux")))'
```

在现有实例的候选配置中，仅在原来的 `external_sub` 下增加 `transport: plugin`。保留原 `executable/home/model/timeout/allowed_tools`、模型池顺序和权限；完整任务 CLI 仍使用原 executable。经该实例的配置 loader 校验后，用 `orchestra publish` 发布。`orchestra backends` 或 `/admin/backends` 报告 metadata 是否发现、transport 以及实际加载是否已验证；**发现不等于生成验收**。

插件只在显式启用后惰性加载，要求 `api_version=1`、`model_session` 能力与会话工厂。未安装、导入失败、版本不兼容会给出明确错误，不暗中改用 subprocess 或其他付费通道。没有 SeatMux 包装进程时，wrapper 退出码保持 `null`，不伪造 0；仍检查真实 ACP 的 `stop_reason/auth_method/native_exit_code/process_cleanup` 和 SDK 收尾状态。

同进程模式会共享宿主 Python 故障域，但不会把 AGY 或业务工具变成宿主内执行，也不会放宽 OAuth/profile/bwrap 隔离。只有匹配的插件版本才应启用；需要进程故障隔离时保留默认 subprocess。

回退：在候选配置中把 `transport` 改回 `subprocess`（或删除该字段），通过同一发布入口生效；SDK 包可暂时保留。回退不删除账号、凭据、账本或在途任务。不在有原生会话运行时强行重启实例。

## 性能测量与验证

```bash
.venv/bin/python -m pytest -q tests/test_sdk.py tests/test_messages_bridge.py tests/test_model_api.py
.venv/bin/python -P scripts/benchmark_protocol.py --samples 7 --rounds 16
```

基准使用明确标注的合成执行器，对比相同事件、SQLite 生命周期与工具往返：旧通道每次启动 Python/SeatMux 并经过 NDJSON，新通道在已运行的宿主内传对象，不启动包装进程、不做中间 JSON 编解码。两个通道都不访问厂商或真实账号；结果**只能说明协议开销，不能宣称模型生成或网络延迟同比加速**。输出保留原始样本与中位数，可在部署机器重新测量。

本机实测（2026-12-12，7 次交替样本、每次 16 个工具往返与 4 KiB 文本/轮）：NDJSON subprocess 总耗时中位数约 **782 ms**，同进程约 **90 ms**；首次 ready 中位数约 **613 ms → 82 ms**。这是热宿主复用相对每次冷启动包装进程的比较，不是模型生成加速比例。基准参数、原始样本和 JSON 输出由上述脚本复现，不作为跨机器保证。

跨包验收需在同一解释器安装 Orchestra，或显式提供它的源码及测试依赖，再运行：`PYTHONPATH=/path/to/Orchestra .venv/bin/python -m pytest -q tests/test_orchestra_sdk.py`。该验收通过真实 Orchestra NativeSession → 已登记 entry point → SDK → 合成原生 ACP/MCP 验证成功、工具往返、崩溃与权限拒绝；缺少可选宿主时会跳过，跳过不能算接线成功。

## 选择依据

- [Python entry points](https://docs.python.org/3/library/importlib.metadata.html#entry-points)：复用标准分发元数据，避免自建安装登记与动态路径注入；只显式加载被选中的后端。
- [MCP 标准传输](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)：保持现有 ACP/MCP 工具权限语义，不另造私有业务工具执行协议。
- [MCP Python SDK 连接生命周期](https://github.com/modelcontextprotocol/python-sdk/blob/main/docs/client/transports.md)：复用长期宿主和明确所有权的思路；本轮不增加另一层 HTTP 连接池，直接移除不必要的本机包装进程/JSON 往返。
