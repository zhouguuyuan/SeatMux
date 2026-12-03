# 参与贡献

SeatMux 是本机官方 CLI 的账号、额度和执行管理台。贡献应改善完整使用路径，不应绕过官方认证、账号隔离或安全检查。

## 开始开发

```bash
uv sync --frozen --extra web
.venv/bin/ruff check src tests
node --check src/seatmux/static/app.js
bash -n seatmux.sh
```

使用独立状态目录和随机端口调试，不要用日常账号目录做测试：

```bash
.venv/bin/python -m seatmux --home /tmp/seatmux-development ui --port 0 --no-open
```

这会启动空的本机控制台，不会自动登记账号、认证或生成任务。网页使用原生 HTML/CSS/JavaScript，没有 Node 构建步骤和 CDN 依赖。端口仅监听 loopback，不应通过反代对外开放。

## 测试修改

优先运行与改动相关的测试，每批不超过三个文件。完整分批命令见 README 的“开发与测试”，CI 使用同样的测试入口。

```bash
# 临时状态不能放在官方凭证目录或其他受保护目录内
export TMPDIR=/tmp
# 额度与调度
.venv/bin/pytest -q tests/test_operations.py tests/test_jobs.py tests/test_web.py

# 用户界面（需预先安装 Chromium）
SEATMUX_BROWSER=/path/to/chromium .venv/bin/pytest -q tests/test_browser.py tests/test_browser_concurrency.py
```

浏览器测试自行创建临时服务、状态、工作区和假 CLI，执行完会关闭自有服务/浏览器。`SEATMUX_SCREENSHOTS` 可指定截图输出目录；未设置时截图在 pytest 的临时目录。它们只证明本机集成行为，不证明真实厂商认证、额度或模型可用。

提交 UI 修改时检查明暗主题、约 390px 手机宽度、长名称/输出、键盘焦点、空态和失败状态。状态不能只依赖颜色；未知额度不能显示为满额或 0%。避免轮询大体积正文和重建用户正在编辑的表单。

## 关键边界

- Web 和 CLI 复用 `operations.py`；账号的唯一并发事实来源是 `Store.reserve()/release()` 的 SQLite 短事务租约。
- Web `Jobs` 只负责本进程的运行槽位、FIFO 队列和会话内结果；额度池单独约束查询并合并在途请求。不要把进程内预算描述为整机上限。
- 子进程必须使用现有 runtime 的超时、输出限制和进程组回收；新取消路径应有可推翻错误实现的测试。
- 不保存 prompt/response 到数据库或浏览器持久存储，不接收密码、token、验证码或 OAuth code。
- 不静默安装官方 CLI，不自动登录、切换供应商、付费回退或重放可能产生副作用的任务。
- 实际复用第三方源码时保留其许可证和版权；仅参考设计时不要声称使用了未引入的依赖。

## 提交问题与 PR

说明复现步骤、预期/实际结果、操作系统和 CLI 版本，并列出实际运行的验证。未执行或跳过的测试应明确标注。截图请使用合成数据，清除本机路径和账号信息。

**不要上传 profile、状态数据库、凭证、原始认证日志或包含私人任务正文的截图。** 涉及凭证泄露或安全边界的问题，不要在公开 issue 中发布可利用细节；先通过维护者提供的私密渠道沟通，未找到渠道时只提交不含敏感细节的联系请求。

## 实现参考

并发生命周期参考 [FastAPI lifespan](https://fastapi.tiangolo.com/advanced/events/)；任务可观察性调研了 [fastapi-jobs](https://github.com/stackadnan/fastapi-jobs) 和 [fastapi-bgtasks-dashboard](https://github.com/Harshil-Jani/fastapi-bgtasks-dashboard)，但未引入其 worker、存储或自动重放机制。界面信息层级参考了 [Tabler 的布局与可访问性说明](https://docs.tabler.io/ui/layout/page-layouts)，未引入其框架、插件或远程资源。
