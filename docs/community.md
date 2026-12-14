# Build with SeatMux

Help a user connect an authorized account, understand its observed state, and inspect a task result without exposing private account data.

## Suggested first contributions

These are proposals, not created or assigned issues. Check existing issues and follow [Contributing](../CONTRIBUTING.md).

| Outcome | Relevant files | Acceptance |
| --- | --- | --- |
| Clarify the first account-connection walkthrough | `README.md`, `README.zh-CN.md`, `docs/deployment.md` | Explain same-machine OAuth, separate verification/quota states, and cancellation without using real credentials in examples |
| Add a quota-display regression fixture | `tests/test_static_quota.py`, `src/seatmux/static/app.js` | Distinguish a stale observation, a failed refresh, and genuine zero remaining; use synthetic data |
| Improve JSON integration documentation | `docs/AGENT.md`, `tests/test_operations.py` | Show a sanitized success and an explicit failure with actual fields; separate model completion from task acceptance |

Never upload profiles, account databases, authorization URLs containing private parameters, credentials, or private prompts. Synthetic screenshots must remain labeled as demonstrations.

## Share a useful local workflow

| Candidate channel | A useful contribution |
| --- | --- |
| [DEV Community](https://dev.to/) | Explain truthful quota-state handling and cancellation using synthetic accounts |
| [Show HN](https://news.ycombinator.com/showhn.html) | Consider a runnable local-console demo with official-client prerequisites and vendor-term restrictions visible |
| [Awesome Selfhosted](https://github.com/awesome-selfhosted/awesome-selfhosted) | Review category fit, maturity, and contribution requirements before proposing inclusion |

### Short introduction drafts

**English:** SeatMux is a local account and task workspace for official agent CLIs on Linux. Connect independent profiles through official login, inspect supported quota observations, and run headless tasks through a shared Web and JSON interface. Vendor policies and native permissions continue to apply.

**中文：** SeatMux 为 Linux 上的官方 Agent CLI 提供统一的本机账号与任务工作台。通过官方流程连接独立账号，查看受支持的额度信息，并使用 Web 或 JSON 接口执行任务；厂商条款与原生权限始终适用。

These are future publishing drafts, not announcements already sent. Identify your relationship to the project and follow community rules. Avoid growth claims based on automated account rotation, coordinated votes, or unverified quota savings.

## A practical first month

1. **Week 1:** Have a new reader open the local console; fix the first documented setup obstacle.
2. **Week 2:** Share a synthetic account-state walkthrough, including stale/unknown/error states and current limits.
3. **Week 3:** Turn real onboarding feedback into small documentation or fixture issues with clear checks.
4. **Week 4:** Review aggregate referrals and useful repeat feedback; prioritize a working connection over star growth.

Use [GitHub Traffic](https://docs.github.com/en/repositories/viewing-activity-and-data-for-your-repository/viewing-traffic-to-a-repository) within its reporting window. Do not use account quotas, prompts, or credential data as adoption telemetry.

Suggested repository description: `Local account and task workspace for official agent CLIs, with profile isolation, quota visibility, and Web and JSON interfaces.`

Suggested topics: `developer-tools`, `cli`, `local-first`, `account-management`, `python`, `self-hosted`. These are metadata proposals, not applied settings.

## Editorial references

[uv](https://github.com/astral-sh/uv) informed the value → install → example hierarchy; [FastAPI](https://github.com/fastapi/fastapi) informed the explicit first-result walkthrough. We reuse their navigation principles, not performance claims. [Finding users](https://opensource.guide/finding-users/) informs focused, transparent sharing.
