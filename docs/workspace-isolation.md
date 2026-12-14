# Explicit workspace mounts

Managed Antigravity tasks can expose selected project paths while keeping host authentication and session state hidden. These controls apply to the Linux bubblewrap execution path, including OAuth ACP tasks.

## Choose a project, then narrow its view

For a normal project, use `--cwd`. To hide an existing sensitive directory inside it:

```bash
seatmux --home /path/to/seatmux-state run --agent agy --account auto \
  --model YOUR_AVAILABLE_MODEL --cwd /path/to/project \
  --workspace-exclude private-config \
  --prompt 'Inspect the project without changing files.' --json
```

Replace all placeholders and confirm the account, task, and permissions before executing. Excluded directories appear empty and read-only; excluded files are unreadable or empty. The host originals are unchanged.

## Projects under the host `.claude` directory

When the selected workspace is the host `.claude` root, SeatMux constructs a default-hidden, read-only root view. Select actual project directories explicitly:

```bash
seatmux --home /path/to/seatmux-state run --agent agy --account auto \
  --model YOUR_AVAILABLE_MODEL --cwd "$HOME/.claude" \
  --workspace-include skills --workspace-exclude skills/private-config \
  --prompt 'Inspect the selected skill instructions.' --json
```

The included paths must exist. Repeating `--workspace-include` selects additional projects; repeating `--workspace-exclude` hides paths inside those projects. Writes to explicitly included projects persist on the host. Creating files directly in the synthetic root is denied. An empty root without includes is expected, not data loss.

## Validation and limits

- Include/exclude values are workspace-relative, nonempty paths. Absolute paths, `..`, symlink components, duplicate or overlapping entries are rejected.
- Includes are available only for the synthetic `.claude` root. Ordinary project directories use `--cwd` directly.
- Exclusions must exist within an exposed project. They are not a secret-detection system: the caller must identify sensitive paths.
- Host authentication, settings and backups, sessions, history, and runtime-state entries cannot be exposed as projects. Existing state/profile and protected-directory checks still apply.
- Unsupported clients and account modes reject these options rather than ignoring them or dropping isolation.
- Authentication probes expose no task workspace. They do not inherit a task's project mounts.

To return to an ordinary workspace, select a regular project with `--cwd` and remove include flags. Do not remove account profiles to change workspace visibility.

## Verification and reference

`tests/test_claude_workspace.py` covers path rejection, real bubblewrap mount behavior where available, CLI propagation, and ACP forwarding. Synthetic clients and profiles do not establish vendor-model acceptance.

The [upstream bubblewrap documentation](https://github.com/containers/bubblewrap/blob/main/README.md) explains why the application constructing mount arguments owns the sandbox policy. This integration retains the existing SeatMux mount-validation implementation and native tests rather than introducing another sandbox layer. Bubblewrap retains its upstream license; no upstream source is copied here.
