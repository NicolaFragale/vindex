"""SQLite database manager for profiles, snapshots, and execution history."""

from __future__ import annotations
import contextlib
import json
import os
import sqlite3
import threading
from pathlib import Path
from typing import Generator, List, Optional
from core.config import get_db_path, create_default_profile
from core.models import Profile, Snapshot, SnapshotStatus, EngineType


class Database:
    """Manages SQLite storage for Vindex metadata."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path or get_db_path()
        self._lock = threading.Lock()
        self._init_db()

    @contextlib.contextmanager
    def _connection(self) -> Generator[sqlite3.Connection, None, None]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        # Enable WAL mode for high concurrency
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connection() as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS profiles (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                engine TEXT NOT NULL,
                source_paths TEXT NOT NULL,
                exclude_patterns TEXT NOT NULL,
                destination_path TEXT NOT NULL,
                include_hidden INTEGER NOT NULL DEFAULT 1,
                options TEXT NOT NULL DEFAULT '{}'
            );

            CREATE TABLE IF NOT EXISTS snapshots (
                id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                engine TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                status TEXT NOT NULL,
                total_files INTEGER NOT NULL DEFAULT 0,
                total_bytes INTEGER NOT NULL DEFAULT 0,
                duration_seconds INTEGER NOT NULL DEFAULT 0,
                snapshot_ref TEXT NOT NULL DEFAULT '',
                error_message TEXT
            );

            CREATE TABLE IF NOT EXISTS logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_id TEXT,
                timestamp TEXT NOT NULL,
                level TEXT NOT NULL,
                message TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_snapshots_profile ON snapshots(profile_id);
            CREATE INDEX IF NOT EXISTS idx_snapshots_timestamp ON snapshots(timestamp DESC);
            """)

            # Seed default profile if empty
            cursor = conn.execute("SELECT COUNT(*) FROM profiles")
            if cursor.fetchone()[0] == 0:
                default_prof = create_default_profile()
                self._insert_profile(conn, default_prof)

    def _insert_profile(self, conn: sqlite3.Connection, profile: Profile) -> None:
        cursor = conn.execute(
            """
            UPDATE profiles SET
                name = ?, engine = ?, source_paths = ?, exclude_patterns = ?,
                destination_path = ?, include_hidden = ?, options = ?
            WHERE id = ?
            """,
            (
                profile.name,
                profile.engine.value,
                json.dumps(profile.source_paths),
                json.dumps(profile.exclude_patterns),
                profile.destination_path,
                1 if profile.include_hidden else 0,
                json.dumps(profile.options),
                profile.id,
            ),
        )
        if cursor.rowcount == 0:
            conn.execute(
                """
                INSERT INTO profiles (
                    id, name, engine, source_paths, exclude_patterns,
                    destination_path, include_hidden, options
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    profile.id,
                    profile.name,
                    profile.engine.value,
                    json.dumps(profile.source_paths),
                    json.dumps(profile.exclude_patterns),
                    profile.destination_path,
                    1 if profile.include_hidden else 0,
                    json.dumps(profile.options),
                ),
            )

    # Public Profile Methods
    def save_profile(self, profile: Profile) -> None:
        with self._lock, self._connection() as conn:
            self._insert_profile(conn, profile)

    def get_profile(self, profile_id: str) -> Optional[Profile]:
        with self._lock, self._connection() as conn:
            cursor = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return Profile(
                id=row["id"],
                name=row["name"],
                engine=EngineType(row["engine"]),
                source_paths=json.loads(row["source_paths"]),
                exclude_patterns=json.loads(row["exclude_patterns"]),
                destination_path=row["destination_path"],
                include_hidden=bool(row["include_hidden"]),
                options=json.loads(row["options"]),
            )

    def list_profiles(self) -> List[Profile]:
        with self._lock, self._connection() as conn:
            cursor = conn.execute("SELECT * FROM profiles ORDER BY id")
            profiles = []
            for row in cursor.fetchall():
                profiles.append(
                    Profile(
                        id=row["id"],
                        name=row["name"],
                        engine=EngineType(row["engine"]),
                        source_paths=json.loads(row["source_paths"]),
                        exclude_patterns=json.loads(row["exclude_patterns"]),
                        destination_path=row["destination_path"],
                        include_hidden=bool(row["include_hidden"]),
                        options=json.loads(row["options"]),
                    )
                )
            return profiles

    def delete_profile(self, profile_id: str) -> bool:
        with self._lock, self._connection() as conn:
            cursor = conn.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
            return cursor.rowcount > 0

    # Public Snapshot Methods
    def save_snapshot(self, snapshot: Snapshot) -> None:
        with self._lock, self._connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO snapshots (
                    id, profile_id, engine, timestamp, status,
                    total_files, total_bytes, duration_seconds,
                    snapshot_ref, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot.id,
                    snapshot.profile_id,
                    snapshot.engine.value,
                    snapshot.timestamp,
                    snapshot.status.value,
                    snapshot.total_files,
                    snapshot.total_bytes,
                    snapshot.duration_seconds,
                    snapshot.snapshot_ref,
                    snapshot.error_message,
                ),
            )

    def get_snapshot(self, snapshot_id: str) -> Optional[Snapshot]:
        with self._lock, self._connection() as conn:
            cursor = conn.execute("SELECT * FROM snapshots WHERE id = ?", (snapshot_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return Snapshot(
                id=row["id"],
                profile_id=row["profile_id"],
                engine=EngineType(row["engine"]),
                timestamp=row["timestamp"],
                status=SnapshotStatus(row["status"]),
                total_files=row["total_files"],
                total_bytes=row["total_bytes"],
                duration_seconds=row["duration_seconds"],
                snapshot_ref=row["snapshot_ref"],
                error_message=row["error_message"],
            )

    def list_snapshots(
        self, profile_id: Optional[str] = None, sync_disk: bool = True
    ) -> List[Snapshot]:
        if sync_disk:
            try:
                self.sync_snapshots_from_disk()
            except Exception:
                pass

        with self._lock, self._connection() as conn:
            if profile_id:
                cursor = conn.execute(
                    "SELECT * FROM snapshots WHERE profile_id = ? ORDER BY timestamp DESC",
                    (profile_id,),
                )
            else:
                cursor = conn.execute("SELECT * FROM snapshots ORDER BY timestamp DESC")

            snapshots = []
            for row in cursor.fetchall():
                snapshots.append(
                    Snapshot(
                        id=row["id"],
                        profile_id=row["profile_id"],
                        engine=EngineType(row["engine"]),
                        timestamp=row["timestamp"],
                        status=SnapshotStatus(row["status"]),
                        total_files=row["total_files"],
                        total_bytes=row["total_bytes"],
                        duration_seconds=row["duration_seconds"],
                        snapshot_ref=row["snapshot_ref"],
                        error_message=row["error_message"],
                    )
                )
            return snapshots

    def sync_snapshots_from_disk(self) -> int:
        """Scans on-disk backup locations and imports any unindexed snapshots into SQLite."""
        dest_dirs = set()
        # Scan profiles from DB
        try:
            with self._lock, self._connection() as conn:
                cursor = conn.execute("SELECT destination_path FROM profiles")
                for row in cursor.fetchall():
                    if row["destination_path"]:
                        dest_dirs.add(Path(row["destination_path"]).expanduser().resolve())
        except Exception:
            pass

        # Also always check default ~/Backup_Vindex
        dest_dirs.add((Path.home() / "Backup_Vindex").resolve())

        imported_count = 0
        for dest in dest_dirs:
            snaps_dir = dest / "snapshots"
            if not snaps_dir.is_dir():
                continue

            for snap_path in snaps_dir.iterdir():
                if not snap_path.is_dir() or snap_path.name.startswith("."):
                    continue

                snap_id = snap_path.name
                # Check if already present in database with valid metrics
                with self._lock, self._connection() as conn:
                    cursor = conn.execute(
                        "SELECT id, total_files FROM snapshots WHERE id = ?", (snap_id,)
                    )
                    row = cursor.fetchone()
                    if row and row["total_files"] and row["total_files"] > 0:
                        continue

                # Estimate files and bytes
                file_count = 0
                byte_count = 0
                try:
                    for root, _, files in os.walk(snap_path):
                        for f in files:
                            file_count += 1
                            try:
                                byte_count += os.path.getsize(os.path.join(root, f))
                            except OSError:
                                pass
                except Exception:
                    pass

                # Derive timestamp from name (snap-YYYYMMDD-HHMMSS) or directory mtime
                from datetime import datetime, timezone
                ts_iso = None
                if snap_id.startswith("snap-") and len(snap_id) >= 20:
                    try:
                        raw_date = snap_id[5:13] # YYYYMMDD
                        raw_time = snap_id[14:20] # HHMMSS
                        dt = datetime.strptime(f"{raw_date}{raw_time}", "%Y%m%d%H%M%S")
                        ts_iso = dt.replace(tzinfo=timezone.utc).isoformat()
                    except Exception:
                        pass

                if not ts_iso:
                    mtime = snap_path.stat().st_mtime
                    ts_iso = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()

                # Infer profile id
                prof_id = "default"

                snapshot = Snapshot(
                    id=snap_id,
                    profile_id=prof_id,
                    engine=EngineType.RSYNC,
                    timestamp=ts_iso,
                    status=SnapshotStatus.SUCCESS,
                    total_files=file_count,
                    total_bytes=byte_count,
                    duration_seconds=0,
                    snapshot_ref=str(snap_path.resolve()),
                    error_message=None,
                )
                self.save_snapshot(snapshot)
                imported_count += 1

        # Check for Borg repositories in dest_dirs
        import shutil, subprocess
        if shutil.which("borg"):
            for dest in dest_dirs:
                borg_candidates = [dest / "borg_repo", dest]
                for repo_dir in borg_candidates:
                    if not repo_dir.is_dir() or not (repo_dir / "config").exists():
                        continue

                    try:
                        res = subprocess.run(
                            ["borg", "list", "--json", str(repo_dir.resolve())],
                            capture_output=True,
                            text=True,
                            check=False,
                        )
                        if res.returncode != 0:
                            continue
                        data = json.loads(res.stdout)
                        archives = data.get("archives", [])
                        for arch in archives:
                            arch_name = arch.get("name") or arch.get("archive")
                            if not arch_name:
                                continue

                            with self._lock, self._connection() as conn:
                                cur = conn.execute(
                                    "SELECT id, total_files FROM snapshots WHERE id = ?", (arch_name,)
                                )
                                r = cur.fetchone()
                                if r and r["total_files"] and r["total_files"] > 0:
                                    continue

                            file_count = 0
                            byte_count = 0
                            duration = 0
                            ts_iso = arch.get("time") or arch.get("start")
                            try:
                                info_res = subprocess.run(
                                    ["borg", "info", "--json", f"{repo_dir.resolve()}::{arch_name}"],
                                    capture_output=True,
                                    text=True,
                                    check=False,
                                )
                                if info_res.returncode == 0:
                                    info_data = json.loads(info_res.stdout)
                                    arch_info = info_data.get("archives", [{}])[0]
                                    stats = arch_info.get("stats", {})
                                    file_count = stats.get("nfiles", 0)
                                    byte_count = stats.get("original_size", 0)
                                    duration = int(arch_info.get("duration", 0))
                            except Exception:
                                pass

                            from datetime import datetime, timezone
                            snap = Snapshot(
                                id=arch_name,
                                profile_id="default",
                                engine=EngineType.BORG,
                                timestamp=ts_iso or datetime.now(timezone.utc).isoformat(),
                                status=SnapshotStatus.SUCCESS,
                                total_files=file_count,
                                total_bytes=byte_count,
                                duration_seconds=duration,
                                snapshot_ref=f"{repo_dir.resolve()}::{arch_name}",
                                error_message=None,
                            )
                            self.save_snapshot(snap)
                            imported_count += 1
                    except Exception:
                        pass

        return imported_count

    def get_latest_successful_snapshot(self, profile_id: str) -> Optional[Snapshot]:
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                SELECT * FROM snapshots
                WHERE profile_id = ? AND status = 'SUCCESS'
                ORDER BY timestamp DESC LIMIT 1
                """,
                (profile_id,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            return Snapshot(
                id=row["id"],
                profile_id=row["profile_id"],
                engine=EngineType(row["engine"]),
                timestamp=row["timestamp"],
                status=SnapshotStatus(row["status"]),
                total_files=row["total_files"],
                total_bytes=row["total_bytes"],
                duration_seconds=row["duration_seconds"],
                snapshot_ref=row["snapshot_ref"],
                error_message=row["error_message"],
            )

    # Logging Methods
    def log(self, snapshot_id: Optional[str], level: str, message: str) -> None:
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connection() as conn:
            target_snap_id = snapshot_id
            if snapshot_id:
                try:
                    cursor = conn.execute("SELECT id FROM snapshots WHERE id = ?", (snapshot_id,))
                    if not cursor.fetchone():
                        # If snapshot does not exist yet (e.g. logging start of backup before snapshot is committed)
                        # and legacy table has foreign keys enabled, fallback target_snap_id to None
                        target_snap_id = None
                        message = f"[{snapshot_id}] {message}"
                except Exception:
                    target_snap_id = None
            conn.execute(
                "INSERT INTO logs (snapshot_id, timestamp, level, message) VALUES (?, ?, ?, ?)",
                (target_snap_id, now, level, message),
            )

    def list_logs(
        self, snapshot_id: Optional[str] = None, limit: int = 200
    ) -> List[dict]:
        with self._lock, self._connection() as conn:
            if snapshot_id:
                cursor = conn.execute(
                    "SELECT * FROM logs WHERE snapshot_id = ? ORDER BY id DESC LIMIT ?",
                    (snapshot_id, limit),
                )
            else:
                cursor = conn.execute(
                    "SELECT * FROM logs ORDER BY id DESC LIMIT ?",
                    (limit,),
                )
            return [dict(row) for row in cursor.fetchall()]
