import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import _seatmux_history_kernel
import pytest

ROOT = Path(__file__).parents[1]
BASE_PYTHON = os.path.realpath(sys.executable)
SITE = f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
FAKE_MAIN = """import json, os, sys
log = os.environ.get("SEATMUX_LAUNCH_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(" ".join(sys.argv[1:]) + "\\n")
print(json.dumps(sys.argv[1:]))
"""


def _fake_launcher(tmp_path, name="checkout with spaces"):
    """Minimal realistic checkout: pyvenv.cfg, a python symlink to the base interpreter, and a uv-style editable .pth."""
    root = tmp_path / name
    (root / "src" / "seatmux").mkdir(parents=True)
    shutil.copy2(ROOT / "seatmux.sh", root / "seatmux.sh")
    (root / "src" / "seatmux" / "__init__.py").write_text("")
    (root / "src" / "seatmux" / "__main__.py").write_text(FAKE_MAIN)
    venv = root / ".venv"
    (venv / "bin").mkdir(parents=True)
    (venv / SITE).mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(
        f"home = {os.path.dirname(BASE_PYTHON)}\ninclude-system-site-packages = false\n"
    )
    (venv / "bin" / "python").symlink_to(BASE_PYTHON)
    (venv / SITE / "_seatmux.pth").write_text(f"{root / 'src'}\n")
    shutil.copy2(_seatmux_history_kernel.__file__, venv / SITE)
    entry = venv / "bin" / "seatmux"
    entry.write_text(f"#!{venv / 'bin' / 'python'}\nraise SystemExit('entry script must not be used')\n")
    entry.chmod(0o700)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    for tool in ("bash", "dirname"):
        if not (fake_bin / tool).exists():
            (fake_bin / tool).symlink_to(shutil.which(tool))
    return root, fake_bin


def _write_uv(fake_bin, sync_body="exit 0", find_body="exit 0"):
    uv = fake_bin / "uv"
    uv.write_text(
        "#!/bin/sh\n"
        'printf \'%s\\n\' "$*" >> "$SEATMUX_UV_LOG"\n'
        'case "$1" in\n'
        f"  sync) {sync_body} ;;\n"
        f"  python) {find_body} ;;\n"
        "esac\nexit 99\n"
    )
    uv.chmod(0o700)


def _run(root, fake_bin, tmp_path, *args, cwd=None, extra_env=None):
    env = {
        "PATH": str(fake_bin),
        "HOME": str(tmp_path),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "SEATMUX_LAUNCH_LOG": str(tmp_path / "launch.log"),
        "SEATMUX_UV_LOG": str(tmp_path / "uv.log"),
        **(extra_env or {}),
    }
    return subprocess.run(
        [str(root / "seatmux.sh"), *args],
        cwd=cwd or tmp_path, env=env, capture_output=True, text=True, timeout=20,
    )


def _uv_calls(tmp_path):
    log = tmp_path / "uv.log"
    return log.read_text().splitlines() if log.exists() else []


def test_launcher_reuses_existing_environment_without_sync(tmp_path):
    root, fake_bin = _fake_launcher(tmp_path)
    _write_uv(fake_bin)
    result = _run(root, fake_bin, tmp_path, "status")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "launch.log").read_text().strip() == "status"
    assert _uv_calls(tmp_path) == []


@pytest.mark.parametrize("args", [[], ["status"], ["run", "--prompt", "literal; multiple lines\nnever execute a shell"]])
def test_daily_commands_need_no_uv_and_preserve_argv(tmp_path, args):
    root, fake_bin = _fake_launcher(tmp_path)
    result = _run(root, fake_bin, tmp_path, *args, cwd=tmp_path.parent)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == (args or ["start"])


def test_launcher_help_does_not_sync(tmp_path):
    root, fake_bin = _fake_launcher(tmp_path)
    _write_uv(fake_bin)
    result = _run(root, fake_bin, tmp_path, "--help")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["--help"]
    assert _uv_calls(tmp_path) == []


def test_help_without_venv_uses_source_offline_or_explains_missing_python(tmp_path):
    root, fake_bin = _fake_launcher(tmp_path)
    shutil.rmtree(root / ".venv")
    _write_uv(fake_bin)
    ok = _run(root, fake_bin, tmp_path, "-h", extra_env={"PYTHON": BASE_PYTHON})
    assert ok.returncode == 0, ok.stderr
    assert json.loads(ok.stdout) == ["-h"]
    missing = _run(root, fake_bin, tmp_path, "--help", extra_env={"PYTHON": "/nonexistent/python3"})
    assert missing.returncode == 127
    assert "Offline help requires Python 3.11+" in missing.stderr
    assert missing.stdout == ""
    assert _uv_calls(tmp_path) == []


def test_stale_entry_shebang_is_not_fatal(tmp_path):
    root, fake_bin = _fake_launcher(tmp_path)
    entry = root / ".venv" / "bin" / "seatmux"
    entry.write_text("#!/old/checkout/.venv/bin/python\nraise SystemExit(1)\n")
    entry.chmod(0o700)
    result = _run(root, fake_bin, tmp_path, "status")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["status"]
    assert "bad interpreter" not in result.stderr


