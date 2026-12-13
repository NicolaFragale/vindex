"""Modelli dati ed enumerazioni principali per Vindex.

Definisce le strutture dati serializzabili per i profili di backup, gli snapshot,
lo stato di avanzamento in tempo reale e i tipi di motore/compressione supportati.
"""

from __future__ import annotations
import json
from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Dict, List, Optional


class EngineType(str, Enum):
    """Enumerazione dei motori di backup supportati da Vindex."""

    #: Motore rsync incrementale basato su snapshot ad hard-link (`--link-dest`).
    RSYNC = "rsync"
    #: Motore BorgBackup con deduplicazione a blocchi Content-Defined Chunking.
    BORG = "borg"
    #: Motore classico Tar compresso con selezione ricorsiva ad albero.
    TAR = "tar"


class TarCompression(str, Enum):
    """Metodi di compressione supportati dal motore `EngineType.TAR`."""

    #: Compressione GNU Gzip (`.tar.gz`).
    GZ = "gz"
    #: Compressione Bzip2 (`.tar.bz2`).
    BZ2 = "bz2"
    #: Compressione XZ / LZMA2 (`.tar.xz`).
    XZ = "xz"
    #: Compressione Zstandard (`.tar.zst`).
    ZST = "zst"


class BorgCompression(str, Enum):
    """Modalità di compressione supportate dal motore `EngineType.BORG`."""

    #: Selezione automatica veloce LZ4 (default Borg, ideale per uso generale).
    AUTO_LZ4 = "auto,lz4"
    #: Nessuna compressione (ideale per modelli AI `.gguf`/`.safetensors`, video e archivi già compressi).
    NONE = "none"
    #: Compressione Zstandard bilanciata (buon rapporto compressione/velocità).
    ZSTD = "zstd"
    #: Compressione automatica Zstandard (comprime solo blocchi comprimibili).
    AUTO_ZSTD = "auto,zstd"


class BackupState(str, Enum):
    """Stati operativi del servizio di esecuzione dei backup."""

    #: Nessun backup in corso.
    IDLE = "IDLE"
    #: Operazione di backup attualmente in esecuzione.
    RUNNING = "RUNNING"
    #: Richiesta di interruzione inviata al processo di backup attivo.
    CANCELLING = "CANCELLING"
    #: Stato di errore critico del servizio.
    ERROR = "ERROR"


class SnapshotStatus(str, Enum):
    """Esiti finali possibili di una sessione di backup (snapshot)."""

    #: Snapshot completato e verificato con successo.
    SUCCESS = "SUCCESS"
    #: Snapshot completato con avvisi o trasferimento parziale (es. rsync codice 23/24 o borg codice 1).
    PARTIAL = "PARTIAL"
    #: Snapshot interrotto a causa di un errore.
    FAILED = "FAILED"
    #: Snapshot annullato volontariamente dall'utente.
    CANCELLED = "CANCELLED"


@dataclass
class BackupProgress:
    """Rappresenta metriche e stato di avanzamento in tempo reale di un backup.

    # Parametri
    - `percentage`: Percentuale di completamento compresa tra `0.0` e `100.0`.
    - `current_file`: Percorso o nome del file attualmente in elaborazione.
    - `speed`: Velocità stimata di trasferimento/compressione (es. `"42.5 MB/s"`).
    - `eta`: Tempo residuo stimato al completamento (es. `"00:12"`).
    - `bytes_transferred`: Numero totale di byte elaborati finora.
    - `files_transferred`: Numero totale di file elaborati finora.
    """

    percentage: float = 0.0
    current_file: str = ""
    speed: str = ""
    eta: str = ""
    bytes_transferred: int = 0
    files_transferred: int = 0

    def to_dict(self) -> Dict[str, Any]:
        """Converte lo stato di avanzamento in un dizionario serializzabile JSON.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Dizionario contenente tutti i campi di `BackupProgress`.
        """
        return asdict(self)


