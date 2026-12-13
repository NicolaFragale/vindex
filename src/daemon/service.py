"""Servizio Demone unificato (D-Bus + HTTP REST / WebSocket) per Vindex.

Pubblica l'interfaccia D-Bus `org.vindex.BackupService` sul Session Bus utente (per
`vindex-gui` GTK4 e CLI `vindex`) e avvia contestualmente nello stesso processo
`EmbeddedWebServer` (`aiohttp`, default `http://127.0.0.1:8765`), condividendo
l'unica istanza thread-safe `BackupCoordinator`.
"""

import argparse
import json
import sys
from pathlib import Path

# Assicura che src sia nel sys.path
_src_dir = str(Path(__file__).resolve().parent.parent)
if _src_dir not in sys.path:
    sys.path.insert(0, _src_dir)

import threading
import time
from typing import Any, Dict, Optional
from dasbus.connection import SessionMessageBus
from dasbus.loop import EventLoop
from dasbus.server.interface import dbus_interface, dbus_signal
import dasbus.typing as dt
from core.config import get_db_path
from core.db import Database
from core.logger import log_event
from core.models import Profile
from daemon.coordinator import BackupCoordinator
from daemon.web_auth import load_web_daemon_config
from daemon.web_server import EmbeddedWebServer

#: Nome del servizio registrato sul Session Bus D-Bus.
DBUS_SERVICE_NAME: str = "org.vindex.BackupService"

#: Percorso dell'oggetto pubblicato sul Session Bus D-Bus.
DBUS_OBJECT_PATH: str = "/org/vindex/BackupService"


