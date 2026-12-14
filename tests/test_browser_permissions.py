"""Real-browser checks of one-time permissions, without providers or business-tool execution."""

import asyncio
import os
import re
import sys
from pathlib import Path

import pytest

from seatmux.runtime import terminate_process

pytestmark = pytest.mark.skipif(not os.environ.get("SEATMUX_BROWSER"), reason="Provide existing Chromium")


async def test_browser_approves_and_rejects_concurrent_tasks(tmp_path):
    from playwright.async_api import async_playwright, expect

    source = '''import sys
from acp.schema import ToolCall, PermissionOption
from seatmux import web
from seatmux.adapters.acp import _Client
from seatmux.models import RunResult
from seatmux.settings import update_settings

async def run(store, request, *, permission_handler, **kwargs):
    client = _Client(permission_handler)
    await client.request_permission('s', ToolCall(tool_call_id='t', title='Synthetic WebSearch permission',
        name='web_search', kind='search', raw_input={'query':request.prompt}),
        [PermissionOption(option_id='yes', name='Allow', kind='allow_once'),
         PermissionOption(option_id='no', name='Reject', kind='reject_once')])
    return RunResult(agent='antigravity', account='synthetic',
        status='error' if client.permission_required else 'success', response='Synthetic approved reply',
        error={'code':'permission_required','message':'Synthetic rejected'} if client.permission_required else None)
web.run_request = run
update_settings(sys.argv[1], {'health_interval':3600})
web.serve(sys.argv[1], port=0, open_browser=False)
'''
    server = await asyncio.create_subprocess_exec(sys.executable, "-c", source, str(tmp_path / "state"),
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                start_new_session=True)
    try:
        async with asyncio.timeout(10):
            while line := await server.stdout.readline():
                match = re.search(r"http://127\.0\.0\.1:\d+/", line.decode())
                if match:
                    url = match.group()
                    break
            else:
                raise AssertionError((await server.stderr.read()).decode())
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(executable_path=os.environ["SEATMUX_BROWSER"], headless=True)
            try:
                page = await browser.new_page(viewport={"width": 1280, "height": 1000})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.goto(url + "#/run")
                await expect(page.locator("#run-agent")).to_have_value("antigravity")
                for prompt in ("Synthetic public search A", "Synthetic public search B"):
                    await page.locator("#run-prompt").fill(prompt)
                    await page.locator('#run-form [type="submit"]').click()
                await expect(page.get_by_text("Awaiting your one-time permission", exact=True)).to_have_count(2)
                await expect(page.locator("#run-result-title")).to_have_text("Awaiting tool permission")
                screenshot = os.environ.get("SEATMUX_PERMISSION_SCREENSHOT")
                if screenshot:
                    await page.screenshot(path=str(Path(screenshot)), full_page=True)
                await page.get_by_role("button", name="Allow once", exact=True).first.click()
                await expect(page.locator(".job-card.success")).to_have_count(1)
                await expect(page.get_by_text("Awaiting your one-time permission", exact=True)).to_have_count(1)
                await page.get_by_role("button", name="Deny", exact=True).click()
                await expect(page.locator(".job-card.error")).to_have_count(1)
                await expect(page.locator(".job-permission")).to_have_count(0)
                assert not errors
            finally:
                await browser.close()
    finally:
        await terminate_process(server)
