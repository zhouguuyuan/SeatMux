"""单一SQLite状态源；不保存token、prompt或模型正文。"""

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
        # 首次建库仍为0600；已有文件只交SQLite打开，避免裸close释放同进程的POSIX锁。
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

        # 兼容旧数据库；串行检查，避免同时启动CLI/UI时重复ALTER。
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
            raise SeatMuxError("invalid_account_name", "auto是选号保留字，不能用作账号名")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", account.name):
            raise SeatMuxError("invalid_account_name", "账号名仅允许1–64个字母数字、_、-、.")
        validate_parallel_limit(account)
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in account.allowed_env):
            raise SeatMuxError(
                "invalid_env_reference", "--allow-env只接受变量名，不能传NAME=VALUE或秘密值"
            )
        if account.mode not in {"current", "managed"}:
            raise SeatMuxError("invalid_account_mode", "账号模式必须是current或managed")
        if account.mode == "managed" and not account.profile:
            raise SeatMuxError("profile_required", "独立账号需要profile路径")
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
                "账号名或原生profile已存在，或该Agent已有current账号；不能把同一默认会话登记多次",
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
            raise SeatMuxError("account_not_found", f"账号 {name!r} 未登记")
        return self._account(row)

    def set_enabled(self, name: str, enabled: bool):
        self.update_account(name, enabled=enabled)

    @staticmethod
    def clean_label(label: str) -> str:
        if not isinstance(label, str) or len(label) > 120 or any(ord(c) < 32 for c in label):
            raise SeatMuxError("invalid_label", "友好名称最多120个字符，不允许控制字符")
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
                    raise SeatMuxError("invalid_enabled", "enabled必须是布尔值")
                db.execute("UPDATE accounts SET enabled=?,auth_epoch=auth_epoch+1 WHERE name=?",
                           (int(enabled), name))
        return self.account(name)

    def remove_account(self, name: str):
        with self.transaction() as db:
            self.account(name)
            self._reap(db)
            if db.execute("SELECT 1 FROM leases WHERE account=?", (name,)).fetchone():
                raise SeatMuxError("account_busy", "账号正在使用，不能移除登记")
            # FK删除关联配额；保留历史摘要和所有官方凭证文件。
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
            raise SeatMuxError("account_not_found", "账号已移除")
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
            # 登录失效标记或更新的检查，不能被较早开始的探测覆盖。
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
        """同一条只读查询取得账号及其验证、额度，避免刷新列表时逐账号往返。"""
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
                # 旧调用的 auth-check 继续独占；显式 observe 的 agy 核验使用私有视图。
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
                        raise SeatMuxError("account_agent_mismatch", "账号不属于所选Agent")
                    if not account.enabled:
                        raise SeatMuxError("account_disabled", "账号已停用")
                    if account.mode != "managed":
                        raise SeatMuxError("oauth_profile_required", "旧current会话仅保留记录；请创建独立OAuth账号。")
                    if account.allowed_env:
                        raise SeatMuxError("oauth_env_forbidden", "OAuth-only不接受认证环境放行。")
                    raise SeatMuxError("account_busy", "账号已达到并发上限，请稍后重试")
                if not require_quota and busy:
                    raise SeatMuxError("account_busy", "启用账号处于维护或没有并发空位；尚未执行任务")
                raise SeatMuxError(
                    "no_eligible_account",
                    "没有配额已知、未过期且有并发空位的账号；请检查账号与官方配额状态"
                    if require_quota else "没有启用、隔离配置合法且有并发空位的账号；余额未知，不代表额度耗尽",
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
        """只读最小运行摘要；不连接凭证或补造已丢弃的正文。"""
        if (
            type(page) is not int
            or type(page_size) is not int
            or not 1 <= page <= 1_000_000
            or not 1 <= page_size <= 100
        ):
            raise SeatMuxError("invalid_pagination", "页码须为1–1000000，每页条数须为1–100")
        filters, values = [], []
        for column, value in (("agent", agent), ("account", account), ("status", status)):
            if value is not None:
                if not isinstance(value, str) or not 1 <= len(value) <= 64:
                    raise SeatMuxError("invalid_filter", "摘要筛选值须为1–64个字符")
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
