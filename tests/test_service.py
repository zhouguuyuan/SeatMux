import argparse
import json

import pytest

from seatmux import service
from seatmux.models import SeatMuxError


def test_render_unit_quotes_paths_and_does_not_persist_auth(monkeypatch):
    monkeypatch.setenv("PATH", "/bin:/path with spaces")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-be-written")
    text = service.render_unit(
        {"home": "/tmp/seat mux/%profile/$state", "port": 9876, "unit": service.DEFAULT_UNIT}
    )
    assert '"/tmp/seat mux/%%profile/$$state"' in text
    assert "StartLimitIntervalSec=60" in text
    assert "StartLimitBurst=3" in text
    assert "After=default.target" not in text
    assert "UMask=0077" in text
    assert "KillMode=control-group" in text
    assert "Restart=on-failure" in text
    assert "OPENAI_API_KEY" not in text
    assert "HTTP_PROXY" in text


def test_config_is_atomic_secret_free_and_mode_0600(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    service._write_config({"home": tmp_path / "state", "port": 8765, "unit": service.DEFAULT_UNIT})
    path = service.config_path()
    assert path.stat().st_mode & 0o777 == 0o600
    data = json.loads(path.read_text())
    assert data == {
        "home": str((tmp_path / "state").resolve()),
        "port": 8765,
        "unit": service.DEFAULT_UNIT,
        "version": 1,
    }
    assert set(data) == {"home", "port", "unit", "version"}


def test_non_owned_unit_requires_adopt_and_keeps_backup(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = service.unit_path()
    path.parent.mkdir(parents=True)
    path.write_text("[Service]\nExecStart=/old/service\n")
    config = {"home": str(tmp_path / "state"), "port": 9001, "unit": service.DEFAULT_UNIT}
    with pytest.raises(SeatMuxError) as exc:
        service._write_unit(config)
    assert exc.value.code == "unit_not_owned"
    _, backup = service._write_unit(config, adopt=True)
    assert backup is not None and backup.read_text() == "[Service]\nExecStart=/old/service\n"
    assert service.UNIT_MARKER in path.read_text()


def test_service_parser_uses_suppressed_subcommand_home():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    service.configure_parser(sub)
    args = parser.parse_args(["start", "--port", "9000"])
    assert args.port == 9000
    assert not hasattr(args, "home")


def test_status_json_is_one_line_when_systemd_missing(monkeypatch, capsys):
    monkeypatch.setattr(service, "_which", lambda name: None)
    args = argparse.Namespace(command="status", json=True)
    assert service.handle(args) == 69
    output = capsys.readouterr().out.splitlines()
    assert len(output) == 1
    assert json.loads(output[0])["error"]["code"] == "systemd_unavailable"


def _owned_service(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    service._write_config({"home": tmp_path / "state", "port": 8765, "unit": service.DEFAULT_UNIT})
    path = service.unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(service.UNIT_MARKER + "\n")
    return path


def test_start_idempotent_active_service_does_not_rewrite(monkeypatch, tmp_path):
    path = _owned_service(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "_systemd_required", lambda: "/bin/systemctl")
    monkeypatch.setattr(
        service, "_show", lambda config: {"ActiveState": "active", "MainPID": "123"}
    )
    ready = []
    monkeypatch.setattr(service, "_wait_ready", lambda config: ready.append(config) or {"status": "ok"})
    monkeypatch.setattr(service, "_write_unit", lambda *args, **kwargs: pytest.fail("rewrite"))
    monkeypatch.setattr(service, "_write_config", lambda *args, **kwargs: pytest.fail("rewrite"))
    args = argparse.Namespace(home=None, port=None, no_open=True, adopt=False)
    assert service._start(args) == 0
    assert ready and path.exists()


def test_start_propagates_show_failure(monkeypatch, tmp_path):
    _owned_service(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "_systemd_required", lambda: "/bin/systemctl")
    failure = service.ServiceFailure("show_failed", "show failed", 77)
    monkeypatch.setattr(service, "_show", lambda config: (_ for _ in ()).throw(failure))
    with pytest.raises(service.ServiceFailure) as exc:
        service._start(argparse.Namespace(home=None, port=None, no_open=True, adopt=False))
    assert exc.value is failure


def test_health_bypasses_proxy_and_rejects_pid_mismatch(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"status":"ok","app":"seatmux","pid":99}'

    class Opener:
        def open(self, url, timeout):
            seen["url"] = url
            seen["timeout"] = timeout
            return Response()

    def build_opener(proxy):
        seen["proxy"] = proxy
        return Opener()

    monkeypatch.setattr(service.urllib.request, "build_opener", build_opener)
    with pytest.raises(service.ServiceFailure, match="pid"):
        service._health(8765, 100)
    assert isinstance(seen["proxy"], service.urllib.request.ProxyHandler)
    assert seen["proxy"].proxies == {}


def test_logs_follow_uses_inherited_stdio_and_bounded_history(monkeypatch, tmp_path):
    _owned_service(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "_systemd_required", lambda: "/bin/systemctl")
    monkeypatch.setattr(service, "_which", lambda name: "/usr/bin/" + name)
    calls = []
    monkeypatch.setattr(service.subprocess, "call", lambda command: calls.append(command) or 7)
    args = argparse.Namespace(follow=True)
    assert service._logs(args) == 7
    assert calls == [[
        "/usr/bin/journalctl",
        "--user",
        "-u",
        service.DEFAULT_UNIT,
        "--no-pager",
        "-n",
        "100",
        "-f",
    ]]


def test_logs_keyboard_interrupt_is_shell_cancel(monkeypatch, tmp_path):
    _owned_service(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "_systemd_required", lambda: "/bin/systemctl")
    monkeypatch.setattr(service, "_which", lambda name: "/usr/bin/" + name)

    def interrupt(command):
        raise KeyboardInterrupt

    monkeypatch.setattr(service.subprocess, "call", interrupt)
    assert service._logs(argparse.Namespace(follow=False)) == 130


def test_logs_parser_supports_follow_aliases():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    service.configure_parser(sub)
    assert parser.parse_args(["logs", "-f"]).follow is True
    assert parser.parse_args(["logs", "--follow"]).follow is True


@pytest.mark.parametrize("linger_value,request_linger,expect_enable", [("yes", True, False), ("no", True, True)])
def test_autostart_reports_linger_and_requests_when_needed(
    monkeypatch, tmp_path, capsys, linger_value, request_linger, expect_enable
):
    _owned_service(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "_which", lambda name: "/usr/bin/" + name)
    systemctl_calls = []
    monkeypatch.setattr(
        service, "_systemctl", lambda *args: systemctl_calls.append(args) or service.subprocess.CompletedProcess(args, 0)
    )
    login_calls = []

    def fake_run(argv, **kwargs):
        login_calls.append(argv)
        if argv[1] == "show-user":
            return service.subprocess.CompletedProcess(argv, 0, stdout=linger_value + "\n", stderr="")
        return service.subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(service, "_run", fake_run)
    args = argparse.Namespace(autostart_action="enable", linger=request_linger)
    assert service._autostart(args) == 0
    enable_calls = [call for call in login_calls if call[1] == "enable-linger"]
    assert bool(enable_calls) is expect_enable
    output = capsys.readouterr().out
    assert "Enabled start on user login" in output
    assert "User linger enabled" in output


def test_update_refuses_dirty_source(monkeypatch, tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    monkeypatch.setattr(service, "_source_root", lambda: root)
    monkeypatch.setattr(service, "_which", lambda name: "/usr/bin/" + name)
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return service.subprocess.CompletedProcess(argv, 0, stdout=" M src/seatmux/service.py\n", stderr="")

    monkeypatch.setattr(service, "_run", fake_run)
    with pytest.raises(service.ServiceFailure) as exc:
        service._update(argparse.Namespace())
    assert exc.value.code == "source_dirty"
    assert len(calls) == 1
