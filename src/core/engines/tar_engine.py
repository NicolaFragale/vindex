"""Motore di backup Tar compresso con selezione ricorsiva ad albero e report di log.

Supporta la creazione atomica e il ripristino di archivi `.tar.gz`, `.tar.bz2`,
`.tar.xz` e `.tar.zst` a partire dalla selezione gerarchica `TarTreeSelection`,
generando al termine un file `.log` strutturato accanto all'archivio prodotto.
"""

from __future__ import annotations
import os
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from core.engines.base import AbstractBackupEngine
from core.logger import format_structured_log, log_event
from core.models import (
    BackupProgress,
    EngineType,
    Profile,
    Snapshot,
    SnapshotStatus,
    TarCompression,
)
from core.tar_tree import TarTreeSelection, TarWalkPlan

#: Configurazione per ciascun formato di compressione Tar: (estensione, flag CLI tar, binario compressore).
TAR_COMPRESSION_SPECS: Dict[str, Tuple[str, str, str]] = {
    TarCompression.GZ.value: (".tar.gz", "-z", "gzip"),
    TarCompression.BZ2.value: (".tar.bz2", "-j", "bzip2"),
    TarCompression.XZ.value: (".tar.xz", "-J", "xz"),
    TarCompression.ZST.value: (".tar.zst", "--zstd", "zstd"),
}


def format_human_bytes(num_bytes: int) -> str:
    """Converte un numero di byte in una stringa leggibile con unità di misura binarie.

    # Parametri
    - `num_bytes`: Quantità di byte da formattare.

    # Valore di ritorno
    Stringa formattata (es. `"12.4 MB"` o `"0 B"`).
    """
    if num_bytes <= 0:
        return "0 B"
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(value) < 1024.0:
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} PB"


