"""Coordinatore centrale thread-safe per le operazioni di backup, ripristino e notifiche.

Incapsula lo stato operativo del demone Vindex, il database SQLite, il worker thread
di esecuzione dei motori (`RsyncEngine`, `BorgEngine`, `TarEngine`), l'ispezione degli
snapshot e il bus interno di distribuzione eventi condiviso tra l'adattatore D-Bus
(`BackupService`) e il server HTTP REST + WebSocket (`EmbeddedWebServer`).
"""

from __future__ import annotations
import os
import re
import shutil
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from core.config import APP_VERSION, get_db_path, get_standard_user_directories
from core.db import Database
from core.engines.base import AbstractBackupEngine
from core.engines.borg_engine import BorgEngine
from core.engines.rsync_engine import RsyncEngine
from core.engines.tar_engine import TarEngine
from core.filesystem import analyze_destination as analyze_fs_destination
from core.logger import format_structured_log, log_event
from core.models import (
    BackupProgress,
    BackupState,
    EngineType,
    Profile,
    Snapshot,
    SnapshotStatus,
    TarCompression,
)
from core.tar_tree import TarTreeSelection, normalize_rel_path

#: Firma di un listener di eventi emessi dal `BackupCoordinator`: `(event_type, payload)`.
CoordinatorEventListener = Callable[[str, Dict[str, Any]], None]


def instantiate_backup_engine(engine_type: EngineType) -> AbstractBackupEngine:
    """Istanzia il motore di backup concreto corrispondente al valore `EngineType`.

    # Parametri
    - `engine_type`: Enumerativo `EngineType` del profilo o dello snapshot.

    # Valore di ritorno
    Istanza concreta di `AbstractBackupEngine` (`RsyncEngine`, `BorgEngine` o `TarEngine`).
    """
    if engine_type == EngineType.BORG:
        return BorgEngine()
    if engine_type == EngineType.TAR:
        return TarEngine()
    return RsyncEngine()


def sanitize_project_name(raw_name: str) -> str:
    """Normalizza il nome di un progetto per l'uso sicuro come prefisso del nome file dello snapshot.

    Sostituisce spazi e caratteri non ammessi (diversi da lettere, cifre, `.`, `_`, `-`)
    con un trattino singolo e rimuove trattini/punti iniziali e finali.

    # Parametri
    - `raw_name`: Nome grezzo del progetto (tipicamente il nome base della directory radice Tar).

    # Valore di ritorno
    Nome sanificato (es. `"Mio Progetto!"` -> `"Mio-Progetto"`), oppure stringa vuota se non valido.
    """
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (raw_name or "").strip())
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    return cleaned.strip("-.")


def build_snapshot_id(profile: Profile, now_dt: Optional[datetime] = None) -> str:
    """Genera l'identificativo univoco (e nome file base) di un nuovo snapshot.

    - Motore `tar`: `<nome_progetto>-snap-YYYYMMDD-HHMMSS`, dove `<nome_progetto>` è il nome
      base della directory radice selezionata (es. `thalos-snap-20261215-120000`, da cui
      l'archivio `thalos-snap-20261215-120000.tar.bz2` e il report `.log` omonimo).
    - Motori `rsync` / `borg` (o radice Tar non determinabile): `snap-YYYYMMDD-HHMMSS`.

    # Parametri
    - `profile`: Profilo di backup da eseguire.
    - `now_dt`: Istante opzionale di riferimento (default `datetime.now()`).

    # Valore di ritorno
    Stringa identificativa dello snapshot.
    """
    stamp = (now_dt or datetime.now()).strftime("%Y%m%d-%H%M%S")
    base_id = f"snap-{stamp}"
    if profile.engine != EngineType.TAR:
        return base_id

    root_path = TarTreeSelection.from_profile(profile).root_path
    project = sanitize_project_name(Path(root_path).name) if root_path else ""
    if not project:
        return base_id
    return f"{project}-{base_id}"


