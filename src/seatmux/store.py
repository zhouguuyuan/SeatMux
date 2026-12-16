"""Single SQLite state source; tokens, prompts, and model content are never stored."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, replace
from itertools import chain, groupby
from pathlib import Path

from seatmux.models import (
    Account,
    QuotaSnapshot,
    QuotaWindow,
    SeatMuxError,
    validate_parallel_limit,
)


def default_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "seatmux"


def process_identity(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()[19]
    except (OSError, IndexError):
        return ""


def process_alive(pid: int, identity: str) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return not identity or process_identity(pid) == identity


class Store:
    def __init__(self, home: str | Path | None = None):
        self.home = Path(home or default_home()).expanduser().absolute()
        self.home.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.path = self.home / "state.sqlite3"
        # A new database is still 0600; existing files are opened only by SQLite so a bare close cannot release this process's POSIX locks.
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        self.db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS accounts (
                name TEXT PRIMARY KEY, agent TEXT NOT NULL, profile TEXT,
                executable TEXT, enabled INTEGER NOT NULL, max_parallel INTEGER NOT NULL,
                allowed_env TEXT NOT NULL, mode TEXT NOT NULL,
                last_selected REAL NOT NULL DEFAULT 0
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_current_account
                ON accounts(agent) WHERE mode='current';
            CREATE UNIQUE INDEX IF NOT EXISTS one_managed_profile
                ON accounts(agent, profile) WHERE mode='managed';
            CREATE TABLE IF NOT EXISTS quotas (
                account TEXT NOT NULL REFERENCES accounts(name) ON DELETE CASCADE,
                group_name TEXT NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(account, group_name)
            );
            CREATE TABLE IF NOT EXISTS verifications (
                account TEXT PRIMARY KEY REFERENCES accounts(name) ON DELETE CASCADE,
                data TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS leases (
                id TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES accounts(name),
                pid INTEGER NOT NULL, identity TEXT NOT NULL, started REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, account TEXT NOT NULL, agent TEXT NOT NULL,
                model TEXT, status TEXT NOT NULL, native_exit_code INTEGER,
                duration REAL NOT NULL, finished REAL NOT NULL
            );
        """)

        # Compatible with old databases; checks are serialized so concurrent CLI/UI startup cannot repeat ALTER.
        with self.transaction() as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(accounts)")}
            if "label" not in columns:
                db.execute("ALTER TABLE accounts ADD COLUMN label TEXT NOT NULL DEFAULT ''")
            if "auth_epoch" not in columns:
                db.execute("ALTER TABLE accounts ADD COLUMN auth_epoch INTEGER NOT NULL DEFAULT 0")
            db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            lease_columns = {row[1] for row in db.execute("PRAGMA table_info(leases)")}
            if "exclusive" not in lease_columns:
                db.execute("ALTER TABLE leases ADD COLUMN exclusive INTEGER NOT NULL DEFAULT 0")
            if "purpose" not in lease_columns:
                db.execute("ALTER TABLE leases ADD COLUMN purpose TEXT NOT NULL DEFAULT 'run'")

    def close(self):
        self.db.close()

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")

    def add_account(self, account: Account):
        if account.name == "auto":
            raise SeatMuxError("invalid_account_name", "auto is reserved for account selection and cannot be an account name")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", account.name):
            raise SeatMuxError("invalid_account_name", "Account names allow only 1–64 letters, digits, _, -, and .")
        validate_parallel_limit(account)
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in account.allowed_env):
            raise SeatMuxError(
                "invalid_env_reference", "--allow-env accepts only variable names, not NAME=VALUE or secret values"
            )
        if account.mode not in {"current", "managed"}:
            raise SeatMuxError("invalid_account_mode", "Account mode must be current or managed")
        if account.mode == "managed" and not account.profile:
            raise SeatMuxError("profile_required", "An independent account requires a profile path")
        try:
            with self.transaction() as db:
                db.execute(
                    "INSERT INTO accounts "
                    "(name,agent,profile,executable,enabled,max_parallel,allowed_env,mode,label,last_selected,auth_epoch) "
                    "VALUES(?,?,?,?,?,?,?,?,?,0,?)",
                    (
                        account.name,
                        account.agent,
                        str(Path(account.profile).expanduser().resolve())
                        if account.profile
                        else None,
                        account.executable,
                        int(account.enabled),
                        account.max_parallel,
                        json.dumps(account.allowed_env),
                        account.mode,
                        self.clean_label(account.label),
                        time.time_ns(),
                    ),
                )
        except sqlite3.IntegrityError:
            raise SeatMuxError(
                "account_conflict",
                "The account name or native profile already exists, or this agent already has a current account; the same default session cannot be registered twice",
            ) from None

    @staticmethod
    def _account(row: sqlite3.Row) -> Account:
        return Account(
            row["name"],
            row["agent"],
            row["profile"],
            row["executable"],
            bool(row["enabled"]),
            row["max_parallel"],
            tuple(json.loads(row["allowed_env"])),
            row["mode"],
            row["label"],
        )

    def accounts(self, agent: str | None = None) -> list[Account]:
        query = "SELECT * FROM accounts"
        args = ()
        if agent:
            query += " WHERE agent=?"
            args = (agent,)
        return [self._account(r) for r in self.db.execute(query + " ORDER BY name", args)]

    def account(self, name: str) -> Account:
        row = self.db.execute("SELECT * FROM accounts WHERE name=?", (name,)).fetchone()
        if not row:
            raise SeatMuxError("account_not_found", f"Account {name!r} is not registered")
        return self._account(row)

    def set_enabled(self, name: str, enabled: bool):
        self.update_account(name, enabled=enabled)

    @staticmethod
    def clean_label(label: str) -> str:
        if not isinstance(label, str) or len(label) > 120 or any(ord(c) < 32 for c in label):
            raise SeatMuxError("invalid_label", "Display names allow at most 120 characters and no control characters")
        return label.strip()

    def update_account(self, name: str, *, label=None, enabled=None, max_parallel=None):
        with self.transaction() as db:
            account = self.account(name)
            if max_parallel is not None:
                validate_parallel_limit(replace(account, max_parallel=max_parallel))
                db.execute("UPDATE accounts SET max_parallel=? WHERE name=?", (max_parallel, name))
            if label is not None:
                db.execute(
                    "UPDATE accounts SET label=? WHERE name=?", (self.clean_label(label), name)
                )
            if enabled is not None:
                if not isinstance(enabled, bool):
                    raise SeatMuxError("invalid_enabled", "enabled must be a boolean")
                db.execute("UPDATE accounts SET enabled=?,auth_epoch=auth_epoch+1 WHERE name=?",
                           (int(enabled), name))
        return self.account(name)

    def remove_account(self, name: str):
        with self.transaction() as db:
            self.account(name)
            self._reap(db)
            if db.execute("SELECT 1 FROM leases WHERE account=?", (name,)).fetchone():
                raise SeatMuxError("account_busy", "Account is in use and cannot be removed")
            # The FK deletes related quota; history summaries and all official credential files are kept.
            db.execute("DELETE FROM accounts WHERE name=?", (name,))

    def inflight(self) -> dict[str, int]:
        with self.transaction() as db:
            self._reap(db)
            return {
                row[0]: row[1]
                for row in db.execute("SELECT account,COUNT(*) FROM leases GROUP BY account")
            }

    def auth_epoch(self, name):
        row = self.db.execute("SELECT auth_epoch FROM accounts WHERE name=?", (name,)).fetchone()
        if row is None:
            raise SeatMuxError("account_not_found", "Account was removed")
        return row[0]

    def invalidate_auth(self, name):
        with self.transaction() as db:
            self.account(name)
            db.execute("UPDATE accounts SET auth_epoch=auth_epoch+1 WHERE name=?", (name,))
            db.execute("DELETE FROM quotas WHERE account=?", (name,))
            db.execute("DELETE FROM verifications WHERE account=?", (name,))

    def _current_epoch(self, name, epoch):
        row = self.db.execute("SELECT auth_epoch,enabled FROM accounts WHERE name=?", (name,)).fetchone()
        return row is not None and (epoch is None or (row[0] == epoch and row[1]))

    def save_quota(self, snapshot: QuotaSnapshot, *, epoch=None):
        with self.transaction() as db:
            if not self._current_epoch(snapshot.account, epoch):
                return False
            previous = self.quota(snapshot.account, snapshot.group)
            checked = snapshot.checked_at or snapshot.observed_at
            if previous and (previous.checked_at or previous.observed_at) > checked:
                return False
            if snapshot.error and previous and previous.windows:
                snapshot = replace(snapshot, windows=previous.windows,
                                   observed_at=previous.observed_at, ttl=previous.ttl,
                                   checked_at=checked, check_error=snapshot.error)
            elif snapshot.error:
                snapshot = replace(snapshot, check_error=snapshot.error)
            db.execute(
                "INSERT OR REPLACE INTO quotas VALUES(?,?,?)",
                (snapshot.account, snapshot.group, json.dumps(asdict(snapshot), allow_nan=False)),
            )
            return True

    def verification(self, name: str):
        row = self.db.execute(
            "SELECT data FROM verifications WHERE account=?", (name,)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def save_verification(self, name: str, data: dict, *, epoch=None):
        with self.transaction() as db:
            if not self._current_epoch(name, epoch):
                return False
            previous = self.verification(name)
            # A sign-in invalidation mark or newer check cannot be overwritten by an earlier probe.
            prev_at = previous.get("checked_at") if previous else None
            new_at = data.get("checked_at")
            if prev_at is not None and (new_at is None or prev_at > new_at):
                return False
            db.execute(
                "INSERT OR REPLACE INTO verifications VALUES(?,?)",
                (name, json.dumps(data, allow_nan=False)),
            )
            return True

    def last_success(self, agent: str):
        row = self.db.execute(
            "SELECT account,model,native_exit_code,finished FROM runs "
            "WHERE agent=? AND status='success' ORDER BY finished DESC LIMIT 1", (agent,),
        ).fetchone()
        return dict(row) if row else None

    def quota(self, name: str, group: str) -> QuotaSnapshot | None:
        row = self.db.execute(
            "SELECT data FROM quotas WHERE account=? AND group_name=?", (name, group)
        ).fetchone()
        return self._decode_quota(row["data"]) if row else None

    @staticmethod
    def _decode_quota(raw: str) -> QuotaSnapshot:
        data = json.loads(raw)
        data["windows"] = tuple(QuotaWindow(**w) for w in data["windows"])
        return QuotaSnapshot(**data)

    def account_snapshots(self):
        """Read accounts, verification and quotas in one query instead of one round trip per account."""
        rows = self.db.execute("""
            SELECT a.*, v.data AS verification, q.group_name, q.data AS quota
            FROM accounts a LEFT JOIN verifications v ON v.account = a.name
            LEFT JOIN quotas q ON q.account = a.name
            ORDER BY a.name
        """)
        for _, group in groupby(rows, key=lambda row: row["name"]):
            first = next(group)
            verification = json.loads(first["verification"]) if first["verification"] else None
            quotas = {row["group_name"]: self._decode_quota(row["quota"])
                      for row in chain((first,), group) if row["quota"] is not None}
            yield self._account(first), verification, quotas

    def _reap(self, db):
        for row in db.execute("SELECT id,pid,identity FROM leases").fetchall():
            if not process_alive(row["pid"], row["identity"]):
                db.execute("DELETE FROM leases WHERE id=?", (row["id"],))

    def reserve(self, agent: str, group: str, requested: str = "auto", *,
                require_quota: bool = True, exclude=(), purpose="run") -> tuple[Account, str]:
        now = time.time()
        with self.transaction() as db:
            self._reap(db)
            rows = db.execute("SELECT * FROM accounts WHERE agent=?", (agent,)).fetchall()
            candidates = []
            busy = False
            for row in rows:
                account = self._account(row)
                if requested != "auto" and account.name != requested:
                    continue
                if (account.name in exclude or not account.enabled
                        or account.mode != "managed" or account.allowed_env):
                    continue
                validate_parallel_limit(account)
                count, exclusive, running = db.execute(
                    "SELECT COUNT(*),COALESCE(MAX(exclusive),0),"
                    "COALESCE(SUM(purpose='run'),0) FROM leases WHERE account=?", (account.name,)
                ).fetchone()
                # Legacy auth-check callers stay exclusive; explicit observe agy verification uses a private view.
                maintenance = group == "auth" or (group == "auth-check" and purpose != "observe")
                if exclusive or (maintenance and count):
                    busy = True
                    continue
                used = running if account.agent == "antigravity" else count
                if (not maintenance and (purpose == "run" or account.agent != "antigravity")
                        and account.max_parallel > 0 and used >= account.max_parallel):
                    busy = True
                    continue
                headroom = 0.0
                if requested == "auto" and require_quota:
                    snapshot = self.quota(account.name, group)
                    if not snapshot or not snapshot.available(now):
                        continue
                    headroom = snapshot.headroom or 0.0
                    if headroom <= 0:
                        continue
                candidates.append((-headroom, count, row["last_selected"], account.name, account))
            if not candidates:
                if requested != "auto":
                    account = self.account(requested)
                    if account.agent != agent:
                        raise SeatMuxError("account_agent_mismatch", "Account does not belong to the selected agent")
                    if not account.enabled:
                        raise SeatMuxError("account_disabled", "Account is disabled")
                    if account.mode != "managed":
                        raise SeatMuxError("oauth_profile_required", "Legacy current sessions are kept for record only; create an independent OAuth account.")
                    if account.allowed_env:
                        raise SeatMuxError("oauth_env_forbidden", "OAuth-only does not accept authentication environment overrides.")
                    raise SeatMuxError("account_busy", "Account is at its concurrency limit; try again later")
                if not require_quota and busy:
                    raise SeatMuxError("account_busy", "Enabled accounts are under maintenance or have no free concurrency; no task was run")
                raise SeatMuxError(
                    "no_eligible_account",
                    "No account has known, unexpired quota and free concurrency; check accounts and official quota state"
                    if require_quota else "No enabled account with valid isolation and free concurrency; balance unknown does not mean quota exhausted",
                )
            account = min(candidates, key=lambda c: c[:4])[-1]
            lease = uuid.uuid4().hex
            db.execute(
                "INSERT INTO leases (id,account,pid,identity,started,exclusive,purpose) VALUES(?,?,?,?,?,?,?)",
                (lease, account.name, os.getpid(), process_identity(os.getpid()), now,
                 int(maintenance), purpose),
            )
            db.execute("UPDATE accounts SET last_selected=? WHERE name=?", (now, account.name))
        return account, lease

    def run_history(self, *, page=1, page_size=20, agent=None, account=None, status=None):
        """Read only the minimal run summary; never join credentials or reconstruct discarded content."""
        if (
            type(page) is not int
            or type(page_size) is not int
            or not 1 <= page <= 1_000_000
            or not 1 <= page_size <= 100
        ):
            raise SeatMuxError("invalid_pagination", "page must be 1–1000000 and page size 1–100")
        filters, values = [], []
        for column, value in (("agent", agent), ("account", account), ("status", status)):
            if value is not None:
                if not isinstance(value, str) or not 1 <= len(value) <= 64:
                    raise SeatMuxError("invalid_filter", "summary filter values must be 1–64 characters")
                filters.append(f"{column}=?")
                values.append(value)
        where = " WHERE " + " AND ".join(filters) if filters else ""
        total = self.db.execute("SELECT COUNT(*) FROM runs" + where, values).fetchone()[0]
        rows = self.db.execute(
            "SELECT account,agent,model,status,native_exit_code,duration,finished FROM runs"
            + where
            + " ORDER BY finished DESC,id DESC LIMIT ? OFFSET ?",
            [*values, page_size, (page - 1) * page_size],
        ).fetchall()
        return {
            "runs": [dict(row) for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def release(self, lease: str, result=None):
        with self.transaction() as db:
            db.execute("DELETE FROM leases WHERE id=?", (lease,))
            if result:
                db.execute(
                    "INSERT OR REPLACE INTO runs VALUES(?,?,?,?,?,?,?,?)",
                    (
                        lease,
                        result.account,
                        result.agent,
                        result.model,
                        result.status,
                        result.native_exit_code,
                        result.duration_seconds,
                        time.time(),
                    ),
                )
