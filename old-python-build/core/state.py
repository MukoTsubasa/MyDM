"""SQLite-backed persistent job/segment state (WAL mode).

Implements the data model from blueprint section 4.3.  All access is guarded
by a single lock so the engine's worker threads and the UI can share one
connection safely.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 5000;
PRAGMA temp_store = MEMORY;
PRAGMA cache_size = -65536;
PRAGMA mmap_size = 268435456;
PRAGMA wal_autocheckpoint = 1000;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS downloads (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    effective_url TEXT,
    source_url TEXT,
    filename TEXT NOT NULL,
    dest_dir TEXT NOT NULL,
    temp_path TEXT NOT NULL,
    chunk_dir TEXT DEFAULT '',
    final_path TEXT DEFAULT '',
    description TEXT DEFAULT '',
    category TEXT DEFAULT 'General',
    queue_name TEXT DEFAULT 'Default',
    queue_id INTEGER,
    queue_position INTEGER,
    scheduled_start REAL,
    scheduled_end REAL,
    last_attempt_at REAL,
    status TEXT NOT NULL,
    total_size INTEGER,
    supports_ranges INTEGER DEFAULT 0,
    etag TEXT,
    last_modified TEXT,
    headers_json TEXT,
    max_connections INTEGER DEFAULT 8,
    bytes_downloaded INTEGER DEFAULT 0,
    error_message TEXT,
    error_code TEXT,
    capture_id TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS queues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'download',
    position INTEGER NOT NULL DEFAULT 0,
    max_active INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    running INTEGER NOT NULL DEFAULT 0,
    manual_stopped INTEGER NOT NULL DEFAULT 0,
    schedule_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    download_id TEXT NOT NULL REFERENCES downloads(id) ON DELETE CASCADE,
    start_byte INTEGER NOT NULL,
    end_byte INTEGER NOT NULL,
    current_byte INTEGER NOT NULL,
    segment_index INTEGER,
    status TEXT NOT NULL,
    worker_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_segments_download ON segments(download_id, status);
CREATE INDEX IF NOT EXISTS idx_downloads_queue_status ON downloads(queue_name, status);

CREATE TABLE IF NOT EXISTS grabber_projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    settings_json TEXT NOT NULL DEFAULT '{}',
    files_json TEXT NOT NULL DEFAULT '[]',
    visited_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'idle',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
"""

JOB_COLUMNS = {
    "url", "effective_url", "source_url", "filename", "dest_dir", "temp_path", "chunk_dir",
    "final_path", "description", "category",
    "queue_name", "queue_id", "queue_position", "scheduled_start", "scheduled_end",
    "last_attempt_at", "status",
    "total_size", "supports_ranges", "etag",
    "last_modified", "headers_json", "max_connections", "bytes_downloaded",
    "error_message", "error_code", "capture_id", "created_at", "updated_at",
    "last_checked", "next_check", "retry_count", "next_retry_at",
}