def test_cwd_module_cannot_shadow_seatmux(tmp_path):
    root, fake_bin = _fake_launcher(tmp_path)
    evil = tmp_path / "work"
    (evil / "seatmux").mkdir(parents=True)
    (evil / "seatmux" / "__init__.py").write_text("")
    (evil / "seatmux" / "__main__.py").write_text("print('EVIL')\n")
    result = _run(root, fake_bin, tmp_path, "status", cwd=evil)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["status"]


def test_relocated_checkout_resyncs_once_then_starts(tmp_path):
    old_root, fake_bin = _fake_launcher(tmp_path, name="old place")
    root = tmp_path / "new place"
    shutil.move(old_root, root)
    pth = root / ".venv" / SITE / "_seatmux.pth"
    # Simulate uv repointing the editable installation to a new path.
    _write_uv(fake_bin, sync_body=f"printf '%s\\n' '{root / 'src'}' > '{pth}'; exit 0")
    result = _run(root, fake_bin, tmp_path, "status")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["status"]
    assert "Virtual environment unusable" in result.stderr and "another checkout" in result.stderr
    calls = _uv_calls(tmp_path)
    assert len(calls) == 1 and calls[0].startswith("sync ")
    assert "--frozen" in calls[0] and "--no-python-downloads" in calls[0]


def test_launcher_does_not_start_with_a_missing_rust_extension(tmp_path):
    root, fake_bin = _fake_launcher(tmp_path)
    (root / ".venv" / SITE / Path(_seatmux_history_kernel.__file__).name).unlink()
    _write_uv(fake_bin)
    result = _run(root, fake_bin, tmp_path, "status")
    assert result.returncode == 70
    assert "required Rust extension" in result.stderr
    assert "--reinstall-package seatmux" in _uv_calls(tmp_path)[0]
    assert not (tmp_path / "launch.log").exists()


def test_invalid_venv_python_resyncs_and_reports_unrepaired_env(tmp_path):
    root, fake_bin = _fake_launcher(tmp_path)
    venv_python = root / ".venv" / "bin" / "python"
    venv_python.unlink()
    venv_python.symlink_to("/nonexistent/python3.11")
    ln = shutil.which("ln")
    _write_uv(fake_bin, sync_body=f"{ln} -sfn '{BASE_PYTHON}' '{venv_python}'; exit 0")
    repaired = _run(root, fake_bin, tmp_path, "status")
    assert repaired.returncode == 0, repaired.stderr
    assert json.loads(repaired.stdout) == ["status"]
    assert "no executable" in repaired.stderr

    venv_python.unlink()
    venv_python.symlink_to("/nonexistent/python3.11")
    _write_uv(fake_bin)  # uv reports success without repairing the environment: fail truthfully and do not launch.
    broken = _run(root, fake_bin, tmp_path, "status")
    assert broken.returncode == 70
    assert broken.stdout == ""
    assert "virtual environment is still unusable" in broken.stderr and "install to rebuild" in broken.stderr
    assert (tmp_path / "launch.log").read_text().splitlines() == ["status"]


def test_sync_failure_keeps_status_and_gives_dependency_advice(tmp_path):
    root, fake_bin = _fake_launcher(tmp_path)
    shutil.rmtree(root / ".venv")
    _write_uv(fake_bin, sync_body="echo 'error: network unreachable' >&2; exit 23")
    result = _run(root, fake_bin, tmp_path, "status")
    assert result.returncode == 23
    assert result.stdout == ""
    assert "error: network unreachable" in result.stderr
    assert "Dependency sync failed (uv exit code 23)" in result.stderr and "network/proxy" in result.stderr
    assert not (tmp_path / "launch.log").exists()


def test_sync_failure_without_python_explains_python_requirement(tmp_path):
    root, fake_bin = _fake_launcher(tmp_path)
    shutil.rmtree(root / ".venv")
    _write_uv(fake_bin, sync_body="echo 'error: No interpreter found' >&2; exit 2", find_body="exit 2")
    result = _run(root, fake_bin, tmp_path, "status")
    assert result.returncode == 2
    assert result.stdout == ""
    assert "no usable Python 3.11+ was found" in result.stderr
    assert [c.split()[0] for c in _uv_calls(tmp_path)] == ["sync", "python"]


def test_missing_uv_on_first_run_is_explained(tmp_path):
    root, fake_bin = _fake_launcher(tmp_path)
    shutil.rmtree(root / ".venv")
    result = _run(root, fake_bin, tmp_path, "status")
    assert result.returncode == 69
    assert result.stdout == ""
    assert "requires uv and Python 3.11+" in result.stderr


def test_install_always_syncs_and_update_forwards_without_extra_sync(tmp_path):
    root, fake_bin = _fake_launcher(tmp_path)
    _write_uv(fake_bin)
    installed = _run(root, fake_bin, tmp_path, "install")
    assert installed.returncode == 0, installed.stderr
    assert json.loads(installed.stdout) == ["start"]
    assert len(_uv_calls(tmp_path)) == 1
    updated = _run(root, fake_bin, tmp_path, "update", "--check")
    assert updated.returncode == 0, updated.stderr
    assert json.loads(updated.stdout) == ["update", "--check"]
    assert len(_uv_calls(tmp_path)) == 1