@dbus_interface(DBUS_SERVICE_NAME)
class BackupService:
    """Adattatore D-Bus `org.vindex.BackupService` delegato a `BackupCoordinator`."""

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

    def __init__(
        self,
        db: Optional[Database] = None,
        coordinator: Optional[BackupCoordinator] = None,
    ) -> None:
        """Inizializza l'adattatore D-Bus collegandolo al `BackupCoordinator` condiviso.

        # Parametri
        - `db`: Istanza `Database` opzionale (retrocompatibilità con i test esistenti).
        - `coordinator`: Istanza `BackupCoordinator` opzionale condivisa con il server Web.
        """
        if coordinator is not None:
            self.coordinator: BackupCoordinator = coordinator
        else:
            effective_db = db or Database(get_db_path())
            self.coordinator = BackupCoordinator(db=effective_db)

        self.db: Database = self.coordinator.db
        self._loop: Optional[EventLoop] = None
        self.coordinator.subscribe(self._on_coordinator_event)

    @property
    def _worker_thread(self) -> Optional[threading.Thread]:
        """Espone il riferimento al worker thread attivo del coordinatore (compatibilità test)."""
        return self.coordinator._worker_thread

    def _on_coordinator_event(self, event_type: str, payload: Dict[str, Any]) -> None:
        """Traduce gli eventi interni del `BackupCoordinator` nei segnali D-Bus corrispondenti.

        # Parametri
        - `event_type`: Tipo di evento emesso dal coordinatore.
        - `payload`: Dizionario dati dell'evento.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if event_type == "progress_updated":
            self.ProgressUpdated.emit(
                float(payload.get("percentage", 0.0)),
                str(payload.get("current_file", "")),
                str(payload.get("speed", "")),
                str(payload.get("eta", "")),
            )
        elif event_type == "status_changed":
            self.StatusChanged.emit(
                str(payload.get("state", "IDLE")),
                str(payload.get("message", "")),
            )
        elif event_type == "backup_completed":
            self.BackupCompleted.emit(
                str(payload.get("snapshot_id", "")),
                bool(payload.get("success", False)),
                str(payload.get("summary", "")),
            )

    def StartBackup(self, profile_id: dt.Str) -> dt.Tuple[dt.Bool, dt.Str]:
        """Metodo D-Bus: valida il profilo e avvia una sessione di backup tramite il coordinatore.

        # Parametri
        - `profile_id`: ID del profilo da eseguire (`"default"` se vuoto).

        # Valore di ritorno
        Tupla `(avviato_con_successo, messaggio_descrittivo)`.
        """
        return self.coordinator.start_backup(profile_id)

    def CancelBackup(self) -> dt.Tuple[dt.Bool, dt.Str]:
        """Metodo D-Bus: richiede l'interruzione immediata del backup attualmente in corso.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Tupla `(richiesta_accettata, messaggio_descrittivo)`.
        """
        return self.coordinator.cancel_backup()

    def GetStatus(self) -> dt.Tuple[dt.Str, dt.Double, dt.Str, dt.Str, dt.Str, dt.Str]:
        """Metodo D-Bus: restituisce una fotografia istantanea dello stato e avanzamento.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Tupla `(stato, percentuale, file_corrente, velocita, eta, id_profilo_attivo)`.
        """
        return self.coordinator.get_status_tuple()

    def ListProfiles(self) -> dt.Str:
        """Metodo D-Bus: elenca tutti i profili salvati serializzati in formato JSON.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Stringa JSON contenente la lista dei profili.
        """
        profiles = self.coordinator.list_profiles()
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
            return self.coordinator.save_profile(profile, source_channel="D-Bus")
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
        snapshots = self.coordinator.list_snapshots(profile_id if profile_id else None)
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
        return self.coordinator.restore_snapshot(
            snapshot_id=snapshot_id,
            target_dir=target_dir,
            file_list=list(file_list) if file_list else None,
        )

    def StopDaemon(self) -> dt.Tuple[dt.Bool, dt.Str]:
        """Metodo D-Bus: arresta in modo pulito il ciclo di eventi del demone Vindex.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Tupla `(True, messaggio_arresto)`.
        """
        return self.coordinator.request_stop_daemon(source_channel="D-Bus")


def run_daemon(
    web_host: Optional[str] = None,
    web_port: Optional[int] = None,
    no_web: bool = False,
) -> None:
    """Avvia `BackupCoordinator`, il server HTTP/WebSocket integrato e il servizio D-Bus.

    # Parametri
    - `web_host`: Override opzionale dell'host HTTP (default da `daemon.json` o `127.0.0.1`).
    - `web_port`: Override opzionale della porta TCP HTTP/WS (default da `daemon.json` o `8765`).
    - `no_web`: Se `True`, disabilita l'avvio del server HTTP/WebSocket integrato.

    # Valore di ritorno
    Nessun valore di ritorno.
    """
    log_event("INFO", "service.run_daemon", "Avvio di Vindex Backup Service (D-Bus + Web GUI)...")

    coordinator = BackupCoordinator()
    web_cfg = load_web_daemon_config()
    if web_host:
        web_cfg.host = web_host
    if web_port is not None:
        web_cfg.port = int(web_port)
    if no_web:
        web_cfg.enabled = False

    web_server: Optional[EmbeddedWebServer] = None
    if web_cfg.enabled:
        try:
            web_server = EmbeddedWebServer(coordinator=coordinator, config=web_cfg)
            web_server.start_in_background()
        except Exception as ex:
            log_event(
                "ERROR",
                "service.run_daemon",
                f"Server Web non avviato ({ex}); il demone prosegue con il solo servizio D-Bus.",
            )
            web_server = None

    loop: Optional[EventLoop] = None
    stop_event = threading.Event()

    def _schedule_graceful_stop() -> None:
        """Pianifica l'arresto asincrono di EventLoop D-Bus o dell'attesa headless."""
        def _stop() -> None:
            time.sleep(0.25)
            stop_event.set()
            if loop is not None:
                loop.quit()

        threading.Thread(target=_stop, daemon=True).start()

    coordinator.set_stop_callback(_schedule_graceful_stop)

    dbus_registered = False
    service: Optional[BackupService] = None
    try:
        bus = SessionMessageBus()
        service = BackupService(coordinator=coordinator)
        bus.publish_object(DBUS_OBJECT_PATH, service)
        bus.register_service(DBUS_SERVICE_NAME)
        dbus_registered = True
        log_event(
            "INFO",
            "service.run_daemon",
            f"Servizio D-Bus Vindex registrato su {DBUS_SERVICE_NAME} ({DBUS_OBJECT_PATH}).",
        )
    except Exception as ex:
        if web_server is None:
            log_event(
                "ERROR",
                "service.run_daemon",
                f"Impossibile registrare D-Bus ({ex}) e server Web disabilitato. Arresto demone.",
            )
            raise
        log_event(
            "WARNING",
            "service.run_daemon",
            f"Session Bus D-Bus non disponibile ({ex}); il demone resta attivo in modalità Web-only su "
            f"http://{web_cfg.host}:{web_server.bound_port}.",
        )

    try:
        if dbus_registered and service is not None:
            loop = EventLoop()
            service._loop = loop
            loop.run()
        else:
            while not stop_event.is_set():
                stop_event.wait(timeout=1.0)
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        if web_server is not None:
            web_server.stop()
        log_event("INFO", "service.run_daemon", "Arresto demone Vindex completato.")


def main() -> None:
    """Punto d'ingresso CLI per `vindex-daemon` con opzioni di binding HTTP/WebSocket.

    # Parametri
    Nessun parametro richiesto (legge `sys.argv`).

    # Valore di ritorno
    Nessun valore di ritorno.
    """
    parser = argparse.ArgumentParser(
        prog="vindex-daemon",
        description="Demone Vindex (servizio D-Bus org.vindex.BackupService + server Web HTTP/WebSocket).",
    )
    parser.add_argument(
        "--web-host",
        default=None,
        help="Indirizzo IP di ascolto per la Web GUI (default: 127.0.0.1, oppure 0.0.0.0 per LAN con Argon2id)",
    )
    parser.add_argument(
        "--web-port",
        type=int,
        default=None,
        help="Porta TCP per HTTP REST, WebSocket e Web GUI (default: 8765)",
    )
    parser.add_argument(
        "--no-web",
        action="store_true",
        help="Disabilita il server HTTP/WebSocket integrato ed espone solo D-Bus",
    )
    args = parser.parse_args()
    run_daemon(web_host=args.web_host, web_port=args.web_port, no_web=args.no_web)


if __name__ == "__main__":
    main()