class TarEngine(AbstractBackupEngine):
    """Esegue backup selettivi e ripristini mediante GNU `tar` con compressione configurabile."""

    @classmethod
    def is_available(cls) -> bool:
        """Verifica se il binario di sistema `tar` è disponibile nell'ambiente corrente.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        `True` se `tar` è presente nel `PATH`, `False` altrimenti.
        """
        return shutil.which("tar") is not None

    @classmethod
    def is_compression_available(cls, compression: str) -> bool:
        """Verifica se `tar` e il compressore richiesto (`gzip`, `bzip2`, `xz`, `zstd`) sono installati.

        # Parametri
        - `compression`: Codice del metodo di compressione (`"gz"`, `"bz2"`, `"xz"`, `"zst"`).

        # Valore di ritorno
        `True` se sia `tar` sia il binario di compressione corrispondente sono presenti nel `PATH`.
        """
        if not cls.is_available():
            return False
        spec = TAR_COMPRESSION_SPECS.get(compression)
        if not spec:
            return False
        _, _, binary = spec
        return shutil.which(binary) is not None

    @classmethod
    def get_compression_spec(cls, profile: Profile) -> Tuple[str, str, str, str]:
        """Estrae dal profilo i dettagli del metodo di compressione Tar configurato.

        # Parametri
        - `profile`: Profilo di backup contenente `options["tar_compression"]`.

        # Valore di ritorno
        Tupla `(codice_compressione, estensione_file, flag_tar, binario_richiesto)`.
        """
        raw_comp = str((profile.options or {}).get("tar_compression", TarCompression.GZ.value)).lower()
        if raw_comp not in TAR_COMPRESSION_SPECS:
            raw_comp = TarCompression.GZ.value
        ext, flag, binary = TAR_COMPRESSION_SPECS[raw_comp]
        return raw_comp, ext, flag, binary

    def backup(
        self,
        profile: Profile,
        snapshot_id: str,
        progress_cb: Optional[Callable[[BackupProgress], None]] = None,
    ) -> Snapshot:
        """Esegue il backup Tar compresso della directory radice secondo la selezione ad albero.

        Genera l'archivio `.tar.<ext>` in modo atomico nella directory `<destination_path>/snapshots/`
        e produce contestualmente il file `<snapshot_id>.log` con il registro completo dell'operazione.

        # Parametri
        - `profile`: Configurazione del profilo con radice, metodo di compressione e regole albero.
        - `snapshot_id`: Identificativo univoco dello snapshot, con prefisso del nome progetto
          (es. `"thalos-snap-20261209-113000"` -> archivio `thalos-snap-20261209-113000.tar.bz2`).
        - `progress_cb`: Callback opzionale invocata ad ogni avanzamento per aggiornare GUI/D-Bus.

        # Valore di ritorno
        Oggetto `Snapshot` popolato con stato, metriche, percorso dell'archivio ed eventuali errori.
        """
        self._cancel_requested.clear()
        start_time = time.time()
        now_iso = datetime.now(timezone.utc).isoformat()
        exec_logs: List[str] = []

        def record_log(level: str, method_ctx: str, msg: str) -> None:
            """Aggiunge una riga formattata sia al logger di sistema sia al buffer del file .log."""
            line = log_event(level, method_ctx, msg)
            exec_logs.append(line)

        comp_code, ext, comp_flag, comp_binary = self.get_compression_spec(profile)
        dest_root = Path(profile.destination_path).expanduser().resolve()
        snapshots_dir = dest_root / "snapshots"
        snapshots_dir.mkdir(parents=True, exist_ok=True)

        final_archive_path = snapshots_dir / f"{snapshot_id}{ext}"
        temp_archive_path = snapshots_dir / f".incomplete-{snapshot_id}{ext}"
        log_file_path = snapshots_dir / f"{snapshot_id}.log"

        record_log(
            "INFO",
            "TarEngine.backup",
            f"Avvio sessione Tar '{snapshot_id}' per profilo '{profile.name}' "
            f"(compressione: tar.{comp_code}, destinazione: '{final_archive_path}').",
        )

        if not self.is_available():
            err = "Il binario 'tar' non è installato sul sistema."
            record_log("ERROR", "TarEngine.backup", err)
            self._write_result_log_file(
                log_file_path=log_file_path,
                snapshot_id=snapshot_id,
                profile=profile,
                comp_code=comp_code,
                archive_path=final_archive_path,
                status=SnapshotStatus.FAILED,
                duration=0,
                archive_bytes=0,
                plan=None,
                exec_logs=exec_logs,
                error_msg=err,
            )
            return Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=EngineType.TAR,
                timestamp=now_iso,
                status=SnapshotStatus.FAILED,
                error_message=err,
            )

        if not self.is_compression_available(comp_code):
            err = f"Il compressore '{comp_binary}' richiesto per 'tar.{comp_code}' non è installato nel sistema."
            record_log("ERROR", "TarEngine.backup", err)
            self._write_result_log_file(
                log_file_path=log_file_path,
                snapshot_id=snapshot_id,
                profile=profile,
                comp_code=comp_code,
                archive_path=final_archive_path,
                status=SnapshotStatus.FAILED,
                duration=0,
                archive_bytes=0,
                plan=None,
                exec_logs=exec_logs,
                error_msg=err,
            )
            return Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=EngineType.TAR,
                timestamp=now_iso,
                status=SnapshotStatus.FAILED,
                error_message=err,
            )

        # Costruzione del piano di scansione selettiva
        selection = TarTreeSelection.from_profile(profile)
        try:
            plan = selection.build_walk_plan(exclude_patterns=profile.exclude_patterns)
        except Exception as ex:
            err = f"Errore nella scansione della directory radice: {ex}"
            record_log("ERROR", "TarEngine.backup", err)
            self._write_result_log_file(
                log_file_path=log_file_path,
                snapshot_id=snapshot_id,
                profile=profile,
                comp_code=comp_code,
                archive_path=final_archive_path,
                status=SnapshotStatus.FAILED,
                duration=int(time.time() - start_time),
                archive_bytes=0,
                plan=None,
                exec_logs=exec_logs,
                error_msg=err,
            )
            return Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=EngineType.TAR,
                timestamp=now_iso,
                status=SnapshotStatus.FAILED,
                error_message=err,
            )

        if not plan.included_arcnames:
            err = "Nessun file o directory attivo selezionato nell'albero per l'archiviazione Tar."
            record_log("WARNING", "TarEngine.backup", err)
            self._write_result_log_file(
                log_file_path=log_file_path,
                snapshot_id=snapshot_id,
                profile=profile,
                comp_code=comp_code,
                archive_path=final_archive_path,
                status=SnapshotStatus.FAILED,
                duration=int(time.time() - start_time),
                archive_bytes=0,
                plan=plan,
                exec_logs=exec_logs,
                error_msg=err,
            )
            return Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=EngineType.TAR,
                timestamp=now_iso,
                status=SnapshotStatus.FAILED,
                error_message=err,
            )

        record_log(
            "INFO",
            "TarEngine.backup",
            f"Scansione albero completata: radice='{plan.root_path}', file inclusi={plan.total_files}, "
            f"cartelle incluse={plan.total_dirs}, dimensione originale={format_human_bytes(plan.total_bytes)}, "
            f"rami/file esclusi={len(plan.excluded_rel_paths)}.",
        )

        if temp_archive_path.exists():
            temp_archive_path.unlink(missing_ok=True)

        status = SnapshotStatus.SUCCESS
        error_msg: Optional[str] = None
        manifest_fd, manifest_path_str = tempfile.mkstemp(
            prefix=f".vindex_tar_manifest_{snapshot_id}_",
            dir=str(snapshots_dir),
        )
        manifest_path = Path(manifest_path_str)

        try:
            with os.fdopen(manifest_fd, "wb") as mf:
                for arcname in plan.included_arcnames:
                    mf.write(arcname.encode("utf-8", errors="surrogateescape") + b"\0")

            cmd = [
                "tar",
                "--create",
                comp_flag,
                "--verbose",
                "--file",
                str(temp_archive_path),
                "-C",
                str(plan.root_path.parent),
                "--no-recursion",
                "--null",
                "--verbatim-files-from",
                "-T",
                str(manifest_path),
            ]

            record_log(
                "INFO",
                "TarEngine.backup",
                f"Esecuzione processo GNU tar con compressione '{comp_flag}' su {len(plan.included_arcnames)} voci.",
            )

            self._current_process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )

            total_entries = max(1, len(plan.included_arcnames))
            processed_entries = 0
            processed_files = 0
            processed_bytes = 0

            if self._current_process.stdout is not None:
                for raw_line in self._current_process.stdout:
                    if self._cancel_requested.is_set():
                        self._current_process.terminate()
                        status = SnapshotStatus.CANCELLED
                        error_msg = "Operazione di archiviazione Tar annullata dall'utente."
                        record_log("WARNING", "TarEngine.backup", error_msg)
                        break

                    entry_line = raw_line.rstrip("\r\n").rstrip("/")
                    processed_entries += 1
                    if entry_line in plan.file_sizes:
                        processed_files += 1
                        processed_bytes += plan.file_sizes[entry_line]

                    if progress_cb:
                        elapsed = max(0.001, time.time() - start_time)
                        if plan.total_bytes > 0:
                            pct = min(99.9, (processed_bytes / plan.total_bytes) * 100.0)
                        else:
                            pct = min(99.9, (processed_entries / total_entries) * 100.0)

                        bps = processed_bytes / elapsed
                        speed_str = f"{format_human_bytes(int(bps))}/s" if processed_bytes > 0 else "--"
                        if bps > 0 and plan.total_bytes > processed_bytes:
                            rem_sec = int((plan.total_bytes - processed_bytes) / bps)
                            eta_str = f"{rem_sec // 60:02d}:{rem_sec % 60:02d}"
                        else:
                            eta_str = "00:00"

                        progress_cb(
                            BackupProgress(
                                percentage=round(pct, 1),
                                current_file=entry_line,
                                speed=speed_str,
                                eta=eta_str,
                                bytes_transferred=processed_bytes,
                                files_transferred=processed_files,
                            )
                        )

            returncode = self._current_process.wait()
            stderr_output = ""
            if self._current_process.stderr is not None:
                stderr_output = self._current_process.stderr.read().strip()

            # In GNU tar: 0 = successo pieno, 1 = warning non fatale (es. file modificato durante la lettura)
            if status != SnapshotStatus.CANCELLED:
                if returncode not in (0, 1):
                    status = SnapshotStatus.FAILED
                    error_msg = f"GNU tar terminato con codice errore {returncode}: {stderr_output}"
                    record_log("ERROR", "TarEngine.backup", error_msg)
                elif returncode == 1 and stderr_output:
                    record_log(
                        "WARNING",
                        "TarEngine.backup",
                        f"Avviso non bloccante da GNU tar (codice 1): {stderr_output}",
                    )

        except Exception as ex:
            status = SnapshotStatus.FAILED
            error_msg = f"Eccezione imprevista durante l'esecuzione di Tar: {ex}"
            record_log("ERROR", "TarEngine.backup", error_msg)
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
            manifest_path.unlink(missing_ok=True)

        duration = int(time.time() - start_time)
        archive_bytes = 0

        if status == SnapshotStatus.SUCCESS and temp_archive_path.exists():
            temp_archive_path.rename(final_archive_path)
            try:
                archive_bytes = final_archive_path.stat().st_size
            except OSError:
                archive_bytes = 0
            snapshot_ref = str(final_archive_path)

            if progress_cb:
                progress_cb(
                    BackupProgress(
                        percentage=100.0,
                        current_file=final_archive_path.name,
                        speed="--",
                        eta="00:00",
                        bytes_transferred=plan.total_bytes,
                        files_transferred=plan.total_files,
                    )
                )

            record_log(
                "INFO",
                "TarEngine.backup",
                f"Archivio Tar completato con successo: '{final_archive_path}' "
                f"(dimensione compressa: {format_human_bytes(archive_bytes)}, durata: {duration}s, "
                f"log salvato in: '{log_file_path}').",
            )
        else:
            temp_archive_path.unlink(missing_ok=True)
            snapshot_ref = ""

        self._write_result_log_file(
            log_file_path=log_file_path,
            snapshot_id=snapshot_id,
            profile=profile,
            comp_code=comp_code,
            archive_path=final_archive_path,
            status=status,
            duration=duration,
            archive_bytes=archive_bytes,
            plan=plan,
            exec_logs=exec_logs,
            error_msg=error_msg,
        )

        return Snapshot(
            id=snapshot_id,
            profile_id=profile.id,
            engine=EngineType.TAR,
            timestamp=now_iso,
            status=status,
            total_files=plan.total_files if status == SnapshotStatus.SUCCESS else 0,
            total_bytes=plan.total_bytes if status == SnapshotStatus.SUCCESS else 0,
            duration_seconds=duration,
            snapshot_ref=snapshot_ref,
            error_message=error_msg,
        )

    def _write_result_log_file(
        self,
        log_file_path: Path,
        snapshot_id: str,
        profile: Profile,
        comp_code: str,
        archive_path: Path,
        status: SnapshotStatus,
        duration: int,
        archive_bytes: int,
        plan: Optional[TarWalkPlan],
        exec_logs: List[str],
        error_msg: Optional[str],
    ) -> None:
        """Scrive su disco il file `.log` completo del risultato dell'operazione Tar.

        # Parametri
        - `log_file_path`: Percorso del file `.log` da generare accanto all'archivio.
        - `snapshot_id`: Identificativo dello snapshot.
        - `profile`: Profilo utilizzato per il backup.
        - `comp_code`: Metodo di compressione utilizzato (`"gz"`, `"bz2"`, `"xz"`, `"zst"`).
        - `archive_path`: Percorso finale previsto per l'archivio `.tar.*`.
        - `status`: Esito finale dello snapshot (`SnapshotStatus`).
        - `duration`: Durata complessiva in secondi.
        - `archive_bytes`: Dimensione finale dell'archivio compresso su disco.
        - `plan`: Piano di scansione `TarWalkPlan` con gli elenchi di file inclusi ed esclusi.
        - `exec_logs`: Lista delle righe di log strutturate raccolte durante l'esecuzione.
        - `error_msg`: Messaggio di errore eventuale.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        try:
            ratio_str = "--"
            if plan and plan.total_bytes > 0 and archive_bytes > 0:
                ratio_pct = (archive_bytes / plan.total_bytes) * 100.0
                saving_pct = 100.0 - ratio_pct
                ratio_str = f"{ratio_pct:.1f}% dell'originale (risparmio: {saving_pct:+.1f}%)"

            lines: List[str] = [
                "================================================================================",
                f" VINDEX - RAPPORTO DI BACKUP TAR COMPRESSO ({snapshot_id})",
                "================================================================================",
                f"Data/Ora Generazione : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                f"Profilo              : {profile.name} ({profile.id})",
                f"Motore               : TAR (tar.{comp_code})",
                f"Esito Operazione     : {status.value}",
                f"Radice Sorgente      : {plan.root_path if plan else (profile.options.get('tar_root_path', '--'))}",
                f"Archivio Prodotto    : {archive_path if status == SnapshotStatus.SUCCESS else '--'}",
                f"File di Log          : {log_file_path}",
                f"Includi Dotfiles     : {'Sì' if profile.include_hidden else 'No'}",
                f"Durata               : {duration} secondi",
                f"File Inclusi         : {plan.total_files if plan else 0}",
                f"Cartelle Incluse     : {plan.total_dirs if plan else 0}",
                f"Dimensione Originale : {format_human_bytes(plan.total_bytes) if plan else '0 B'} ({plan.total_bytes if plan else 0} byte)",
                f"Dimensione Archivio  : {format_human_bytes(archive_bytes)} ({archive_bytes} byte)",
                f"Rapporto Compressione: {ratio_str}",
            ]
            if error_msg:
                lines.append(f"Dettaglio Errore     : {error_msg}")

            lines.extend([
                "",
                "--------------------------------------------------------------------------------",
                " REGISTRO EVENTI STRUTTURATO",
                "--------------------------------------------------------------------------------",
            ])
            lines.extend(exec_logs)
            lines.append(
                format_structured_log(
                    "INFO" if status == SnapshotStatus.SUCCESS else "ERROR",
                    "TarEngine._write_result_log_file",
                    f"Generazione report finale completata con stato {status.value}.",
                )
            )

            if plan:
                lines.extend([
                    "",
                    "--------------------------------------------------------------------------------",
                    f" RAMI E FILE ESCLUSI ({len(plan.excluded_rel_paths)})",
                    "--------------------------------------------------------------------------------",
                ])
                if plan.excluded_rel_paths:
                    for ex_p in plan.excluded_rel_paths:
                        lines.append(f" [OFF] {ex_p}")
                else:
                    lines.append(" (Nessun elemento escluso)")

                lines.extend([
                    "",
                    "--------------------------------------------------------------------------------",
                    f" ELEMENTI INCLUSI NELL'ARCHIVIO ({len(plan.included_rel_paths)})",
                    "--------------------------------------------------------------------------------",
                ])
                for inc_p in plan.included_rel_paths:
                    lines.append(f" [ON]  {inc_p}")

            lines.append("")
            log_file_path.write_text("\n".join(lines), encoding="utf-8")
        except Exception as ex:
            log_event(
                "ERROR",
                "TarEngine._write_result_log_file",
                f"Impossibile scrivere il file di log '{log_file_path}': {ex}",
            )

    def restore(
        self,
        snapshot: Snapshot,
        target_dir: str,
        file_list: Optional[List[str]] = None,
        progress_cb: Optional[Callable[[BackupProgress], None]] = None,
    ) -> bool:
        """Estrae un archivio Tar compresso (interamente o selettivamente) in `target_dir`.

        # Parametri
        - `snapshot`: Metadati dello snapshot Tar contenenti `snapshot_ref`.
        - `target_dir`: Directory di destinazione in cui estrarre i file.
        - `file_list`: Sottoinsieme opzionale di percorsi relativi nell'archivio da ripristinare.
        - `progress_cb`: Callback opzionale per notifiche di avanzamento.

        # Valore di ritorno
        `True` se l'estrazione è terminata con codice `0`, `False` in caso di errore.
        """
        if not snapshot.snapshot_ref or not os.path.exists(snapshot.snapshot_ref):
            log_event(
                "ERROR",
                "TarEngine.restore",
                f"Archivio snapshot non trovato per il ripristino: '{snapshot.snapshot_ref}'.",
            )
            return False

        target_path = Path(target_dir).expanduser().resolve()
        target_path.mkdir(parents=True, exist_ok=True)
        archive_path = Path(snapshot.snapshot_ref).resolve()

        # GNU tar rileva automaticamente il compressore (-a / auto-compress in estrazione con -xf)
        cmd = [
            "tar",
            "--extract",
            "--file",
            str(archive_path),
            "-C",
            str(target_path),
        ]
        if file_list:
            cmd.extend([f.lstrip("/") for f in file_list if f.strip()])

        log_event(
            "INFO",
            "TarEngine.restore",
            f"Avvio estrazione archivio '{archive_path}' verso '{target_path}'.",
        )

        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if res.returncode == 0:
                if progress_cb:
                    progress_cb(BackupProgress(percentage=100.0, current_file=archive_path.name))
                log_event(
                    "INFO",
                    "TarEngine.restore",
                    f"Ripristino archivio '{archive_path.name}' completato con successo in '{target_path}'.",
                )
                return True

            log_event(
                "ERROR",
                "TarEngine.restore",
                f"Estrazione Tar fallita (codice {res.returncode}): {res.stderr.strip()}",
            )
            return False
        except Exception as ex:
            log_event(
                "ERROR",
                "TarEngine.restore",
                f"Eccezione durante l'estrazione dell'archivio '{archive_path}': {ex}",
            )
            return False
