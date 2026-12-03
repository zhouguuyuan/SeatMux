"""真实浏览器验收：SEATMUX_BROWSER=/path/to/chromium pytest -q tests/test_browser.py。

只使用全新临时状态、浏览器profile和自建fake，不登录或调用真实厂商模型。
"""

import asyncio
import os
import signal
import sys
import time
from pathlib import Path

import pytest

from seatmux.models import Account, QuotaSnapshot, QuotaWindow, RunResult
from seatmux.store import Store

pytestmark = pytest.mark.skipif(
    not os.environ.get("SEATMUX_BROWSER"), reason="需显式指定已有Chromium；不自动下载浏览器"
)


@pytest.mark.asyncio
async def test_cpa_navigation_accounts_and_native_tasks(tmp_path):
    from playwright.async_api import async_playwright, expect

    home = tmp_path / "state"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    # 登录页面仅解析自建 stub，不启动真实客户端、桌面终端或浏览器认证。
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for name in ("qwen", "dsh"):
        stub = binaries / name
        stub.write_text("#!/bin/sh\nexit 97\n")
        stub.chmod(0o700)
    auth_url = "https://auth.openai.com/oauth/authorize?state=synthetic-browser-test"
    stub = binaries / "codex"
    stub.write_text(
        f"#!{sys.executable}\nimport os, subprocess, time\n"
        f"subprocess.run([os.environ['BROWSER'], {auth_url!r}], check=True)\n"
        "time.sleep(30)\n"
    )
    stub.chmod(0o700)
    env = {k: v for k, v in os.environ.items() if k not in {
        "DISPLAY", "WAYLAND_DISPLAY", "CLAUDE_CONFIG_DIR", "CODEX_HOME"}}
    env["HOME"] = str(tmp_path / "user-home")
    env["XDG_CONFIG_HOME"] = str(tmp_path / "config")
    env["PATH"] = f"{binaries}{os.pathsep}{env.get('PATH', '')}"
    server = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "seatmux",
        "--home",
        str(home),
        "ui",
        "--port",
        "0",
        "--no-open",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
        env=env,
    )
    stderr_task = asyncio.create_task(server.stderr.read())
    browser = None
    try:
        line = (await asyncio.wait_for(server.stdout.readline(), 10)).decode()
        assert "http://127.0.0.1:" in line, line
        url = line[line.index("http://127.0.0.1:") :].strip()
        assert "#token=" not in url
        errors = []
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=os.environ["SEATMUX_BROWSER"],
                headless=True,
            )
            page = await browser.new_page(viewport={"width": 1440, "height": 1050}, locale="zh-CN")
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.goto(url)
            await expect(page.locator("#view-overview")).to_be_visible()
            assert "#token=" not in page.url
            assert not await page.locator("#auth-warning").is_visible()

            async def navigate(name):
                await page.locator(f'a[href="#/{name}"]').first.click()
                await expect(page.locator(f"#view-{name}")).to_be_visible()

            for name in (
                "run",
                "accounts",
                "login",
                "agents",
                "quota",
                "history",
                "system",
                "overview",
            ):
                await navigate(name)
            await page.go_back()
            await expect(page.locator("#view-system")).to_be_visible()
            await page.go_forward()
            await expect(page.locator("#view-overview")).to_be_visible()
            await page.reload()
            await expect(page.locator("#view-overview")).to_be_visible()
            assert not await page.locator("#auth-warning").is_visible()

            # 提供商卡片＋预选Agent；创建本身不发起官方认证。
            await navigate("login")
            provider = page.locator('#view-login [data-agent="codex"]')
            await provider.locator(".provider-add").click()
            await expect(page.locator("#account-agent")).to_have_value("codex")
            await page.locator("#account-mode").select_option("managed")
            await page.locator("#account-label").fill("界面账号 1")
            await page.locator("#create-account").click()
            await expect(page.locator("#account-dialog")).not_to_be_visible()
            # 后续按需创建到第6个，不存在预设槽位或第5个上限。
            for index in range(2, 7):
                await page.locator("#open-add").click()
                await page.locator("#account-agent").select_option("codex")
                await page.locator("#account-mode").select_option("managed")
                await page.locator("#account-label").fill(f"界面账号 {index}")
                await page.locator("#create-account").click()
                await expect(page.locator("#account-dialog")).not_to_be_visible()
            store = Store(home)
            try:
                assert len(store.accounts()) == 6
                assert all(not Path(a.profile).exists() for a in store.accounts())
            finally:
                store.close()

            # 点击同步预开授权窗口；官方 CLI 的浏览器 helper 将地址交还前端。
            await page.context.route("https://auth.openai.com/**", lambda route: route.fulfill(
                content_type="text/html", body="<title>合成官方授权页</title>仅测试，不包含认证"))
            async with page.context.expect_page() as popup_event:
                await page.locator("#login-next-action").click()
            popup = await popup_event.value
            await popup.wait_for_url(auth_url)
            assert await popup.evaluate("window.opener === null")
            await expect(page.locator("#auth-link")).to_have_attribute("href", auth_url)
            await page.locator("#login-cancel").click()
            await expect(page.locator("#login-status")).to_contain_text("已取消")
            await popup.close()
            await page.locator("#command-dialog .close-button").click()

            # 弹窗受阻仍有可点击授权链接，不要求复制命令。
            await page.evaluate("window.__testOpen = window.open; window.open = () => null")
            await page.locator("#login-next-action").click()
            await expect(page.locator("#auth-link")).to_be_visible()
            await expect(page.locator("#login-status")).to_contain_text("阻止")
            async with page.context.expect_page() as fallback_event:
                await page.locator("#auth-link").click()
            fallback = await fallback_event.value
            await fallback.wait_for_url(auth_url)
            await page.locator("#login-cancel").click()
            await expect(page.locator("#login-status")).to_contain_text("已取消")
            await fallback.close()
            await page.locator("#command-dialog .close-button").click()
            await page.evaluate("window.open = window.__testOpen; delete window.__testOpen")
            store = Store(home)
            try:
                assert not store.inflight()
            finally:
                store.close()

            await navigate("accounts")
            await page.locator("#account-search").fill("界面账号 6")
            await expect(page.locator("#view-accounts .account-card")).to_have_count(1)
            await page.locator("#view-accounts .rename-action").click()
            await page.locator("#detail-label").fill("<img src=x onerror=window.__xss=1>")
            await page.locator("#detail-save").click()
            await expect(page.locator("#account-detail-dialog")).not_to_be_visible()
            await page.locator("#account-search").fill("<img")
            await expect(page.locator("#view-accounts .account-card")).to_have_count(1)
            assert await page.locator("#view-accounts .account-card img").count() == 0
            assert await page.evaluate("window.__xss === undefined")
            await page.locator("#view-accounts .rename-action").click()
            await page.locator("#detail-label").fill("界面账号 6")
            await page.locator("#detail-save").click()
            await expect(page.locator("#account-detail-dialog")).not_to_be_visible()
            await page.locator("#account-search").fill("")
            await page.locator("#account-page-size").select_option("6")
            await page.locator("#view-accounts .account-check").first.check()
            await page.locator("#select-visible-accounts").click()
            await page.locator("#batch-disable").click()
            await page.locator("#confirm-action").click()
            await expect(page.locator("#batch-results p")).to_have_count(6)
            await expect(page.locator("#view-accounts .enabled-badge.off")).to_have_count(6)
            await page.locator("#view-accounts .account-check").first.check()
            await page.locator("#select-visible-accounts").click()
            await page.locator("#batch-enable").click()
            await page.locator("#confirm-action").click()
            await expect(page.locator("#view-accounts .enabled-badge.off")).to_have_count(0)
            await page.locator("#accounts-list-view").click()
            await expect(page.locator("#account-grid")).to_have_class("account-grid list-view")
            await page.locator("#accounts-card-view").click()
            await navigate("login")
            await page.locator('#view-login [data-agent="claude"] .provider-add').click()
            await expect(page.locator("#account-mode")).to_have_value("managed")
            await page.locator("#account-dialog .close-button").click()

            await navigate("run")
            await page.locator("#run-prompt").fill("只存在内存的草稿")
            await page.locator("#run-cwd").fill(str(workspace))
            await navigate("quota")
            await navigate("run")
            await expect(page.locator("#run-prompt")).to_have_value("只存在内存的草稿")
            assert "只存在内存的草稿" not in await page.evaluate("JSON.stringify(localStorage)")
            assert "只存在内存的草稿" not in await page.evaluate("JSON.stringify(sessionStorage)")

            # 模拟官方CLI仅作用于临时数据库，浏览器不能提交任意binary。
            binary = tmp_path / "synthetic-agy"
            binary.write_text(
                "#!/usr/bin/python3\n"
                + """
import json, os, sys, time
from pathlib import Path
if '/usage' in sys.argv:
    if (Path.home()/'quota-fail').exists():
        print('Authentication required', file=sys.stderr)
        raise SystemExit(1)
    groups={f'{group}-{window}': {'remaining_fraction': value}
            for group in ('gemini','3p') for window,value in (('5h',.42),('weekly',0))}
    print(json.dumps({'status':'SUCCESS','command':{'name':'usage','data':{'groups':groups}}}))
    raise SystemExit(0)
def reply(ident,value):
    print(json.dumps({'jsonrpc':'2.0','id':ident,'result':value}),flush=True)
for line in sys.stdin:
    r=json.loads(line); m=r.get('method'); ident=r.get('id'); value={}
    if ident is None: continue
    if m=='initialize':
        value={'protocolVersion':1,'agentCapabilities':{},'authMethods':[{'id':'oauth-personal','name':'Google'}]}
    elif m=='session/new':
        value={'sessionId':'fixture','configOptions':[{'id':'model','name':'Model','category':'model','type':'select','currentValue':'gemini-synthetic','options':[{'value':'gemini-synthetic','name':'Gemini'}]}]}
    elif m=='session/set_config_option': value={'configOptions':[]}
    elif m=='session/prompt':
        prompt=r['params']['prompt'][0]['text']
        if prompt=='SLOW':
            Path('native-pid').write_text(str(os.getpid()))
            time.sleep(30)
        print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'sessionId':'fixture','update':{'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':'浏览器夹具：'+prompt}}}}),flush=True)
        value={'stopReason':'end_turn'}
    reply(ident,value)
"""
            )
            binary.chmod(0o700)
            store = Store(home)
            try:
                from seatmux.adapters.agy_isolation import validate_profile
                account = Account('fixture','antigravity',profile=str(home / 'profiles' / 'fixture'),
                                  executable=str(binary),label='合成测试 CLI')
                store.add_account(account)
                validate_profile(account,home,create=True)
                store.save_quota(
                    QuotaSnapshot(
                        "fixture",
                        "gemini",
                        (QuotaWindow("5h", 0.5), QuotaWindow("weekly", 0.5)),
                        observed_at=time.time() - 3600,
                    )
                )
                # 历史生成走原release，正文绝不落盘。
                store.release(
                    "synthetic-history",
                    RunResult(
                        "codex",
                        "removed-fixture",
                        model="fixture-model",
                        status="success",
                        response="HISTORY_BODY_MUST_NOT_EXIST",
                    ),
                )
            finally:
                store.close()
            await page.reload()
            await expect(page.locator("#view-run")).to_be_visible()
            await navigate("accounts")
            await page.locator("#account-page-size").select_option("6")
            await page.locator("#view-accounts .account-check").first.check()
            await page.locator("#account-next").click()
            await expect(page.locator("#view-accounts .account-card")).to_have_count(1)
            await expect(page.locator("#account-batch")).not_to_be_visible()
            await page.locator("#account-prev").click()
            await navigate("quota")
            quota_card = page.locator('#view-quota [data-account="fixture"]')
            await expect(quota_card).to_contain_text("已过期")
            await quota_card.locator(".refresh-action").click()
            await expect(quota_card).to_contain_text("42%", timeout=10000)
            await expect(quota_card).to_contain_text("0%")

            await navigate("run")
            await page.locator("#run-agent").select_option("antigravity")
            await page.locator("#run-account").select_option("fixture")
            await page.locator("#run-model").fill("gemini-synthetic")
            await page.locator("#run-cwd").fill(str(workspace))
            await page.locator("#run-prompt").fill("HELLO")
            await page.locator('#run-form button[type="submit"]').click()
            latest = page.locator("#view-run .job-card").filter(has_text="运行任务").first
            await expect(latest.locator(".job-result")).to_have_text("已完成", timeout=10000)
            await expect(latest.locator(".view-job")).to_be_visible()
            await latest.locator(".view-job").click()
            await expect(page.locator("#job-output")).to_contain_text("浏览器夹具：HELLO")
            await page.locator("#result-dialog .close-button").click()
            await navigate("history")
            await expect(page.locator("#view-history")).not_to_contain_text(
                "HISTORY_BODY_MUST_NOT_EXIST"
            )
            await expect(page.locator("#view-history")).to_contain_text("fixture-model")

            await navigate("run")
            await page.locator("#run-prompt").fill("SLOW")
            await page.locator('#run-form button[type="submit"]').click()
            for _ in range(150):
                if (workspace / "native-pid").exists():
                    break
                await asyncio.sleep(0.02)
            assert (workspace / "native-pid").exists()
            # 沙箱内PID不是宿主PID；从本测试服务的直属子进程获取真实监督PID。
            native_pids = [int(pid) for pid in Path(
                f'/proc/{server.pid}/task/{server.pid}/children'
            ).read_text().split()]
            assert native_pids
            store = Store(home)
            try:
                removable = next(a for a in store.accounts() if a.agent == "codex")
                marker = Path(removable.profile) / "synthetic-not-credentials"
                # 官方认证可能已经创建该独立profile，夹具只追加保留标记。
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text("preserve")
            finally:
                store.close()
            await navigate("accounts")
            await page.locator("#account-page-size").select_option("12")
            await page.locator('#view-accounts [data-account="fixture"] .account-check').check()
            await page.locator(
                f'#view-accounts [data-account="{removable.name}"] .account-check'
            ).check()
            await page.locator("#batch-remove").click()
            await page.locator("#confirm-action").click()
            await expect(page.locator("#batch-results p")).to_have_count(2)
            await expect(page.locator("#batch-results")).to_contain_text("失败")
            await expect(page.locator("#batch-results")).to_contain_text("已移除")
            assert marker.read_text() == "preserve"
            await expect(page.locator('#view-accounts [data-account="fixture"]')).to_be_visible()
            await navigate("run")
            latest = page.locator("#view-run .job-card").filter(has_text="运行任务").first
            await latest.locator(".cancel-job").click()
            await expect(latest.locator(".cancel-job")).not_to_be_visible()
            assert all(not Path(f'/proc/{pid}').exists() for pid in native_pids)
            store = Store(home)
            try:
                assert not store.inflight()
            finally:
                store.close()
            await navigate("quota")
            (home / 'profiles' / 'fixture' / 'quota-fail').touch()
            await page.locator('#view-quota [data-account="fixture"] .refresh-action').click()
            await expect(page.locator('#view-quota [data-account="fixture"]')).to_contain_text(
                "需要登录", timeout=10000
            )
            await expect(page.locator("#toast-region")).not_to_contain_text("配额已更新")
            await navigate("accounts")
            await page.screenshot(
                path=str(tmp_path / "accounts-dark.png"), full_page=True, animations="disabled"
            )
            await navigate("login")
            await page.screenshot(
                path=str(tmp_path / "desktop-dark.png"), full_page=True, animations="disabled"
            )
            await page.locator("#theme-toggle").click()
            await expect(page.locator("html")).to_have_attribute("data-theme", "light")
            await page.screenshot(
                path=str(tmp_path / "desktop-light.png"), full_page=True, animations="disabled"
            )
            await page.locator("#theme-toggle").click()
            await page.set_viewport_size({"width": 390, "height": 844})
            await page.locator("#sidebar-open").click()
            await page.locator('nav a[href="#/run"]').click()
            await expect(page.locator("#view-run")).to_be_visible()
            await expect(page.locator("#sidebar-scrim")).not_to_be_visible()
            await page.screenshot(
                path=str(tmp_path / "mobile.png"), full_page=True, animations="disabled"
            )
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors, errors
            # 全新浏览器上下文直接访问普通端口，不需要会话链接或保存令牌。
            isolated = await browser.new_context()
            bad_page = await isolated.new_page()
            bad_page.on("pageerror", lambda error: errors.append(str(error)))
            await bad_page.goto(url)
            await expect(bad_page.locator("#view-overview")).to_be_visible()
            await expect(bad_page.locator("#provider-grid .provider-card")).to_have_count(3)
            assert await bad_page.evaluate("sessionStorage.getItem('seatmux-token')") is None
            assert not errors, errors
            # 使用同一端口重启服务；页面不需要新令牌或特殊启动链接。
            server.send_signal(signal.SIGINT)
            await asyncio.wait_for(server.wait(), 10)
            assert not (await stderr_task).decode(errors="replace")
            from urllib.parse import urlsplit
            server = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "seatmux", "--home", str(home), "ui", "--port",
                str(urlsplit(url).port), "--no-open", stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, start_new_session=True, env=env,
            )
            stderr_task = asyncio.create_task(server.stderr.read())
            assert url in (await asyncio.wait_for(server.stdout.readline(), 10)).decode()
            for attempt in range(50):
                try:
                    response = await bad_page.request.get(url + "api/health", timeout=500)
                    if response.ok:
                        break
                except Exception:
                    if attempt == 49:
                        raise
                await asyncio.sleep(.05)
            await bad_page.reload()
            await expect(bad_page.locator("#provider-grid .provider-card")).to_have_count(3)
            assert not errors, errors
            await isolated.close()
            await browser.close()
            browser = None
    finally:
        if browser is not None:
            await browser.close()
        if server.returncode is None:
            server.send_signal(signal.SIGINT)
            try:
                await asyncio.wait_for(server.wait(), 10)
            except TimeoutError:
                os.killpg(server.pid, signal.SIGKILL)
                await server.wait()
                raise
        stderr = (await stderr_task).decode(errors="replace")
        assert not stderr, stderr