@dataclass
class Profile:
    """Configurazione persistente di un profilo di backup Vindex.

    # Parametri
    - `id`: Identificativo univoco del profilo (es. `"default"`).
    - `name`: Nome descrittivo leggibile del profilo.
    - `engine`: Motore di backup selezionato (`EngineType`).
    - `source_paths`: Lista dei percorsi sorgente da includere nel backup.
    - `exclude_patterns`: Lista di pattern di esclusione.
    - `destination_path`: Cartella di destinazione degli snapshot/archivi.
    - `include_hidden`: Se `True`, include file e directory nascosti (dotfiles `.`).
    - `options`: Dizionario di opzioni specifiche del motore (es. compressione Tar e regole albero).
    """

    id: str
    name: str
    engine: EngineType = EngineType.RSYNC
    source_paths: List[str] = field(default_factory=list)
    exclude_patterns: List[str] = field(default_factory=list)
    destination_path: str = ""
    include_hidden: bool = False
    options: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Serializza il profilo in un dizionario Python compatibile con JSON.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Dizionario con le proprietà del profilo e `engine` convertito in stringa.
        """
        data = asdict(self)
        data["engine"] = self.engine.value
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Profile:
        """Ricostruisce un'istanza `Profile` a partire da un dizionario.

        # Parametri
        - `data`: Dizionario contenente gli attributi del profilo.

        # Valore di ritorno
        Nuova istanza validata di `Profile`.

        # Errori
        Solleva `KeyError` se mancano campi obbligatori (`id`, `name`) o `ValueError`
        se il valore di `engine` non appartiene a `EngineType`.
        """
        engine = EngineType(data.get("engine", "rsync"))
        return cls(
            id=data["id"],
            name=data["name"],
            engine=engine,
            source_paths=list(data.get("source_paths", [])),
            exclude_patterns=list(data.get("exclude_patterns", [])),
            destination_path=data.get("destination_path", ""),
            include_hidden=bool(data.get("include_hidden", False)),
            options=dict(data.get("options", {})),
        )

    def to_json(self) -> str:
        """Serializza il profilo in una stringa JSON formattata.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Stringa JSON indentata rappresentante il profilo.
        """
        return json.dumps(self.to_dict(), indent=2)

    @classmethod
    def from_json(cls, json_str: str) -> Profile:
        """Deserializza un'istanza `Profile` da una stringa JSON.

        # Parametri
        - `json_str`: Stringa JSON valida contenente la configurazione del profilo.

        # Valore di ritorno
        Istanza `Profile` corrispondente.

        # Errori
        Solleva `json.JSONDecodeError` se la stringa JSON non è sintatticamente valida.
        """
        return cls.from_dict(json.loads(json_str))


@dataclass
class Snapshot:
    """Metadati storici relativi a un singolo snapshot o archivio generato.

    # Parametri
    - `id`: Identificativo univoco dello snapshot (es. `"snap-20261209-113000"`).
    - `profile_id`: Identificativo del profilo che ha generato lo snapshot.
    - `engine`: Motore utilizzato per creare lo snapshot (`EngineType`).
    - `timestamp`: Data e ora ISO-8601 UTC di creazione.
    - `status`: Esito finale dell'operazione (`SnapshotStatus`).
    - `total_files`: Numero complessivo di file inclusi nello snapshot.
    - `total_bytes`: Dimensione complessiva in byte dei dati elaborati.
    - `duration_seconds`: Durata dell'operazione di backup in secondi.
    - `snapshot_ref`: Percorso su disco della cartella snapshot, repo Borg o archivio `.tar.*`.
    - `error_message`: Eventuale messaggio d'errore in caso di fallimento o annullamento.
    """

    id: str
    profile_id: str
    engine: EngineType
    timestamp: str
    status: SnapshotStatus
    total_files: int = 0
    total_bytes: int = 0
    duration_seconds: int = 0
    snapshot_ref: str = ""
    error_message: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Converte lo snapshot in un dizionario compatibile con JSON.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Dizionario con i metadati dello snapshot.
        """
        data = asdict(self)
        data["engine"] = self.engine.value
        data["status"] = self.status.value
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Snapshot:
        """Ricostruisce un'istanza `Snapshot` da un dizionario.

        # Parametri
        - `data`: Dizionario con i campi dello snapshot.

        # Valore di ritorno
        Nuova istanza `Snapshot`.

        # Errori
        Solleva `KeyError` o `ValueError` in caso di campi obbligatori assenti o non validi.
        """
        return cls(
            id=data["id"],
            profile_id=data["profile_id"],
            engine=EngineType(data["engine"]),
            timestamp=data["timestamp"],
            status=SnapshotStatus(data["status"]),
            total_files=int(data.get("total_files", 0)),
            total_bytes=int(data.get("total_bytes", 0)),
            duration_seconds=int(data.get("duration_seconds", 0)),
            snapshot_ref=data.get("snapshot_ref", ""),
            error_message=data.get("error_message"),
        )

    def to_json(self) -> str:
        """Serializza lo snapshot in formato JSON indentato.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Stringa JSON rappresentante lo snapshot.
        """
        return json.dumps(self.to_dict(), indent=2)

    @classmethod
    def from_json(cls, json_str: str) -> Snapshot:
        """Ricostruisce un'istanza `Snapshot` da una stringa JSON.

        # Parametri
        - `json_str`: Stringa JSON valida.

        # Valore di ritorno
        Istanza `Snapshot` deserializzata.

        # Errori
        Solleva `json.JSONDecodeError` in caso di JSON malformato.
        """
        return cls.from_dict(json.loads(json_str))
