# 部署、远程访问与维护

SeatMux 保留官方 CLI 登录、OAuth 账号隔离、原生权限和使用政策。管理面只监听 127.0.0.1；不要公网反代，也不要把 profiles/ 登录态提交或打包。

| 场景 | 入口 | 注意 |
| --- | --- | --- |
| Linux 桌面 | `seatmux start` | 已有 systemd 用户服务 producer |
| SSH 无头服务器 | `seatmux start --no-open`、`seatmux tunnel` | 浏览器在本地电脑，服务留在远程 loopback |
| 无 systemd / WSL / CI | `seatmux --home /path/to/state ui --port 8765 --no-open` | 前台持有，SIGTERM 取消并回收本 UI 的任务 |
| 多实例 | 独立 `--unit`、`--home`、`--port` | 每个 unit 独立 service 配置 |

## 最短路径

按 README 安装官方 CLI 和 SeatMux（源码入口 `./seatmux.sh`、uv tool 或 wheel）。源码用户可将以下 `seatmux` 替换为 `./seatmux.sh`。

```sh
seatmux start --no-open
seatmux doctor --deploy
seatmux status --json
seatmux open
```

控制台“系统”显示运行/安装版本、目录、管理器、服务状态与只读维护命令。版本相同不证明源码相同；重装包后显式 restart。

unit 捕获启动 shell 的 PATH 和当前代理变量；服务运行的环境不等于 SSH shell。`status --json` 可核对代理变量；凭据会脱敏，但不要把含秘密的代理 URL 放入 unit。远程服务器直接联网，不要照抄本地代理地址。

## SSH、无头登录与多实例

```sh
seatmux start --unit seatmux-remote.service --home ~/.local/share/seatmux-remote --port 8767 --no-open
seatmux tunnel --unit seatmux-remote.service --local-port 18767 --target user@server
seatmux autostart enable --unit seatmux-remote.service --linger
```

在本地电脑执行 tunnel 返回的命令，打开 `http://127.0.0.1:18767/`。`--linger` 是明确变更，不默认启用；无权限时让管理员处理，不绕过拒绝。

官方登录仍须遵循各 CLI 的官方交互流程（SSH 终端/官方设备码等），浏览器打开 UI 不等于完成原生登录。不要复制个人 token 为第三方 HTTP provider。无头认证流程因客户端而异，尚未实测的客户端应保持未知。

多实例必须同时分离 unit、home、port；本地端口可与远程端口不同。旧版本自定义 unit 的配置可能仍保存在默认 service.json；升级后先查看原 status 并保存配置，再显式指定三个参数重建，不能让新配置猜测旧实例。

## 健康、更新、回滚、卸载

```sh
seatmux health --unit seatmux-remote.service
seatmux logs --unit seatmux-remote.service -f
seatmux doctor --deploy --unit seatmux-remote.service
```

健康只证明 UI HTTP 服务，不证明账号额度、登录或任务成功。无 systemd 时用 `health --port PORT`。

更新前结束在途任务、停止服务并离线备份私有 home；保留源码 revision 或旧 wheel。

- `seatmux update`：源码 dirty 拒绝，fast-forward 后同步依赖；uv tool 沿用其来源。更新不会自动重启。
- `seatmux rollback`：源码回到最近一次 update 记录的 revision，保留账号目录；dirty 工作树拒绝。同步依赖失败会保留错误，不算回滚完成。
- uv tool/wheel 的 rollback 只给出重装旧版本提示，不能伪称已自动回滚。使用保存的可信 wheel 或固定 commit 重装。
- 最后 `seatmux restart --no-open`，再 health、doctor 和控制台核对。

```sh
seatmux uninstall --unit seatmux-remote.service           # 只显示计划
seatmux uninstall --unit seatmux-remote.service --yes     # 停用并删除自有 unit/服务配置
```

账号数据、官方登录态和接管备份始终保留；程序包按原安装方式卸载。无法确认服务停止时不删除 unit。非自有 unit 拒绝操作；已有 `start --adopt --home ... --port ...` 会先备份，不能隐式接管。

| 故障 | 处理 |
| --- | --- |
| 无 user bus/systemctl | 使用前台 ui；不自动 sudo |
| active 但 health 失败 | logs；核对端口/PID，不把 active 当可用 |
| 端口或 home 已被另一实例登记 | 三项隔离，不停止未知进程 |
| 代理/PATH 未传入 | 在正确环境中显式 restart 重写 unit |
| SSH 退出服务停止 | 核对 autostart 与显式 linger |

## 边界与参考

SeatMux 是可选原生账号层；[CliWeave](https://github.com/zhouguuyuan/cliweave)、[Orchestra](https://github.com/zhouguuyuan/orchestra)、[PraxisMesh](https://github.com/zhouguuyuan/praxis-mesh) 独立安装，不要求整个生态全部常驻。不提供携带宿主登录态的 Docker 镜像。

参考 [systemd.service](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html) 与 [systemd/User](https://wiki.archlinux.org/title/Systemd/User) 的服务生命周期和显式 lingering 语义；没有复制第三方代码。
