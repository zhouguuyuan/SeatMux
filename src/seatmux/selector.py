"""Account selection relies only on sourced, unexpired quota; model token counts are never used to guess balances."""

from seatmux.adapters.registry import get_agent, validate_account
from seatmux.models import RunRequest, model_group
from seatmux.store import Store


def select_account(store: Store, request: RunRequest, *, require_quota=True, exclude=()):
    group = model_group(request.agent, request.model) if request.account == "auto" else "default"
    account, lease = store.reserve(request.agent, group, request.account,
                                   require_quota=require_quota, exclude=exclude)
    try:
        validate_account(
            get_agent(request.agent),
            account,
            state_home=store.home,
            protected_paths=(store.home, *(a.profile for a in store.accounts() if a.profile)),
        )
    except BaseException as exc:
        store.release(lease)
        if hasattr(exc, "code"):
            exc.account_name = account.name
        raise
    return account, lease
