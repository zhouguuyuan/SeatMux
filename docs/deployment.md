# Deployment, remote access, and maintenance

SeatMux preserves official CLI sign-in, OAuth account isolation, native permissions, and provider policies. Its management interface listens only on `127.0.0.1`. Do not expose it through a public reverse proxy or publish account state under `profiles/`.

| Environment | Entry point | Behavior |
| --- | --- | --- |
| Linux desktop | `seatmux start` | Uses the existing systemd user-service lifecycle |
| SSH headless server | `seatmux start --no-open`, `seatmux tunnel` | Browser stays on the local computer; service stays on remote loopback |
| No systemd / WSL / CI | `seatmux --home /path/to/state ui --port 8765 --no-open` | Foreground ownership; SIGTERM cancels this UI's tasks and cleans up their processes |
| Multiple instances | Separate `--unit`, `--home`, and `--port` | Each unit has independent service configuration |

## Shortest path

Install the official CLI and SeatMux as described in the [README](../README.md), using a source checkout, uv tool, or wheel. Source users can replace `seatmux` below with `./seatmux.sh`.

```sh
seatmux start --no-open
seatmux doctor --deploy
seatmux status --json
seatmux open
```

The console's System page shows running and installed versions, directories, manager, service state, and read-only maintenance commands. Equal versions do not prove identical source; restart explicitly after reinstalling a package.

The unit captures `PATH` and proxy variables from the launching shell. The service environment may differ from an SSH shell. Inspect proxy variables through `status --json`. Credentials are redacted, but do not place secret-bearing proxy URLs in a unit. Remote servers connect directly; do not copy a local proxy address into their configuration.

## SSH, headless sign-in, and multiple instances

```sh
seatmux start --unit seatmux-remote.service --home ~/.local/share/seatmux-remote --port 8767 --no-open
seatmux tunnel --unit seatmux-remote.service --local-port 18767 --target user@server
seatmux autostart enable --unit seatmux-remote.service --linger
```

Run the returned tunnel command on your local computer, then open `http://127.0.0.1:18767/`. `--linger` is an explicit change, never enabled by default. Ask an administrator if permissions are missing; do not bypass a denial.

Authentication must still follow each official CLI's supported interaction, such as an SSH terminal or official device-code flow. Opening the UI does not complete native sign-in. Do not copy personal tokens into third-party HTTP providers. Headless authentication varies by client; untested clients remain unverified.

Separate all three of unit, home, and port for multiple instances. Local and remote tunnel ports may differ. Older custom units may still have configuration in the default `service.json`. Inspect the original status and save its configuration before rebuilding with all three explicit arguments; do not infer an old instance's settings.

## Health, updates, rollback, and uninstall

```sh
seatmux health --unit seatmux-remote.service
seatmux logs --unit seatmux-remote.service -f
seatmux doctor --deploy --unit seatmux-remote.service
```

Health checks establish only UI HTTP availability, not account quota, authentication, or task success. Without systemd, use `health --port PORT`.

Before updating, finish in-flight tasks, stop the service, and make an offline backup of the private home. Retain the source revision or previous wheel.

- `seatmux update` refuses dirty source trees, fast-forwards, and synchronizes dependencies. uv tool installations retain their original source. Updates do not restart automatically.
- `seatmux rollback` restores the source revision recorded before the latest update while preserving account directories. Dirty worktrees are refused. A dependency-sync failure remains an error, not a completed rollback.
- For uv tool or wheel installations, rollback prints reinstallation instructions rather than claiming an automatic rollback. Reinstall from a retained trusted wheel or pinned commit.
- Finish with `seatmux restart --no-open`, then check health, doctor, and the console.

```sh
seatmux uninstall --unit seatmux-remote.service           # Show the plan only
seatmux uninstall --unit seatmux-remote.service --yes     # Disable and remove owned unit/configuration
```

Account data, official sign-in state, and adoption backups are always preserved. Remove the package through its original installation method. If service shutdown cannot be confirmed, the unit is not deleted. Units not owned by SeatMux are refused. Explicit `start --adopt --home ... --port ...` creates a backup first; adoption is never implicit.

| Failure | Next action |
| --- | --- |
| No user bus or systemctl | Use foreground `ui`; no automatic sudo |
| Active service but failing health | Inspect logs and port/PID; active does not mean available |
| Port or home registered to another instance | Separate all three instance parameters; do not stop unknown processes |
| Proxy or PATH missing | Restart explicitly from the intended environment to rewrite the unit |
| Service stops after SSH sign-out | Inspect autostart and explicitly authorized lingering |

## Boundaries and references

SeatMux is an optional native-account layer. [CliWeave](https://github.com/zhouguuyuan/cliweave), [Orchestra](https://github.com/zhouguuyuan/orchestra), and [PraxisMesh](https://github.com/zhouguuyuan/praxis-mesh) install independently; the full ecosystem need not run continuously. No Docker image containing host sign-in state is provided.

Service lifecycle and explicit lingering semantics follow [systemd.service](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html) and [systemd/User](https://wiki.archlinux.org/title/Systemd/User). No third-party code was copied for this implementation.
