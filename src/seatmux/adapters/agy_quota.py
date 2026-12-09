"""所选managed账号的只读额度适配；不刷新、复制或持久化凭据。"""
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
    """CLI封装和已验证HTTP响应共用窗口完整性规则，不以展示名称猜分组。"""
    try:
        if isinstance(groups, list):
            buckets = []
            for entry in groups:
                buckets.extend(entry["buckets"] if "buckets" in entry else [entry])
            keys = [bucket["id"] for bucket in buckets]
            if len(set(keys)) != len(keys):
                raise ValueError("重复额度窗口")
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
                raise ValueError("disabled必须是布尔值")
            remaining = 0.0 if disabled else item["remaining_fraction"]
            if isinstance(remaining, bool) or not isinstance(remaining, (int, float)):
                raise ValueError("额度必须是数值fraction")
            reset = item.get("reset_time")
            if isinstance(reset, str):
                reset = datetime.fromisoformat(reset.replace("Z", "+00:00")).timestamp()
            elif reset is not None and (isinstance(reset, bool)
                                       or not isinstance(reset, (int, float))):
                raise ValueError("未知reset_time结构")
            windows.append(QuotaWindow(suffix, remaining, reset))
        if not windows:
            raise ValueError("没有所选分组的官方窗口")
        return QuotaSnapshot(account, group, tuple(windows), ttl=ttl, source=source,
                             error="quota_incomplete" if len(windows) < 2 and not complete else None)
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return QuotaSnapshot(account, group, ttl=ttl, source=source, error="quota_unavailable")


def read_access_token(profile):
    """仅返回有效consumer access token；None表示交还官方CLI兼容/刷新。"""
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
                raise SeatMuxError("unsafe_credentials", "官方凭据权限或文件类型不安全。")
            raw = stream.read(131073)
            if len(raw) > 131072:
                raise SeatMuxError("unsafe_credentials", "官方凭据文件超出读取限制。")
    except FileNotFoundError:
        raise SeatMuxError("auth_required", "尚无官方登录凭据，请通过官方CLI登录。") from None
    except OSError:
        raise SeatMuxError("unsafe_credentials", "无法安全读取所选账号的官方凭据。") from None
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
    """只接受分组摘要，不把模型级快照或缺省100%响应作为选路数据。"""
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
    """无凭据缓存、重定向或拒绝后重试；客户端随本次请求关闭。"""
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
        # 原始异常可能包含请求信息；只返回固定分类，不记录其文本或响应正文。
        return failed(account.name, "quota_probe_failed")