class StateStore:
    """Small thread-safe wrapper around SQLite for download state."""

    def __init__(self, path: str):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(path, check_same_thread=False, timeout=15)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            # Additive migration for databases created by earlier versions.
            for column in ("error_code", "source_url"):
                try:
                    self._conn.execute(f"ALTER TABLE downloads ADD COLUMN {column} TEXT")
                    self._conn.commit()
                except sqlite3.OperationalError:
                    pass
            for table, column, definition in (
                ("downloads", "capture_id", "TEXT"),
                ("downloads", "final_path", "TEXT DEFAULT ''"),
                ("downloads", "description", "TEXT DEFAULT ''"),
                ("downloads", "chunk_dir", "TEXT DEFAULT ''"),
                ("downloads", "scheduled_start", "REAL"),
                ("downloads", "scheduled_end", "REAL"),
                ("downloads", "queue_id", "INTEGER"),
                ("downloads", "queue_position", "INTEGER"),
                ("downloads", "last_attempt_at", "REAL"),
                ("queues", "manual_stopped", "INTEGER NOT NULL DEFAULT 0"),
                ("downloads", "last_checked", "REAL"),
                ("downloads", "next_check", "REAL"),
                ("downloads", "retry_count", "INTEGER DEFAULT 0"),
                ("downloads", "next_retry_at", "REAL"),
                ("segments", "segment_index", "INTEGER"),
            ):
                try:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                except sqlite3.OperationalError:
                    pass
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_downloads_queue_position "
                "ON downloads(queue_id, queue_position)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_downloads_capture "
                "ON downloads(capture_id)"
            )
            self._migrate_queues()
            # Old rows were inserted in segment-list order, not byte order.
            previous = None
            index = 0
            for row in self._conn.execute(
                "SELECT id, download_id FROM segments WHERE segment_index IS NULL ORDER BY download_id, id"
            ).fetchall():
                if row["download_id"] != previous:
                    previous, index = row["download_id"], 0
                self._conn.execute(
                    "UPDATE segments SET segment_index = ? WHERE id = ?", (index, row["id"])
                )
                index += 1
            self._conn.commit()

    def _migrate_queues(self) -> None:
        """Create queue rows for legacy names and link existing downloads.

        This is deliberately idempotent: every launch may run it, but it only
        inserts missing names and fills missing queue IDs.  Download rows are
        never renamed or deleted.
        """
        now = time.time()
        # A fresh database gets a *stopped* Main queue.  INSERT OR IGNORE means
        # an existing queue row keeps its persisted running state on upgrade.
        self._conn.execute(
            "INSERT OR IGNORE INTO queues "
            "(name,kind,position,max_active,enabled,running,schedule_json,created_at,updated_at) "
            "VALUES ('Default','download',0,3,1,0,'{}',?,?)", (now, now))
        legacy = [row[0] for row in self._conn.execute(
            "SELECT DISTINCT queue_name FROM downloads "
            "WHERE queue_name IS NOT NULL AND TRIM(queue_name) <> '' "
            "AND queue_name <> 'Default' ORDER BY queue_name").fetchall()]
        for name in legacy:
            # Legacy rows carried no running flag.  A queue with in-flight work
            # starts running so those bytes are not stranded; otherwise it
            # starts stopped, like a newly created queue.
            active = self._conn.execute(
                "SELECT 1 FROM downloads d WHERE d.queue_name = ? "
                "AND d.status IN ('queued','downloading','probing') LIMIT 1",
                (name,)).fetchone() is not None
            self._conn.execute(
                "INSERT OR IGNORE INTO queues "
                "(name,kind,position,max_active,enabled,running,schedule_json,created_at,updated_at) "
                "SELECT ?, 'download', COALESCE(MAX(position),0)+1, 1, 1, ?, '{}', ?, ? "
                "FROM queues", (name, int(active), now, now))
        self._conn.execute(
            "UPDATE downloads SET queue_id = ("
            "  SELECT q.id FROM queues q WHERE q.name = downloads.queue_name"
            ") WHERE queue_id IS NULL")
        # Preserve the historical list order for jobs that never had a
        # queue position.  The subquery is deterministic for equal timestamps.
        self._conn.execute(
            "UPDATE downloads SET queue_position = ("
            "  SELECT COUNT(*) FROM downloads d2 "
            "  WHERE d2.queue_id = downloads.queue_id AND ("
            "    d2.created_at < downloads.created_at OR "
            "    (d2.created_at = downloads.created_at AND d2.id <= downloads.id)"
            "  )"
            ") WHERE queue_position IS NULL AND queue_id IS NOT NULL")
        # Completed downloads never belong to a queue.  Removing only the
        # membership keeps the row, its metadata, output and chunks intact.
        self._conn.execute(
            "UPDATE downloads SET queue_name = '', queue_id = NULL, "
            "queue_position = NULL WHERE status = 'completed' AND "
            "(queue_name <> '' OR queue_id IS NOT NULL OR queue_position IS NOT NULL) "
            "AND COALESCE(queue_id, -1) NOT IN "
            "(SELECT id FROM queues WHERE kind = 'sync')")
        self._conn.commit()

    # ------------------------------------------------------------------ #
    # grabber projects
    # ------------------------------------------------------------------ #
    def list_grabber_projects(self) -> list[dict]:
        if self._closed:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM grabber_projects ORDER BY updated_at DESC, id").fetchall()
            return [self._grabber_project(row) for row in rows]

    def get_grabber_project(self, name: str) -> dict | None:
        if self._closed:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM grabber_projects WHERE name = ?", (str(name),)).fetchone()
            return self._grabber_project(row) if row else None

    @staticmethod
    def _grabber_project(row) -> dict:
        data = dict(row)
        for key in ("settings", "files", "visited"):
            raw = data.pop(f"{key}_json", "{}" if key == "settings" else "[]")
            try:
                data[key] = json.loads(raw or ("{}" if key == "settings" else "[]"))
            except (TypeError, ValueError):
                data[key] = {} if key == "settings" else []
        return data

    def save_grabber_project(self, name: str, settings: dict, files: list,
                             visited: list, status: str = "idle") -> dict | None:
        name = str(name or "").strip()
        if not name or self._closed:
            return None
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO grabber_projects "
                "(name,settings_json,files_json,visited_json,status,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
                "settings_json=excluded.settings_json, files_json=excluded.files_json, "
                "visited_json=excluded.visited_json, status=excluded.status, "
                "updated_at=excluded.updated_at",
                (name, json.dumps(settings or {}), json.dumps(files or []),
                 json.dumps(visited or []), str(status or "idle"), now, now))
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM grabber_projects WHERE name = ?", (name,)).fetchone()
            return self._grabber_project(row) if row else None

    def delete_grabber_project(self, name: str) -> bool:
        if self._closed:
            return False
        with self._lock:
            changed = self._conn.execute(
                "DELETE FROM grabber_projects WHERE name = ?", (str(name),)).rowcount
            self._conn.commit()
            return changed > 0

    # ------------------------------------------------------------------ #
    # queues
    # ------------------------------------------------------------------ #
    def legacy_queues_imported(self) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM app_meta WHERE key = 'legacy_queues_imported'"
            ).fetchone() is not None

    def mark_legacy_queues_imported(self) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO app_meta(key,value) "
                "VALUES ('legacy_queues_imported','1')"
            )
            self._conn.commit()

    @staticmethod
    def _queue_dict(row) -> dict:
        data = dict(row)
        try:
            data["schedule"] = json.loads(data.pop("schedule_json") or "{}")
        except (TypeError, ValueError):
            data["schedule"] = {}
            data.pop("schedule_json", None)
        data["enabled"] = bool(data.get("enabled", 1))
        data["running"] = bool(data.get("running", 1))
        data["manual_stopped"] = bool(data.get("manual_stopped", 0))
        return data

    def list_queues(self) -> list[dict]:
        if self._closed:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM queues ORDER BY position, id").fetchall()
            return [self._queue_dict(row) for row in rows]

    def get_queue(self, name_or_id: str | int) -> dict | None:
        if self._closed:
            return None
        with self._lock:
            if isinstance(name_or_id, int):
                row = self._conn.execute(
                    "SELECT * FROM queues WHERE id = ?", (int(name_or_id),)).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM queues WHERE name = ?", (str(name_or_id),)).fetchone()
            return self._queue_dict(row) if row else None

    def create_queue(self, name: str, max_active: int = 1, *, kind: str = "download",
                     schedule: dict | None = None, running: bool = False) -> dict | None:
        name = str(name or "").strip()
        if not name or self._closed:
            return None
        now = time.time()
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM queues WHERE name = ?", (name,)).fetchone()
            if existing:
                return self._queue_dict(existing)
            position = self._conn.execute(
                "SELECT COALESCE(MAX(position),-1)+1 FROM queues").fetchone()[0]
            self._conn.execute(
                "INSERT INTO queues "
                "(name,kind,position,max_active,enabled,running,schedule_json,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (name, kind, position, max(1, min(16, int(max_active))), 1,
                 int(bool(running)), json.dumps(schedule or {}), now, now))
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM queues WHERE name = ?", (name,)).fetchone()
            return self._queue_dict(row) if row else None

    def update_queue(self, name_or_id: str | int, **fields) -> bool:
        allowed = {"name", "kind", "position", "max_active", "enabled",
                   "running", "manual_stopped", "schedule_json", "schedule"}
        updates = {key: value for key, value in fields.items() if key in allowed}
        if "schedule" in updates:
            updates["schedule_json"] = json.dumps(updates.pop("schedule") or {})
        if "name" in updates:
            updates["name"] = str(updates["name"]).strip()
            if not updates["name"]:
                return False
        if not updates or self._closed:
            return False
        updates["updated_at"] = time.time()
        where, param = ("id", int(name_or_id)) if (
            isinstance(name_or_id, int)) else (
            "name", str(name_or_id))
        assignments = ",".join(f"{key} = ?" for key in updates)
        with self._lock:
            row = self._conn.execute(
                f"SELECT id FROM queues WHERE {where} = ?", (param,)).fetchone()
            if not row:
                return False
            queue_id = row["id"]
            if "name" in updates and self._conn.execute(
                    "SELECT name FROM queues WHERE id = ?",
                    (queue_id,)).fetchone()["name"] == "Default":
                return False
            try:
                self._conn.execute(
                    f"UPDATE queues SET {assignments} WHERE id = ?",
                    [*updates.values(), queue_id])
                if "name" in updates:
                    self._conn.execute(
                        "UPDATE downloads SET queue_name = ? WHERE queue_id = ?",
                        (updates["name"], queue_id))
                self._conn.commit()
                return True
            except sqlite3.IntegrityError:
                self._conn.rollback()
                return False

    def delete_queue(self, name_or_id: str | int, *,
                     move_to: str | None = "Default") -> bool:
        """Remove a queue but never its downloads or partial files.

        ``move_to=None`` leaves members unassigned.  A named destination must
        exist; falling back to Main keeps a typo from silently unassigning
        jobs.  Completed rows and their files are never touched.
        """
        if self._closed:
            return False
        queue = self.get_queue(name_or_id)
        if not queue or queue["name"] == "Default":
            return False
        target = self.get_queue(move_to) if move_to else None
        with self._lock:
            if move_to is not None and target is None:
                target = self.get_queue("Default")
            if target:
                self._conn.execute(
                    "UPDATE downloads SET queue_name = ?, queue_id = ?, "
                    "queue_position = COALESCE(queue_position, 0) WHERE queue_id = ?",
                    (target["name"], target["id"], queue["id"]))
            else:
                self._conn.execute(
                    "UPDATE downloads SET queue_name = '', queue_id = NULL, "
                    "queue_position = NULL WHERE queue_id = ?", (queue["id"],))
            self._conn.execute("DELETE FROM queues WHERE id = ?", (queue["id"],))
            self._conn.commit()
        return True

    def assign_jobs(self, job_ids: list[str], queue_name: str) -> bool:
        if self._closed or not job_ids:
            return False
        queue = self.get_queue(queue_name)
        if not queue:
            return False
        ids = list(dict.fromkeys(str(job_id) for job_id in job_ids))
        with self._lock:
            marks = ",".join("?" for _ in ids)
            rows = self._conn.execute(
                f"SELECT id FROM downloads WHERE id IN ({marks}) "
                "AND status <> 'completed'", ids).fetchall()
            eligible = {row["id"] for row in rows}
            ordered = [job_id for job_id in ids if job_id in eligible]
            if not ordered:
                return False
            position = self._conn.execute(
                "SELECT COALESCE(MAX(queue_position),-1)+1 FROM downloads "
                "WHERE queue_id = ?", (queue["id"],)).fetchone()[0]
            for offset, job_id in enumerate(ordered):
                self._conn.execute(
                    "UPDATE downloads SET queue_name = ?, queue_id = ?, queue_position = ?, "
                    "updated_at = ? WHERE id = ?",
                    (queue["name"], queue["id"], position + offset, time.time(), job_id))
            self._conn.commit()
        return True

    def remove_jobs_from_queue(self, job_ids: list[str]) -> bool:
        if self._closed or not job_ids:
            return False
        with self._lock:
            for job_id in job_ids:
                self._conn.execute(
                    "UPDATE downloads SET queue_name = '', queue_id = NULL, "
                    "queue_position = NULL, updated_at = ? WHERE id = ?",
                    (time.time(), job_id))
            self._conn.commit()
        return True

    def _reindex(self, queue_id: int, ordered_ids: list[str]) -> None:
        """Assign contiguous positions; callers hold ``self._lock``."""
        for position, job_id in enumerate(ordered_ids):
            self._conn.execute(
                "UPDATE downloads SET queue_position = ?, updated_at = ? "
                "WHERE id = ? AND queue_id = ?",
                (position, time.time(), job_id, queue_id))
        self._conn.commit()

    @staticmethod
    def _queue_members(conn, queue_id: int) -> list[sqlite3.Row]:
        """Canonical order: active first, pending/paused next, errors last."""
        return conn.execute(
            "SELECT id, status FROM downloads WHERE queue_id = ? "
            "ORDER BY (status = 'error') ASC, "
            "COALESCE(queue_position, 999999999), created_at, id",
            (queue_id,)).fetchall()

    def reorder_jobs(self, queue_name: str, job_ids: list[str]) -> bool:
        """Validate and persist a whole reorderable-section order.

        ``job_ids`` must list every non-active, non-completed member of this
        queue exactly once.  Active files keep their place at the top and error
        files must remain at the bottom; a cross-section move is rejected so
        the UI can never show a false order.
        """
        if self._closed:
            return False
        queue = self.get_queue(queue_name)
        if not queue:
            return False
        requested = [str(job_id) for job_id in job_ids]
        if len(requested) != len(set(requested)):
            return False
        with self._lock:
            members = self._queue_members(self._conn, queue["id"])
            statuses = {row["id"]: row["status"] for row in members}
            active = [row["id"] for row in members
                      if row["status"] in ("downloading", "probing")]
            movable = {job_id for job_id, status in statuses.items()
                       if status not in ("downloading", "probing", "completed")}
            if set(requested) != movable or len(requested) != len(movable):
                return False
            seen_error = False
            for job_id in requested:
                if statuses[job_id] == "error":
                    seen_error = True
                elif seen_error:
                    return False
            self._reindex(queue["id"], active + requested)
        return True

    def finish_queued_job(self, job_id: str, expected_queue_id: int | None = None) -> bool:
        """Detach a completed job from its queue without touching its output.

        Scoping by ``expected_queue_id`` prevents a late worker completion from
        detaching a job the user has since reassigned.
        """
        if self._closed:
            return False
        with self._lock:
            statement = (
                "UPDATE downloads SET status = 'completed', queue_id = NULL, "
                "queue_name = '', queue_position = NULL, updated_at = ? WHERE id = ?"
            )
            params: list = [time.time(), str(job_id)]
            if expected_queue_id is not None:
                statement += " AND queue_id = ?"
                params.append(expected_queue_id)
            changed = self._conn.execute(statement, params).rowcount
            self._conn.commit()
            return changed > 0

    def finish_synced_job(self, job_id: str, expected_queue_id: int | None,
                          next_check: float) -> bool:
        """Complete a sync member while keeping it in its queue for rechecks."""
        if self._closed:
            return False
        with self._lock:
            statement = (
                "UPDATE downloads SET status = 'completed', last_checked = ?, "
                "next_check = ?, updated_at = ? WHERE id = ?"
            )
            params: list = [time.time(), float(next_check), time.time(), str(job_id)]
            if expected_queue_id is not None:
                statement += " AND queue_id = ?"
                params.append(expected_queue_id)
            changed = self._conn.execute(statement, params).rowcount
            self._conn.commit()
            return changed > 0

    def update_sync_check(self, job_id: str, next_check: float,
                          etag: str = "", last_modified: str = "") -> bool:
        if self._closed:
            return False
        with self._lock:
            changed = self._conn.execute(
                "UPDATE downloads SET last_checked = ?, next_check = ?, "
                "etag = COALESCE(NULLIF(?, ''), etag), "
                "last_modified = COALESCE(NULLIF(?, ''), last_modified), "
                "updated_at = ? WHERE id = ?",
                (time.time(), float(next_check), etag, last_modified,
                 time.time(), str(job_id))).rowcount
            self._conn.commit()
            return changed > 0

    def list_sync_due(self, now: float) -> list[dict]:
        if self._closed:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT d.* FROM downloads d JOIN queues q ON q.id = d.queue_id "
                "WHERE q.kind = 'sync' AND d.status = 'completed' "
                "AND (d.next_check IS NULL OR d.next_check <= ?) "
                "ORDER BY d.next_check, d.id", (float(now),)).fetchall()
            return [dict(row) for row in rows]

    def record_job_retry(self, job_id: str, count: int, next_retry_at: float) -> bool:
        if self._closed:
            return False
        with self._lock:
            changed = self._conn.execute(
                "UPDATE downloads SET retry_count = ?, scheduled_start = ?, "
                "status = 'queued', updated_at = ? WHERE id = ?",
                (int(count), float(next_retry_at), time.time(), str(job_id))).rowcount
            self._conn.commit()
            return changed > 0

    def delete_segments(self, job_id: str) -> None:
        if self._closed:
            return
        with self._lock:
            self._conn.execute("DELETE FROM segments WHERE download_id = ?", (str(job_id),))
            self._conn.commit()

    def sink_failed_job(self, job_id: str,
                        expected_queue_id: int | None = None) -> bool:
        """Move an errored member to the bottom of its queue and compact."""
        if self._closed:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT queue_id FROM downloads WHERE id = ?", (str(job_id),)).fetchone()
            if not row or row["queue_id"] is None:
                return False
            queue_id = row["queue_id"]
            if expected_queue_id is not None and queue_id != expected_queue_id:
                return False
            members = self._queue_members(self._conn, queue_id)
            pending = [item["id"] for item in members
                       if item["id"] != job_id and item["status"] != "error"]
            errors = [item["id"] for item in members
                      if item["id"] != job_id and item["status"] == "error"]
            self._reindex(queue_id, pending + errors + [str(job_id)])
        return True

    def move_to_pending_bottom(self, job_id: str,
                               expected_queue_id: int | None = None) -> bool:
        """Place a retried job after pending members but above error rows."""
        if self._closed:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT queue_id FROM downloads WHERE id = ?", (str(job_id),)).fetchone()
            if not row or row["queue_id"] is None:
                return False
            queue_id = row["queue_id"]
            if expected_queue_id is not None and queue_id != expected_queue_id:
                return False
            members = self._queue_members(self._conn, queue_id)
            pending = [item["id"] for item in members
                       if item["id"] != job_id and item["status"] != "error"]
            errors = [item["id"] for item in members
                      if item["id"] != job_id and item["status"] == "error"]
            self._reindex(queue_id, pending + [str(job_id)] + errors)
        return True

    def detach_completed_jobs(self) -> int:
        """Idempotently remove stale queue membership from completed rows."""
        if self._closed:
            return 0
        with self._lock:
            changed = self._conn.execute(
                "UPDATE downloads SET queue_name = '', queue_id = NULL, "
                "queue_position = NULL WHERE status = 'completed' AND "
                "(queue_name <> '' OR queue_id IS NOT NULL OR "
                "queue_position IS NOT NULL) AND COALESCE(queue_id, -1) NOT IN "
                "(SELECT id FROM queues WHERE kind = 'sync')").rowcount
            self._conn.commit()
            return changed

    def list_queue_jobs(self, queue_name: str) -> list[dict]:
        if self._closed:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM downloads WHERE queue_name = ? "
                "ORDER BY (status = 'error') ASC, "
                "COALESCE(queue_position, 999999999), created_at, id",
                (str(queue_name),)).fetchall()
            return [dict(row) for row in rows]

    # ------------------------------------------------------------------ #
    def create_job(self, job: dict) -> None:
        if self._closed:
            return
        values = dict(job)
        values.setdefault("created_at", time.time())
        values.setdefault("updated_at", values["created_at"])
        cols = ["id"] + [c for c in JOB_COLUMNS if c in values]
        placeholders = ",".join("?" for _ in cols)
        with self._lock:
            self._conn.execute(
                f"INSERT OR REPLACE INTO downloads ({','.join(cols)}) VALUES ({placeholders})",
                [values[c] for c in cols],
            )
            self._conn.commit()

    def get_job(self, job_id: str) -> dict | None:
        if self._closed:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM downloads WHERE id = ?", (job_id,)
            ).fetchone()
            return dict(row) if row else None

    def find_job_by_capture_id(self, capture_id: str) -> dict | None:
        """Return the job created for an idempotent capture, if any."""
        if self._closed or not capture_id:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM downloads WHERE capture_id = ? ORDER BY created_at DESC "
                "LIMIT 1", (str(capture_id),)).fetchone()
            return dict(row) if row else None

    def update_job(self, job_id: str, **fields) -> None:
        if self._closed:
            return
        updates = {k: v for k, v in fields.items() if k in JOB_COLUMNS}
        if not updates:
            return
        updates["updated_at"] = time.time()
        assignments = ",".join(f"{k} = ?" for k in updates)
        with self._lock:
            self._conn.execute(
                f"UPDATE downloads SET {assignments} WHERE id = ?",
                [*updates.values(), job_id],
            )
            self._conn.commit()

    def list_jobs(self, status: str | None = None, queue: str | None = None) -> list[dict]:
        if self._closed:
            return []
        query = "SELECT * FROM downloads"
        clauses, params = [], []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if queue:
            clauses.append("queue_name = ?")
            params.append(queue)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at"
        with self._lock:
            return [dict(r) for r in self._conn.execute(query, params).fetchall()]

    def delete_job(self, job_id: str) -> None:
        if self._closed:
            return
        with self._lock:
            self._conn.execute("DELETE FROM downloads WHERE id = ?", (job_id,))
            self._conn.commit()

    def mark_interrupted(self) -> None:
        """On startup, mark jobs that were mid-flight as paused for recovery."""
        if self._closed:
            return
        with self._lock:
            self._conn.execute(
                "UPDATE downloads SET status = 'paused' "
                "WHERE status IN ('downloading','probing')"
            )
            self._conn.execute(
                "UPDATE segments SET status = 'pending' WHERE status = 'active'"
            )
            self._conn.commit()

    # segments -------------------------------------------------------- #
    def replace_segments(self, job_id: str, segments: list[dict]) -> None:
        if self._closed:
            return
        with self._lock:
            self._conn.execute("DELETE FROM segments WHERE download_id = ?", (job_id,))
            self._conn.executemany(
                "INSERT INTO segments "
                "(download_id,start_byte,end_byte,current_byte,segment_index,status,worker_id) "
                "VALUES (?,?,?,?,?,?,?)",
                [
                    (job_id, s["start"], s["end"], s.get("current", s["start"]),
                     s.get("index", i), s.get("status", "pending"), s.get("worker_id"))
                    for i, s in enumerate(segments)
                ],
            )
            self._conn.commit()

    def upsert_segment(self, job_id: str, segment: dict) -> None:
        if self._closed:
            return
        with self._lock:
            existing = self._conn.execute(
                "SELECT id FROM segments WHERE download_id = ? AND start_byte = ? "
                "AND end_byte = ? ORDER BY id LIMIT 1",
                (job_id, segment["start"], segment["end"]),
            ).fetchone()
            if existing:
                self._conn.execute(
                    "UPDATE segments SET current_byte = ?, status = ?, worker_id = ? "
                    "WHERE id = ?",
                    (segment.get("current", segment["start"]),
                     segment.get("status", "pending"), segment.get("worker_id"),
                     existing["id"]),
                )
            else:
                self._conn.execute(
                    "INSERT INTO segments "
                    "(download_id,start_byte,end_byte,current_byte,status,worker_id) "
                    "VALUES (?,?,?,?,?,?)",
                    (job_id, segment["start"], segment["end"],
                     segment.get("current", segment["start"]),
                     segment.get("status", "pending"), segment.get("worker_id")),
                )
            self._conn.commit()

    def split_segment(self, job_id: str, old_start: int, new_end: int,
                      remainder_start: int, remainder_end: int) -> None:
        """Shrink a segment's end and insert the split-off remainder."""
        if self._closed:
            return
        with self._lock:
            self._conn.execute(
                "UPDATE segments SET end_byte = ? "
                "WHERE download_id = ? AND start_byte = ?",
                (new_end, job_id, old_start),
            )
            self._conn.execute(
                "INSERT INTO segments "
                "(download_id,start_byte,end_byte,current_byte,status) "
                "VALUES (?,?,?,?,'pending')",
                (job_id, remainder_start, remainder_end, remainder_start),
            )
            self._conn.commit()

    def list_segments(self, job_id: str) -> list[dict]:
        if self._closed:
            return []
        with self._lock:
            return [dict(r) for r in self._conn.execute(
                "SELECT * FROM segments WHERE download_id = ? ORDER BY segment_index, id",
                (job_id,),
            ).fetchall()]

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._conn.close()


def encode_headers(headers: dict) -> str:
    return json.dumps(headers or {})


def decode_headers(raw: str | None) -> dict:
    try:
        return json.loads(raw or "{}")
    except Exception:
        return {}
