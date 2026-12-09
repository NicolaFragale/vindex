"""Motore di backup BorgBackup con deduplicazione a blocchi (Content-Defined Chunking)."""

from __future__ import annotations
import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional
from core.engines.base import AbstractBackupEngine
from core.logger import log_event
from core.models import (
    BackupProgress,
    EngineType,
    Profile,
    Snapshot,
    SnapshotStatus,
)


class BorgEngine(AbstractBackupEngine):
    """Esegue backup deduplicati e compressi tramite `borg` (Content-Addressable Storage)."""

    @classmethod
    def is_available(cls) -> bool:
        """Verifica se l'eseguibile `borg` è installato nel `PATH` di sistema.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        `True` se `borg` è presente, `False` altrimenti.
        """
        return shutil.which("borg") is not None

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
        """Crea un nuovo archivio deduplicato nel repository Borg del profilo.

        # Parametri
        - `profile`: Configurazione del profilo di backup.
        - `snapshot_id`: Nome univoco dell'archivio Borg da generare.
        - `progress_cb`: Callback opzionale per aggiornamenti `BackupProgress`.

        # Valore di ritorno
        Oggetto `Snapshot` popolato con statistiche ed esito finale.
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

        archive_ref = f"{repo_path}::{snapshot_id}"
        cmd = [
            "borg",
            "create",
            "--json",
            "--progress",
            f"--exclude-from={exclude_file}",
            archive_ref,
        ]
        cmd.extend(valid_sources)

        log_event("INFO", "BorgEngine.backup", f"Avvio borg create per archivio '{archive_ref}'.")

        status = SnapshotStatus.SUCCESS
        error_msg = None
        total_bytes = 0
        total_files = 0

        env = os.environ.copy()
        if "borg_passphrase" in profile.options:
            env["BORG_PASSPHRASE"] = profile.options["borg_passphrase"]

        try:
            self._current_process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env=env,
            )

            if self._current_process.stderr is not None:
                for line in self._current_process.stderr:
                    if self._cancel_requested.is_set():
                        self._current_process.terminate()
                        status = SnapshotStatus.CANCELLED
                        error_msg = "Operazione annullata dall'utente."
                        break

                    line_str = line.strip()
                    if line_str and line_str.startswith("{") and line_str.endswith("}"):
                        try:
                            data = json.loads(line_str)
                            msg_type = data.get("type")
                            if msg_type == "archive_progress" and progress_cb:
                                current = data.get("current", 0)
                                total = data.get("total", 0)
                                path = data.get("path", "")
                                pct = (current / total * 100.0) if total > 0 else 0.0
                                total_bytes = current
                                prog = BackupProgress(
                                    percentage=round(pct, 1),
                                    current_file=path,
                                    bytes_transferred=current,
                                )
                                progress_cb(prog)
                        except json.JSONDecodeError:
                            pass

            returncode = self._current_process.wait()
            if status != SnapshotStatus.CANCELLED and returncode != 0:
                stdout_out = self._current_process.stdout.read() if self._current_process.stdout else ""
                status = SnapshotStatus.FAILED
                error_msg = f"Borg ha restituito codice errore {returncode}: {stdout_out.strip()}"
                log_event("ERROR", "BorgEngine.backup", error_msg)

        except Exception as ex:
            status = SnapshotStatus.FAILED
            error_msg = str(ex)
            log_event("ERROR", "BorgEngine.backup", f"Eccezione borg create: {error_msg}")
        finally:
            self._current_process = None
            if exclude_file.exists():
                exclude_file.unlink(missing_ok=True)

        duration = int(time.time() - start_time)

        if status == SnapshotStatus.SUCCESS:
            try:
                info_res = subprocess.run(
                    ["borg", "info", "--json", archive_ref],
                    capture_output=True,
                    text=True,
                    check=False,
                    env=env,
                )
                if info_res.returncode == 0:
                    info_data = json.loads(info_res.stdout)
                    archives = info_data.get("archives", [])
                    if archives:
                        stats = archives[0].get("stats", {})
                        total_bytes = stats.get("original_size", total_bytes)
                        total_files = stats.get("nfiles", total_files)
            except Exception:
                pass
            log_event(
                "INFO",
                "BorgEngine.backup",
                f"Archivio Borg '{snapshot_id}' completato ({total_files} file, durata {duration}s).",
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
            snapshot_ref=archive_ref if status == SnapshotStatus.SUCCESS else "",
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
