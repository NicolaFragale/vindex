"""Servizio Demone D-Bus per l'esecuzione in background delle operazioni di backup Vindex."""

import json
import sys
from pathlib import Path

# Assicura che src sia nel sys.path
_src_dir = str(Path(__file__).resolve().parent.parent)
if _src_dir not in sys.path:
    sys.path.insert(0, _src_dir)

import threading
import time
from datetime import datetime, timezone
from typing import Optional
from dasbus.connection import SessionMessageBus
from dasbus.loop import EventLoop
from dasbus.server.interface import dbus_interface, dbus_signal
import dasbus.typing as dt
from core.config import get_db_path
from core.db import Database
from core.engines.base import AbstractBackupEngine
from core.engines.borg_engine import BorgEngine
from core.engines.rsync_engine import RsyncEngine
from core.engines.tar_engine import TarEngine
from core.logger import log_event
from core.models import (
    BackupProgress,
    BackupState,
    EngineType,
    Profile,
    Snapshot,
    SnapshotStatus,
)

#: Nome del servizio registrato sul Session Bus D-Bus.
DBUS_SERVICE_NAME: str = "org.vindex.BackupService"

#: Percorso dell'oggetto pubblicato sul Session Bus D-Bus.
DBUS_OBJECT_PATH: str = "/org/vindex/BackupService"


def _instantiate_engine(engine_type: EngineType) -> AbstractBackupEngine:
    """Istanzia il motore di backup corrispondente al tipo richiesto.

    # Parametri
    - `engine_type`: Valore `EngineType` del profilo o dello snapshot.

    # Valore di ritorno
    Istanza concreta di `AbstractBackupEngine` (`RsyncEngine`, `BorgEngine` o `TarEngine`).
    """
    if engine_type == EngineType.BORG:
        return BorgEngine()
    if engine_type == EngineType.TAR:
        return TarEngine()
    return RsyncEngine()


