import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]


def _copy_launcher(tmp_path, uv_exit_code=0):
    root = tmp_path / "checkout with spaces"
    root.mkdir()
    shutil.copy2(ROOT / "seatmux.sh", root / "seatmux.sh")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    package = root / "src" / "seatmux"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "__main__.py").write_text('print(\'{"source":"fake-seatmux"}\')\n')
    (fake_bin / "uv").write_text(
        f"""#!{sys.executable}
import sys, venv
from pathlib import Path
print('uv stdout log')
print('uv stderr log', file=sys.stderr)
if sys.argv[1] == 'python':
    sys.exit(0)
project = Path(sys.argv[sys.argv.index('--project') + 1])
if {uv_exit_code} == 0:
    target = project / '.venv'
    venv.EnvBuilder(with_pip=False).create(target)
    site = target / 'lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages'
    (site / '_seatmux.pth').write_text(str(project / 'src') + '\\n')
sys.exit({uv_exit_code})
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
