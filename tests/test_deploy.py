import argparse
import json
import socket
import subprocess

import pytest

from seatmux import cli, deploy, service


@pytest.fixture
def config_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for name in service._PROXY_NAMES:
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _done(argv, code=0, out=""):
    return subprocess.CompletedProcess(argv, code, out, "")


def test_instances_have_separate_config_and_unit(config_home):
    service._write_config({"home": config_home / "a", "port": 8765, "unit": service.DEFAULT_UNIT})
    args = argparse.Namespace(unit="seatmux-b.service", home=config_home / "b", port=8766)
    second = service._service_config(args)
    assert second["unit"] == "seatmux-b.service"
    service._write_config(second)
    assert service.config_path("seatmux-b.service").name == "service-seatmux-b.json"
    default = service._service_config(argparse.Namespace())
    assert default["port"] == 8765 and default["home"].endswith("/a")
    again = service._service_config(argparse.Namespace(unit="seatmux-b.service"))
    assert again["port"] == 8766 and again["home"].endswith("/b")
    assert {row["unit"] for row in deploy.service_configs()} == {
        service.DEFAULT_UNIT, "seatmux-b.service"}
    with pytest.raises(service.ServiceFailure):
        service.config_path("../evil.service")


def test_unit_proxy_is_visible_and_credentials_redacted(config_home, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://user:secret@proxy.example:3128")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = {"home": str(config_home / "s"), "port": port, "unit": service.DEFAULT_UNIT}
    service._write_unit(config)
    baked = deploy.unit_environment()
    assert baked == {"HTTPS_PROXY": "http://***@proxy.example:3128", "NO_PROXY": "localhost,127.0.0.1"}
    monkeypatch.delenv("HTTPS_PROXY")
    monkeypatch.setattr(deploy.shutil, "which", lambda name: "/bin/" + name)
    monkeypatch.setattr(service, "_status", lambda cfg: {
        "owned": True, "enabled": True, "active": False, "active_state": "inactive", "linger": False})
    monkeypatch.setattr(deploy, "_port_free", lambda port: True)
    rows = {row["check"]: row for row in deploy.checks(config)}
    assert rows["proxy"]["status"] == "warn" and "restart" in rows["proxy"]["fix"]
    assert "secret" not in json.dumps(rows)
    assert rows["linger"]["fix"].endswith("autostart enable --linger")
    assert rows["health"]["fix"].endswith(" start --no-open")


def test_doctor_deploy_flags_foreign_port_owner(config_home, monkeypatch, capsys):
    monkeypatch.setattr(deploy.shutil, "which", lambda name: None)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        service._write_config({"home": config_home / "s", "port": port, "unit": service.DEFAULT_UNIT})
        code = cli.main(["doctor", "--deploy"])
    rows = {row["check"]: row for row in json.loads(capsys.readouterr().out)}
    assert code == 1
    assert rows["port"]["status"] == "fail" and str(port) in rows["port"]["fix"]
    assert rows["service_manager"]["status"] == "warn" and " ui --port " in rows["service_manager"]["fix"]


def test_uninstall_requires_yes_and_keeps_data(config_home, monkeypatch, capsys):
    home = config_home / "state"
    (home / "profiles").mkdir(parents=True)
    config = {"home": str(home), "port": 8765, "unit": service.DEFAULT_UNIT}
    service._write_config(config)
    path, _ = service._write_unit(config)
    calls = []
    monkeypatch.setattr(deploy.shutil, "which", lambda name: "/bin/" + name)
    monkeypatch.setattr(service, "_systemctl", lambda *a: calls.append(a) or _done(a))
    assert cli.main(["uninstall"]) == 2
    assert path.exists() and calls == []
    assert cli.main(["uninstall", "--yes"]) == 0
    assert calls == [("stop", service.DEFAULT_UNIT), ("disable", service.DEFAULT_UNIT), ("daemon-reload",)]
    assert not path.exists() and not service.config_path().exists()
    assert (home / "profiles").is_dir()
    assert "Preserve" in capsys.readouterr().out


def test_uninstall_refuses_foreign_unit(config_home):
    path = service.unit_path()
    path.parent.mkdir(parents=True)
    path.write_text("[Service]\nExecStart=/bin/true\n")
    assert cli.main(["uninstall", "--yes"]) == 2
    assert path.exists()


def test_update_records_revision_and_rollback_resets(config_home, monkeypatch, tmp_path):
    root = tmp_path / "checkout"
    monkeypatch.setattr(service, "_source_root", lambda: root)
    monkeypatch.setattr(service, "_which", lambda name: "/bin/" + name)
    monkeypatch.setattr(deploy.shutil, "which", lambda name: "/bin/" + name)
    monkeypatch.setattr(deploy, "installed_version", lambda: "0.1.0")
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return _done(argv, out=("abc1234def\n" if sum('rev-parse' in call for call in calls) == 1 else 'fff1234def\n') if "rev-parse" in argv else "")

    monkeypatch.setattr(service, "_run", fake_run)
    assert service.handle(argparse.Namespace(command="update")) == 0
    state = json.loads((config_home / "config/seatmux/update-state.json").read_text())
    assert state["previous_rev"] == "abc1234def" and state["method"] == "source"
    calls.clear()
    assert cli.main(["rollback"]) == 0
    assert calls[1] == ["/bin/git", "-C", str(root), "reset", "--keep", "abc1234def"]
    assert calls[2][:2] == ["/bin/uv", "sync"]


def test_rollback_without_record_fails(config_home):
    assert cli.main(["rollback"]) == 2


def test_tunnel_and_health_commands(config_home, monkeypatch, capsys):
    service._write_config({"home": config_home / "s", "port": 8799, "unit": service.DEFAULT_UNIT})
    assert cli.main(["tunnel", "--json", "--target", "me@box", "--local-port", "18799"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"command": "ssh -N -L 18799:127.0.0.1:8799 me@box", "url": "http://127.0.0.1:18799/"}
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        free = sock.getsockname()[1]
    assert cli.main(["health", "--port", str(free), "--timeout", "0.5"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "unhealthy"
    monkeypatch.setattr(deploy, "_fetch_health", lambda port, timeout: {"status": "ok", "app": "seatmux"})
    assert cli.main(["health"]) == 0
    assert json.loads(capsys.readouterr().out)["port"] == 8799


def test_runtime_info_foreground_is_secret_free(config_home, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://u:p@h:1")
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    info = deploy.runtime_info(config_home / "s", 8123)
    assert info["mode"] == "foreground" and info["unit"] is None
    assert info["listen"] == "127.0.0.1:8123" and info["exposure"] == "loopback"
    assert info["proxy"] == {"HTTP_PROXY": "http://***@h:1"}
    assert info["commands"]["tunnel"].startswith("ssh -N -L 8123:127.0.0.1:8123 ")
    assert "p@h" not in json.dumps(info)
