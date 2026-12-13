"""Rilevamento del filesystem di destinazione e analisi di compatibilità per i motori di backup.

Fornisce utility per identificare il tipo di filesystem (`ext4`, `btrfs`, `exfat`, `vfat`, `ntfs`, ecc.)
su cui risiede una directory di destinazione, verificare limiti fisici (come il limite di 4 GiB per
singolo file su `vfat`/FAT32) e generare avvisi operativi chiari per i motori `rsync` e `borg`.
"""

from __future__ import annotations
import os
import shutil
import subprocess
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from core.logger import log_event
from core.models import EngineType

#: Filesystem POSIX con supporto completo a permessi, symlink, hard-link e metadati estesi.
POSIX_FILESYSTEMS: Set[str] = {
    "ext2",
    "ext3",
    "ext4",
    "btrfs",
    "xfs",
    "zfs",
    "f2fs",
    "reiserfs",
    "jfs",
    "tmpfs",
    "overlay",
    "apfs",
}

#: Filesystem non-POSIX privi di supporto nativo affidabile per symlink/hard-link/ACL/xattr Linux.
NON_POSIX_FILESYSTEMS: Set[str] = {
    "exfat",
    "vfat",
    "fat",
    "fat32",
    "msdos",
    "ntfs",
    "ntfs3",
    "fuseblk",
}

#: Filesystem privi di journaling (più esposti a corruzione in caso di rimozione improvvisa USB).
NO_JOURNAL_FILESYSTEMS: Set[str] = {
    "exfat",
    "vfat",
    "fat",
    "fat32",
    "msdos",
}

#: Filesystem della famiglia FAT32 con limite fisico di 4 GiB - 1 byte per singolo file.
FAT32_FILESYSTEMS: Set[str] = {
    "vfat",
    "fat",
    "fat32",
    "msdos",
}

#: Dimensione massima di un singolo file su filesystem FAT32 (`4 GiB - 1 byte`).
FAT32_MAX_FILE_SIZE_BYTES: int = (4 * 1024 * 1024 * 1024) - 1


