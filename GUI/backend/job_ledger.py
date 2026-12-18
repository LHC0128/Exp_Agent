"""任务轻量台账：SQLite 保存可恢复摘要与幂等键，不保存 events/result。"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

REQUEST_ID_PATTERN = r"^[\x21-\x7e]{1,128}$"
INTERRUPTED_MESSAGE = "后台重启时任务已中断且未确认完成；未自动续跑/重跑，请核查仪器与运行目录"
TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})

RECORD_COLUMNS = (
    "id",
    "request_id",
    "request_fingerprint",
    "kind",
    "experiment_id",
    "setup_id",
    "status",
    "stage",
    "percent",
    "message",
    "created_at",
    "started_at",
    "finished_at",
    "error",
    "run_dir",
    "session_id",
    "recovered",
    "created_order",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS job_records (
    id TEXT PRIMARY KEY,
    request_id TEXT UNIQUE,
    request_fingerprint TEXT,
    kind TEXT NOT NULL,
    experiment_id TEXT,
    setup_id TEXT,
    status TEXT NOT NULL,
    stage TEXT,
    percent REAL,
    message TEXT,
    created_at TEXT,
    started_at TEXT,
    finished_at TEXT,
    error TEXT,
    run_dir TEXT,
    session_id TEXT,
    recovered INTEGER NOT NULL DEFAULT 0,
    created_order INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_job_records_created
    ON job_records(created_order DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_job_records_experiment
    ON job_records(experiment_id, created_order DESC);
CREATE INDEX IF NOT EXISTS idx_job_records_status
    ON job_records(status, created_order DESC);
PRAGMA user_version = 1;
"""


def validate_request_id(value: Any) -> str:
    """校验幂等键：1-128 个可见 ASCII 字符，禁止任何空白。"""
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 128
        or any(not 0x21 <= ord(char) <= 0x7E for char in value)
    ):
        raise ValueError("request_id 必须为 1-128 个可见 ASCII 字符（不含空白）")
    return value


class JobLedger:
    """按任务一行的 SQLite 台账；构造时不创建文件，首次写入或恢复时才建库。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def _connect(self, *, create: bool) -> sqlite3.Connection | None:
        if not create and not self.path.exists():
            return None
        if create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        if create:
            try:
                connection.executescript(_SCHEMA)
            except BaseException:
                connection.close()
                raise
        return connection

    @staticmethod
    def _values(record: dict[str, Any]) -> dict[str, Any]:
        values = {column: record.get(column) for column in RECORD_COLUMNS}
        values["recovered"] = int(values.get("recovered") or 0)
        values["created_order"] = int(values.get("created_order") or 0)
        return values

    def insert(self, record: dict[str, Any]) -> None:
        values = self._values(record)
        columns = ", ".join(RECORD_COLUMNS)
        placeholders = ", ".join(f":{column}" for column in RECORD_COLUMNS)
        connection = self._connect(create=True)
        assert connection is not None
        try:
            with connection:
                connection.execute(
                    f"INSERT INTO job_records ({columns}) VALUES ({placeholders})",
                    values,
                )
        finally:
            connection.close()

    def update(self, record: dict[str, Any]) -> None:
        values = self._values(record)
        columns = ", ".join(RECORD_COLUMNS)
        placeholders = ", ".join(f":{column}" for column in RECORD_COLUMNS)
        updates = ", ".join(
            f"{column}=excluded.{column}"
            for column in RECORD_COLUMNS
            if column != "id"
        )
        connection = self._connect(create=True)
        assert connection is not None
        try:
            with connection:
                connection.execute(
                    f"INSERT INTO job_records ({columns}) VALUES ({placeholders}) "
                    f"ON CONFLICT(id) DO UPDATE SET {updates}",
                    values,
                )
        finally:
            connection.close()

    def get(self, job_id: str) -> dict[str, Any] | None:
        connection = self._connect(create=False)
        if connection is None:
            return None
        try:
            row = connection.execute(
                "SELECT * FROM job_records WHERE id = ?", (job_id,)
            ).fetchone()
            return dict(row) if row is not None else None
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return None
            raise
        finally:
            connection.close()

    def find_by_request_id(self, request_id: str) -> dict[str, Any] | None:
        connection = self._connect(create=False)
        if connection is None:
            return None
        try:
            row = connection.execute(
                "SELECT * FROM job_records WHERE request_id = ?", (request_id,)
            ).fetchone()
            return dict(row) if row is not None else None
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return None
            raise
        finally:
            connection.close()

    def list_records(
        self,
        *,
        request_id: str | None = None,
        experiment_id: str | None = None,
        statuses: Iterable[str] | None = None,
        kind: str | None = None,
        setup_id: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if request_id is not None:
            clauses.append("request_id = ?")
            parameters.append(request_id)
        if experiment_id is not None:
            clauses.append("experiment_id = ?")
            parameters.append(experiment_id)
        if statuses is not None:
            status_values = list(statuses)
            if not status_values:
                return []
            clauses.append(
                "status IN (" + ", ".join("?" for _ in status_values) + ")"
            )
            parameters.extend(status_values)
        if kind is not None:
            clauses.append("kind = ?")
            parameters.append(kind)
        if setup_id is not None:
            clauses.append("setup_id = ?")
            parameters.append(setup_id)
        query = "SELECT * FROM job_records"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_order DESC, id DESC"
        offset_value = max(0, int(offset or 0))
        if limit is not None:
            query += " LIMIT ? OFFSET ?"
            parameters.extend([max(0, int(limit)), offset_value])
        elif offset_value:
            query += " LIMIT -1 OFFSET ?"
            parameters.append(offset_value)
        connection = self._connect(create=False)
        if connection is None:
            return []
        try:
            rows = connection.execute(query, parameters).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return []
            raise
        finally:
            connection.close()
        return [dict(row) for row in rows]

    def delete(self, job_id: str) -> None:
        if not self.path.exists():
            return
        connection = self._connect(create=False)
        if connection is None:
            return
        try:
            with connection:
                connection.execute("DELETE FROM job_records WHERE id = ?", (job_id,))
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                raise
        finally:
            connection.close()

    def max_order(self) -> int:
        connection = self._connect(create=False)
        if connection is None:
            return 0
        try:
            row = connection.execute(
                "SELECT COALESCE(MAX(created_order), 0) AS value FROM job_records"
            ).fetchone()
            return int(row["value"]) if row is not None else 0
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return 0
            raise
        finally:
            connection.close()

    def recover_incomplete(self, *, now: str | None = None) -> list[str]:
        """将上次进程遗留的非终态记录标为中断失败；终端记录保持不变。"""
        connection = self._connect(create=False)
        if connection is None:
            return []
        timestamp = now or datetime.now().isoformat(timespec="seconds")
        placeholders = ", ".join("?" for _ in TERMINAL_STATUSES)
        try:
            with connection:
                rows = connection.execute(
                    "SELECT id FROM job_records "
                    f"WHERE status IS NULL OR status NOT IN ({placeholders}) "
                    "ORDER BY created_order DESC, id DESC",
                    sorted(TERMINAL_STATUSES),
                ).fetchall()
                for row in rows:
                    connection.execute(
                        "UPDATE job_records SET status = 'failed', message = ?, "
                        "error = ?, finished_at = ?, recovered = 1 WHERE id = ?",
                        (
                            INTERRUPTED_MESSAGE,
                            INTERRUPTED_MESSAGE,
                            timestamp,
                            row["id"],
                        ),
                    )
            return [row["id"] for row in rows]
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return []
            raise
        finally:
            connection.close()
