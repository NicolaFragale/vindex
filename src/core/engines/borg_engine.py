"""Motore di backup BorgBackup con deduplicazione a blocchi (Content-Defined Chunking).

Supporta compressione configurabile (`--compression auto,lz4`, `none`, `zstd`, `auto,zstd`),
analisi preventiva del filesystem di destinazione (avviso assenza journaling su `exfat`/`vfat`),
drenaggio concorrente di `stdout`/`stderr` e progresso live tramite `--progress --log-json`.
"""

from __future__ import annotations
import json
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from core.engines.base import AbstractBackupEngine
from core.filesystem import analyze_destination
from core.logger import log_event
from core.models import (
    BackupProgress,
    BorgCompression,
    EngineType,
    Profile,
    Snapshot,
    SnapshotStatus,
)


def _format_speed(bytes_per_sec: float) -> str:
    """Formatta una velocità in byte/secondo in una stringa leggibile (es. `'45.2 MB/s'`).

    # Parametri
    - `bytes_per_sec`: Velocità stimata in byte al secondo.

    # Valore di ritorno
    Stringa formattata con unità di misura (`B/s`, `kB/s`, `MB/s`, `GB/s`).
    """
    if bytes_per_sec <= 0:
        return ""
    units = ["B/s", "kB/s", "MB/s", "GB/s"]
    val = float(bytes_per_sec)
    idx = 0
    while val >= 1024.0 and idx < len(units) - 1:
        val /= 1024.0
        idx += 1
    return f"{val:.1f} {units[idx]}"