@dataclass
class DestinationAnalysis:
    """Risultato dell'analisi di compatibilità del filesystem di destinazione.

    # Parametri
    - `destination_path`: Percorso della directory di destinazione analizzata.
    - `fstype`: Tipo di filesystem rilevato in minuscolo (es. `"ext4"`, `"exfat"`, `"vfat"`).
    - `is_posix`: `True` se il filesystem supporta metadati POSIX completi (permessi, symlink, hard-link).
    - `supports_hardlinks`: `True` se il filesystem supporta hard-link (`rsync --link-dest`).
    - `supports_symlinks`: `True` se il filesystem supporta collegamenti simbolici POSIX.
    - `has_journaling`: `True` se il filesystem dispone di journaling.
    - `max_file_size_bytes`: Limite massimo per singolo file in byte (es. 4 GiB - 1 su FAT32) o `None`.
    - `warnings`: Elenco di avvisi descrittivi in italiano per log e interfaccia utente.
    - `oversized_files`: Elenco di eventuali file sorgente che superano `max_file_size_bytes`.
    """

    destination_path: str
    fstype: str
    is_posix: bool
    supports_hardlinks: bool
    supports_symlinks: bool
    has_journaling: bool
    max_file_size_bytes: Optional[int] = None
    warnings: List[str] = field(default_factory=list)
    oversized_files: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Converte l'analisi in un dizionario serializzabile JSON.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Dizionario contenente tutte le proprietà dell'analisi.
        """
        return asdict(self)


def _resolve_existing_ancestor(path_str: str) -> Path:
    """Risale dal percorso indicato fino al primo genitore esistente su disco.

    # Parametri
    - `path_str`: Percorso di destinazione (anche non ancora creato su disco).

    # Valore di ritorno
    Percorso `Path` risolto del primo antenato esistente (o `/` come fallback finale).
    """
    raw = Path(path_str).expanduser()
    curr = raw
    try:
        while not curr.exists():
            parent = curr.parent
            if parent == curr:
                break
            curr = parent
        return curr.resolve()
    except OSError:
        return Path("/")


def _detect_fstype_from_proc_mounts(target: Path) -> str:
    """Legge `/proc/mounts` per determinare il tipo di filesystem del mount point più specifico.

    # Parametri
    - `target`: Percorso risolto esistente su disco.

    # Valore di ritorno
    Nome del tipo di filesystem in minuscolo, oppure `"unknown"` se non determinabile.
    """
    mounts_file = Path("/proc/mounts")
    if not mounts_file.is_file():
        return "unknown"

    target_str = str(target)
    best_mount = ""
    best_fstype = "unknown"

    try:
        with open(mounts_file, "r", encoding="utf-8", errors="replace") as mf:
            for line in mf:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mount_point = parts[1].replace("\\040", " ")
                fstype = parts[2].lower()
                if target_str == mount_point or (
                    mount_point == "/"
                    or target_str.startswith(mount_point.rstrip("/") + "/")
                ):
                    if len(mount_point) > len(best_mount):
                        best_mount = mount_point
                        best_fstype = fstype
    except OSError as ex:
        log_event(
            "WARNING",
            "filesystem._detect_fstype_from_proc_mounts",
            f"Impossibile leggere /proc/mounts per '{target}': {ex}",
        )
    return best_fstype


def detect_filesystem_type(path_str: str) -> str:
    """Rileva il tipo di filesystem su cui risiede `path_str`.

    Utilizza `findmnt -n -o FSTYPE -T <percorso>` come metodo primario e ricade su
    `/proc/mounts` se `findmnt` non è disponibile o restituisce errore.

    # Parametri
    - `path_str`: Percorso della directory di destinazione da ispezionare.

    # Valore di ritorno
    Tipo di filesystem normalizzato in minuscolo (es. `"ext4"`, `"exfat"`, `"vfat"`, `"ntfs3"`),
    oppure `"unknown"` se non rilevabile.
    """
    if not path_str or not path_str.strip():
        return "unknown"

    existing = _resolve_existing_ancestor(path_str)

    if shutil.which("findmnt"):
        try:
            res = subprocess.run(
                ["findmnt", "-n", "-o", "FSTYPE", "-T", str(existing)],
                capture_output=True,
                text=True,
                check=False,
                timeout=2,
            )
            if res.returncode == 0:
                fstype = res.stdout.strip().splitlines()[0].strip().lower() if res.stdout.strip() else ""
                if fstype:
                    return fstype
        except Exception as ex:
            log_event(
                "WARNING",
                "filesystem.detect_filesystem_type",
                f"Fallback a /proc/mounts dopo errore findmnt su '{existing}': {ex}",
            )

    return _detect_fstype_from_proc_mounts(existing)


def find_oversized_files(
    source_paths: List[str],
    max_bytes: int = FAT32_MAX_FILE_SIZE_BYTES,
    limit: int = 5,
) -> List[Tuple[str, int]]:
    """Individua file nelle sorgenti che superano la soglia `max_bytes` (es. limite 4 GiB FAT32).

    Non segue i collegamenti simbolici (`followlinks=False`) per evitare loop infiniti e
    si arresta al raggiungimento di `limit` elementi trovati.

    # Parametri
    - `source_paths`: Lista di percorsi file o directory sorgente da scansionare.
    - `max_bytes`: Dimensione massima consentita in byte (default `FAT32_MAX_FILE_SIZE_BYTES`).
    - `limit`: Numero massimo di file eccedenti da raccogliere.

    # Valore di ritorno
    Lista di tuple `(percorso_file, dimensione_in_byte)` dei file che superano `max_bytes`.
    """
    found: List[Tuple[str, int]] = []
    for raw_src in source_paths:
        if len(found) >= limit:
            break
        src = Path(raw_src).expanduser()
        if not src.exists():
            continue
        if src.is_file() and not src.is_symlink():
            try:
                sz = src.stat().st_size
                if sz > max_bytes:
                    found.append((str(src), sz))
            except OSError:
                continue
        elif src.is_dir():
            for root, _, files in os.walk(src, followlinks=False):
                for fname in files:
                    fpath = os.path.join(root, fname)
                    try:
                        st = os.lstat(fpath)
                        if os.path.isfile(fpath) and not os.path.islink(fpath) and st.st_size > max_bytes:
                            found.append((fpath, st.st_size))
                            if len(found) >= limit:
                                return found
                    except OSError:
                        continue
    return found


def analyze_destination(
    destination_path: str,
    engine: EngineType = EngineType.RSYNC,
    source_paths: Optional[List[str]] = None,
    check_oversized: bool = False,
    fstype_override: Optional[str] = None,
) -> DestinationAnalysis:
    """Analizza il filesystem di destinazione e produce flag di compatibilità e avvisi per l'utente.

    # Parametri
    - `destination_path`: Percorso della directory di destinazione configurata.
    - `engine`: Motore di backup selezionato (`EngineType.RSYNC`, `BORG` o `TAR`).
    - `source_paths`: Elenco opzionale dei percorsi sorgente (usato per il controllo file > 4 GiB su FAT32).
    - `check_oversized`: Se `True` e il filesystem è FAT32, scansiona `source_paths` per file > 4 GiB.
    - `fstype_override`: Tipo di filesystem forzato (utile nei test unitari senza mount reale).

    # Valore di ritorno
    Oggetto `DestinationAnalysis` con capacità del filesystem ed eventuali avvisi localizzati.
    """
    fstype = (fstype_override or detect_filesystem_type(destination_path)).lower()
    is_non_posix = fstype in NON_POSIX_FILESYSTEMS
    is_posix = not is_non_posix
    has_journaling = fstype not in NO_JOURNAL_FILESYSTEMS
    is_fat32 = fstype in FAT32_FILESYSTEMS
    max_file_size = FAT32_MAX_FILE_SIZE_BYTES if is_fat32 else None

    warnings: List[str] = []
    oversized_entries: List[Dict[str, Any]] = []

    if engine == EngineType.RSYNC and is_non_posix:
        warnings.append(
            f"Filesystem di destinazione '{fstype}' non POSIX rilevato: Vindex disabiliterà "
            f"automaticamente hard-link (--link-dest), permessi POSIX, ACL, xattr e adatterà "
            f"la gestione dei collegamenti simbolici per evitare errori di copia."
        )
        if is_fat32:
            warnings.append(
                "Filesystem FAT32 (vfat) rilevato: il limite fisico per singolo file è 4 GiB. "
                "File più grandi (es. modelli AI o archivi) falliranno con rsync; valuta BorgBackup o ext4."
            )
            if check_oversized and source_paths:
                oversized = find_oversized_files(source_paths, FAT32_MAX_FILE_SIZE_BYTES)
                for fpath, fsize in oversized:
                    size_gib = fsize / (1024 ** 3)
                    oversized_entries.append({"path": fpath, "size_bytes": fsize})
                    warnings.append(
                        f"File oltre il limite FAT32 (4 GiB): '{Path(fpath).name}' ({size_gib:.2f} GiB)."
                    )

    elif engine == EngineType.BORG and not has_journaling:
        warnings.append(
            f"Filesystem '{fstype}' privo di journaling rilevato per repository BorgBackup: "
            f"ricorda di smontare/rimuovere in sicurezza il disco al termine del backup per "
            f"evitare corruzione del repository. Per backup Linux critici è consigliato ext4."
        )

    return DestinationAnalysis(
        destination_path=destination_path,
        fstype=fstype,
        is_posix=is_posix,
        supports_hardlinks=is_posix,
        supports_symlinks=is_posix,
        has_journaling=has_journaling,
        max_file_size_bytes=max_file_size,
        warnings=warnings,
        oversized_files=oversized_entries,
    )
