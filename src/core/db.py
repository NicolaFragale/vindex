"""Gestore del database SQLite per profili, snapshot e cronologia dei log operativi."""

from __future__ import annotations
import contextlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Generator, List, Optional, Tuple
from core.config import get_db_path, create_default_profile
from core.logger import log_event
from core.models import Profile, Snapshot, SnapshotStatus, EngineType

#: Suffissi riconosciuti su disco per gli archivi generati dal motore Tar.
TAR_ARCHIVE_SUFFIXES: Tuple[str, ...] = (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst", ".tgz", ".tbz2")


def _strip_tar_suffix(filename: str) -> Optional[str]:
    """Estrae l'identificativo dello snapshot rimuovendo l'estensione `.tar.*`.

    # Parametri
    - `filename`: Nome base del file archivio (es. `"thalos-snap-20261209-113000.tar.gz"`).

    # Valore di ritorno
    Nome dello snapshot senza estensione se `filename` termina con un suffisso Tar valido,
    altrimenti `None`.
    """
    lower = filename.lower()
    for suffix in TAR_ARCHIVE_SUFFIXES:
        if lower.endswith(suffix):
            return filename[: -len(suffix)]
    return None


def _parse_tar_log_metrics(log_path: Path) -> Tuple[int, int, int]:
    """Estrae metriche (`total_files`, `total_bytes`, `duration`) da un file `.log` di TarEngine.

    # Parametri
    - `log_path`: Percorso del file `<snapshot_id>.log` associato all'archivio Tar.

    # Valore di ritorno
    Tupla `(file_inclusi, byte_originali, durata_secondi)` letta dall'intestazione del report.
    """
    files_count = 0
    bytes_count = 0
    duration_sec = 0
    if not log_path.is_file():
        return files_count, bytes_count, duration_sec

    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as lf:
            for _ in range(30):
                line = lf.readline()
                if not line:
                    break
                if line.startswith("File Inclusi"):
                    m = re.search(r":\s*(\d+)", line)
                    if m:
                        files_count = int(m.group(1))
                elif line.startswith("Dimensione Originale"):
                    m = re.search(r"\((\d+)\s*byte\)", line)
                    if m:
                        bytes_count = int(m.group(1))
                elif line.startswith("Durata"):
                    m = re.search(r":\s*(\d+)", line)
                    if m:
                        duration_sec = int(m.group(1))
    except OSError:
        pass
    return files_count, bytes_count, duration_sec


class Database:
    """Gestisce la persistenza SQLite thread-safe per tutti i metadati di Vindex."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        """Inizializza la connessione al database SQLite e crea lo schema se assente.

        # Parametri
        - `db_path`: Percorso opzionale del file SQLite; se omesso usa `get_db_path()`.
        """
        self.db_path: Path = db_path or get_db_path()
        self._lock = threading.Lock()
        self._init_db()

    @contextlib.contextmanager
    def _connection(self) -> Generator[sqlite3.Connection, None, None]:
        """Fornisce una connessione SQLite transazionale in modalità WAL.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Generatore che cede l'istanza `sqlite3.Connection` con commit/rollback automatico.

        # Errori
        Rilancia qualsiasi eccezione `sqlite3.Error` dopo aver eseguito `rollback()`.
        """
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception as ex:
            conn.rollback()
            log_event("ERROR", "Database._connection", f"Transazione SQLite annullata per errore: {ex}")
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        """Crea tabelle, indici e profilo predefinito al primo avvio del database.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        with self._lock, self._connection() as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS profiles (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                engine TEXT NOT NULL,
                source_paths TEXT NOT NULL,
                exclude_patterns TEXT NOT NULL,
                destination_path TEXT NOT NULL,
                include_hidden INTEGER NOT NULL DEFAULT 0,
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

            cursor = conn.execute("SELECT COUNT(*) FROM profiles")
            if cursor.fetchone()[0] == 0:
                default_prof = create_default_profile()
                self._insert_profile(conn, default_prof)
                log_event("INFO", "Database._init_db", "Creato profilo predefinito 'default' in SQLite.")

    def _insert_profile(self, conn: sqlite3.Connection, profile: Profile) -> None:
        """Inserisce o aggiorna un record nella tabella `profiles` su connessione aperta.

        # Parametri
        - `conn`: Connessione SQLite attiva.
        - `profile`: Istanza `Profile` da persistere.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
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

    def save_profile(self, profile: Profile) -> None:
        """Salva o aggiorna in modo atomico un profilo di backup nel database.

        # Parametri
        - `profile`: Oggetto `Profile` da salvare.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        with self._lock, self._connection() as conn:
            self._insert_profile(conn, profile)
        log_event(
            "INFO",
            "Database.save_profile",
            f"Salvato profilo '{profile.id}' (motore={profile.engine.value}, destinazione='{profile.destination_path}').",
        )

    def get_profile(self, profile_id: str) -> Optional[Profile]:
        """Recupera un profilo dal database tramite il suo identificativo.

        # Parametri
        - `profile_id`: Identificativo univoco del profilo.

        # Valore di ritorno
        Istanza `Profile` se trovata, altrimenti `None`.
        """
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
        """Elenca tutti i profili di backup registrati in SQLite ordinati per ID.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Lista di istanze `Profile`.
        """
        with self._lock, self._connection() as conn:
            cursor = conn.execute("SELECT * FROM profiles ORDER BY id")
            profiles: List[Profile] = []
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
        """Elimina un profilo dal database tramite il suo ID.

        # Parametri
        - `profile_id`: Identificativo del profilo da cancellare.

        # Valore di ritorno
        `True` se il profilo esisteva ed è stato rimosso, `False` altrimenti.
        """
        with self._lock, self._connection() as conn:
            cursor = conn.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
            deleted = cursor.rowcount > 0
        log_event(
            "INFO" if deleted else "WARNING",
            "Database.delete_profile",
            f"Richiesta eliminazione profilo '{profile_id}' (eliminato={deleted}).",
        )
        return deleted

    def save_snapshot(self, snapshot: Snapshot) -> None:
        """Inserisce o aggiorna i metadati di uno snapshot completato o fallito.

        # Parametri
        - `snapshot`: Istanza `Snapshot` da registrare.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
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
        log_event(
            "INFO",
            "Database.save_snapshot",
            f"Registrato snapshot '{snapshot.id}' [motore={snapshot.engine.value}, stato={snapshot.status.value}].",
        )

    def get_snapshot(self, snapshot_id: str) -> Optional[Snapshot]:
        """Recupera i metadati di uno specifico snapshot tramite ID.

        # Parametri
        - `snapshot_id`: Identificativo univoco dello snapshot.

        # Valore di ritorno
        Oggetto `Snapshot` se presente, altrimenti `None`.
        """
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
        """Restituisce la cronologia degli snapshot ordinata dal più recente al meno recente.

        # Parametri
        - `profile_id`: Filtra opzionalmente per uno specifico profilo.
        - `sync_disk`: Se `True`, sincronizza preventivamente eventuali snapshot trovati su disco.

        # Valore di ritorno
        Lista di oggetti `Snapshot`.
        """
        if sync_disk:
            try:
                self.sync_snapshots_from_disk()
            except Exception as ex:
                log_event("WARNING", "Database.list_snapshots", f" Errore sincronizzazione disco: {ex}")

        with self._lock, self._connection() as conn:
            if profile_id:
                cursor = conn.execute(
                    "SELECT * FROM snapshots WHERE profile_id = ? ORDER BY timestamp DESC",
                    (profile_id,),
                )
            else:
                cursor = conn.execute("SELECT * FROM snapshots ORDER BY timestamp DESC")

            snapshots: List[Snapshot] = []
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

    def _derive_timestamp_iso(self, snap_id: str, fallback_path: Path) -> str:
        """Ricava un timestamp ISO-8601 UTC dal nome dello snapshot o, in alternativa, da `mtime`.

        Riconosce sia il formato classico `snap-YYYYMMDD-HHMMSS` sia quello con prefisso
        progetto dei backup Tar `<progetto>-snap-YYYYMMDD-HHMMSS` (es. `thalos-snap-20261215-120000`).

        # Parametri
        - `snap_id`: Identificativo dello snapshot.
        - `fallback_path`: File o cartella da cui leggere `st_mtime` in caso di nome custom.

        # Valore di ritorno
        Stringa data/ora ISO-8601 in UTC.
        """
        match = re.search(r"(?:^|-)snap-(\d{8})-(\d{6})$", snap_id)
        if match:
            try:
                dt = datetime.strptime(f"{match.group(1)}{match.group(2)}", "%Y%m%d%H%M%S")
                return dt.replace(tzinfo=timezone.utc).isoformat()
            except ValueError:
                pass
        mtime = fallback_path.stat().st_mtime
        return datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()

    def sync_snapshots_from_disk(self) -> int:
        """Scansiona le cartelle di destinazione su disco e indicizza snapshot non presenti in SQLite.

        Rileva automaticamente:
        - Directory snapshot create da `RsyncEngine` in `<dest>/snapshots/<snap_id>/`.
        - Archivi compressi creati da `TarEngine` in `<dest>/snapshots/<snap_id>.tar.*`.
        - Archivi `BorgEngine` presenti in `<dest>/borg_repo` o `<dest>`.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Numero totale di nuovi snapshot importati nel database SQLite.
        """
        dest_dirs = set()
        try:
            with self._lock, self._connection() as conn:
                cursor = conn.execute("SELECT destination_path FROM profiles")
                for row in cursor.fetchall():
                    if row["destination_path"]:
                        dest_dirs.add(Path(row["destination_path"]).expanduser().resolve())
        except Exception:
            pass

        dest_dirs.add((Path.home() / "Backup_Vindex").resolve())

        imported_count = 0
        for dest in dest_dirs:
            snaps_dir = dest / "snapshots"
            if not snaps_dir.is_dir():
                continue

            for snap_path in snaps_dir.iterdir():
                if snap_path.name.startswith("."):
                    continue

                # Caso 1: Directory snapshot rsync
                if snap_path.is_dir():
                    snap_id = snap_path.name
                    with self._lock, self._connection() as conn:
                        cursor = conn.execute(
                            "SELECT id, total_files FROM snapshots WHERE id = ?", (snap_id,)
                        )
                        row = cursor.fetchone()
                        if row and row["total_files"] and row["total_files"] > 0:
                            continue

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

                    ts_iso = self._derive_timestamp_iso(snap_id, snap_path)
                    snapshot = Snapshot(
                        id=snap_id,
                        profile_id="default",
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

                # Caso 2: Archivio Tar compresso (.tar.gz, .tar.bz2, .tar.xz, .tar.zst)
                elif snap_path.is_file():
                    tar_snap_id = _strip_tar_suffix(snap_path.name)
                    if not tar_snap_id:
                        continue

                    with self._lock, self._connection() as conn:
                        cursor = conn.execute(
                            "SELECT id FROM snapshots WHERE id = ?", (tar_snap_id,)
                        )
                        if cursor.fetchone():
                            continue

                    companion_log = snaps_dir / f"{tar_snap_id}.log"
                    f_cnt, b_cnt, dur = _parse_tar_log_metrics(companion_log)
                    if b_cnt == 0:
                        try:
                            b_cnt = snap_path.stat().st_size
                        except OSError:
                            b_cnt = 0

                    ts_iso = self._derive_timestamp_iso(tar_snap_id, snap_path)
                    tar_snap = Snapshot(
                        id=tar_snap_id,
                        profile_id="default",
                        engine=EngineType.TAR,
                        timestamp=ts_iso,
                        status=SnapshotStatus.SUCCESS,
                        total_files=f_cnt,
                        total_bytes=b_cnt,
                        duration_seconds=dur,
                        snapshot_ref=str(snap_path.resolve()),
                        error_message=None,
                    )
                    self.save_snapshot(tar_snap)
                    imported_count += 1

        # Caso 3: Repository BorgBackup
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
        """Restituisce l'ultimo snapshot completato con successo per il profilo indicato.

        # Parametri
        - `profile_id`: Identificativo del profilo.

        # Valore di ritorno
        Istanza `Snapshot` più recente con stato `SUCCESS`, oppure `None`.
        """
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

    def log(self, snapshot_id: Optional[str], level: str, message: str) -> None:
        """Registra un evento operativo nella tabella `logs` di SQLite.

        # Parametri
        - `snapshot_id`: ID opzionale dello snapshot correlato.
        - `level`: Livello di severità (`"INFO"`, `"WARNING"`, `"ERROR"`).
        - `message`: Testo del messaggio di log.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connection() as conn:
            target_snap_id = snapshot_id
            if snapshot_id:
                try:
                    cursor = conn.execute("SELECT id FROM snapshots WHERE id = ?", (snapshot_id,))
                    if not cursor.fetchone():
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
    ) -> List[Dict[str, object]]:
        """Recupera gli ultimi eventi di log memorizzati nel database SQLite.

        # Parametri
        - `snapshot_id`: Filtra opzionalmente per uno specifico snapshot.
        - `limit`: Numero massimo di record da restituire (predefinito `200`).

        # Valore di ritorno
        Lista di dizionari rappresentanti le righe della tabella `logs`.
        """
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
