import json
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[1]


def _copy_launcher(tmp_path, uv_exit_code=0):
    root = tmp_path / "checkout with spaces"
    root.mkdir()
    shutil.copy2(ROOT / "seatmux.sh", root / "seatmux.sh")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "uv").write_text(
        f"""#!/bin/sh
project=
while [ "$#" -gt 0 ]; do
    if [ "$1" = "--project" ]; then
        project=$2
        shift 2
    else
        shift
    fi
done
printf '%s\\n' 'uv stdout log'
printf '%s\\n' 'uv stderr log' >&2
mkdir -p "$project/.venv/bin"
cat > "$project/.venv/bin/seatmux" <<'SEATMUX'
#!/bin/sh
printf '%s\\n' '{{"source":"fake-seatmux"}}'
SEATMUX
chmod 700 "$project/.venv/bin/seatmux"
exit {uv_exit_code}
"""
    )
    (fake_bin / "uv").chmod(0o700)
    return root, fake_bin


def _run_launcher(root, fake_bin):
    return subprocess.run(
        [str(root / "seatmux.sh")],
        env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=5,
    )


def test_initial_sync_keeps_stdout_machine_readable(tmp_path):
    root, fake_bin = _copy_launcher(tmp_path)

    result = _run_launcher(root, fake_bin)

    assert result.returncode == 0
    assert result.stdout.splitlines() == ['{"source":"fake-seatmux"}']
    assert json.loads(result.stdout) == {"source": "fake-seatmux"}
    assert "uv stdout log" in result.stderr
    assert "uv stderr log" in result.stderr


def test_initial_sync_failure_preserves_uv_exit_code_and_skips_seatmux(tmp_path):
    root, fake_bin = _copy_launcher(tmp_path, uv_exit_code=37)

    result = _run_launcher(root, fake_bin)

    assert result.returncode == 37
    assert result.stdout == ""
    assert "uv stdout log" in result.stderr
    assert "uv stderr log" in result.stderr
