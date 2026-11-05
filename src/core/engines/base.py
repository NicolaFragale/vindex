"""Abstract base class for all Vindex backup engines."""

from __future__ import annotations
import abc
import threading
from typing import Callable, List, Optional
from core.models import BackupProgress, Profile, Snapshot


class AbstractBackupEngine(abc.ABC):
    """Abstract interface for pluggable backup engines."""

    def __init__(self) -> None:
        self._cancel_requested = threading.Event()
        self._current_process = None

    @classmethod
    @abc.abstractmethod
    def is_available(cls) -> bool:
        """Check if required system binaries/dependencies for this engine are present."""
        pass

    @abc.abstractmethod
    def backup(
        self,
        profile: Profile,
        snapshot_id: str,
        progress_cb: Optional[Callable[[BackupProgress], None]] = None,
    ) -> Snapshot:
        """Execute a backup operation.

        Args:
            profile: Profile configuration.
            snapshot_id: Unique ID for the snapshot to be created.
            progress_cb: Optional callback receiving BackupProgress updates.

        Returns:
            Snapshot object populated with execution metrics and status.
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
        """Restore files from a snapshot.

        Args:
            snapshot: Snapshot metadata object to restore from.
            target_dir: Directory where restored files will be written.
            file_list: Optional subset of relative file paths to restore.
            progress_cb: Optional progress callback.

        Returns:
            True if restore succeeded, False otherwise.
        """
        pass

    def cancel(self) -> None:
        """Signal cancellation to the running backup."""
        self._cancel_requested.set()
        if self._current_process:
            try:
                self._current_process.terminate()
            except Exception:
                pass

