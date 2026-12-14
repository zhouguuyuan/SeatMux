"""Read-only quota adapter for the selected managed account; never refreshes, copies, or persists credentials."""
from __future__ import annotations

import asyncio
import json
import os
import stat
import time
from datetime import datetime
from pathlib import Path

import httpx

from seatmux.models import QuotaSnapshot, QuotaWindow, SeatMuxError

QUOTA_URL = "https://daily-cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary"
SOURCE = "official-quota-http"
MAX_RESPONSE = 1 << 20


def parse_groups(groups, account, group, ttl=120, *, source="official-cli"):
    """The CLI wrapper and verified HTTP responses share window-integrity rules; groups are never guessed from display names."""
    try:
        if isinstance(groups, list):
            buckets = []
            for entry in groups:
                buckets.extend(entry["buckets"] if "buckets" in entry else [entry])
            keys = [bucket["id"] for bucket in buckets]
            if len(set(keys)) != len(keys):
                raise ValueError("duplicate quota window")
            groups = dict(zip(keys, buckets))
        declared = {key: value for key, value in groups.items() if key.startswith(group + "-")}
        if not declared and any(key.startswith(("gemini-", "3p-")) for key in groups):
            return QuotaSnapshot(account, group, ttl=ttl, source=source,
                                 error="quota_group_unavailable")
        complete = bool(declared) and all(
            value.get("window") in {"5h", "weekly"}
            and key == f"{group}-{value['window']}" for key, value in declared.items()
        )
        windows = []
        for suffix in ("5h", "weekly"):
            if f"{group}-{suffix}" not in groups:
                continue
            item = groups[f"{group}-{suffix}"]
            disabled = item.get("disabled", False)
            if type(disabled) is not bool:
                raise ValueError("disabled must be a boolean")
            remaining = 0.0 if disabled else item["remaining_fraction"]
            if isinstance(remaining, bool) or not isinstance(remaining, (int, float)):
                raise ValueError("quota must be a numeric fraction")
            reset = item.get("reset_time")
            if isinstance(reset, str):
                reset = datetime.fromisoformat(reset.replace("Z", "+00:00")).timestamp()
            elif reset is not None and (isinstance(reset, bool)
                                       or not isinstance(reset, (int, float))):
                raise ValueError("unknown reset_time structure")
            windows.append(QuotaWindow(suffix, remaining, reset))
        if not windows:
            raise ValueError("no official window for the selected group")
        return QuotaSnapshot(account, group, tuple(windows), ttl=ttl, source=source,
                             error="quota_incomplete" if len(windows) < 2 and not complete else None)
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return QuotaSnapshot(account, group, ttl=ttl, source=source, error="quota_unavailable")


def read_access_token(profile):
    """Return only a valid consumer access token; None hands compatibility/refresh back to the official CLI."""
    path = Path(profile) / ".gemini/antigravity-cli/antigravity-oauth-token"
    directory = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 131072):
                raise SeatMuxError("unsafe_credentials", "Official credential permissions or file type are unsafe.")
            raw = stream.read(131073)
            if len(raw) > 131072:
                raise SeatMuxError("unsafe_credentials", "Official credential file exceeds the read limit.")
    except FileNotFoundError:
        raise SeatMuxError("auth_required", "No official sign-in credentials yet; sign in through the official CLI.") from None
    except OSError:
        raise SeatMuxError("unsafe_credentials", "Cannot safely read the selected account's official credentials.") from None
    finally:
        os.close(directory)
    try:
        data = json.loads(raw)
        if data.get("auth_method") != "consumer":
            return None
        token = data["token"]
        expiry = datetime.fromisoformat(token["expiry"].replace("Z", "+00:00"))
        if expiry.tzinfo is None or expiry.timestamp() <= time.time() + 5:
            return None
        access = token["access_token"]
        if (token["token_type"].lower() != "bearer" or not isinstance(access, str)
                or not access or len(access) > 8192 or any(c.isspace() for c in access)):
            return None
        return access
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return None


def parse_summary(data, account):
    """Accept only group summaries; model-level snapshots or default 100% responses are not routing data."""
    try:
        groups = []
        for entry in data["groups"]:
            buckets = []
            for value in entry["buckets"]:
                item = {"id": value["bucketId"]}
                for src, dest in (("window", "window"), ("remainingFraction", "remaining_fraction"),
                                  ("resetTime", "reset_time"), ("disabled", "disabled")):
                    if src in value:
                        item[dest] = value[src]
                buckets.append(item)
            groups.append({"buckets": buckets})
        return {group: parse_groups(groups, account, group, source=SOURCE)
                for group in ("gemini", "3p")}
    except (ValueError, KeyError, TypeError, AttributeError):
        return failed(account, "quota_unavailable")


def failed(account, code):
    return {group: QuotaSnapshot(account, group, source=SOURCE, error=code)
            for group in ("gemini", "3p")}


async def query(account, *, env, timeout):
    """No credential caching, redirects, or retry after rejection; the client closes with this request."""
    access = read_access_token(account.profile)
    if access is None:
        return None
    proxy = (env.get("https_proxy") or env.get("HTTPS_PROXY")
             or env.get("http_proxy") or env.get("HTTP_PROXY"))
    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(proxy=proxy, trust_env=False, follow_redirects=False,
                                         timeout=timeout) as client:
                async with client.stream("POST", QUOTA_URL, json={}, headers={
                    "Authorization": "Bearer " + access,
                    "User-Agent": "antigravity/cli/1.5.20 (aidev_client; os_type=linux; arch=amd64)",
                    "Accept": "application/json",
                }) as response:
                    del access
                    if response.status_code != 200:
                        code = {401: "auth_required", 403: "quota_access_denied",
                                429: "quota_rate_limited"}.get(response.status_code, "quota_probe_failed")
                        return failed(account.name, code)
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_RESPONSE:
                            return failed(account.name, "output_limit")
                    return parse_summary(json.loads(body), account.name)
    except (TimeoutError, httpx.TimeoutException):
        return failed(account.name, "timeout")
    except (httpx.HTTPError, ValueError, UnicodeError):
        # The original exception may contain request details; return only a fixed category and never log its text or the response body.
        return failed(account.name, "quota_probe_failed")
