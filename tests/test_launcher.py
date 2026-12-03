import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def _fake_launcher(tmp_path):
    root = tmp_path / "checkout with spaces"
    root.mkdir()
    shutil.copy2(ROOT / "seatmux.sh", root / "seatmux.sh")
    (root / ".venv" / "bin").mkdir(parents=True)
    (root / ".venv" / "bin" / "seatmux").write_text(
        "#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$SEATMUX_LAUNCH_LOG\"\nexit 0\n"
    )
    (root / ".venv" / "bin" / "seatmux").chmod(0o700)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "uv").write_text("#!/bin/sh\nprintf 'uv\\n' >> \"$SEATMUX_UV_LOG\"\nexit 0\n")
    (fake_bin / "uv").chmod(0o700)
    return root, fake_bin


def test_launcher_reuses_existing_environment_without_sync(tmp_path):
    root, fake_bin = _fake_launcher(tmp_path)
    launch_log = tmp_path / "launch.log"
    uv_log = tmp_path / "uv.log"
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "SEATMUX_LAUNCH_LOG": str(launch_log),
        "SEATMUX_UV_LOG": str(uv_log),
    }
    result = subprocess.run(
        [str(root / "seatmux.sh"), "status"], env=env, capture_output=True, text=True
    )
    assert result.returncode == 0
    assert launch_log.read_text().strip() == "status"
    assert not uv_log.exists()


@pytest.mark.parametrize("args", [[], ["status"], ["run", "--prompt", "literal; 多行\n不执行 shell"]])
def test_daily_commands_need_no_uv_and_preserve_argv(tmp_path, args):
    root, fake_bin = _fake_launcher(tmp_path)
    (fake_bin / "uv").unlink()
    for name in ("bash", "dirname"):
        (fake_bin / name).symlink_to(shutil.which(name))
    entry = root / ".venv/bin/seatmux"
    entry.write_text(f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    result = subprocess.run([str(root / "seatmux.sh"), *args],
                            cwd=tmp_path.parent, env={**os.environ, "PATH": str(fake_bin)},
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == (args or ["start"])


def test_launcher_help_does_not_sync(tmp_path):
    root, fake_bin = _fake_launcher(tmp_path)
    uv_log = tmp_path / "uv.log"
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "SEATMUX_UV_LOG": str(uv_log),
    }
    result = subprocess.run(
        [str(root / "seatmux.sh"), "--help"], env=env, capture_output=True, text=True
    )
    assert result.returncode == 0
    assert not uv_log.exists()