def detect_snapshot_contained_dirs(snapshot: Snapshot) -> List[str]:
    """Ispeziona `snapshot_ref` su disco, repository Borg o report Tar per estrarre le cartelle incluse.

    # Parametri
    - `snapshot`: Istanza `Snapshot` di cui individuare le directory principali.

    # Valore di ritorno
    Lista ordinata (fino a 5 elementi) dei nomi delle directory principali contenute nello snapshot.
    """
    if not snapshot.snapshot_ref:
        return []

    if "::" in snapshot.snapshot_ref or snapshot.engine == EngineType.BORG:
        try:
            res = subprocess.run(
                ["borg", "list", snapshot.snapshot_ref],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            if res.returncode == 0:
                dirs = set()
                for line in res.stdout.splitlines():
                    parts = line.strip().split()
                    if parts and parts[0].startswith("d"):
                        path = parts[-1]
                        segments = [s for s in path.split("/") if s and not s.startswith(".")]
                        if segments:
                            dirs.add(segments[-1])
                return sorted(list(dirs))[:5]
        except Exception:
            return []

    ref_path = Path(snapshot.snapshot_ref)

    if snapshot.engine == EngineType.TAR or ref_path.is_file():
        companion_log = ref_path.parent / f"{snapshot.id}.log"
        if companion_log.is_file():
            try:
                with open(companion_log, "r", encoding="utf-8", errors="replace") as lf:
                    for _ in range(25):
                        line = lf.readline()
                        if not line:
                            break
                        if line.startswith("Radice Sorgente"):
                            parts = line.split(":", 1)
                            if len(parts) == 2:
                                root_str = parts[1].strip()
                                if root_str and root_str != "--":
                                    return [Path(root_str).name or root_str]
            except OSError:
                pass

        if ref_path.is_file() and shutil.which("tar"):
            try:
                proc = subprocess.Popen(
                    ["tar", "-tf", str(ref_path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                )
                top_names = set()
                if proc.stdout:
                    for idx, entry in enumerate(proc.stdout):
                        seg = entry.strip().split("/", 1)[0]
                        if seg:
                            top_names.add(seg)
                        if idx >= 30 or len(top_names) >= 5:
                            break
                proc.terminate()
                return sorted(list(top_names))[:5]
            except Exception:
                return []
        return []

    if not ref_path.exists():
        return []
    try:
        top_dirs = [p for p in ref_path.iterdir() if p.is_dir() and not p.name.startswith(".")]
        if len(top_dirs) == 1 and top_dirs[0].name == "home":
            curr = top_dirs[0]
            while True:
                children = [p for p in curr.iterdir() if p.is_dir() and not p.name.startswith(".")]
                if len(children) == 1:
                    curr = children[0]
                else:
                    top_dirs = children if children else [curr]
                    break
        return sorted([p.name for p in top_dirs])[:5]
    except Exception:
        return []


def resolve_snapshot_log_path(snapshot: Snapshot, db: Optional[Database] = None) -> Optional[Path]:
    """Individua sul filesystem il file `<snapshot_id>.log` associato a uno snapshot Tar.

    # Parametri
    - `snapshot`: Istanza `Snapshot` da verificare.
    - `db`: Istanza `Database` opzionale per risalire alla destinazione del profilo se `snapshot_ref` è vuoto.

    # Valore di ritorno
    Percorso `Path` del file `.log` se esistente sul disco, altrimenti `None`.
    """
    candidates: List[Path] = []
    if snapshot.snapshot_ref and "::" not in snapshot.snapshot_ref:
        ref = Path(snapshot.snapshot_ref)
        candidates.append(ref.parent / f"{snapshot.id}.log")
        if ref.is_dir():
            candidates.append(ref / f"{snapshot.id}.log")

    if db is not None:
        prof = db.get_profile(snapshot.profile_id)
        if prof and prof.destination_path:
            dest_snaps = Path(prof.destination_path).expanduser().resolve() / "snapshots"
            candidates.append(dest_snaps / f"{snapshot.id}.log")

    for cand in candidates:
        try:
            if cand.is_file():
                return cand.resolve()
        except OSError:
            continue
    return None


def compute_tar_tree_summary(selection: TarTreeSelection) -> Tuple[str, Dict[str, Any]]:
    """Calcola la chiave i18n e i parametri del riepilogo testuale per `TarTreeSelection`.

    Replica la medesima logica mostrata dalla GUI GTK4, restituendo le chiavi dei cataloghi
    JSON condivisi (`src/i18n/it.json`, `src/i18n/en.json`).

    # Parametri
    - `selection`: Istanza `TarTreeSelection` da sintetizzare.

    # Valore di ritorno
    Tupla `(chiave_i18n, dizionario_parametri)`.
    """
    if not selection.root_path or not os.path.isdir(selection.root_path):
        return "tar_tree.summary_no_valid_root", {}

    if not selection.is_switch_active(""):
        return "tar_tree.summary_root_off", {}

    if not selection.apply_default_excludes and selection.rules == {"": True}:
        return "tar_tree.summary_forced_all", {}

    exclusions, inclusions = selection.count_custom_overrides()
    if selection.rules.get("", True) is False and inclusions > 0:
        return "tar_tree.summary_partial_targeted", {"count": inclusions}

    if exclusions == 0 and inclusions == 0:
        return "tar_tree.summary_default_clean", {}

    return (
        "tar_tree.summary_with_overrides",
        {
            "exclusions": exclusions,
            "inclusions": inclusions,
        },
    )


class BackupCoordinator:
    """Facade thread-safe del core di Vindex condivisa tra D-Bus e server HTTP/WebSocket."""

    def __init__(
        self,
        db: Optional[Database] = None,
        stop_callback: Optional[Callable[[], None]] = None,
    ) -> None:
        """Inizializza il coordinatore, il riferimento SQLite e il registro dei listener eventi.

        # Parametri
        - `db`: Istanza `Database` opzionale (iniettabile per test isolati).
        - `stop_callback`: Funzione opzionale invocata quando viene richiesto l'arresto del demone.
        """
        self.db: Database = db or Database(get_db_path())
        self._state: BackupState = BackupState.IDLE
        self._current_progress: BackupProgress = BackupProgress()
        self._active_profile_id: str = ""
        self._current_engine: Optional[AbstractBackupEngine] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._listeners_lock = threading.Lock()
        self._listeners: List[CoordinatorEventListener] = []
        self._stop_callback: Optional[Callable[[], None]] = stop_callback

    def set_stop_callback(self, callback: Callable[[], None]) -> None:
        """Registra la funzione di arresto pulito del processo demone.

        # Parametri
        - `callback`: Funzione senza argomenti che interrompe il loop principale del demone.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self._stop_callback = callback

    def subscribe(self, listener: CoordinatorEventListener) -> None:
        """Sottoscrive un listener per ricevere tutti gli eventi operativi in tempo reale.

        # Parametri
        - `listener`: Funzione `(event_type, payload)` chiamata ad ogni evento.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        with self._listeners_lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def unsubscribe(self, listener: CoordinatorEventListener) -> None:
        """Rimuove un listener precedentemente registrato.

        # Parametri
        - `listener`: Funzione listener da rimuovere.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        with self._listeners_lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _emit_event(self, event_type: str, payload: Dict[str, Any]) -> None:
        """Notifica in modo sicuro tutti i listener registrati (D-Bus, WebSocket, ecc.).

        # Parametri
        - `event_type`: Tipo di evento (`"status_changed"`, `"progress_updated"`, `"backup_completed"`, `"log_emitted"`).
        - `payload`: Dizionario JSON-serializzabile con i dati dell'evento.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        with self._listeners_lock:
            current_listeners = list(self._listeners)

        for cb in current_listeners:
            try:
                cb(event_type, payload)
            except Exception as ex:
                log_event(
                    "ERROR",
                    "BackupCoordinator._emit_event",
                    f"Errore nel listener durante la notifica dell'evento '{event_type}': {ex}",
                )

    def emit_and_record_log(
        self,
        level: str,
        context: str,
        message: str,
        snapshot_id: Optional[str] = None,
        persist_db: bool = True,
    ) -> str:
        """Registra un evento nel logger strutturato, opzionalmente in SQLite, e lo trasmette via push.

        # Parametri
        - `level`: Livello di severità (`"INFO"`, `"WARNING"`, `"ERROR"`).
        - `context`: Contesto `Classe.metodo` dell'evento.
        - `message`: Descrizione in italiano dell'operazione.
        - `snapshot_id`: ID snapshot opzionale da associare nella tabella `logs`.
        - `persist_db`: Se `True`, persiste la riga anche nella tabella `logs` di SQLite.

        # Valore di ritorno
        Riga di log completa nel formato `YYYY-MM-DD HH:MM:SS LEVEL [Contesto] messaggio`.
        """
        now = datetime.now()
        formatted = format_structured_log(level, context, message, dt=now)
        log_event(level, context, message)
        if persist_db:
            try:
                self.db.log(snapshot_id, level.upper(), formatted)
            except Exception:
                pass
        self._emit_event(
            "log_emitted",
            {
                "formatted_line": formatted,
                "level": level.upper(),
                "context": context,
                "message": message,
                "snapshot_id": snapshot_id,
            },
        )
        return formatted

    def get_engines_capabilities(self) -> Dict[str, Any]:
        """Rileva la disponibilità sul sistema dei binari `rsync`, `borg`, `tar` e dei compressori.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Dizionario con lo stato di installazione di ciascun motore e metodo di compressione.
        """
        return {
            "rsync": RsyncEngine.is_available(),
            "borg": BorgEngine.is_available(),
            "tar": {
                "available": TarEngine.is_available(),
                "compressors": {
                    TarCompression.GZ.value: TarEngine.is_compression_available(TarCompression.GZ.value),
                    TarCompression.BZ2.value: TarEngine.is_compression_available(TarCompression.BZ2.value),
                    TarCompression.XZ.value: TarEngine.is_compression_available(TarCompression.XZ.value),
                    TarCompression.ZST.value: TarEngine.is_compression_available(TarCompression.ZST.value),
                },
            },
        }

    def get_status_tuple(self) -> Tuple[str, float, str, str, str, str]:
        """Restituisce la tupla di stato nel formato richiesto da `BackupService.GetStatus()` D-Bus.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Tupla `(state, percentage, current_file, speed, eta, active_profile_id)`.
        """
        with self._lock:
            return (
                self._state.value,
                float(self._current_progress.percentage),
                str(self._current_progress.current_file),
                str(self._current_progress.speed),
                str(self._current_progress.eta),
                str(self._active_profile_id),
            )

    def get_status_dict(self) -> Dict[str, Any]:
        """Restituisce lo stato completo del demone per le API REST e il frame iniziale WebSocket.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Dizionario contenente `version`, `state`, `active_profile_id`, `progress` ed `engines`.
        """
        with self._lock:
            state_val = self._state.value
            active_prof = self._active_profile_id
            prog_dict = self._current_progress.to_dict()

        return {
            "version": APP_VERSION,
            "state": state_val,
            "active_profile_id": active_prof,
            "progress": prog_dict,
            "engines": self.get_engines_capabilities(),
        }

    def list_profiles(self) -> List[Profile]:
        """Restituisce l'elenco di tutti i profili salvati in SQLite.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Lista di istanze `Profile`.
        """
        return self.db.list_profiles()

    def get_profile(self, profile_id: str) -> Optional[Profile]:
        """Recupera un singolo profilo tramite il suo identificativo.

        # Parametri
        - `profile_id`: Identificativo univoco del profilo.

        # Valore di ritorno
        Istanza `Profile` se presente, altrimenti `None`.
        """
        return self.db.get_profile(profile_id)

    def save_profile(self, profile: Profile, source_channel: str = "API") -> Tuple[bool, str]:
        """Persiste o aggiorna un profilo di backup nel database SQLite.

        # Parametri
        - `profile`: Istanza `Profile` validata da salvare.
        - `source_channel`: Canale chiamante per il tracciamento nei log (`"D-Bus"` o `"Web REST"`).

        # Valore di ritorno
        Tupla `(esito_positivo, messaggio_descrittivo)`.
        """
        try:
            self.db.save_profile(profile)
            self.emit_and_record_log(
                "INFO",
                "BackupCoordinator.save_profile",
                f"Profilo '{profile.id}' ('{profile.name}') salvato tramite {source_channel}.",
                persist_db=False,
            )
            return True, f"Profilo '{profile.name}' salvato con successo."
        except Exception as ex:
            log_event(
                "ERROR",
                "BackupCoordinator.save_profile",
                f"Errore salvataggio profilo '{profile.id}' tramite {source_channel}: {ex}",
            )
            return False, f"Errore nel salvataggio profilo: {ex}"

    def delete_profile(self, profile_id: str) -> Tuple[bool, str]:
        """Elimina un profilo di backup dal database SQLite (impedendo l'eliminazione se in esecuzione).

        # Parametri
        - `profile_id`: Identificativo del profilo da eliminare.

        # Valore di ritorno
        Tupla `(eliminato, messaggio)`.
        """
        with self._lock:
            if self._state == BackupState.RUNNING and self._active_profile_id == profile_id:
                msg = f"Impossibile eliminare il profilo '{profile_id}' mentre un suo backup è in corso."
                log_event("WARNING", "BackupCoordinator.delete_profile", msg)
                return False, msg

        deleted = self.db.delete_profile(profile_id)
        if deleted:
            self.emit_and_record_log(
                "INFO",
                "BackupCoordinator.delete_profile",
                f"Profilo '{profile_id}' eliminato dal database SQLite.",
                persist_db=False,
            )
            return True, f"Profilo '{profile_id}' eliminato con successo."
        return False, f"Profilo '{profile_id}' non trovato."

    def start_backup(self, profile_id: str) -> Tuple[bool, str]:
        """Valida il profilo richiesto e avvia una nuova sessione di backup in un worker thread.

        # Parametri
        - `profile_id`: ID del profilo da eseguire (`"default"` se stringa vuota).

        # Valore di ritorno
        Tupla `(avviato_con_successo, messaggio_descrittivo)`.
        """
        target_id = profile_id or "default"
        with self._lock:
            if self._state == BackupState.RUNNING:
                msg = "Un backup è già attualmente in esecuzione."
                log_event("WARNING", "BackupCoordinator.start_backup", msg)
                return False, msg

            profile = self.db.get_profile(target_id)
            if not profile:
                msg = f"Profilo '{target_id}' non trovato."
                log_event("ERROR", "BackupCoordinator.start_backup", msg)
                return False, msg

            if not profile.destination_path:
                msg = "Nessun percorso di destinazione configurato nel profilo."
                log_event("ERROR", "BackupCoordinator.start_backup", msg)
                return False, msg

            if profile.engine == EngineType.BORG and not BorgEngine.is_available():
                msg = "Motore BorgBackup selezionato ma binario 'borg' non installato."
                log_event("ERROR", "BackupCoordinator.start_backup", msg)
                return False, msg
            if profile.engine == EngineType.RSYNC and not RsyncEngine.is_available():
                msg = "Motore rsync selezionato ma binario 'rsync' non installato."
                log_event("ERROR", "BackupCoordinator.start_backup", msg)
                return False, msg
            if profile.engine == EngineType.TAR:
                comp_code, _, _, comp_bin = TarEngine.get_compression_spec(profile)
                if not TarEngine.is_available():
                    msg = "Motore Tar selezionato ma binario 'tar' non installato."
                    log_event("ERROR", "BackupCoordinator.start_backup", msg)
                    return False, msg
                if not TarEngine.is_compression_available(comp_code):
                    msg = f"Compressore '{comp_bin}' richiesto per 'tar.{comp_code}' non installato."
                    log_event("ERROR", "BackupCoordinator.start_backup", msg)
                    return False, msg

            self._state = BackupState.RUNNING
            self._active_profile_id = profile.id
            self._current_progress = BackupProgress()

        start_notice = f"Avvio backup per profilo: {profile.name}"
        log_event(
            "INFO",
            "BackupCoordinator.start_backup",
            f"Avvio worker thread di backup per profilo '{profile.name}' (motore={profile.engine.value}).",
        )
        self._emit_event(
            "status_changed",
            {
                "state": BackupState.RUNNING.value,
                "active_profile_id": profile.id,
                "message": start_notice,
            },
        )

        self._worker_thread = threading.Thread(
            target=self._run_backup_job,
            args=(profile,),
            daemon=True,
        )
        self._worker_thread.start()
        return True, f"Backup avviato con successo per il profilo '{profile.name}'."

    def cancel_backup(self) -> Tuple[bool, str]:
        """Richiede l'interruzione immediata del backup attualmente in corso.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Tupla `(richiesta_accettata, messaggio_descrittivo)`.
        """
        with self._lock:
            if self._state != BackupState.RUNNING:
                return False, "Nessun backup in esecuzione da annullare."
            self._state = BackupState.CANCELLING
            engine_ref = self._current_engine
            active_prof = self._active_profile_id

        self.emit_and_record_log(
            "WARNING",
            "BackupCoordinator.cancel_backup",
            "Richiesta annullamento backup inviata al motore attivo.",
            persist_db=False,
        )
        self._emit_event(
            "status_changed",
            {
                "state": BackupState.CANCELLING.value,
                "active_profile_id": active_prof,
                "message": "Richiesta annullamento in corso...",
            },
        )
        if engine_ref is not None:
            engine_ref.cancel()
        return True, "Richiesta di annullamento inviata."

    def _run_backup_job(self, profile: Profile) -> None:
        """Esegue il motore di backup nel worker thread ed emette aggiornamenti verso D-Bus e WebSocket.

        # Parametri
        - `profile`: Oggetto `Profile` da eseguire.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        snapshot_id = build_snapshot_id(profile)

        self.emit_and_record_log(
            "INFO",
            "BackupCoordinator._run_backup_job",
            f"Avvio backup '{snapshot_id}' per profilo '{profile.name}' "
            f"(motore: {profile.engine.value}) verso '{profile.destination_path}'.",
            snapshot_id=snapshot_id,
            persist_db=True,
        )

        engine = instantiate_backup_engine(profile.engine)
        with self._lock:
            self._current_engine = engine

        def progress_cb(prog: BackupProgress) -> None:
            """Aggiorna lo stato interno e propaga l'evento `progress_updated` ai sottoscrittori."""
            with self._lock:
                self._current_progress = prog
                state_val = self._state.value
            self._emit_event(
                "progress_updated",
                {
                    "state": state_val,
                    "profile_id": profile.id,
                    "percentage": float(prog.percentage),
                    "current_file": str(prog.current_file),
                    "speed": str(prog.speed),
                    "eta": str(prog.eta),
                    "bytes_transferred": int(prog.bytes_transferred),
                    "files_transferred": int(prog.files_transferred),
                },
            )

        try:
            snapshot = engine.backup(profile, snapshot_id, progress_cb)
            self.db.save_snapshot(snapshot)

            success = snapshot.status in (SnapshotStatus.SUCCESS, SnapshotStatus.PARTIAL)
            is_partial = snapshot.status == SnapshotStatus.PARTIAL
            summary = (
                f"Stato: {snapshot.status.value} | "
                f"File: {snapshot.total_files} | "
                f"Durata: {snapshot.duration_seconds}s"
            )
            log_file_path: Optional[Path] = None
            if profile.engine == EngineType.TAR:
                candidate = (
                    Path(profile.destination_path).expanduser().resolve()
                    / "snapshots"
                    / f"{snapshot.id}.log"
                )
                if candidate.is_file():
                    log_file_path = candidate
                summary += f" | Log: {candidate}"
            if snapshot.error_message:
                label = "Avvisi" if is_partial else "Errore"
                summary += f" | {label}: {snapshot.error_message}"

            log_lvl = "WARNING" if is_partial else ("INFO" if success else "ERROR")
            self.emit_and_record_log(
                log_lvl,
                "BackupCoordinator._run_backup_job",
                f"Backup '{snapshot.id}' terminato -> {summary}",
                snapshot_id=snapshot.id,
                persist_db=True,
            )
            self._emit_event(
                "backup_completed",
                {
                    "snapshot_id": snapshot.id,
                    "profile_id": profile.id,
                    "engine": profile.engine.value,
                    "status": snapshot.status.value,
                    "success": success,
                    "partial": is_partial,
                    "summary": summary,
                    "log_available": log_file_path is not None,
                    "log_path": str(log_file_path) if log_file_path else "",
                },
            )
        except Exception as ex:
            failed_snap = Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=profile.engine,
                timestamp=datetime.now(timezone.utc).isoformat(),
                status=SnapshotStatus.FAILED,
                error_message=str(ex),
            )
            self.db.save_snapshot(failed_snap)
            self.emit_and_record_log(
                "ERROR",
                "BackupCoordinator._run_backup_job",
                f"Eccezione non gestita durante il backup '{snapshot_id}': {ex}",
                snapshot_id=snapshot_id,
                persist_db=True,
            )
            self._emit_event(
                "backup_completed",
                {
                    "snapshot_id": snapshot_id,
                    "profile_id": profile.id,
                    "engine": profile.engine.value,
                    "status": SnapshotStatus.FAILED.value,
                    "success": False,
                    "summary": str(ex),
                    "log_available": False,
                    "log_path": "",
                },
            )
        finally:
            with self._lock:
                self._state = BackupState.IDLE
                self._active_profile_id = ""
                self._current_engine = None
                self._current_progress = BackupProgress()
            self._emit_event(
                "status_changed",
                {
                    "state": BackupState.IDLE.value,
                    "active_profile_id": "",
                    "message": "In attesa di nuovi comandi.",
                },
            )

    def list_snapshots(
        self, profile_id: Optional[str] = None, sync_disk: bool = True
    ) -> List[Snapshot]:
        """Elenca gli snapshot registrati in SQLite, sincronizzando opzionalmente il disco.

        # Parametri
        - `profile_id`: ID profilo opzionale per filtrare i risultati.
        - `sync_disk`: Se `True`, esegue l'auto-scoperta su disco prima della query.

        # Valore di ritorno
        Lista di oggetti `Snapshot`.
        """
        return self.db.list_snapshots(profile_id if profile_id else None, sync_disk=sync_disk)

    def serialize_snapshot_web_dto(self, snapshot: Snapshot) -> Dict[str, Any]:
        """Arricchisce un oggetto `Snapshot` con le cartelle rilevate e la presenza del file `.log`.

        # Parametri
        - `snapshot`: Istanza `Snapshot` da serializzare per la Web GUI.

        # Valore di ritorno
        Dizionario DTO completo pronto per la risposta JSON REST.
        """
        dto = snapshot.to_dict()
        log_path = resolve_snapshot_log_path(snapshot, db=self.db)
        dto["contained_dirs"] = detect_snapshot_contained_dirs(snapshot)
        dto["log_available"] = log_path is not None
        dto["log_path"] = str(log_path) if log_path else ""
        return dto

    def sync_snapshots(self, profile_id: Optional[str] = None) -> Tuple[int, List[Dict[str, Any]]]:
        """Forza la sincronizzazione da disco degli snapshot e restituisce la lista DTO aggiornata.

        # Parametri
        - `profile_id`: Filtro opzionale per profilo.

        # Valore di ritorno
        Tupla `(numero_nuovi_importati, lista_snapshot_dto)`.
        """
        imported = self.db.sync_snapshots_from_disk()
        log_event(
            "INFO",
            "BackupCoordinator.sync_snapshots",
            f"Sincronizzazione disco eseguita: {imported} nuovi snapshot importati.",
        )
        snaps = self.db.list_snapshots(profile_id if profile_id else None, sync_disk=False)
        return imported, [self.serialize_snapshot_web_dto(s) for s in snaps]

    def get_snapshot_log(self, snapshot_id: str) -> Tuple[bool, Dict[str, Any]]:
        """Legge il contenuto integrale del report `<snapshot_id>.log` generato da `TarEngine`.

        # Parametri
        - `snapshot_id`: Identificativo dello snapshot richiesto.

        # Valore di ritorno
        Tupla `(trovato, payload_o_errore)`.
        """
        snap = self.db.get_snapshot(snapshot_id)
        if not snap:
            return False, {"error": f"Snapshot '{snapshot_id}' non trovato."}

        log_path = resolve_snapshot_log_path(snap, db=self.db)
        if not log_path or not log_path.is_file():
            return False, {"error": f"Nessun file .log disponibile per lo snapshot '{snapshot_id}'."}

        try:
            content = log_path.read_text(encoding="utf-8", errors="replace")
            log_event(
                "INFO",
                "BackupCoordinator.get_snapshot_log",
                f"Letto report log '{log_path}' ({len(content)} caratteri).",
            )
            return True, {
                "snapshot_id": snapshot_id,
                "log_path": str(log_path),
                "filename": log_path.name,
                "content": content,
            }
        except OSError as ex:
            log_event(
                "ERROR",
                "BackupCoordinator.get_snapshot_log",
                f"Errore lettura file log '{log_path}': {ex}",
            )
            return False, {"error": f"Impossibile leggere il file di log: {ex}"}

    def restore_snapshot(
        self,
        snapshot_id: str,
        target_dir: str,
        file_list: Optional[List[str]] = None,
    ) -> Tuple[bool, str]:
        """Ripristina uno snapshot (`rsync`, `borg` o `tar`) nella directory di destinazione `target_dir`.

        # Parametri
        - `snapshot_id`: ID univoco dello snapshot da ripristinare.
        - `target_dir`: Percorso della directory in cui estrarre i file.
        - `file_list`: Lista opzionale di sotto-percorsi specifici da ripristinare.

        # Valore di ritorno
        Tupla `(esito_ripristino, messaggio_descrittivo)`.
        """
        if not target_dir or "\x00" in target_dir:
            return False, "Percorso di destinazione per il ripristino non valido."

        resolved_target = str(Path(target_dir).expanduser().resolve())

        snapshot = self.db.get_snapshot(snapshot_id)
        if not snapshot:
            msg = f"Snapshot con ID '{snapshot_id}' non trovato."
            self.emit_and_record_log(
                "ERROR", "BackupCoordinator.restore_snapshot", msg, snapshot_id=snapshot_id
            )
            return False, msg

        if snapshot.status != SnapshotStatus.SUCCESS:
            msg = f"Impossibile ripristinare uno snapshot con stato '{snapshot.status.value}'."
            self.emit_and_record_log(
                "ERROR", "BackupCoordinator.restore_snapshot", msg, snapshot_id=snapshot_id
            )
            return False, msg

        engine = instantiate_backup_engine(snapshot.engine)
        if not engine.is_available():
            msg = f"Motore {snapshot.engine.value} non disponibile per il ripristino."
            self.emit_and_record_log(
                "ERROR", "BackupCoordinator.restore_snapshot", msg, snapshot_id=snapshot_id
            )
            return False, msg

        self.emit_and_record_log(
            "INFO",
            "BackupCoordinator.restore_snapshot",
            f"Avvio ripristino snapshot '{snapshot_id}' [{snapshot.engine.value}] verso '{resolved_target}'.",
            snapshot_id=snapshot_id,
        )

        success = engine.restore(snapshot, resolved_target, list(file_list) if file_list else None)
        if success:
            ok_msg = f"Ripristino completato con successo in '{resolved_target}'."
            self.emit_and_record_log(
                "INFO", "BackupCoordinator.restore_snapshot", ok_msg, snapshot_id=snapshot_id
            )
            return True, ok_msg

        err_msg = "Ripristino fallito. Controlla i permessi o l'integrità dell'archivio."
        self.emit_and_record_log(
            "ERROR", "BackupCoordinator.restore_snapshot", err_msg, snapshot_id=snapshot_id
        )
        return False, err_msg

    def list_logs(self, snapshot_id: Optional[str] = None, limit: int = 200) -> List[Dict[str, object]]:
        """Recupera gli ultimi record di log registrati nel database SQLite.

        # Parametri
        - `snapshot_id`: Filtra opzionalmente per ID snapshot.
        - `limit`: Numero massimo di righe restituite.

        # Valore di ritorno
        Lista di dizionari con i record della tabella `logs`.
        """
        clamped = max(1, min(1000, int(limit)))
        return self.db.list_logs(snapshot_id=snapshot_id if snapshot_id else None, limit=clamped)

    def get_xdg_directories(self) -> Dict[str, str]:
        """Restituisce la mappa delle directory standard XDG dell'utente corrente.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Dizionario `etichetta -> percorso_assoluto`.
        """
        return get_standard_user_directories()

    def browse_filesystem(self, raw_path: str = "", show_hidden: bool = False) -> Dict[str, Any]:
        """Esplora le sottocartelle di un percorso locale per il selettore di directory Web.

        # Parametri
        - `raw_path`: Percorso da esplorare (se vuoto utilizza la Home dell'utente corrente).
        - `show_hidden`: Se `True`, include anche le sottodirectory che iniziano con `'.'`.

        # Valore di ritorno
        Dizionario con `current_path`, `parent_path`, `home_path` e lista `directories`.

        # Errori
        Solleva `ValueError` se il percorso contiene caratteri nulli o non è una directory valida,
        oppure `PermissionError` in caso di accesso negato dal sistema operativo.
        """
        if "\x00" in raw_path:
            raise ValueError("Il percorso specificato contiene caratteri non validi.")

        home_dir = Path.home().resolve()
        target = Path(raw_path).expanduser().resolve() if raw_path.strip() else home_dir
        if not target.exists():
            raise ValueError(f"Il percorso '{target}' non esiste.")
        if not target.is_dir():
            raise ValueError(f"Il percorso '{target}' non è una directory.")

        entries: List[Dict[str, Any]] = []
        with os.scandir(target) as it:
            for entry in it:
                if not show_hidden and entry.name.startswith("."):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        entries.append(
                            {
                                "name": entry.name,
                                "path": str((target / entry.name).resolve()),
                                "is_hidden": entry.name.startswith("."),
                            }
                        )
                except OSError:
                    continue

        entries.sort(key=lambda d: (d["is_hidden"], d["name"].lower()))
        parent_str = str(target.parent) if target.parent != target else None

        return {
            "current_path": str(target),
            "parent_path": parent_str,
            "home_path": str(home_dir),
            "directories": entries,
        }

    def create_directory(self, parent_path: str, new_name: str) -> Dict[str, Any]:
        """Crea una nuova sottocartella all'interno di `parent_path` (utile per destinazioni di backup/ripristino).

        # Parametri
        - `parent_path`: Directory padre esistente.
        - `new_name`: Nome della nuova cartella da creare (senza separatori di percorso).

        # Valore di ritorno
        Dizionario con `created_path` risolto sul filesystem.

        # Errori
        Solleva `ValueError` se i parametri non sono validi o `OSError` per errori di permessi/filesystem.
        """
        clean_name = (new_name or "").strip()
        if not clean_name or "/" in clean_name or "\\" in clean_name or clean_name in (".", "..") or "\x00" in clean_name:
            raise ValueError("Nome cartella non valido.")
        if not parent_path or "\x00" in parent_path:
            raise ValueError("Percorso padre non valido.")

        base = Path(parent_path).expanduser().resolve()
        if not base.is_dir():
            raise ValueError(f"La directory padre '{base}' non esiste.")

        new_dir = (base / clean_name).resolve()
        new_dir.mkdir(parents=False, exist_ok=True)
        log_event("INFO", "BackupCoordinator.create_directory", f"Creata directory '{new_dir}'.")
        return {"created_path": str(new_dir)}

    def query_tar_tree_nodes(
        self,
        root_path: str,
        rel_dir: str = "",
        include_hidden: bool = False,
        apply_default_excludes: bool = True,
        rules: Optional[Dict[str, bool]] = None,
    ) -> Dict[str, Any]:
        """Carica in modo lazy un singolo livello dell'albero selettivo Tar per la Web GUI.

        # Parametri
        - `root_path`: Percorso della directory radice da esplorare.
        - `rel_dir`: Sotto-percorso relativo da espandere (`""` per i figli diretti della radice).
        - `include_hidden`: Flag inclusione dotfiles.
        - `apply_default_excludes`: Flag applicazione esclusioni predefinite v3.
        - `rules`: Mappa delle regole utente `rel_path -> bool`.

        # Valore di ritorno
        Dizionario con stato radice, chiave riepilogo i18n, conteggi override e lista `nodes`.

        # Errori
        Solleva `ValueError` se `root_path` contiene caratteri nulli o non è una directory esistente.
        """
        if not root_path or "\x00" in root_path:
            raise ValueError("Percorso directory radice Tar mancante o non valido.")

        resolved_root = Path(root_path).expanduser().resolve()
        if not resolved_root.exists() or not resolved_root.is_dir():
            raise ValueError(f"La directory radice '{resolved_root}' non esiste o non è una cartella.")

        selection = TarTreeSelection(
            root_path=str(resolved_root),
            include_hidden=include_hidden,
            rules=rules,
            apply_default_excludes=apply_default_excludes,
        )

        norm_rel_dir = normalize_rel_path(rel_dir)
        base_depth = 1 if norm_rel_dir == "" else len(norm_rel_dir.split("/")) + 1
        children = selection.list_direct_children(norm_rel_dir)

        nodes: List[Dict[str, Any]] = []
        for entry in children:
            nodes.append(
                {
                    "relPath": entry.rel_path,
                    "name": entry.name,
                    "isDir": entry.is_dir,
                    "isSymlink": entry.is_symlink,
                    "isHardlink": entry.is_hardlink,
                    "nlinkCount": entry.nlink_count,
                    "sizeBytes": entry.size_bytes,
                    "isDefaultExcluded": entry.is_default_excluded,
                    "active": selection.is_switch_active(entry.rel_path),
                    "depth": base_depth,
                }
            )

        summary_key, summary_params = compute_tar_tree_summary(selection)
        exclusions, inclusions = selection.count_custom_overrides()

        return {
            "root_path": selection.root_path,
            "root_name": resolved_root.name or str(resolved_root),
            "root_active": selection.is_switch_active(""),
            "apply_default_excludes": selection.apply_default_excludes,
            "rules": dict(selection.rules),
            "exclusions": exclusions,
            "inclusions": inclusions,
            "summary_key": summary_key,
            "summary_params": summary_params,
            "nodes": nodes,
        }

    def mutate_tar_tree_selection(
        self,
        root_path: str,
        include_hidden: bool = False,
        apply_default_excludes: bool = True,
        rules: Optional[Dict[str, bool]] = None,
        action: str = "toggle",
        target_rel_path: str = "",
        active: bool = True,
        loaded_rel_paths: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Applica sul server una mutazione a `TarTreeSelection` (`toggle`, `reset_defaults`, `select_all`, `deselect_all`).

        Mantiene il core Python come unica sorgente di verità per la propagazione ricorsiva
        padre/figli, il collasso automatico a `OFF` e le esclusioni di default.

        # Parametri
        - `root_path`: Directory radice selezionata.
        - `include_hidden`: Flag inclusione dotfiles.
        - `apply_default_excludes`: Stato corrente delle esclusioni di default.
        - `rules`: Regole correnti `rel_path -> bool`.
        - `action`: Operazione richiesta (`"toggle"`, `"reset_defaults"`, `"select_all"`, `"deselect_all"`).
        - `target_rel_path`: Percorso relativo del nodo commutato (usato per `action == "toggle"`).
        - `active`: Nuovo valore booleano dello switch (usato per `action == "toggle"`).
        - `loaded_rel_paths`: Elenco dei percorsi relativi attualmente visibili nella UI Web di cui ricalcolare `active`.

        # Valore di ritorno
        Dizionario con nuove `rules`, `apply_default_excludes`, mappa `active_states` e riepilogo.

        # Errori
        Solleva `ValueError` se `root_path` o `action` non sono validi.
        """
        if not root_path or "\x00" in root_path:
            raise ValueError("Percorso directory radice Tar non valido.")

        resolved_root = Path(root_path).expanduser().resolve()
        if not resolved_root.exists() or not resolved_root.is_dir():
            raise ValueError(f"La directory radice '{resolved_root}' non esiste.")

        selection = TarTreeSelection(
            root_path=str(resolved_root),
            include_hidden=include_hidden,
            rules=rules,
            apply_default_excludes=apply_default_excludes,
        )

        if action == "toggle":
            selection.set_state(target_rel_path, bool(active))
        elif action == "reset_defaults":
            selection.reset_to_defaults()
        elif action == "select_all":
            selection.select_all()
        elif action == "deselect_all":
            selection.deselect_all()
        else:
            raise ValueError(f"Azione albero Tar non riconosciuta: '{action}'.")

        paths_to_eval = set(loaded_rel_paths or [])
        paths_to_eval.add("")
        if target_rel_path:
            paths_to_eval.add(normalize_rel_path(target_rel_path))

        active_states: Dict[str, bool] = {}
        for rel_p in paths_to_eval:
            norm_p = normalize_rel_path(rel_p)
            active_states[norm_p] = selection.is_switch_active(norm_p)

        summary_key, summary_params = compute_tar_tree_summary(selection)
        exclusions, inclusions = selection.count_custom_overrides()

        return {
            "root_path": selection.root_path,
            "root_active": selection.is_switch_active(""),
            "apply_default_excludes": selection.apply_default_excludes,
            "rules": dict(selection.rules),
            "active_states": active_states,
            "exclusions": exclusions,
            "inclusions": inclusions,
            "summary_key": summary_key,
            "summary_params": summary_params,
        }

    def analyze_destination(
        self,
        destination_path: str,
        engine: str = "rsync",
        source_paths: Optional[List[str]] = None,
        check_oversized: bool = False,
    ) -> Dict[str, Any]:
        """Analizza il filesystem di destinazione e restituisce compatibilità e avvisi operativi.

        # Parametri
        - `destination_path`: Percorso della directory di destinazione da ispezionare.
        - `engine`: Nome del motore di backup (`"rsync"`, `"borg"` o `"tar"`).
        - `source_paths`: Lista opzionale dei percorsi sorgente (per il controllo file > 4 GiB su FAT32).
        - `check_oversized`: Se `True`, scansiona le sorgenti per rilevare file oltre 4 GiB su FAT32.

        # Valore di ritorno
        Dizionario serializzabile JSON con i campi di `DestinationAnalysis`.
        """
        try:
            eng = EngineType(engine.strip().lower())
        except ValueError:
            eng = EngineType.RSYNC
        analysis = analyze_fs_destination(
            destination_path=destination_path,
            engine=eng,
            source_paths=source_paths,
            check_oversized=check_oversized,
        )
        return analysis.to_dict()

    def request_stop_daemon(self, source_channel: str = "D-Bus") -> Tuple[bool, str]:
        """Richiede l'arresto ordinato del processo demone Vindex.

        # Parametri
        - `source_channel`: Canale da cui proviene il comando (`"D-Bus"` o `"Web REST"`).

        # Valore di ritorno
        Tupla `(True, messaggio_arresto)`.
        """
        log_event(
            "INFO",
            "BackupCoordinator.request_stop_daemon",
            f"Richiesta di arresto demone ricevuta tramite {source_channel}.",
        )
        if self._stop_callback is not None:
            self._stop_callback()
        return True, "Demone in fase di arresto."