@dbus_interface(DBUS_SERVICE_NAME)
class BackupService:
    """Implementazione dell'interfaccia D-Bus per il demone di backup Vindex."""

    @dbus_signal
    def ProgressUpdated(
        self, progress_pct: dt.Double, current_file: dt.Str, speed: dt.Str, eta: dt.Str
    ):
        """Segnale D-Bus emesso ad ogni aggiornamento di avanzamento del backup attivo.

        # Parametri
        - `progress_pct`: Percentuale di avanzamento (`0.0` - `100.0`).
        - `current_file`: File attualmente in lavorazione.
        - `speed`: Velocità stimata di trasferimento/compressione.
        - `eta`: Tempo residuo stimato.
        """
        pass

    @dbus_signal
    def StatusChanged(self, state: dt.Str, message: dt.Str):
        """Segnale D-Bus emesso ad ogni transizione di stato operativo del demone.

        # Parametri
        - `state`: Nuovo stato (`"IDLE"`, `"RUNNING"`, `"CANCELLING"`, `"ERROR"`).
        - `message`: Descrizione testuale della transizione.
        """
        pass

    @dbus_signal
    def BackupCompleted(self, snapshot_id: dt.Str, success: dt.Bool, summary: dt.Str):
        """Segnale D-Bus emesso al completamento (con successo o errore) di un backup.

        # Parametri
        - `snapshot_id`: Identificativo dello snapshot concluso.
        - `success`: `True` se completato con stato `SUCCESS`, `False` altrimenti.
        - `summary`: Stringa riepilogativa delle metriche ed eventuali file di log prodotti.
        """
        pass

    def __init__(self, db: Optional[Database] = None) -> None:
        """Inizializza lo stato interno e il riferimento al database SQLite del servizio.

        # Parametri
        - `db`: Istanza `Database` opzionale (utile per iniezione nei test automatici).
        """
        self.db: Database = db or Database(get_db_path())
        self._state: BackupState = BackupState.IDLE
        self._current_progress: BackupProgress = BackupProgress()
        self._active_profile_id: str = ""
        self._current_engine: Optional[AbstractBackupEngine] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._loop: Optional[EventLoop] = None

    def StartBackup(self, profile_id: dt.Str) -> dt.Tuple[dt.Bool, dt.Str]:
        """Metodo D-Bus: valida il profilo e avvia in un worker thread una sessione di backup.

        # Parametri
        - `profile_id`: ID del profilo da eseguire (`"default"` se vuoto).

        # Valore di ritorno
        Tupla `(avviato_con_successo, messaggio_descrittivo)`.
        """
        with self._lock:
            if self._state == BackupState.RUNNING:
                msg = "Un backup è già attualmente in esecuzione."
                log_event("WARNING", "BackupService.StartBackup", msg)
                return False, msg

            profile = self.db.get_profile(profile_id or "default")
            if not profile:
                msg = f"Profilo '{profile_id}' non trovato."
                log_event("ERROR", "BackupService.StartBackup", msg)
                return False, msg

            if not profile.destination_path:
                msg = "Nessun percorso di destinazione configurato nel profilo."
                log_event("ERROR", "BackupService.StartBackup", msg)
                return False, msg

            if profile.engine == EngineType.BORG and not BorgEngine.is_available():
                msg = "Motore BorgBackup selezionato ma binario 'borg' non installato."
                log_event("ERROR", "BackupService.StartBackup", msg)
                return False, msg
            elif profile.engine == EngineType.RSYNC and not RsyncEngine.is_available():
                msg = "Motore rsync selezionato ma binario 'rsync' non installato."
                log_event("ERROR", "BackupService.StartBackup", msg)
                return False, msg
            elif profile.engine == EngineType.TAR:
                comp_code, _, _, comp_bin = TarEngine.get_compression_spec(profile)
                if not TarEngine.is_available():
                    msg = "Motore Tar selezionato ma binario 'tar' non installato."
                    log_event("ERROR", "BackupService.StartBackup", msg)
                    return False, msg
                if not TarEngine.is_compression_available(comp_code):
                    msg = f"Compressore '{comp_bin}' richiesto per 'tar.{comp_code}' non installato."
                    log_event("ERROR", "BackupService.StartBackup", msg)
                    return False, msg

            self._state = BackupState.RUNNING
            self._active_profile_id = profile.id
            self._current_progress = BackupProgress()

        log_event(
            "INFO",
            "BackupService.StartBackup",
            f"Avvio worker thread di backup per profilo '{profile.name}' (motore={profile.engine.value}).",
        )
        self.StatusChanged.emit("RUNNING", f"Avvio backup per profilo: {profile.name}")

        self._worker_thread = threading.Thread(
            target=self._run_backup_job,
            args=(profile,),
            daemon=True,
        )
        self._worker_thread.start()
        return True, f"Backup avviato con successo per il profilo '{profile.name}'."

    def CancelBackup(self) -> dt.Tuple[dt.Bool, dt.Str]:
        """Metodo D-Bus: richiede l'interruzione immediata del backup attualmente in corso.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Tupla `(richiesta_accettata, messaggio_descrittivo)`.
        """
        with self._lock:
            if self._state != BackupState.RUNNING:
                return False, "Nessun backup in esecuzione da annullare."
            self._state = BackupState.CANCELLING

        log_event("WARNING", "BackupService.CancelBackup", "Richiesta annullamento backup inviata al motore.")
        self.StatusChanged.emit("CANCELLING", "Richiesta annullamento in corso...")
        if self._current_engine:
            self._current_engine.cancel()
        return True, "Richiesta di annullamento inviata."

    def GetStatus(self) -> dt.Tuple[dt.Str, dt.Double, dt.Str, dt.Str, dt.Str, dt.Str]:
        """Metodo D-Bus: restituisce una fotografia istantanea dello stato e avanzamento.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Tupla `(stato, percentuale, file_corrente, velocita, eta, id_profilo_attivo)`.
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

    def ListProfiles(self) -> dt.Str:
        """Metodo D-Bus: elenca tutti i profili salvati serializzati in formato JSON.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Stringa JSON contenente la lista dei profili.
        """
        profiles = self.db.list_profiles()
        return json.dumps([p.to_dict() for p in profiles])

    def SaveProfile(self, profile_json: dt.Str) -> dt.Tuple[dt.Bool, dt.Str]:
        """Metodo D-Bus: salva o aggiorna un profilo ricevuto come stringa JSON.

        # Parametri
        - `profile_json`: Rappresentazione JSON del profilo.

        # Valore di ritorno
        Tupla `(esito_salvataggio, messaggio)`.
        """
        try:
            data = json.loads(profile_json)
            profile = Profile.from_dict(data)
            self.db.save_profile(profile)
            log_event("INFO", "BackupService.SaveProfile", f"Profilo '{profile.id}' salvato via D-Bus.")
            return True, f"Profilo '{profile.name}' salvato con successo."
        except Exception as ex:
            log_event("ERROR", "BackupService.SaveProfile", f"Errore salvataggio profilo via D-Bus: {ex}")
            return False, f"Errore nel salvataggio profilo: {str(ex)}"

    def ListSnapshots(self, profile_id: dt.Str) -> dt.Str:
        """Metodo D-Bus: restituisce in JSON gli snapshot storici registrati per un profilo.

        # Parametri
        - `profile_id`: ID del profilo da filtrare (stringa vuota per tutti i profili).

        # Valore di ritorno
        Stringa JSON con la lista degli snapshot.
        """
        snapshots = self.db.list_snapshots(profile_id if profile_id else None)
        return json.dumps([s.to_dict() for s in snapshots])

    def RestoreSnapshot(
        self, snapshot_id: dt.Str, target_dir: dt.Str, file_list: dt.List[dt.Str]
    ) -> dt.Tuple[dt.Bool, dt.Str]:
        """Metodo D-Bus: ripristina uno snapshot (`rsync`, `borg` o `tar`) in `target_dir`.

        # Parametri
        - `snapshot_id`: ID univoco dello snapshot da ripristinare.
        - `target_dir`: Percorso della directory in cui scrivere i file estratti.
        - `file_list`: Lista opzionale di file specifici da estrarre.

        # Valore di ritorno
        Tupla `(esito_ripristino, messaggio_descrittivo)`.
        """
        snapshot = self.db.get_snapshot(snapshot_id)
        if not snapshot:
            msg = f"Snapshot con ID '{snapshot_id}' non trovato."
            log_event("ERROR", "BackupService.RestoreSnapshot", msg)
            self.db.log(snapshot_id, "ERROR", msg)
            return False, msg

        if snapshot.status != SnapshotStatus.SUCCESS:
            msg = f"Impossibile ripristinare uno snapshot con stato '{snapshot.status.value}'."
            log_event("ERROR", "BackupService.RestoreSnapshot", msg)
            self.db.log(snapshot_id, "ERROR", msg)
            return False, msg

        engine = _instantiate_engine(snapshot.engine)
        if not engine.is_available():
            msg = f"Motore {snapshot.engine.value} non disponibile per il ripristino."
            log_event("ERROR", "BackupService.RestoreSnapshot", msg)
            self.db.log(snapshot_id, "ERROR", msg)
            return False, msg

        start_msg = log_event(
            "INFO",
            "BackupService.RestoreSnapshot",
            f"Avvio ripristino snapshot '{snapshot_id}' [{snapshot.engine.value}] verso '{target_dir}'.",
        )
        self.db.log(snapshot_id, "INFO", start_msg)

        success = engine.restore(snapshot, target_dir, list(file_list) if file_list else None)
        if success:
            ok_msg = f"Ripristino completato con successo in '{target_dir}'."
            formatted = log_event("INFO", "BackupService.RestoreSnapshot", ok_msg)
            self.db.log(snapshot_id, "INFO", formatted)
            return True, ok_msg

        err_msg = "Ripristino fallito. Controlla i permessi o l'integrità dell'archivio."
        formatted_err = log_event("ERROR", "BackupService.RestoreSnapshot", err_msg)
        self.db.log(snapshot_id, "ERROR", formatted_err)
        return False, err_msg

    def StopDaemon(self) -> dt.Tuple[dt.Bool, dt.Str]:
        """Metodo D-Bus: arresta in modo pulito il ciclo di eventi del demone Vindex.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Tupla `(True, messaggio_arresto)`.
        """
        log_event("INFO", "BackupService.StopDaemon", "Richiesta di arresto demone ricevuta via D-Bus.")

        def _stop() -> None:
            """Thread ausiliario che chiude l'EventLoop dopo l'invio della risposta D-Bus."""
            time.sleep(0.3)
            if self._loop is not None:
                self._loop.quit()
            else:
                sys.exit(0)

        threading.Thread(target=_stop, daemon=True).start()
        return True, "Demone in fase di arresto."

    def _run_backup_job(self, profile: Profile) -> None:
        """Esegue l'operazione di backup in background e aggiorna database e segnali D-Bus.

        # Parametri
        - `profile`: Oggetto `Profile` da eseguire.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        now_dt = datetime.now()
        snapshot_id = f"snap-{now_dt.strftime('%Y%m%d-%H%M%S')}"

        init_line = log_event(
            "INFO",
            "BackupService._run_backup_job",
            f"Avvio backup '{snapshot_id}' per profilo '{profile.name}' "
            f"(motore: {profile.engine.value}) verso '{profile.destination_path}'.",
        )
        self.db.log(snapshot_id, "INFO", init_line)

        engine = _instantiate_engine(profile.engine)
        with self._lock:
            self._current_engine = engine

        def progress_cb(prog: BackupProgress) -> None:
            """Callback interna di inoltro avanzamento verso stato condiviso e segnale D-Bus."""
            with self._lock:
                self._current_progress = prog
            self.ProgressUpdated.emit(
                float(prog.percentage),
                str(prog.current_file),
                str(prog.speed),
                str(prog.eta),
            )

        try:
            snapshot = engine.backup(profile, snapshot_id, progress_cb)
            self.db.save_snapshot(snapshot)

            success = snapshot.status == SnapshotStatus.SUCCESS
            summary = (
                f"Stato: {snapshot.status.value} | "
                f"File: {snapshot.total_files} | "
                f"Durata: {snapshot.duration_seconds}s"
            )
            if profile.engine == EngineType.TAR:
                log_file = Path(profile.destination_path).expanduser().resolve() / "snapshots" / f"{snapshot.id}.log"
                summary += f" | Log: {log_file}"
            if snapshot.error_message:
                summary += f" | Errore: {snapshot.error_message}"

            end_line = log_event(
                "INFO" if success else "ERROR",
                "BackupService._run_backup_job",
                f"Backup '{snapshot.id}' terminato -> {summary}",
            )
            self.db.log(snapshot.id, "INFO" if success else "ERROR", end_line)
            self.BackupCompleted.emit(snapshot.id, success, summary)
        except Exception as ex:
            err_line = log_event(
                "ERROR",
                "BackupService._run_backup_job",
                f"Eccezione non gestita durante il backup '{snapshot_id}': {ex}",
            )
            failed_snap = Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=profile.engine,
                timestamp=datetime.now(timezone.utc).isoformat(),
                status=SnapshotStatus.FAILED,
                error_message=str(ex),
            )
            self.db.save_snapshot(failed_snap)
            self.db.log(snapshot_id, "ERROR", err_line)
            self.BackupCompleted.emit(snapshot_id, False, str(ex))
        finally:
            with self._lock:
                self._state = BackupState.IDLE
                self._active_profile_id = ""
                self._current_engine = None
                self._current_progress = BackupProgress()
            self.StatusChanged.emit("IDLE", "In attesa di nuovi comandi.")


def run_daemon() -> None:
    """Registra `BackupService` sul Session Bus D-Bus ed entra nel ciclo di eventi principale.

    # Parametri
    Nessun parametro richiesto.

    # Valore di ritorno
    Nessun valore di ritorno.
    """
    log_event("INFO", "service.run_daemon", "Avvio di Vindex Backup Service...")

    bus = SessionMessageBus()
    service = BackupService()

    bus.publish_object(DBUS_OBJECT_PATH, service)
    bus.register_service(DBUS_SERVICE_NAME)

    log_event(
        "INFO",
        "service.run_daemon",
        f"Servizio D-Bus Vindex registrato su {DBUS_SERVICE_NAME} ({DBUS_OBJECT_PATH}).",
    )

    loop = EventLoop()
    service._loop = loop
    try:
        loop.run()
    except (KeyboardInterrupt, SystemExit):
        log_event("INFO", "service.run_daemon", "Arresto demone Vindex completato.")


def main() -> None:
    """Punto d'ingresso CLI per l'esecuzione diretta del demone Vindex.

    # Parametri
    Nessun parametro richiesto.

    # Valore di ritorno
    Nessun valore di ritorno.
    """
    run_daemon()


if __name__ == "__main__":
    main()