class BorgEngine(AbstractBackupEngine):
    """Esegue backup deduplicati e compressi tramite `borg` (Content-Addressable Storage)."""

    #: Valori di compressione ammessi per il flag `--compression` di `borg create`.
    ALLOWED_COMPRESSIONS = {
        BorgCompression.AUTO_LZ4.value,
        BorgCompression.NONE.value,
        BorgCompression.ZSTD.value,
        BorgCompression.AUTO_ZSTD.value,
        "lz4",
        "zlib",
    }

    @classmethod
    def is_available(cls) -> bool:
        """Verifica se l'eseguibile `borg` è installato nel `PATH` di sistema.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        `True` se `borg` è presente, `False` altrimenti.
        """
        return shutil.which("borg") is not None

    @classmethod
    def resolve_compression(cls, profile: Profile) -> str:
        """Determina il valore sicuro del flag `--compression` dalle opzioni del profilo.

        # Parametri
        - `profile`: Profilo di backup da cui leggere `options['borg_compression']`.

        # Valore di ritorno
        Stringa di compressione valida per Borg (default `'auto,lz4'`).
        """
        raw = str(profile.options.get("borg_compression", BorgCompression.AUTO_LZ4.value)).strip().lower()
        if raw in cls.ALLOWED_COMPRESSIONS:
            return raw
        return BorgCompression.AUTO_LZ4.value

    def _get_repo_path(self, dest_path: str) -> Path:
        """Determina il percorso del repository Borg all'interno della destinazione configurata.

        # Parametri
        - `dest_path`: Percorso della cartella di destinazione del profilo.

        # Valore di ritorno
        Percorso `Path` del repository Borg (`dest_path` stesso se già inizializzato, altrimenti `dest_path/borg_repo`).
        """
        resolved = Path(dest_path).expanduser().resolve()
        if (resolved / "config").exists() and (resolved / "README").exists():
            return resolved
        return resolved / "borg_repo"

    def _ensure_repo_initialized(self, repo_path: Path, encryption: str = "none") -> bool:
        """Inizializza automaticamente il repository Borg se non ancora esistente su disco.

        # Parametri
        - `repo_path`: Percorso del repository Borg da verificare o creare.
        - `encryption`: Modalità di cifratura passata a `borg init` (predefinita `"none"`).

        # Valore di ritorno
        `True` se il repository è già pronto o l'inizializzazione ha avuto successo, `False` altrimenti.
        """
        if (repo_path / "config").exists():
            return True
        repo_path.mkdir(parents=True, exist_ok=True)
        init_cmd = ["borg", "init", f"--encryption={encryption}", str(repo_path)]
        log_event("INFO", "BorgEngine._ensure_repo_initialized", f"Inizializzazione repository Borg in '{repo_path}'.")
        try:
            res = subprocess.run(init_cmd, capture_output=True, text=True, check=False)
            return res.returncode == 0
        except Exception as ex:
            log_event("ERROR", "BorgEngine._ensure_repo_initialized", f"Errore borg init: {ex}")
            return False

    def backup(
        self,
        profile: Profile,
        snapshot_id: str,
        progress_cb: Optional[Callable[[BackupProgress], None]] = None,
    ) -> Snapshot:
        """Crea un nuovo archivio deduplicato nel repository Borg del profilo con progresso JSON live.

        # Parametri
        - `profile`: Configurazione del profilo di backup (inclusa `options['borg_compression']`).
        - `snapshot_id`: Nome univoco dell'archivio Borg da generare.
        - `progress_cb`: Callback opzionale per aggiornamenti `BackupProgress`.

        # Valore di ritorno
        Oggetto `Snapshot` popolato con statistiche ed esito finale (`SUCCESS`, `PARTIAL`, `FAILED`, `CANCELLED`).
        """
        self._cancel_requested.clear()
        start_time = time.time()
        now_iso = datetime.now(timezone.utc).isoformat()

        if not self.is_available():
            err = "BorgBackup non è installato sul sistema (binario 'borg' non trovato)."
            log_event("ERROR", "BorgEngine.backup", err)
            return Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=EngineType.BORG,
                timestamp=now_iso,
                status=SnapshotStatus.FAILED,
                error_message=err,
            )

        fstype_override = profile.options.get("_test_fstype_override")
        analysis = analyze_destination(
            profile.destination_path,
            engine=EngineType.BORG,
            fstype_override=fstype_override,
        )
        for warn in analysis.warnings:
            log_event("WARNING", "BorgEngine.backup", warn)

        repo_path = self._get_repo_path(profile.destination_path)
        encryption = profile.options.get("borg_encryption", "none")
        if not self._ensure_repo_initialized(repo_path, encryption=encryption):
            err = f"Inizializzazione del repository Borg fallita in {repo_path}."
            log_event("ERROR", "BorgEngine.backup", err)
            return Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=EngineType.BORG,
                timestamp=now_iso,
                status=SnapshotStatus.FAILED,
                error_message=err,
            )

        exclude_file = repo_path / f".vindex_excludes_{snapshot_id}.txt"
        with open(exclude_file, "w", encoding="utf-8") as ef:
            if not profile.include_hidden:
                ef.write("*/.*\n")
            for pattern in profile.exclude_patterns:
                ef.write(f"{pattern}\n")

        valid_sources = [
            os.path.expanduser(p)
            for p in profile.source_paths
            if os.path.exists(os.path.expanduser(p))
        ]
        if not valid_sources:
            if exclude_file.exists():
                exclude_file.unlink(missing_ok=True)
            err = "Nessun percorso sorgente valido o esistente specificato."
            log_event("ERROR", "BorgEngine.backup", err)
            return Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=EngineType.BORG,
                timestamp=now_iso,
                status=SnapshotStatus.FAILED,
                error_message=err,
            )

        compression = self.resolve_compression(profile)
        archive_ref = f"{repo_path}::{snapshot_id}"
        cmd = [
            "borg",
            "create",
            "--json",
            "--log-json",
            "--progress",
            "--compression",
            compression,
            f"--exclude-from={exclude_file}",
            archive_ref,
        ]
        cmd.extend(valid_sources)

        log_event(
            "INFO",
            "BorgEngine.backup",
            f"Avvio borg create per archivio '{archive_ref}' (compression={compression}, fstype={analysis.fstype}).",
        )

        status = SnapshotStatus.SUCCESS
        error_msg: Optional[str] = None
        total_bytes = 0
        total_files = 0
        borg_warnings: List[str] = []
        stdout_chunks: List[str] = []

        env = os.environ.copy()
        if "borg_passphrase" in profile.options:
            env["BORG_PASSPHRASE"] = profile.options["borg_passphrase"]

        def _drain_stdout(pipe_stream) -> None:
            """Drena concorrentemente `stdout` di `borg create --json` per evitare deadlock della pipe."""
            try:
                content = pipe_stream.read()
                if content:
                    stdout_chunks.append(content)
            except Exception:
                pass

        stdout_thread: Optional[threading.Thread] = None

        try:
            self._current_process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env=env,
            )

            if self._current_process.stdout is not None:
                stdout_thread = threading.Thread(
                    target=_drain_stdout,
                    args=(self._current_process.stdout,),
                    name=f"vindex-borg-stdout-{snapshot_id}",
                    daemon=True,
                )
                stdout_thread.start()

            if self._current_process.stderr is not None:
                for line in self._current_process.stderr:
                    if self._cancel_requested.is_set():
                        self._current_process.terminate()
                        status = SnapshotStatus.CANCELLED
                        error_msg = "Operazione annullata dall'utente."
                        break

                    line_str = line.strip()
                    if not line_str:
                        continue
                    if line_str.startswith("{") and line_str.endswith("}"):
                        try:
                            data: Dict[str, Any] = json.loads(line_str)
                            msg_type = data.get("type")
                            if msg_type == "archive_progress":
                                original_size = int(data.get("original_size", data.get("current", 0)) or 0)
                                total_est = int(data.get("total", 0) or 0)
                                nfiles = int(data.get("nfiles", 0) or 0)
                                path = str(data.get("path", ""))
                                finished = bool(data.get("finished", False))

                                total_bytes = max(total_bytes, original_size)
                                total_files = max(total_files, nfiles)

                                elapsed = max(time.time() - start_time, 0.1)
                                speed_str = _format_speed(original_size / elapsed)
                                if finished:
                                    pct = 100.0
                                elif total_est > 0:
                                    pct = min(99.9, round((original_size / total_est) * 100.0, 1))
                                else:
                                    pct = 0.0

                                if progress_cb:
                                    progress_cb(
                                        BackupProgress(
                                            percentage=pct,
                                            current_file=path,
                                            speed=speed_str,
                                            bytes_transferred=original_size,
                                            files_transferred=nfiles,
                                        )
                                    )
                            elif msg_type == "log_message":
                                lvl = str(data.get("levelname", "INFO")).upper()
                                msg_txt = str(data.get("message", "")).strip()
                                if msg_txt and lvl in ("WARNING", "ERROR", "CRITICAL"):
                                    borg_warnings.append(msg_txt)
                                    log_event(
                                        "ERROR" if lvl in ("ERROR", "CRITICAL") else "WARNING",
                                        "BorgEngine.stderr",
                                        msg_txt,
                                    )
                        except json.JSONDecodeError:
                            pass

            returncode = self._current_process.wait()
            if stdout_thread is not None:
                stdout_thread.join(timeout=5.0)

            stdout_out = "".join(stdout_chunks).strip()
            if stdout_out.startswith("{"):
                try:
                    summary_json = json.loads(stdout_out)
                    stats = summary_json.get("archive", {}).get("stats", {})
                    if stats:
                        total_bytes = int(stats.get("original_size", total_bytes) or total_bytes)
                        total_files = int(stats.get("nfiles", total_files) or total_files)
                except json.JSONDecodeError:
                    pass

            if status != SnapshotStatus.CANCELLED:
                if returncode == 0:
                    status = SnapshotStatus.SUCCESS
                elif returncode == 1:
                    status = SnapshotStatus.PARTIAL
                    n_warn = max(len(borg_warnings), 1)
                    tail = borg_warnings[-1] if borg_warnings else "avvisi durante l'archiviazione"
                    error_msg = f"Completato con {n_warn} avvisi (borg codice 1): {tail}"
                    log_event("WARNING", "BorgEngine.backup", error_msg)
                else:
                    status = SnapshotStatus.FAILED
                    detail = borg_warnings[-1] if borg_warnings else stdout_out
                    error_msg = f"Borg ha restituito codice errore {returncode}: {detail}"
                    log_event("ERROR", "BorgEngine.backup", error_msg)

        except Exception as ex:
            status = SnapshotStatus.FAILED
            error_msg = str(ex)
            log_event("ERROR", "BorgEngine.backup", f"Eccezione borg create: {error_msg}")
        finally:
            if self._current_process:
                try:
                    if self._current_process.stdout:
                        self._current_process.stdout.close()
                    if self._current_process.stderr:
                        self._current_process.stderr.close()
                except Exception:
                    pass
            self._current_process = None
            if exclude_file.exists():
                exclude_file.unlink(missing_ok=True)

        duration = int(time.time() - start_time)

        if status in (SnapshotStatus.SUCCESS, SnapshotStatus.PARTIAL):
            if progress_cb:
                progress_cb(
                    BackupProgress(
                        percentage=100.0,
                        bytes_transferred=total_bytes,
                        files_transferred=total_files,
                    )
                )
            log_event(
                "INFO" if status == SnapshotStatus.SUCCESS else "WARNING",
                "BorgEngine.backup",
                f"Archivio Borg '{snapshot_id}' terminato [{status.value}] ({total_files} file, durata {duration}s).",
            )

        return Snapshot(
            id=snapshot_id,
            profile_id=profile.id,
            engine=EngineType.BORG,
            timestamp=now_iso,
            status=status,
            total_files=total_files,
            total_bytes=total_bytes,
            duration_seconds=duration,
            snapshot_ref=archive_ref if status in (SnapshotStatus.SUCCESS, SnapshotStatus.PARTIAL) else "",
            error_message=error_msg,
        )

    def restore(
        self,
        snapshot: Snapshot,
        target_dir: str,
        file_list: Optional[List[str]] = None,
        progress_cb: Optional[Callable[[BackupProgress], None]] = None,
    ) -> bool:
        """Estrae un archivio Borg (`borg extract`) all'interno di `target_dir`.

        # Parametri
        - `snapshot`: Snapshot Borg contenente `snapshot_ref` nel formato `repo::archive`.
        - `target_dir`: Cartella locale di destinazione dell'estrazione.
        - `file_list`: Lista opzionale di percorsi relativi specifici da estrarre.
        - `progress_cb`: Callback opzionale di avanzamento.

        # Valore di ritorno
        `True` se `borg extract` termina con codice `0`, `False` altrimenti.
        """
        _ = progress_cb
        if not snapshot.snapshot_ref or "::" not in snapshot.snapshot_ref:
            log_event("ERROR", "BorgEngine.restore", f"Riferimento archivio Borg non valido: '{snapshot.snapshot_ref}'.")
            return False

        target_path = Path(target_dir).expanduser().resolve()
        target_path.mkdir(parents=True, exist_ok=True)

        cmd = ["borg", "extract", snapshot.snapshot_ref]
        if file_list:
            cmd.extend([f.lstrip("/") for f in file_list])

        log_event("INFO", "BorgEngine.restore", f"Estrazione Borg '{snapshot.snapshot_ref}' in '{target_path}'.")
        try:
            res = subprocess.run(
                cmd,
                cwd=str(target_path),
                capture_output=True,
                text=True,
                check=False,
            )
            return res.returncode == 0
        except Exception as ex:
            log_event("ERROR", "BorgEngine.restore", f"Errore borg extract: {ex}")
            return False
