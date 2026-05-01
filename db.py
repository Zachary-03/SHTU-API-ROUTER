from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class UsageBreakdown:
    input_tokens: int
    output_tokens: int
    total_tokens: int
    input_cost_usd: float
    output_cost_usd: float
    total_cost_usd: float


class DB:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;

                CREATE TABLE IF NOT EXISTS proxy_users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    disabled INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                );

                CREATE TABLE IF NOT EXISTS proxy_api_keys (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    key_hash TEXT NOT NULL UNIQUE,
                    key_prefix TEXT NOT NULL,
                    key_suffix TEXT NOT NULL,
                    label TEXT DEFAULT '',
                    disabled INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    last_used_at TEXT,
                    FOREIGN KEY(user_id) REFERENCES proxy_users(id)
                );

                CREATE TABLE IF NOT EXISTS upstream_keys (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    provider_name TEXT NOT NULL,
                    api_key TEXT NOT NULL,
                    label TEXT DEFAULT '',
                    disabled INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    last_used_at TEXT,
                    total_input_tokens INTEGER NOT NULL DEFAULT 0,
                    total_output_tokens INTEGER NOT NULL DEFAULT 0,
                    total_cost_usd REAL NOT NULL DEFAULT 0.0,
                    total_requests INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS model_pricing (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    model TEXT NOT NULL UNIQUE,
                    input_usd_per_1m REAL NOT NULL DEFAULT 0.0,
                    output_usd_per_1m REAL NOT NULL DEFAULT 0.0,
                    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                );

                CREATE TABLE IF NOT EXISTS usage_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL,
                    proxy_key_id INTEGER NOT NULL,
                    proxy_key_prefix TEXT NOT NULL,
                    provider_name TEXT NOT NULL,
                    upstream_key_id INTEGER,
                    upstream_key_label TEXT,
                    model TEXT NOT NULL,
                    client_protocol TEXT NOT NULL,
                    ip TEXT NOT NULL,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    input_cost_usd REAL NOT NULL DEFAULT 0.0,
                    output_cost_usd REAL NOT NULL DEFAULT 0.0,
                    total_cost_usd REAL NOT NULL DEFAULT 0.0
                );

                CREATE INDEX IF NOT EXISTS idx_usage_events_created_at ON usage_events(created_at);
                CREATE INDEX IF NOT EXISTS idx_usage_events_user ON usage_events(user_id);
                CREATE INDEX IF NOT EXISTS idx_usage_events_ip ON usage_events(ip);
                CREATE INDEX IF NOT EXISTS idx_upstream_keys_provider ON upstream_keys(provider_name, disabled);

                CREATE TABLE IF NOT EXISTS banned_ips (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ip TEXT NOT NULL UNIQUE,
                    reason TEXT NOT NULL DEFAULT '',
                    disabled INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                );
                """
            )

    @staticmethod
    def hash_key(raw_key: str) -> str:
        return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()

    @staticmethod
    def create_api_key() -> str:
        return f"ak_{secrets.token_urlsafe(32)}"

    @staticmethod
    def key_visible_parts(raw_key: str) -> tuple[str, str]:
        if len(raw_key) <= 8:
            return raw_key, raw_key
        return raw_key[:6], raw_key[-4:]

    def create_user(self, name: str) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("INSERT INTO proxy_users(name) VALUES (?)", (name,))
            return int(cur.lastrowid)

    def list_users(self) -> list[sqlite3.Row]:
        with self._lock, self._connect() as conn:
            return list(conn.execute("SELECT * FROM proxy_users ORDER BY id ASC"))

    def create_proxy_key(self, user_name: str, label: str = "") -> tuple[str, sqlite3.Row]:
        raw_key = self.create_api_key()
        key_hash = self.hash_key(raw_key)
        prefix, suffix = self.key_visible_parts(raw_key)
        with self._lock, self._connect() as conn:
            user_row = conn.execute(
                "SELECT id, name FROM proxy_users WHERE name=? AND disabled=0",
                (user_name,),
            ).fetchone()
            if user_row is None:
                raise ValueError(f"user '{user_name}' does not exist or disabled")
            conn.execute(
                """
                INSERT INTO proxy_api_keys(user_id, key_hash, key_prefix, key_suffix, label)
                VALUES (?, ?, ?, ?, ?)
                """,
                (int(user_row["id"]), key_hash, prefix, suffix, label),
            )
            key_row = conn.execute(
                """
                SELECT pak.id, pu.name AS user_name, pak.key_prefix, pak.key_suffix, pak.label, pak.disabled, pak.created_at
                FROM proxy_api_keys pak
                JOIN proxy_users pu ON pu.id = pak.user_id
                WHERE pak.key_hash=?
                """,
                (key_hash,),
            ).fetchone()
            if key_row is None:
                raise RuntimeError("failed to load created key")
            return raw_key, key_row

    def disable_proxy_key_by_prefix(self, key_prefix: str) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE proxy_api_keys SET disabled=1 WHERE key_prefix=?",
                (key_prefix,),
            )
            return cur.rowcount

    def validate_proxy_key(self, raw_key: str) -> sqlite3.Row | None:
        key_hash = self.hash_key(raw_key)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT pak.id AS key_id, pak.user_id, pu.name AS user_name, pak.key_prefix, pak.key_suffix
                FROM proxy_api_keys pak
                JOIN proxy_users pu ON pu.id = pak.user_id
                WHERE pak.key_hash=? AND pak.disabled=0 AND pu.disabled=0
                """,
                (key_hash,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE proxy_api_keys SET last_used_at=datetime('now') WHERE id=?",
                (int(row["key_id"]),),
            )
            return row

    def add_upstream_key(self, provider_name: str, api_key: str, label: str = "") -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO upstream_keys(provider_name, api_key, label, disabled)
                VALUES (?, ?, ?, 0)
                """,
                (provider_name, api_key, label),
            )
            return int(cur.lastrowid)

    def upsert_upstream_key_if_missing(self, provider_name: str, api_key: str, label: str = "bootstrap") -> None:
        if not api_key:
            return
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM upstream_keys WHERE provider_name=? AND api_key=?",
                (provider_name, api_key),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO upstream_keys(provider_name, api_key, label, disabled) VALUES (?, ?, ?, 0)",
                    (provider_name, api_key, label),
                )

    def list_upstream_keys(self) -> list[sqlite3.Row]:
        with self._lock, self._connect() as conn:
            return list(conn.execute("SELECT * FROM upstream_keys ORDER BY provider_name, id"))

    def set_upstream_key_disabled(self, key_id: int, disabled: bool) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE upstream_keys SET disabled=? WHERE id=?",
                (1 if disabled else 0, key_id),
            )
            return cur.rowcount

    def get_active_upstream_keys(self, provider_name: str) -> list[sqlite3.Row]:
        with self._lock, self._connect() as conn:
            return list(
                conn.execute(
                    """
                    SELECT id, provider_name, api_key, label
                    FROM upstream_keys
                    WHERE provider_name=? AND disabled=0
                    ORDER BY id ASC
                    """,
                    (provider_name,),
                )
            )

    def set_model_price(self, model: str, input_usd_per_1m: float, output_usd_per_1m: float) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO model_pricing(model, input_usd_per_1m, output_usd_per_1m, updated_at)
                VALUES (?, ?, ?, datetime('now'))
                ON CONFLICT(model) DO UPDATE SET
                    input_usd_per_1m=excluded.input_usd_per_1m,
                    output_usd_per_1m=excluded.output_usd_per_1m,
                    updated_at=datetime('now')
                """,
                (model, input_usd_per_1m, output_usd_per_1m),
            )

    def get_model_price(self, model: str) -> tuple[float, float]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT input_usd_per_1m, output_usd_per_1m FROM model_pricing WHERE model=?",
                (model,),
            ).fetchone()
            if row is None:
                return 0.0, 0.0
            return float(row["input_usd_per_1m"]), float(row["output_usd_per_1m"])

    def list_model_prices(self) -> list[sqlite3.Row]:
        with self._lock, self._connect() as conn:
            return list(conn.execute("SELECT * FROM model_pricing ORDER BY model"))

    def compute_usage_cost(self, model: str, input_tokens: int, output_tokens: int) -> UsageBreakdown:
        input_rate, output_rate = self.get_model_price(model)
        input_cost = (max(0, input_tokens) / 1_000_000.0) * input_rate
        output_cost = (max(0, output_tokens) / 1_000_000.0) * output_rate
        total_tokens = max(0, input_tokens) + max(0, output_tokens)
        return UsageBreakdown(
            input_tokens=max(0, input_tokens),
            output_tokens=max(0, output_tokens),
            total_tokens=total_tokens,
            input_cost_usd=round(input_cost, 8),
            output_cost_usd=round(output_cost, 8),
            total_cost_usd=round(input_cost + output_cost, 8),
        )

    def record_usage_event(
        self,
        *,
        request_id: str,
        user_id: int,
        user_name: str,
        proxy_key_id: int,
        proxy_key_prefix: str,
        provider_name: str,
        upstream_key_id: int | None,
        upstream_key_label: str | None,
        model: str,
        client_protocol: str,
        ip: str,
        usage: UsageBreakdown,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO usage_events(
                    request_id, user_id, user_name, proxy_key_id, proxy_key_prefix, provider_name,
                    upstream_key_id, upstream_key_label, model, client_protocol, ip,
                    input_tokens, output_tokens, total_tokens,
                    input_cost_usd, output_cost_usd, total_cost_usd
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request_id,
                    user_id,
                    user_name,
                    proxy_key_id,
                    proxy_key_prefix,
                    provider_name,
                    upstream_key_id,
                    upstream_key_label,
                    model,
                    client_protocol,
                    ip,
                    usage.input_tokens,
                    usage.output_tokens,
                    usage.total_tokens,
                    usage.input_cost_usd,
                    usage.output_cost_usd,
                    usage.total_cost_usd,
                ),
            )
            if upstream_key_id is not None:
                conn.execute(
                    """
                    UPDATE upstream_keys
                    SET
                        last_used_at=datetime('now'),
                        total_input_tokens=total_input_tokens + ?,
                        total_output_tokens=total_output_tokens + ?,
                        total_cost_usd=total_cost_usd + ?,
                        total_requests=total_requests + 1
                    WHERE id=?
                    """,
                    (usage.input_tokens, usage.output_tokens, usage.total_cost_usd, upstream_key_id),
                )

    def is_ip_banned(self, ip: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM banned_ips WHERE ip=? AND disabled=0",
                (ip,),
            ).fetchone()
            return row is not None

    def ban_ip(self, ip: str, reason: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO banned_ips(ip, reason, disabled)
                VALUES (?, ?, 0)
                ON CONFLICT(ip) DO UPDATE SET reason=excluded.reason, disabled=0
                """,
                (ip, reason),
            )

    def unban_ip(self, ip: str) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE banned_ips SET disabled=1 WHERE ip=?", (ip,))
            return cur.rowcount

    def list_banned_ips(self) -> list[sqlite3.Row]:
        with self._lock, self._connect() as conn:
            return list(
                conn.execute("SELECT * FROM banned_ips WHERE disabled=0 ORDER BY created_at DESC")
            )

    def aggregate_user_period(self, period: str) -> list[sqlite3.Row]:
        if period not in {"week", "month"}:
            raise ValueError("period must be week or month")
        lower = "datetime('now', '-6 days')" if period == "week" else "datetime('now', 'start of month')"
        with self._lock, self._connect() as conn:
            return list(
                conn.execute(
                    f"""
                    SELECT
                        user_name,
                        SUM(input_tokens) AS input_tokens,
                        SUM(output_tokens) AS output_tokens,
                        SUM(total_tokens) AS total_tokens,
                        SUM(total_cost_usd) AS total_cost_usd,
                        COUNT(*) AS request_count
                    FROM usage_events
                    WHERE created_at >= {lower}
                    GROUP BY user_name
                    ORDER BY total_cost_usd DESC, request_count DESC
                    """
                )
            )

    def aggregate_ip_period(self, period: str) -> list[sqlite3.Row]:
        if period not in {"week", "month"}:
            raise ValueError("period must be week or month")
        lower = "datetime('now', '-6 days')" if period == "week" else "datetime('now', 'start of month')"
        with self._lock, self._connect() as conn:
            return list(
                conn.execute(
                    f"""
                    SELECT
                        ip,
                        COUNT(*) AS request_count,
                        SUM(total_tokens) AS total_tokens,
                        SUM(total_cost_usd) AS total_cost_usd
                    FROM usage_events
                    WHERE created_at >= {lower}
                    GROUP BY ip
                    ORDER BY total_cost_usd DESC, request_count DESC
                    """
                )
            )

    def recent_ip_key_map(self, limit: int = 5000) -> list[sqlite3.Row]:
        with self._lock, self._connect() as conn:
            return list(
                conn.execute(
                    """
                    SELECT ip, proxy_key_prefix, user_name, COUNT(*) AS request_count, SUM(total_cost_usd) AS total_cost_usd
                    FROM (
                        SELECT * FROM usage_events ORDER BY id DESC LIMIT ?
                    )
                    GROUP BY ip, proxy_key_prefix, user_name
                    ORDER BY total_cost_usd DESC, request_count DESC
                    """,
                    (limit,),
                )
            )

    def key_safe_display(self, prefix: str, suffix: str) -> str:
        return f"{prefix}...{suffix}"

