"""Real-browser acceptance: SEATMUX_BROWSER=/path/to/chromium pytest -q tests/test_browser.py.

Uses fresh temporary state, browser profiles, and synthetic CLIs; no real provider sign-in or generation.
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
    not os.environ.get("SEATMUX_BROWSER"), reason="Explicitly provide existing Chromium; no automatic browser download"
)


@pytest.mark.asyncio
async def test_cpa_navigation_accounts_and_native_tasks(tmp_path):
    from playwright.async_api import async_playwright, expect

    home = tmp_path / "state"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    # Sign-in discovery uses only synthetic stubs, not real clients, desktop terminals, or provider authentication.
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for name in ("qwen", "dsh"):
        stub = binaries / name
        stub.write_text("#!/bin/sh\nexit 97\n")
        stub.chmod(0o700)
    stub = binaries / "codex"
    stub.write_text(
        f"#!{sys.executable}\n" + '''
import os, subprocess, sys
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlencode, urlsplit, parse_qs
marker = Path(os.environ['CODEX_HOME']) / 'fake-connected'
if sys.argv[-2:] == ['login', 'status']:
    print('Logged in using ChatGPT' if marker.exists() else 'Not logged in')
    raise SystemExit(0 if marker.exists() else 1)
class Callback(BaseHTTPRequestHandler):
    def do_GET(self):
        query = parse_qs(urlsplit(self.path).query)
        assert query['state'] == ['synthetic-browser-test']
        assert query['code'] == ['synthetic-code']
        marker.write_text('synthetic-only')
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'Synthetic authorization complete')
    def log_message(self, *args): pass
with HTTPServer(('127.0.0.1', 0), Callback) as server:
    callback = 'http://127.0.0.1:%s/callback' % server.server_port
    auth_url = 'https://auth.openai.com/oauth/authorize?' + urlencode({
        'state': 'synthetic-browser-test', 'redirect_uri': callback})
    subprocess.run([os.environ['BROWSER'], auth_url], check=True)
    server.handle_request()
'''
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
            page = await browser.new_page(viewport={"width": 1440, "height": 1050}, locale="en-US")
            page.on("pageerror", lambda error: errors.append(str(error)))
            from html import escape
            from urllib.parse import parse_qs, urlencode, urlsplit

            async def synthetic_consent(route):
                query = parse_qs(urlsplit(route.request.url).query)
                callback = query['redirect_uri'][0] + '?' + urlencode({
                    'state': query['state'][0], 'code': 'synthetic-code'})
                await route.fulfill(content_type='text/html', body=(
                    '<title>Synthetic authorization test</title><p>Synthetic data only; no real provider connection</p>'
                    f'<a id="consent" href="{escape(callback, quote=True)}">Approve synthetic authorization</a>'))

            await page.context.route('https://auth.openai.com/**', synthetic_consent)
            dropped_logins = []
            recovery_reads = []

            async def lose_first_login_response(route):
                if route.request.method == 'POST' and not dropped_logins:
                    response = await route.fetch()
                    payload = await response.json()
                    dropped_logins.append(payload['session']['id'])
                    await route.abort()
                else:
                    if route.request.method == 'GET':
                        recovery_reads.append(route.request.url)
                    await route.continue_()

            await page.route('**/api/accounts/*/login', lose_first_login_response)
            await page.goto(url)
            await expect(page.locator('#view-run')).to_be_visible()
            assert '#token=' not in page.url

            async def navigate(name):
                aliases = {'overview': 'run', 'login': 'accounts', 'agents': 'system'}
                if name in aliases:
                    await page.evaluate('(route) => location.hash = "#/" + route', name)
                else:
                    await page.locator(f'nav a[href="#/{name}"]').click()
                await expect(page.locator(f'#view-{aliases.get(name, name)}')).to_be_visible()

            for name in ('accounts', 'quota', 'history', 'system', 'overview', 'login', 'agents'):
                await navigate(name)
            await page.go_back()
            await expect(page.locator('#view-accounts')).to_be_visible()
            await page.go_forward()
            await expect(page.locator('#view-system')).to_be_visible()
            await page.reload()
            await expect(page.locator('#view-system')).to_be_visible()
            await navigate('accounts')

            # One connection creates an isolated account, opens authorization, receives the callback, and verifies without commands or pasted codes.
            for index in range(1, 7):
                await page.locator('#open-add').click()
                await page.locator('#account-agent').select_option('codex')
                await expect(page.locator('#account-mode')).to_have_value('managed')
                await page.locator('#account-label').fill(f'UI account {index}')
                async with page.context.expect_page() as popup_event:
                    await page.locator('#create-account').click()
                popup = await popup_event.value
                await popup.wait_for_url('https://auth.openai.com/**')
                assert await popup.evaluate('window.opener === null')
                if index == 1:
                    assert len(dropped_logins) == 1 and len(recovery_reads) == 1
                    response = await page.request.get(recovery_reads[0])
                    assert (await response.json())['session']['id'] == dropped_logins[0]
                await popup.locator('#consent').click()
                await expect(page.locator('#login-status')).to_contain_text('Connected', timeout=10000)
                await expect(page.locator('#login-advanced')).not_to_have_attribute('open', '')
                await expect(page.locator('#command-hint')).not_to_be_visible()
                if index == 1:
                    screenshots = Path(os.environ.get('SEATMUX_SCREENSHOTS', str(tmp_path)))
                    screenshots.mkdir(parents=True, exist_ok=True)
                    for name in ('connected-synthetic.png', 'ux-connected.png', 'login-dark.png'):
                        await page.screenshot(path=str(screenshots / name), full_page=True)
                await page.locator('#command-dialog .close-button').click()
            store = Store(home)
            try:
                assert len(store.accounts()) == 6
                assert all((Path(a.profile) / 'fake-connected').read_text() == 'synthetic-only'
                           for a in store.accounts())
                assert not store.inflight()
            finally:
                store.close()

            # Reconnect cancellation and recovery after a blocked popup.
            async with page.context.expect_page() as popup_event:
                await page.locator('#view-accounts .login-action').first.click()
            popup = await popup_event.value
            await popup.wait_for_url('https://auth.openai.com/**')
            await page.locator('#login-cancel').click()
            await expect(page.locator('#login-status')).to_contain_text('Connection cancelled')
            if not popup.is_closed():
                await popup.close()
            await page.locator('#command-dialog .close-button').click()
            await page.evaluate('window.__testOpen = window.open; window.open = () => null')
            await page.locator('#view-accounts .login-action').first.click()
            await expect(page.locator('#auth-link')).to_be_visible()
            await expect(page.locator('#login-status')).to_contain_text('blocked')
            async with page.context.expect_page() as fallback_event:
                await page.locator('#auth-link').click()
            fallback = await fallback_event.value
            await fallback.wait_for_url('https://auth.openai.com/**')
            await page.locator('#login-cancel').click()
            await expect(page.locator('#login-status')).to_contain_text('Connection cancelled')
            await fallback.close()
            await page.locator('#command-dialog .close-button').click()
            await page.evaluate('window.open = window.__testOpen; delete window.__testOpen')
            store = Store(home)
            try:
                assert not store.inflight()
            finally:
                store.close()

            await navigate("accounts")
            await page.locator("#account-search").fill("UI account 6")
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
            await page.locator("#detail-label").fill("UI account 6")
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
            await navigate("accounts")
            await page.locator('#open-add').click()
            await page.locator('#account-agent').select_option('claude')
            await expect(page.locator("#account-mode")).to_have_value("managed")
            await page.locator("#account-dialog .close-button").click()

            await navigate("run")
            await page.locator("#run-prompt").fill("Memory-only draft")
            if not await page.locator('#run-advanced').evaluate('node => node.open'):
                await page.locator('#run-advanced summary').click()
            await page.locator("#run-cwd").fill(str(workspace))
            await navigate("quota")
            await navigate("run")
            await expect(page.locator("#run-prompt")).to_have_value("Memory-only draft")
            assert "Memory-only draft" not in await page.evaluate("JSON.stringify(localStorage)")
            assert "Memory-only draft" not in await page.evaluate("JSON.stringify(sessionStorage)")

            # The synthetic official CLI uses only the temporary database; browsers cannot submit arbitrary binaries.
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
        print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'sessionId':'fixture','update':{'sessionUpdate':'agent_message_chunk','content':{'type':'text','text':'Browser fixture: '+prompt}}}}),flush=True)
        value={'stopReason':'end_turn'}
    reply(ident,value)
"""
            )
            binary.chmod(0o700)
            store = Store(home)
            try:
                from seatmux.adapters.agy_isolation import validate_profile
                account = Account('fixture','antigravity',profile=str(home / 'profiles' / 'fixture'),
                                  executable=str(binary),label='Synthetic test CLI')
                store.add_account(account)
                profile = validate_profile(account,home,create=True)
                token = profile / '.gemini' / 'antigravity-cli' / 'antigravity-oauth-token'
                token.parent.mkdir(parents=True, exist_ok=True)
                token.write_text('synthetic-only')
                store.save_quota(
                    QuotaSnapshot(
                        "fixture",
                        "gemini",
                        (QuotaWindow("5h", 0.5), QuotaWindow("weekly", 0.5)),
                        observed_at=time.time() - 3600,
                    )
                )
                # History generation uses the original release path; bodies must never persist.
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
            # Synthetic credentials must not use production HTTP; the fake CLI supplies quota while testing periodic server refresh.
            response = await page.request.patch(url + 'api/settings', data={"health_interval": 1, "quota_transport": "cli"})
            assert response.status == 200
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
            # Expired quota updates after the page opens, without a manual click.
            await expect(quota_card).to_contain_text("42%", timeout=10000)
            await expect(quota_card).to_contain_text("0%")

            await navigate("run")
            await page.locator("#run-agent").select_option("antigravity")
            await page.locator("#run-account").select_option("fixture")
            await page.locator("#run-model").fill("gemini-synthetic")
            if not await page.locator('#run-advanced').evaluate('node => node.open'):
                await page.locator('#run-advanced summary').click()
            await page.locator("#run-cwd").fill(str(workspace))
            prompt = '  HELLO\n' + 'Long synthetic acceptance text' * 180 + '\n<img src=x onerror=window.__reply_xss=1>'
            await page.locator('#run-prompt').fill(prompt)
            await page.locator('#run-prompt').press('End')
            await page.locator('#run-prompt').press('Enter')
            prompt += '\n'
            await expect(page.locator('#job-list .job-card')).to_have_count(0)
            async with page.expect_response(lambda r: r.url.endswith('/api/runs') and r.request.method == 'POST') as submitted:
                await page.locator('#run-prompt').press('Control+Enter')
            assert (await submitted.value).request.post_data_json['prompt'] == prompt
            await expect(page.locator('#job-list .job-card')).to_have_count(1)
            latest = page.locator('#job-list .job-card').first
            await expect(latest.locator('.job-result')).to_have_text('Completed', timeout=10000)
            await expect(page.locator('#run-result-body')).to_have_text('Browser fixture: ' + prompt)
            chart = page.locator('#session-chart')
            await expect(chart.locator('button[data-state="success"] b')).to_have_text('1')
            pads = chart.locator('#run-pads button')
            await expect(pads).to_have_count(1)
            await expect(pads.first).to_have_attribute('data-tone', 'success')
            await pads.first.click()
            await expect(page.locator('#run-result-body')).to_have_text('Browser fixture: ' + prompt)
            failed = chart.locator('button[data-state="error"]')
            await failed.click()
            await expect(page.locator('#job-filter')).to_have_value('error')
            await expect(page.locator('#job-list .job-card')).to_have_count(0)
            await failed.click()
            await expect(page.locator('#job-filter')).to_have_value('all')
            await expect(page.locator('#job-list .job-card')).to_have_count(1)
            assert await page.locator('#run-result-body img').count() == 0
            assert await page.evaluate('window.__reply_xss === undefined')
            await page.screenshot(path=str(tmp_path / 'reply-synthetic.png'), full_page=True)
            # API rejection stays in the result panel; do not retain previous success or restore old input.
            async def reject_run(route):
                await route.fulfill(status=400, content_type='application/json', body='{"error":{"code":"synthetic_rejection","message":"Synthetic rejection; revise the input"}}')
            await page.route('**/api/runs', reject_run)
            await page.locator('#run-prompt').fill('New input retained after failure')
            await page.locator('#run-form button[type="submit"]').click()
            await expect(page.locator('#run-result-title')).to_have_text('Submission failed')
            await expect(page.locator('#run-result-body')).to_contain_text('Synthetic rejection')
            await expect(page.locator('#run-copy')).not_to_be_visible()
            await page.locator('#run-prompt').fill('Temporary edit')
            await page.locator('#run-retry').click()
            await expect(page.locator('#run-prompt')).to_have_value('New input retained after failure')
            await page.unroute('**/api/runs', reject_run)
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
            # Sandbox PIDs differ from host PIDs; get the real supervisor PID from this test service's direct children.
            native_pids = [int(pid) for pid in Path(
                f'/proc/{server.pid}/task/{server.pid}/children'
            ).read_text().split()]
            assert native_pids
            store = Store(home)
            try:
                removable = next(a for a in store.accounts() if a.agent == "codex")
                marker = Path(removable.profile) / "synthetic-not-credentials"
                # Official authentication may already have created the isolated profile; the fixture only adds a preservation marker.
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
            await expect(page.locator("#batch-results")).to_contain_text("Failed")
            await expect(page.locator("#batch-results")).to_contain_text("Removed")
            assert marker.read_text() == "preserve"
            await expect(page.locator('#view-accounts [data-account="fixture"]')).to_be_visible()
            await navigate("run")
            latest = page.locator('#job-list .job-card').first
            await page.locator('#run-stop').click()
            await expect(latest.locator('.cancel-job')).not_to_be_visible()
            await expect(page.locator('#run-result-title')).to_have_text('Stopped')
            await expect(page.locator('#run-prompt')).to_have_value('SLOW')
            assert all(not Path(f'/proc/{pid}').exists() for pid in native_pids)
            store = Store(home)
            try:
                assert not store.inflight()
            finally:
                store.close()
            await navigate("quota")
            (home / 'profiles' / 'fixture' / 'quota-fail').touch()
            async with page.expect_response(
                lambda response: response.url.endswith('/api/quota/refresh')
                and response.request.method == 'POST'
            ) as refreshed:
                await page.locator('#view-quota [data-account="fixture"] .refresh-action').click()
            refresh_response = await refreshed.value
            assert refresh_response.status == 202, await refresh_response.text()
            await expect(page.locator('#view-quota [data-account="fixture"]')).to_contain_text(
                "Sign-in required", timeout=10000
            )
            await expect(page.locator("#toast-region")).not_to_contain_text("Quota updated")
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
            await page.locator('#run-cwd').fill('/path/to/your-project')
            await expect(page.locator('#run-cwd-summary')).to_have_text('/path/to/your-project')
            await page.locator('#run-advanced summary').click()
            await page.screenshot(
                path=str(tmp_path / "mobile.png"), full_page=True, animations="disabled"
            )
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors, errors
            # A fresh browser context uses the ordinary port without session links or stored tokens.
            isolated = await browser.new_context()
            bad_page = await isolated.new_page()
            bad_page.on("pageerror", lambda error: errors.append(str(error)))
            await bad_page.goto(url)
            await expect(bad_page.locator('#view-run')).to_be_visible()
            await expect(bad_page.locator('#run-agent option')).to_have_count(3)
            assert await bad_page.evaluate("sessionStorage.getItem('seatmux-token')") is None
            assert not errors, errors
            # Restart on the same port; the page needs no new token or special launch link.
            server.send_signal(signal.SIGINT)
            await asyncio.wait_for(server.wait(), 10)
            assert not (await stderr_task).decode(errors="replace")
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
            await expect(bad_page.locator('#run-agent option')).to_have_count(3)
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
