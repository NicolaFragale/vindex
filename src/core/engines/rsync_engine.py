"""Motore di backup Rsync incrementale con adattamento automatico al filesystem di destinazione.

Supporta snapshot incrementali ad hard-link (`--link-dest`) su filesystem POSIX (`ext4`, `btrfs`,
`xfs`, `zfs`) e adattamento automatico dei flag su filesystem non-POSIX (`exfat`, `vfat`, `ntfs`),
con lettura concorrente non bloccante di `stdout`/`stderr`, parsing in tempo reale di
`--info=progress2` (separato da `\\r` e `\\n`) e classificazione strutturata degli errori.
"""

from __future__ import annotations
import codecs
import os
import re
import select
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional, Pattern, Tuple
from core.engines.base import AbstractBackupEngine
from core.filesystem import DestinationAnalysis, analyze_destination
from core.logger import log_event
from core.models import (
    BackupProgress,
    EngineType,
    Profile,
    Snapshot,
    SnapshotStatus,
)


class RsyncEngine(AbstractBackupEngine):
    """Esegue backup incrementali trasparenti su filesystem tramite `rsync`."""

    #: Espressione regolare per l'estrazione delle metriche dallo stream `rsync --info=progress2`.
    PROGRESS_REGEX: Pattern[str] = re.compile(
        r"([\d,\.]+)\s+(\d+)%\s+([\d\.]+[A-Za-z]+/s)\s+([\d:]+)"
    )

    #: Espressione regolare opzionale per estrarre il contatore `xfr#N` da `--info=progress2`.
    XFR_REGEX: Pattern[str] = re.compile(r"xfr#(\d+)")

    #: Numero massimo di righe di `stderr` conservate in memoria per il riepilogo diagnostico.
    MAX_STDERR_LINES: int = 500

    @classmethod
    def is_available(cls) -> bool:
        """Verifica se il binario `rsync` è installato nel `PATH` di sistema.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        `True` se `rsync` è disponibile, `False` altrimenti.
        """
        return shutil.which("rsync") is not None

    @classmethod
    def parse_progress_line(cls, line: str) -> Optional[BackupProgress]:
        """Estrae un oggetto `BackupProgress` da una riga emessa da `rsync --info=progress2`.

        # Parametri
        - `line`: Riga singola (già privata di `\\r`/`\\n`) proveniente da `stdout` di `rsync`.

        # Valore di ritorno
        Istanza `BackupProgress` se la riga contiene metriche valide, altrimenti `None`.
        """
        match = cls.PROGRESS_REGEX.search(line)
        if not match:
            return None
        raw_bytes, pct, speed, eta = match.groups()
        digits_only = re.sub(r"[^\d]", "", raw_bytes)
        b_val = int(digits_only) if digits_only else 0
        xfr_match = cls.XFR_REGEX.search(line)
        files_val = int(xfr_match.group(1)) if xfr_match else 0
        return BackupProgress(
            percentage=float(pct),
            speed=speed,
            eta=eta,
            bytes_transferred=b_val,
            files_transferred=files_val,
        )

    @classmethod
    def build_rsync_flags(
        cls,
        analysis: DestinationAnalysis,
        profile: Profile,
        exclude_file: Path,
        prev_snapshot: Optional[Path] = None,
    ) -> List[str]:
        """Costruisce i flag `rsync` ottimali in base al tipo di filesystem di destinazione.

        - Su filesystem POSIX (`ext4`, `btrfs`, `xfs`, `zfs`, ...): usa `-aHAX --no-owner
          --no-group --delete --numeric-ids --info=progress2` e `--link-dest` se disponibile.
        - Su filesystem non-POSIX (`exfat`, `vfat`, `ntfs`, `ntfs3`, `fuseblk`): disabilita
          `-H`, `-A`, `-X`, `-p`, `-o`, `-g` e `--link-dest`, applica `--modify-window=2` e
          gestisce i symlink tramite `--copy-links` o `--no-links` (default sicuro).

        # Parametri
        - `analysis`: Risultato `DestinationAnalysis` del filesystem di destinazione.
        - `profile`: Profilo di backup con eventuali opzioni `rsync_non_posix_symlinks`.
        - `exclude_file`: Percorso del file temporaneo con i pattern di esclusione.
        - `prev_snapshot`: Eventuale directory dello snapshot precedente per `--link-dest`.

        # Valore di ritorno
        Lista completa di argomenti iniziali da passare a `subprocess.Popen`.
        """
        if analysis.is_posix:
            cmd = [
                "rsync",
                "-aHAX",
                "--no-owner",
                "--no-group",
                "--delete",
                "--numeric-ids",
                "--info=progress2",
                f"--exclude-from={exclude_file}",
            ]
            if prev_snapshot and prev_snapshot.exists():
                cmd.append(f"--link-dest={prev_snapshot.resolve()}")
            return cmd

        symlink_mode = str(profile.options.get("rsync_non_posix_symlinks", "skip")).strip().lower()
        symlink_flag = "--copy-links" if symlink_mode == "copy" else "--no-links"
        return [
            "rsync",
            "-rt",
            "--no-perms",
            "--no-owner",
            "--no-group",
            "--modify-window=2",
            "--delete",
            symlink_flag,
            "--info=progress2",
            f"--exclude-from={exclude_file}",
        ]

    @classmethod
    def classify_rsync_outcome(
        cls,
        returncode: int,
        stderr_lines: List[str],
    ) -> Tuple[SnapshotStatus, Optional[str]]:
        """Classifica l'esito finale di `rsync` distinguendo successo, trasferimento parziale ed errori critici.

        Analizza sia il codice di uscita (`0`, `23`, `24`, ecc.) sia i messaggi raccolti da `stderr`
        per identificare cause note: disco pieno (`ENOSPC`), disconnessione USB / errore I/O,
        permessi negati, symlink non supportati e file superiori a 4 GiB su FAT32.

        # Parametri
        - `returncode`: Codice di uscita numerico restituito dal processo `rsync`.
        - `stderr_lines`: Elenco delle righe lette da `stderr` durante l'esecuzione.

        # Valore di ritorno
        Tupla `(SnapshotStatus, messaggio_diagnostico_o_None)`.
        """
        if returncode == 0:
            return SnapshotStatus.SUCCESS, None

        joined = "\n".join(stderr_lines)
        lower = joined.lower()

        causes: List[str] = []
        is_storage_fatal = False

        if "no space left on device" in lower or "enospc" in lower:
            causes.append("spazio su disco esaurito (ENOSPC)")
            is_storage_fatal = True
        if (
            "input/output error" in lower
            or "read-only file system" in lower
            or "no such device" in lower
            or "transport endpoint is not connected" in lower
        ):
            causes.append("dispositivo di destinazione disconnesso o errore I/O")
            is_storage_fatal = True
        if "file too large" in lower:
            causes.append("file oltre il limite 4 GiB del filesystem FAT32")
        if "symlink" in lower and "operation not permitted" in lower:
            causes.append("collegamenti simbolici non supportati dal filesystem di destinazione")
        if "permission denied" in lower:
            causes.append("permessi negati su alcuni file/directory")

        warning_count = sum(1 for ln in stderr_lines if ln.strip())
        causes_text = "; ".join(causes) if causes else (
            stderr_lines[-1].strip() if stderr_lines else f"codice uscita {returncode}"
        )

        if returncode in (23, 24) and not is_storage_fatal:
            n_label = max(warning_count, 1)
            msg = (
                f"Completato con {n_label} avvisi/file saltati (rsync codice {returncode}): "
                f"{causes_text}"
            )
            return SnapshotStatus.PARTIAL, msg

        msg = f"Rsync terminato con errore (codice {returncode}): {causes_text}"
        return SnapshotStatus.FAILED, msg

    def backup(
        self,
        profile: Profile,
        snapshot_id: str,
        progress_cb: Optional[Callable[[BackupProgress], None]] = None,
    ) -> Snapshot:
        """Crea uno snapshot `rsync` atomico adattando automaticamente i flag al filesystem di destinazione.

        Drena concorrentemente `stdout` (suddividendo su `\\r` e `\\n` per `--info=progress2`) e
        `stderr` (in un thread daemon dedicato) per prevenire qualsiasi deadlock della pipe OS.

        # Parametri
        - `profile`: Configurazione del profilo con sorgenti, esclusioni e `include_hidden`.
        - `snapshot_id`: Identificativo univoco dello snapshot (es. `"snap-20261213-120000"`).
        - `progress_cb`: Callback opzionale per la notifica di `BackupProgress`.

        # Valore di ritorno
        Oggetto `Snapshot` popolato con metriche ed esito finale (`SUCCESS`, `PARTIAL`, `FAILED` o `CANCELLED`).
        """
        self._cancel_requested.clear()
        start_time = time.time()
        now_iso = datetime.now(timezone.utc).isoformat()

        dest_root = Path(profile.destination_path).expanduser().resolve()
        snapshots_dir = dest_root / "snapshots"
        try:
            snapshots_dir.mkdir(parents=True, exist_ok=True)
        except OSError as ex:
            err = f"Impossibile accedere alla destinazione '{snapshots_dir}': {ex}"
            log_event("ERROR", "RsyncEngine.backup", err)
            return Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=EngineType.RSYNC,
                timestamp=now_iso,
                status=SnapshotStatus.FAILED,
                error_message=err,
            )

        valid_sources = [
            p for p in profile.source_paths if os.path.exists(os.path.expanduser(p))
        ]
        if not valid_sources:
            err = "Nessun percorso sorgente valido o esistente specificato."
            log_event("ERROR", "RsyncEngine.backup", err)
            return Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=EngineType.RSYNC,
                timestamp=now_iso,
                status=SnapshotStatus.FAILED,
                error_message=err,
            )

        fstype_override = profile.options.get("_test_fstype_override")
        analysis = analyze_destination(
            str(dest_root),
            engine=EngineType.RSYNC,
            source_paths=valid_sources,
            check_oversized=True,
            fstype_override=fstype_override,
        )
        for warn in analysis.warnings:
            log_event("WARNING", "RsyncEngine.backup", warn)

        temp_snap_dir = snapshots_dir / f".incomplete-{snapshot_id}"
        final_snap_dir = snapshots_dir / snapshot_id

        if temp_snap_dir.exists():
            shutil.rmtree(temp_snap_dir, ignore_errors=True)
        temp_snap_dir.mkdir(parents=True, exist_ok=True)

        prev_snapshot = self._find_latest_snapshot(snapshots_dir) if analysis.supports_hardlinks else None

        exclude_file = temp_snap_dir / ".vindex_excludes.txt"
        with open(exclude_file, "w", encoding="utf-8") as ef:
            if not profile.include_hidden:
                for src_p in profile.source_paths:
                    base_src = os.path.basename(os.path.expanduser(src_p).rstrip("/"))
                    if base_src.startswith("."):
                        ef.write(f"+ /{base_src}\n")
                ef.write(".*\n")
            for pattern in profile.exclude_patterns:
                ef.write(f"{pattern}\n")
            ef.write(".incomplete-*\n")

        cmd = self.build_rsync_flags(
            analysis=analysis,
            profile=profile,
            exclude_file=exclude_file,
            prev_snapshot=prev_snapshot,
        )
        cmd.extend([os.path.expanduser(s) for s in valid_sources])
        cmd.append(str(temp_snap_dir))

        log_event(
            "INFO",
            "RsyncEngine.backup",
            f"Avvio rsync per snapshot '{snapshot_id}' (fstype={analysis.fstype}, "
            f"posix={analysis.is_posix}, {len(valid_sources)} sorgenti -> '{final_snap_dir}').",
        )

        total_bytes = 0
        total_files = 0
        status = SnapshotStatus.SUCCESS
        error_msg: Optional[str] = None
        stderr_lines: List[str] = []
        stderr_lock = threading.Lock()

        def _drain_stderr(pipe_stream) -> None:
            """Drena continuamente `stderr` di `rsync` in un thread dedicato evitando deadlock della pipe."""
            try:
                for raw_line in iter(pipe_stream.readline, b""):
                    decoded = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                    if not decoded:
                        continue
                    with stderr_lock:
                        if len(stderr_lines) < self.MAX_STDERR_LINES:
                            stderr_lines.append(decoded)
                    log_event("WARNING", "RsyncEngine.stderr", decoded)
            except Exception:
                pass

        stderr_thread: Optional[threading.Thread] = None

        try:
            self._current_process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )

            if self._current_process.stderr is not None:
                stderr_thread = threading.Thread(
                    target=_drain_stderr,
                    args=(self._current_process.stderr,),
                    name=f"vindex-rsync-stderr-{snapshot_id}",
                    daemon=True,
                )
                stderr_thread.start()

            stdout_pipe = self._current_process.stdout
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            buf = ""

            if stdout_pipe is not None:
                stdout_fd = stdout_pipe.fileno()
                while True:
                    if self._cancel_requested.is_set():
                        self._current_process.terminate()
                        status = SnapshotStatus.CANCELLED
                        error_msg = "Operazione annullata dall'utente."
                        break

                    ready, _, _ = select.select([stdout_fd], [], [], 0.1)
                    if not ready:
                        if self._current_process.poll() is not None:
                            break
                        continue

                    chunk = os.read(stdout_fd, 4096)
                    if not chunk:
                        break

                    text_chunk = decoder.decode(chunk, final=False)
                    buf += text_chunk

                    while True:
                        idx_r = buf.find("\r")
                        idx_n = buf.find("\n")
                        if idx_r == -1 and idx_n == -1:
                            break
                        if idx_r != -1 and (idx_n == -1 or idx_r < idx_n):
                            split_at = idx_r
                        else:
                            split_at = idx_n

                        line = buf[:split_at].strip()
                        buf = buf[split_at + 1 :]
                        if line:
                            prog = self.parse_progress_line(line)
                            if prog is not None:
                                total_bytes = max(total_bytes, prog.bytes_transferred)
                                if prog.files_transferred > 0:
                                    total_files = max(total_files, prog.files_transferred)
                                if progress_cb:
                                    progress_cb(prog)

                tail = (buf + decoder.decode(b"", final=True)).strip()
                if tail:
                    prog = self.parse_progress_line(tail)
                    if prog is not None:
                        total_bytes = max(total_bytes, prog.bytes_transferred)
                        if progress_cb:
                            progress_cb(prog)

            returncode = self._current_process.wait()
            if stderr_thread is not None:
                stderr_thread.join(timeout=5.0)

            if status != SnapshotStatus.CANCELLED:
                with stderr_lock:
                    collected_stderr = list(stderr_lines)
                status, error_msg = self.classify_rsync_outcome(returncode, collected_stderr)
                if status == SnapshotStatus.PARTIAL:
                    log_event("WARNING", "RsyncEngine.backup", error_msg or "Trasferimento parziale.")
                elif status == SnapshotStatus.FAILED:
                    log_event("ERROR", "RsyncEngine.backup", error_msg or f"Errore rsync {returncode}.")

        except Exception as ex:
            status = SnapshotStatus.FAILED
            error_msg = str(ex)
            log_event("ERROR", "RsyncEngine.backup", f"Eccezione rsync: {error_msg}")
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

        duration = int(time.time() - start_time)

        if status in (SnapshotStatus.SUCCESS, SnapshotStatus.PARTIAL):
            if exclude_file.exists():
                exclude_file.unlink(missing_ok=True)
            temp_snap_dir.rename(final_snap_dir)
            snapshot_ref = str(final_snap_dir)

            counted_files = 0
            try:
                for _, _, files in os.walk(final_snap_dir):
                    counted_files += len(files)
            except Exception:
                pass
            if counted_files > 0:
                total_files = counted_files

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
                "RsyncEngine.backup",
                f"Snapshot rsync '{snapshot_id}' terminato [{status.value}] "
                f"({total_files} file, durata {duration}s).",
            )
        else:
            shutil.rmtree(temp_snap_dir, ignore_errors=True)
            snapshot_ref = ""

        return Snapshot(
            id=snapshot_id,
            profile_id=profile.id,
            engine=EngineType.RSYNC,
            timestamp=now_iso,
            status=status,
            total_files=total_files,
            total_bytes=total_bytes,
            duration_seconds=duration,
            snapshot_ref=snapshot_ref,
            error_message=error_msg,
        )

    def restore(
        self,
        snapshot: Snapshot,
        target_dir: str,
        file_list: Optional[List[str]] = None,
        progress_cb: Optional[Callable[[BackupProgress], None]] = None,
    ) -> bool:
        """Ripristina una directory snapshot `rsync` (intera o filtrata) in `target_dir`.

        # Parametri
        - `snapshot`: Snapshot da cui copiare i file.
        - `target_dir`: Directory locale di destinazione del ripristino.
        - `file_list`: Lista opzionale di percorsi relativi specifici da ripristinare.
        - `progress_cb`: Callback opzionale di avanzamento.

        # Valore di ritorno
        `True` se `rsync` termina con codice `0`, `False` altrimenti.
        """
        _ = progress_cb
        if not snapshot.snapshot_ref or not os.path.exists(snapshot.snapshot_ref):
            log_event("ERROR", "RsyncEngine.restore", f"Percorso snapshot non trovato: '{snapshot.snapshot_ref}'.")
            return False

        target_path = Path(target_dir).expanduser().resolve()
        target_path.mkdir(parents=True, exist_ok=True)

        snap_path = Path(snapshot.snapshot_ref).resolve()
        analysis = analyze_destination(str(target_path), engine=EngineType.RSYNC)
        if analysis.is_posix:
            cmd = ["rsync", "-aHAX", "--no-owner", "--no-group", "--info=progress2"]
        else:
            cmd = ["rsync", "-rt", "--no-perms", "--no-owner", "--no-group", "--modify-window=2", "--no-links", "--info=progress2"]

        if file_list:
            for item in file_list:
                src_item = snap_path / item.lstrip("/")
                if src_item.exists():
                    cmd.append(str(src_item))
        else:
            cmd.append(f"{snap_path}/")

        cmd.append(f"{target_path}/")

        log_event("INFO", "RsyncEngine.restore", f"Ripristino rsync da '{snap_path}' verso '{target_path}'.")
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            return res.returncode == 0
        except Exception as ex:
            log_event("ERROR", "RsyncEngine.restore", f"Errore ripristino rsync: {ex}")
            return False

    def _find_latest_snapshot(self, snapshots_dir: Path) -> Optional[Path]:
        """Individua la directory snapshot completata più recente da passare a `--link-dest`.

        # Parametri
        - `snapshots_dir`: Cartella `<destinazione>/snapshots` contenente gli snapshot storici.

        # Valore di ritorno
        Percorso `Path` della directory snapshot più recente, oppure `None` se assente.
        """
        if not snapshots_dir.exists():
            return None
        valid_snaps = [
            p
            for p in snapshots_dir.iterdir()
            if p.is_dir() and not p.name.startswith(".")
        ]
        if not valid_snaps:
            return None
        valid_snaps.sort(key=lambda p: p.name, reverse=True)
        return valid_snaps[0]
