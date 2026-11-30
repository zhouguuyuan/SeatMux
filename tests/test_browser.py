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
    )
    stderr_task = asyncio.create_task(server.stderr.read())
    browser = None
    try:
        line = (await asyncio.wait_for(server.stdout.readline(), 10)).decode()
        assert "http://127.0.0.1:" in line, line
        url = line[line.index("http://127.0.0.1:") :].strip()
        token = url.split("#token=", 1)[1]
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
            assert token not in page.url and "#token=" not in page.url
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
            await page.locator('#view-login [data-agent="gemini"] .provider-add').click()
            await expect(page.locator("#account-mode")).to_have_value("")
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
                f"#!{sys.executable}\n"
                + """
import json, os, sys, time
from pathlib import Path
if '/usage' in sys.argv:
    if Path(__file__).with_name('quota-fail').exists():
        print('Authentication required', file=sys.stderr)
        raise SystemExit(1)
    groups={f'{group}-{window}': {'remaining_fraction': value}
            for group in ('gemini','3p') for window,value in (('5h',.42),('weekly',0))}
    print(json.dumps({'status':'SUCCESS','command':{'name':'usage','data':{'groups':groups}}}))
    raise SystemExit(0)
prompt=next((a.split('=',1)[1] for a in sys.argv if a.startswith('--print=')), '')
if prompt=='SLOW':
    Path('native-pid').write_text(str(os.getpid()))
    time.sleep(30)
print(json.dumps({'status':'SUCCESS','response':'浏览器夹具：'+prompt}))
"""
            )
            binary.chmod(0o700)
            store = Store(home)
            try:
                store.add_account(
                    Account(
                        "fixture",
                        "antigravity",
                        executable=str(binary),
                        mode="current",
                        label="合成测试 CLI",
                    )
                )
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
            native_pid = int((workspace / "native-pid").read_text())
            store = Store(home)
            try:
                removable = next(a for a in store.accounts() if a.agent == "codex")
                marker = Path(removable.profile) / "synthetic-not-credentials"
                marker.parent.mkdir(parents=True)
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
            assert not Path(f"/proc/{native_pid}").exists()
            store = Store(home)
            try:
                assert not store.inflight()
            finally:
                store.close()
            await navigate("quota")
            (tmp_path / "quota-fail").touch()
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
            # 畸形启动fragment必须给出可恢复提示，而不是让整个应用崩溃。
            isolated = await browser.new_context()
            bad_page = await isolated.new_page()
            bad_page.on("pageerror", lambda error: errors.append(str(error)))
            await bad_page.goto(url.split("/#token=", 1)[0] + "/#token=%E0%A4%A")
            await expect(bad_page.locator("#auth-warning")).to_be_visible()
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
