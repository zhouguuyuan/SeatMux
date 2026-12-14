"""Non-secret settings shared by the service, CLI, and check tasks."""

import json
import math

from seatmux.models import SeatMuxError
from seatmux.store import Store

DEFAULT_SETTINGS = {
    "task_parallelism": 8,
    "task_queue_limit": 32,
    "check_parallelism": 3,
    "check_queue_limit": 64,
    "health_interval": 30,
    "quota_transport": "auto",
}


def read_settings(home):
    store = Store(home)
    try:
        values = dict(DEFAULT_SETTINGS)
        values.update({row[0]: json.loads(row[1]) for row in store.db.execute(
            "SELECT key,value FROM settings") if row[0] in values})
        return values
    finally:
        store.close()


def update_settings(home, changes):
    for key, value in changes.items():
        if key not in DEFAULT_SETTINGS:
            raise SeatMuxError("invalid_setting", f"Unknown setting: {key}")
        if key == "quota_transport":
            if not isinstance(value, str) or value not in {"auto", "cli"}:
                raise SeatMuxError("invalid_setting", "quota_transport must be auto or cli")
            continue
        minimum = 0 if key.endswith("queue_limit") else 1
        valid = (type(value) in (int, float) and math.isfinite(value)
                 if key == "health_interval" else type(value) is int)
        if not valid or value < minimum:
            raise SeatMuxError("invalid_setting", f"{key} must be a valid number greater than or equal to {minimum}")
    store = Store(home)
    try:
        with store.transaction() as db:
            db.executemany("INSERT OR REPLACE INTO settings VALUES(?,?)",
                           [(key, json.dumps(value)) for key, value in changes.items()])
    finally:
        store.close()
    return read_settings(home)
