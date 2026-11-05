"""Rsync backup engine implementing incremental hard-link snapshots (--link-dest)."""

from __future__ import annotations
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional
from core.engines.base import AbstractBackupEngine
from core.models import (
    BackupProgress,
    EngineType,
    Profile,
    Snapshot,
    SnapshotStatus,
)


class RsyncEngine(AbstractBackupEngine):
    """Executes incremental backups using rsync with --link-dest."""

    PROGRESS_REGEX = re.compile(
        r"^\s*([\d,]+)\s+(\d+)%\s+([\d\.]+[A-Za-z]+/s)\s+([\d:]+)"
    )

    @classmethod
    def is_available(cls) -> bool:
        return shutil.which("rsync") is not None

    def backup(
        self,
        profile: Profile,
        snapshot_id: str,
        progress_cb: Optional[Callable[[BackupProgress], None]] = None,
    ) -> Snapshot:
        self._cancel_requested.clear()
        start_time = time.time()
        now_iso = datetime.now(timezone.utc).isoformat()

        dest_root = Path(profile.destination_path).expanduser().resolve()
        snapshots_dir = dest_root / "snapshots"
        snapshots_dir.mkdir(parents=True, exist_ok=True)

        # Temporary folder for atomic snapshot creation
        temp_snap_dir = snapshots_dir / f".incomplete-{snapshot_id}"
        final_snap_dir = snapshots_dir / snapshot_id

        if temp_snap_dir.exists():
            shutil.rmtree(temp_snap_dir, ignore_errors=True)
        temp_snap_dir.mkdir(parents=True, exist_ok=True)

        # Find the previous completed snapshot for --link-dest
        prev_snapshot = self._find_latest_snapshot(snapshots_dir)

        # Build exclude file
        exclude_file = temp_snap_dir / ".vindex_excludes.txt"
        with open(exclude_file, "w", encoding="utf-8") as ef:
            for pattern in profile.exclude_patterns:
                ef.write(f"{pattern}\n")
            # Always exclude the incomplete directory itself if backing up root
            ef.write(".incomplete-*\n")

        # Build rsync command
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

        # Filter existing source paths
        valid_sources = [
            p for p in profile.source_paths if os.path.exists(os.path.expanduser(p))
        ]
        if not valid_sources:
            return Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=EngineType.RSYNC,
                timestamp=now_iso,
                status=SnapshotStatus.FAILED,
                error_message="Nessun percorso sorgente valido o esistente specificato.",
            )

        cmd.extend([os.path.expanduser(s) for s in valid_sources])
        cmd.append(str(temp_snap_dir))

        total_bytes = 0
        total_files = 0
        status = SnapshotStatus.SUCCESS
        error_msg = None

        try:
            self._current_process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )

            # Parse progress in real time (rsync outputs carriage returns)
            buf = ""
            while True:
                if self._cancel_requested.is_set():
                    self._current_process.terminate()
                    status = SnapshotStatus.CANCELLED
                    error_msg = "Operazione annullata dall'utente."
                    break

                char = self._current_process.stdout.read(1)
                if not char:
                    if self._current_process.poll() is not None:
                        break
                    time.sleep(0.01)
                    continue

                if char in ("\r", "\n"):
                    line = buf.strip()
                    buf = ""
                    if line:
                        match = self.PROGRESS_REGEX.search(line)
                        if match and progress_cb:
                            raw_bytes, pct, speed, eta = match.groups()
                            b_val = int(raw_bytes.replace(",", ""))
                            total_bytes = b_val
                            prog = BackupProgress(
                                percentage=float(pct),
                                speed=speed,
                                eta=eta,
                                bytes_transferred=b_val,
                            )
                            progress_cb(prog)
                else:
                    buf += char

            returncode = self._current_process.wait()

            if status != SnapshotStatus.CANCELLED and returncode not in (0, 24):
                # rsync returncode 24 means some files vanished before being read (common for cache/logs, not fatal)
                stderr_output = self._current_process.stderr.read()
                status = SnapshotStatus.FAILED
                error_msg = f"Rsync uscito con codice errore {returncode}: {stderr_output.strip()}"

        except Exception as ex:
            status = SnapshotStatus.FAILED
            error_msg = str(ex)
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

        if status == SnapshotStatus.SUCCESS:
            # Clean up the exclude file before finalizing
            if exclude_file.exists():
                exclude_file.unlink(missing_ok=True)
            # Atomic rename from incomplete to final snapshot directory
            temp_snap_dir.rename(final_snap_dir)
            snapshot_ref = str(final_snap_dir)

            # Quick file count estimation
            try:
                for _, _, files in os.walk(final_snap_dir):
                    total_files += len(files)
            except Exception:
                pass
        else:
            # Clean up incomplete directory on failure or cancellation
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
        if not snapshot.snapshot_ref or not os.path.exists(snapshot.snapshot_ref):
            return False

        target_path = Path(target_dir).expanduser().resolve()
        target_path.mkdir(parents=True, exist_ok=True)

        snap_path = Path(snapshot.snapshot_ref).resolve()

        cmd = ["rsync", "-aHAX", "--no-owner", "--no-group", "--info=progress2"]

        if file_list:
            for item in file_list:
                src_item = snap_path / item.lstrip("/")
                if src_item.exists():
                    cmd.append(str(src_item))
        else:
            cmd.append(f"{snap_path}/")

        cmd.append(f"{target_path}/")

        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            return res.returncode == 0
        except Exception:
            return False

    def _find_latest_snapshot(self, snapshots_dir: Path) -> Optional[Path]:
        """Finds the most recent valid snapshot directory for hard-linking."""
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
