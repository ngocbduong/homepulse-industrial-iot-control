from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..domain import clock
from ..domain.errors import DuplicateTelemetry
from ..domain.models import CommandRecord, Device, DeviceKind, DeviceState, Event, User


class Store:
    PURGE_BATCH = 10_000

    def __init__(self, database_path: str = "homepulse.db") -> None:
        self.database_path = database_path
        # Observer for realtime clients. The store stays unaware of WebSockets: it only reports "this changed".
        self.on_change: Callable[[dict[str, Any]], None] = lambda _message: None
        self.sensing_source: str | None = None   # which device automation last took its room reading from
        Path(database_path).parent.mkdir(parents=True, exist_ok=True)
        # Write-ahead log: readers and the writer do not block each other. SQLite folds the log back into the file
        # whenever the LAST connection closes, and every method here opens and closes its own; without this one,
        # which stays open and is otherwise unused, that would happen on each call and be slower than no log at all.
        self._keep_log_open = sqlite3.connect(database_path, check_same_thread=False)
        self._keep_log_open.execute("PRAGMA journal_mode=WAL")
        self.initialize()
        self._keep_log_open.execute("SELECT COUNT(*) FROM devices").fetchone()   # a connection joins the log on first use

    def close(self) -> None:
        """Folds the log into the database file. The store still works afterwards, only slower."""
        self._keep_log_open.close()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        # sqlite3's own context manager commits but never closes, so wrap it: commit/rollback, then close.
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS devices (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, room TEXT NOT NULL,
                    online INTEGER NOT NULL, last_seen TEXT, state_json TEXT NOT NULL,
                    boot_id INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS telemetry (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT NOT NULL, sequence INTEGER NOT NULL,
                    timestamp_ms INTEGER NOT NULL, state_json TEXT NOT NULL, boot_id INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(device_id, boot_id, sequence)
                );
                CREATE TABLE IF NOT EXISTS commands (
                    id TEXT PRIMARY KEY, device_id TEXT NOT NULL, command TEXT NOT NULL, level INTEGER,
                    actor TEXT NOT NULL, reason TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL,
                    requested_by TEXT, expires_at_ms INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY, type TEXT NOT NULL, severity TEXT NOT NULL, device_id TEXT,
                    message TEXT NOT NULL, details_json TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS users (
                    username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, role TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, expires_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS home_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1), state TEXT NOT NULL, since TEXT, last_presence TEXT
                );
                INSERT OR IGNORE INTO home_state VALUES (1, 'away', NULL, NULL);
                CREATE TABLE IF NOT EXISTS automation_overrides (
                    device_id TEXT PRIMARY KEY, mode TEXT NOT NULL, since TEXT NOT NULL, username TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at);
                CREATE INDEX IF NOT EXISTS idx_telemetry_device ON telemetry(device_id, timestamp_ms);
                """
            )
            self.seed_devices(conn)

    @staticmethod
    def seed_devices(conn: sqlite3.Connection) -> None:
        count = conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
        if count:
            return
        defaults = [
            Device(id="fan-livingroom-01", name="Living Room Fan", kind=DeviceKind.fan, room="Living room"),
            Device(id="light-desk-01", name="Desk Light", kind=DeviceKind.light, room="Study"),
            Device(id="sensor-livingroom-01", name="Environment Sensor", kind=DeviceKind.sensor, room="Living room"),
            Device(id="sensor-livingroom-02", name="Backup Sensor", kind=DeviceKind.sensor, room="Living room"),
            Device(id="plug-demo-01", name="Demo Smart Plug", kind=DeviceKind.smart_plug, room="Kitchen"),
        ]
        for device in defaults:
            conn.execute(
                "INSERT INTO devices (id, name, kind, room, online, last_seen, state_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (device.id, device.name, device.kind.value, device.room, 0, None, device.state.model_dump_json(by_alias=True)),
            )

    def list_devices(self) -> list[Device]:
        with self.connection() as conn:
            rows = conn.execute("SELECT * FROM devices ORDER BY room, name").fetchall()
        return [self._device_from_row(row) for row in rows]

    def get_device(self, device_id: str) -> Device | None:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
        return self._device_from_row(row) if row else None

    def update_telemetry(self, device_id: str, sequence: int, timestamp_ms: int, state: DeviceState,
                         boot_id: int = 0) -> bool:
        """Stores a report. Returns True when it is the first one after the device restarted."""
        last_seen = clock.now().isoformat()
        payload = state.model_dump_json(by_alias=True)
        with self.connection() as conn:
            before = conn.execute("SELECT boot_id, last_seen, online FROM devices WHERE id=?", (device_id,)).fetchone()
            # A redelivered message is identical, down to its timestamp. The same numbers with another timestamp come
            # from a device that lost its boot counter (erased flash, replaced board) and counts from 1 again: that
            # report is new, and takes the place of the old one.
            stored = conn.execute(
                "INSERT INTO telemetry (device_id, sequence, timestamp_ms, state_json, boot_id) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(device_id, boot_id, sequence) DO UPDATE SET timestamp_ms=excluded.timestamp_ms, "
                "state_json=excluded.state_json WHERE timestamp_ms<>excluded.timestamp_ms",
                (device_id, sequence, timestamp_ms, payload, boot_id)).rowcount
            if stored != 1:
                raise DuplicateTelemetry("duplicate telemetry sequence")
            conn.execute("UPDATE devices SET online=1, last_seen=?, state_json=?, boot_id=? WHERE id=?",
                         (last_seen, payload, boot_id, device_id))
        if before is not None and not before["online"]:
            self.on_change({"type": "device_status", "deviceId": device_id, "online": True})
        self.on_change({"type": "telemetry", "deviceId": device_id, "sequence": sequence, "timestampMs": timestamp_ms,
                        "lastSeen": last_seen, "state": json.loads(payload)})
        # boot_id 0 means "this device does not report boot numbers", so 0 -> n is not evidence of a restart.
        return before is not None and before["boot_id"] not in (0, boot_id)

    def delete_telemetry_before(self, cutoff_ms: int) -> int:
        """In small transactions, so that a first clean-up of months of data does not keep the devices waiting."""
        deleted = 0
        while True:
            with self.connection() as conn:
                batch = conn.execute(
                    "DELETE FROM telemetry WHERE id IN (SELECT id FROM telemetry WHERE device_id IN (SELECT id FROM devices) "
                    "AND timestamp_ms < ? LIMIT ?)", (cutoff_ms, self.PURGE_BATCH)).rowcount
            deleted += batch
            if batch < self.PURGE_BATCH:
                return deleted

    def set_device_online(self, device_id: str, online: bool) -> bool:
        """Connection status reported by the broker. Returns True if it changed what the hub believed."""
        with self.connection() as conn:
            changed = conn.execute("UPDATE devices SET online=? WHERE id=? AND online<>?",
                                   (int(online), device_id, int(online))).rowcount == 1
        if changed:
            self.on_change({"type": "device_status", "deviceId": device_id, "online": online})
        return changed

    def expire_commands(self, now_ms: int) -> list[CommandRecord]:
        """Cancels pending commands whose time has passed and returns them."""
        with self.connection() as conn:
            rows = conn.execute("SELECT * FROM commands WHERE status='pending' AND expires_at_ms < ?", (now_ms,)).fetchall()
            expired = [command for command in self._commands_from_rows(rows)
                       if conn.execute("UPDATE commands SET status='timed_out' WHERE id=? AND status='pending'",
                                       (command.id,)).rowcount == 1]
        return expired

    def count_events_since(self, event_type: str, device_id: str, cutoff_iso: str) -> int:
        with self.connection() as conn:
            return conn.execute("SELECT COUNT(*) FROM events WHERE type=? AND device_id=? AND created_at>=?",
                                (event_type, device_id, cutoff_iso)).fetchone()[0]

    def add_command(self, command: CommandRecord) -> None:
        with self.connection() as conn:
            conn.execute("INSERT INTO commands VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (command.id, command.device_id, command.command, command.level, command.actor,
                          command.reason, command.status, command.created_at.isoformat(), command.requested_by,
                          command.expires_at_ms))
        self.on_change({"type": "command", "command": command.model_dump(mode="json")})

    def get_command(self, command_id: str) -> CommandRecord | None:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM commands WHERE id=?", (command_id,)).fetchone()
        if row is None:
            return None
        return self._commands_from_rows([row])[0]

    def resolve_pending_command(self, command_id: str, status: str) -> bool:
        """Atomically move a command out of 'pending'. Returns False if it was already resolved."""
        with self.connection() as conn:
            changed = conn.execute("UPDATE commands SET status=? WHERE id=? AND status='pending'",
                                   (status, command_id)).rowcount
        return changed == 1

    def list_pending_commands(self, device_id: str, limit: int = 20) -> list[CommandRecord]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM commands WHERE device_id=? AND status='pending' ORDER BY created_at ASC LIMIT ?",
                (device_id, limit),
            ).fetchall()
        return self._commands_from_rows(rows)

    def list_all_pending_commands(self, limit: int = 100) -> list[CommandRecord]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM commands WHERE status='pending' ORDER BY created_at ASC LIMIT ?", (limit,)
            ).fetchall()
        return self._commands_from_rows(rows)

    @staticmethod
    def _commands_from_rows(rows: list[sqlite3.Row]) -> list[CommandRecord]:
        return [CommandRecord(id=row["id"], device_id=row["device_id"], command=row["command"],
                              level=row["level"], actor=row["actor"], reason=row["reason"],
                              requested_by=row["requested_by"], status=row["status"],
                              expires_at_ms=row["expires_at_ms"],
                              created_at=datetime.fromisoformat(row["created_at"]))
                for row in rows]

    def update_device_state(self, device_id: str, state: DeviceState) -> None:
        with self.connection() as conn:
            conn.execute("UPDATE devices SET state_json=? WHERE id=?", (state.model_dump_json(by_alias=True), device_id))
        self.on_change({"type": "device_state", "deviceId": device_id,
                        "state": state.model_dump(mode="json", by_alias=True)})

    def add_event(self, event: Event) -> None:
        with self.connection() as conn:
            conn.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (event.id, event.type, event.severity, event.device_id, event.message,
                          json.dumps(event.details), event.created_at.isoformat()))
        self.on_change({"type": "event", "event": event.model_dump(mode="json")})

    # ---- home state and manual overrides (see automation.py) ---------------------------------------------
    def get_home(self) -> tuple[str, datetime | None, datetime | None]:
        with self.connection() as conn:
            row = conn.execute("SELECT state, since, last_presence FROM home_state WHERE id=1").fetchone()
        parse = lambda value: datetime.fromisoformat(value) if value else None  # noqa: E731
        return row["state"], parse(row["since"]), parse(row["last_presence"])

    def set_home(self, state: str, since: datetime | None, last_presence: datetime | None, changed: bool) -> None:
        iso = lambda value: value.isoformat() if value else None  # noqa: E731
        with self.connection() as conn:
            conn.execute("UPDATE home_state SET state=?, since=?, last_presence=? WHERE id=1",
                         (state, iso(since), iso(last_presence)))
        if changed:
            self.on_change({"type": "home", "state": state, "since": iso(since)})

    def get_override(self, device_id: str) -> str | None:
        with self.connection() as conn:
            row = conn.execute("SELECT mode FROM automation_overrides WHERE device_id=?", (device_id,)).fetchone()
        return row["mode"] if row else None

    def list_overrides(self) -> dict[str, str]:
        with self.connection() as conn:
            rows = conn.execute("SELECT device_id, mode FROM automation_overrides").fetchall()
        return {row["device_id"]: row["mode"] for row in rows}

    def set_override(self, device_id: str, mode: str, username: str | None) -> None:
        with self.connection() as conn:
            conn.execute("INSERT OR REPLACE INTO automation_overrides VALUES (?, ?, ?, ?)",
                         (device_id, mode, clock.now().isoformat(), username))
        self.on_change({"type": "automation_override", "deviceId": device_id, "mode": mode})

    def clear_override(self, device_id: str) -> bool:
        with self.connection() as conn:
            removed = conn.execute("DELETE FROM automation_overrides WHERE device_id=?", (device_id,)).rowcount
        if removed:
            self.on_change({"type": "automation_override", "deviceId": device_id, "mode": None})
        return removed == 1

    def clear_overrides(self) -> None:
        for device_id in self.list_overrides():
            self.clear_override(device_id)

    def last_command_time(self, device_id: str) -> datetime | None:
        with self.connection() as conn:
            row = conn.execute("SELECT MAX(created_at) AS latest FROM commands WHERE device_id=?", (device_id,)).fetchone()
        return datetime.fromisoformat(row["latest"]) if row["latest"] else None

    def last_user_command_time(self, device_id: str) -> datetime | None:
        with self.connection() as conn:
            row = conn.execute("SELECT MAX(created_at) AS latest FROM commands WHERE device_id=? AND actor='user'",
                               (device_id,)).fetchone()
        return datetime.fromisoformat(row["latest"]) if row["latest"] else None

    def count_alerts_since(self, cutoff_iso: str) -> int:
        with self.connection() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM events WHERE severity IN ('warning', 'critical') AND created_at>=?",
                (cutoff_iso,)).fetchone()[0]

    # ---- users and sessions ---------------------------------------------------------------------------
    def count_users(self) -> int:
        with self.connection() as conn:
            return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def add_user(self, username: str, password_hash: str, role: str) -> bool:
        try:
            with self.connection() as conn:
                conn.execute("INSERT INTO users VALUES (?, ?, ?, ?)",
                             (username, password_hash, role, datetime.now(tz=timezone.utc).isoformat()))
        except sqlite3.IntegrityError:
            return False
        return True

    def get_password_hash(self, username: str) -> str | None:
        with self.connection() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE username=?", (username,)).fetchone()
        return row["password_hash"] if row else None

    def add_session(self, token_hash: str, username: str, expires_at_iso: str) -> None:
        with self.connection() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (datetime.now(tz=timezone.utc).isoformat(),))
            conn.execute("INSERT INTO sessions VALUES (?, ?, ?)", (token_hash, username, expires_at_iso))

    def get_session_user(self, token_hash: str) -> User | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT u.username, u.role FROM sessions s JOIN users u ON u.username = s.username "
                "WHERE s.token_hash=? AND s.expires_at>=?",
                (token_hash, datetime.now(tz=timezone.utc).isoformat()),
            ).fetchone()
        return User(username=row["username"], role=row["role"]) if row else None

    def delete_session(self, token_hash: str) -> None:
        with self.connection() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))

    def has_event_since(self, event_type: str, device_id: str, cutoff_iso: str) -> bool:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM events WHERE type=? AND device_id=? AND created_at>=? LIMIT 1",
                (event_type, device_id, cutoff_iso),
            ).fetchone()
        return row is not None

    def list_events(self, limit: int = 30) -> list[Event]:
        with self.connection() as conn:
            rows = conn.execute("SELECT * FROM events ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [Event(id=row["id"], type=row["type"], severity=row["severity"], device_id=row["device_id"],
                      message=row["message"], details=json.loads(row["details_json"]),
                      created_at=datetime.fromisoformat(row["created_at"])) for row in rows]

    def recent_telemetry(self, device_id: str, limit: int = 60) -> list[dict]:
        with self.connection() as conn:
            rows = conn.execute("SELECT sequence, timestamp_ms, state_json FROM telemetry WHERE device_id=? "
                                "ORDER BY timestamp_ms DESC LIMIT ?", (device_id, limit)).fetchall()
        return [{"sequence": row["sequence"], "timestampMs": row["timestamp_ms"], **json.loads(row["state_json"])}
                for row in reversed(rows)]

    def mark_offline_devices(self, cutoff_iso: str) -> list[str]:
        with self.connection() as conn:
            rows = conn.execute("SELECT id FROM devices WHERE online=1 AND last_seen < ?", (cutoff_iso,)).fetchall()
            conn.execute("UPDATE devices SET online=0 WHERE online=1 AND last_seen < ?", (cutoff_iso,))
        return [row["id"] for row in rows]

    @staticmethod
    def _device_from_row(row: sqlite3.Row) -> Device:
        return Device(id=row["id"], name=row["name"], kind=DeviceKind(row["kind"]), room=row["room"],
                      online=bool(row["online"]), boot_id=row["boot_id"],
                      last_seen=datetime.fromisoformat(row["last_seen"]) if row["last_seen"] else None,
                      state=DeviceState.model_validate_json(row["state_json"]))
