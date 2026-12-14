import argparse
import json
import shlex
from types import SimpleNamespace

import pytest

from seatmux import deploy, service


def test_foreground_commands_cannot_target_another_registered_instance(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    service._write_config({'unit': service.DEFAULT_UNIT, 'home': str(tmp_path / 'live'), 'port': 8765})
    monkeypatch.setattr(service, '_source_root', lambda: tmp_path / 'source with spaces')
    monkeypatch.setattr(service, '_status', lambda _: pytest.fail('Must not query the unit of another instance'))
    home = tmp_path / 'isolated home'
    info = deploy.runtime_info(home, 18765)
    assert info['unit'] is None
    assert set(info['commands']) == {'health', 'foreground', 'tunnel'}
    assert shlex.split(info['commands']['foreground']) == [
        str(tmp_path / 'source with spaces' / 'seatmux.sh'), '--home', str(home),
        'ui', '--port', '18765', '--no-open',
    ]


def test_proxy_url_drops_credential_paths_and_handles_bad_ports():
    assert deploy.redact('http://u:p@example.org:3128/path?secret=value#token') == 'http://***@example.org:3128'
    assert deploy.redact('http://u:p@example.org:bad') == '***'
    assert deploy.redact('http://u:p@[::1]:3128') == 'http://***@[::1]:3128'


def test_repeated_noop_update_keeps_previous_rollback_point(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setattr(service, '_source_root', lambda: tmp_path)
    monkeypatch.setattr(service, '_which', lambda name: '/bin/' + name)
    monkeypatch.setattr(deploy, 'installed_version', lambda: '0.1')
    deploy.record_update('aaa1234', '0.0')
    def run(argv):
        return SimpleNamespace(returncode=0, stdout='bbb1234\n' if 'rev-parse' in argv else '', stderr='')
    monkeypatch.setattr(service, '_run', run)
    assert service._update(argparse.Namespace()) == 0
    assert json.loads(deploy._state_path().read_text())['previous_rev'] == 'aaa1234'


def test_multi_instance_cannot_reuse_another_home_or_port(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    service._write_config({'unit':service.DEFAULT_UNIT, 'home':str(tmp_path/'state'), 'port':8765})
    monkeypatch.setattr(service, '_systemd_required', lambda: pytest.fail('Reject conflicts before calling systemd'))
    with pytest.raises(service.ServiceFailure, match='Another instance already registered'):
        service._start(argparse.Namespace(home=tmp_path/'state', port=8766, unit='seatmux-b.service'))
