"""Restricted browser handoff for official CLIs.

No browser is opened on the server; a private, short-lived BROWSER/xdg-open channel captures the current
authentication URL, and the official domain and sensitive parameters are checked before writing and delivery.
"""

from __future__ import annotations

import inspect
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from seatmux.models import AgentSpec, SeatMuxError

_MAX_URL = 4096
_MAX_RECORDS = 16
_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_SECRET_QUERY_KEYS = {
    "access_token",
    "api_key",
    "apikey",
    "auth_token",
    "code",
    "id_token",
    "password",
    "refresh_token",
    "secret",
    "token",
}


def _clean_url(value: str, *, allow_local_token: bool = False) -> str | None:
    value = value.strip().rstrip(".,);]}")
    if len(value) > _MAX_URL or any(ord(char) < 32 for char in value):
        return None
    try:
        parts = urlsplit(value)
        _ = parts.port  # Invalid ports or IPv6 must be rejected without terminating the authentication session.
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or parts.username or parts.password:
        return None
    if not parts.hostname or parts.fragment:
        return None
    if not allow_local_token and any(key.lower() in _SECRET_QUERY_KEYS for key in parse_qs(parts.query)):
        return None
    return value


def _matches_auth_hosts(url: str, *, agent_name: str, auth_hosts: tuple[str, ...]) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    path = parts.path or "/"
    if agent_name == "deepseek":
        try:
            port = parts.port
        except ValueError:
            return False
        return parts.scheme == "http" and host == "127.0.0.1" and bool(port)
    if parts.scheme != "https":
        return False
    for entry in auth_hosts:
        entry = entry.lower().rstrip("/")
        entry_host, _, entry_path = entry.partition("/")
        if host != entry_host and not host.endswith("." + entry_host):
            continue
        if entry_path and not path.lower().startswith("/" + entry_path.lstrip("/")):
            continue
        return True
    return False


def _matches_provider(url: str, spec: AgentSpec) -> bool:
    return _matches_auth_hosts(url, agent_name=spec.name, auth_hosts=spec.auth_hosts)


def extract_authorization_url(text: str, spec: AgentSpec) -> str | None:
    """Extract only authentication URLs allowed for the registered vendor from bounded text."""
    for match in _URL_RE.finditer(text[: 64 * 1024]):
        candidate = _clean_url(match.group(0), allow_local_token=spec.name == "deepseek")
        if candidate and _matches_provider(candidate, spec):
            return candidate
    return None


class BrowserBridge:
    """Private channel and browser-launch adapter dedicated to one authentication subprocess."""

    def __init__(self, spec: AgentSpec, *, home: str | Path):
        self.spec = spec
        self.root = Path(tempfile.mkdtemp(prefix=".login-", dir=Path(home)))
        self.root.chmod(0o700)
        self.channel = self.root / "urls.jsonl"
        self.channel.touch(mode=0o600)
        self.helper = self.root / "browser-helper"
        self._write_helper()
        self._offset = 0
        self._pending = ""
        self._closed = False

    def _write_helper(self) -> None:
        # The same URL rule applies before the child writes and before the parent delivers; rejected secrets are never stored.
        python_bin = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable
        payload = (
            f"#!{python_bin} -I\n"
            "from __future__ import annotations\n"
            "import fcntl, json, os, sys\n"
            "from urllib.parse import parse_qs, urlsplit\n"
            f"_MAX_URL = {_MAX_URL!r}\n"
            f"_SECRET_QUERY_KEYS = {set(_SECRET_QUERY_KEYS)!r}\n"
            f"_AGENT_NAME = {self.spec.name!r}\n"
            f"_AUTH_HOSTS = {tuple(self.spec.auth_hosts)!r}\n\n"
            + inspect.getsource(_clean_url)
            + "\n"
            + inspect.getsource(_matches_auth_hosts)
            + "\n"
            "path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'urls.jsonl')\n"
            "try:\n"
            "    with open(path, 'a', encoding='utf-8', opener=lambda p, f: os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)) as stream:\n"
            "        fcntl.flock(stream, fcntl.LOCK_EX)\n"
            "        for value in sys.argv[1:16]:\n"
            "            candidate = _clean_url(value, allow_local_token=_AGENT_NAME == 'deepseek')\n"
            "            if not candidate or not _matches_auth_hosts(candidate, agent_name=_AGENT_NAME, auth_hosts=_AUTH_HOSTS):\n"
            "                continue\n"
            "            record = json.dumps({'url': candidate}, ensure_ascii=True) + '\\n'\n"
            "            if os.fstat(stream.fileno()).st_size + len(record) > 65536:\n"
            "                break\n"
            "            stream.write(record)\n"
            "            stream.flush()\n"
            "except OSError:\n"
            "    pass\n"
        )
        self.helper.write_text(payload)
        self.helper.chmod(0o700)
        for name in ("xdg-open", "sensible-browser"):
            link = self.root / name
            try:
                link.symlink_to(self.helper.name)
            except FileExistsError:
                pass

    def environment(self, env: dict[str, str]) -> dict[str, str]:
        result = dict(env)
        result["BROWSER"] = str(self.helper)
        result["PATH"] = str(self.root) + os.pathsep + result.get("PATH", "")
        return result

    def _read_records(self) -> list[str]:
        if self._closed:
            return []
        try:
            with self.channel.open(encoding="utf-8") as stream:
                stream.seek(self._offset)
                data = stream.read(64 * 1024)
                self._offset = stream.tell()
        except OSError:
            return []
        if not data:
            return []
        lines = (self._pending + data).splitlines()
        if not data.endswith("\n"):
            self._pending = lines.pop() if lines else self._pending + data
        else:
            self._pending = ""
        urls = []
        for line in lines[:_MAX_RECORDS]:
            try:
                value = json.loads(line).get("url", "")
            except (ValueError, AttributeError):
                continue
            if isinstance(value, str):
                urls.append(value)
        return urls

    def poll(self) -> str | None:
        for value in self._read_records():
            candidate = _clean_url(value, allow_local_token=self.spec.name == "deepseek")
            if candidate and _matches_provider(candidate, self.spec):
                return candidate
        return None

    def cleanup(self) -> None:
        if self._closed:
            return
        self._closed = True
        shutil.rmtree(self.root, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.cleanup()


def validate_browser_login(spec: AgentSpec) -> None:
    if spec.login_mode not in {"browser", "web_config"}:
        raise SeatMuxError(
            "browser_login_unavailable",
            f"{spec.name} supports only official interactive terminal sign-in; use the official terminal button.",
        )
    if spec.login_args is None:
        raise SeatMuxError("login_not_automated", f"Sign in following the official instructions: {spec.install_url}")
