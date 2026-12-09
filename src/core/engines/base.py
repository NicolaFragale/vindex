"""Classe base astratta per tutti i motori di backup supportati da Vindex."""

from __future__ import annotations
import abc
import subprocess
import threading
from typing import Callable, List, Optional
from core.logger import log_event
from core.models import BackupProgress, Profile, Snapshot


class AbstractBackupEngine(abc.ABC):
    """Interfaccia astratta unificata per i motori di backup pluggable (`rsync`, `borg`, `tar`)."""

    def __init__(self) -> None:
        """Inizializza l'evento thread-safe di annullamento e il riferimento al sottoprocesso attivo.

        # Parametri
        Nessun parametro richiesto.
        """
        self._cancel_requested = threading.Event()
        self._current_process: Optional[subprocess.Popen] = None

    @classmethod
    @abc.abstractmethod
    def is_available(cls) -> bool:
        """Verifica se i binari di sistema richiesti dal motore sono presenti nell'ambiente.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        `True` se il motore è utilizzabile sul sistema corrente, `False` altrimenti.
        """
        pass

    @abc.abstractmethod
    def backup(
        self,
        profile: Profile,
        snapshot_id: str,
        progress_cb: Optional[Callable[[BackupProgress], None]] = None,
    ) -> Snapshot:
        """Esegue un'operazione completa di backup per il profilo indicato.

        # Parametri
        - `profile`: Configurazione del profilo da eseguire.
        - `snapshot_id`: Identificativo univoco assegnato allo snapshot.
        - `progress_cb`: Callback opzionale invocata con aggiornamenti `BackupProgress`.

        # Valore di ritorno
        Istanza `Snapshot` popolata con esito, metriche e percorso dell'archivio/snapshot.
        """
        pass

    @abc.abstractmethod
    def restore(
        self,
        snapshot: Snapshot,
        target_dir: str,
        file_list: Optional[List[str]] = None,
        progress_cb: Optional[Callable[[BackupProgress], None]] = None,
    ) -> bool:
        """Ripristina l'intero snapshot o una selezione di file nella directory di destinazione.

        # Parametri
        - `snapshot`: Metadati dello snapshot da ripristinare.
        - `target_dir`: Directory locale in cui scrivere i file ripristinati.
        - `file_list`: Sottoinsieme opzionale di percorsi relativi da estrarre.
        - `progress_cb`: Callback opzionale di avanzamento.

        # Valore di ritorno
        `True` se il ripristino è stato completato senza errori, `False` altrimenti.
        """
        pass

    def cancel(self) -> None:
        """Segnala la richiesta di annullamento e termina il sottoprocesso di backup attivo.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self._cancel_requested.set()
        log_event(
            "WARNING",
            f"{self.__class__.__name__}.cancel",
            "Segnale di annullamento impostato per l'operazione di backup attiva.",
        )
        if self._current_process:
            try:
                self._current_process.terminate()
            except Exception:
                pass
