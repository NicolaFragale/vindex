"""BorgBackup engine implementing chunk-level deduplication and compression."""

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
from core.models import (
    BackupProgress,
    EngineType,
    Profile,
    Snapshot,
    SnapshotStatus,
)


class BorgEngine(AbstractBackupEngine):
    """Executes deduplicated, compressed backups using BorgBackup."""

    @classmethod
    def is_available(cls) -> bool:
        return shutil.which("borg") is not None

    def _get_repo_path(self, dest_path: str) -> Path:
        resolved = Path(dest_path).expanduser().resolve()
        # If destination is already a borg repo or folder, keep it organized
        if (resolved / "config").exists() and (resolved / "README").exists():
            return resolved
        return resolved / "borg_repo"

    def _ensure_repo_initialized(self, repo_path: Path, encryption: str = "none") -> bool:
        if (repo_path / "config").exists():
            return True
        repo_path.mkdir(parents=True, exist_ok=True)
        init_cmd = ["borg", "init", f"--encryption={encryption}", str(repo_path)]
        try:
            res = subprocess.run(init_cmd, capture_output=True, text=True, check=False)
            return res.returncode == 0
        except Exception:
            return False

    def backup(
        self,
        profile: Profile,
        snapshot_id: str,
        progress_cb: Optional[Callable[[BackupProgress], None]] = None,
    ) -> Snapshot:
        self._cancel_requested.clear()
        start_time = time.time()
        now_iso = datetime.now(timezone.utc).isoformat()

        if not self.is_available():
            return Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=EngineType.BORG,
                timestamp=now_iso,
                status=SnapshotStatus.FAILED,
                error_message="BorgBackup non è installato sul sistema (binario 'borg' non trovato).",
            )

        repo_path = self._get_repo_path(profile.destination_path)
        encryption = profile.options.get("borg_encryption", "none")
        if not self._ensure_repo_initialized(repo_path, encryption=encryption):
            return Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=EngineType.BORG,
                timestamp=now_iso,
                status=SnapshotStatus.FAILED,
                error_message=f"Inizializzazione del repository Borg fallita in {repo_path}.",
            )

        # Build exclude file
        exclude_file = repo_path / f".vindex_excludes_{snapshot_id}.txt"
        with open(exclude_file, "w", encoding="utf-8") as ef:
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
            return Snapshot(
                id=snapshot_id,
                profile_id=profile.id,
                engine=EngineType.BORG,
                timestamp=now_iso,
                status=SnapshotStatus.FAILED,
                error_message="Nessun percorso sorgente valido o esistente specificato.",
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

        status = SnapshotStatus.SUCCESS
        error_msg = None
        total_bytes = 0
        total_files = 0

        # Optional passphrase environment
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

            # Borg outputs progress JSON objects to stderr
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
                stdout_out = self._current_process.stdout.read()
                status = SnapshotStatus.FAILED
                error_msg = f"Borg ha restituito codice errore {returncode}: {stdout_out.strip()}"

        except Exception as ex:
            status = SnapshotStatus.FAILED
            error_msg = str(ex)
        finally:
            self._current_process = None
            if exclude_file.exists():
                exclude_file.unlink(missing_ok=True)

        duration = int(time.time() - start_time)

        # If success, extract archive summary info with borg info --json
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
        if not snapshot.snapshot_ref or "::" not in snapshot.snapshot_ref:
            return False

        target_path = Path(target_dir).expanduser().resolve()
        target_path.mkdir(parents=True, exist_ok=True)

        cmd = ["borg", "extract", snapshot.snapshot_ref]
        if file_list:
            cmd.extend([f.lstrip("/") for f in file_list])

        try:
            res = subprocess.run(
                cmd,
                cwd=str(target_path),
                capture_output=True,
                text=True,
                check=False,
            )
            return res.returncode == 0
        except Exception:
            return False

