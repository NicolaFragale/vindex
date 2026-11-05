"""Tests for Vindex data models."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import unittest
from core.models import (
    BackupProgress,
    BackupState,
    EngineType,
    Profile,
    Snapshot,
    SnapshotStatus,
)


class TestModels(unittest.TestCase):
    def test_profile_serialization(self):
        profile = Profile(
            id="test-profile",
            name="Test Backup",
            engine=EngineType.RSYNC,
            source_paths=["/home/user/Documents", "/home/user/.config"],
            exclude_patterns=[".cache/*", "*.tmp"],
            destination_path="/mnt/backup",
            include_hidden=True,
        )
        p_dict = profile.to_dict()
        self.assertEqual(p_dict["id"], "test-profile")
        self.assertEqual(p_dict["engine"], "rsync")
        self.assertEqual(len(p_dict["source_paths"]), 2)

        reconstructed = Profile.from_dict(p_dict)
        self.assertEqual(reconstructed.id, profile.id)
        self.assertEqual(reconstructed.engine, EngineType.RSYNC)
        self.assertTrue(reconstructed.include_hidden)

    def test_snapshot_serialization(self):
        snap = Snapshot(
            id="snap-20261104-120000",
            profile_id="test-profile",
            engine=EngineType.RSYNC,
            timestamp="2026-11-04T12:00:00Z",
            status=SnapshotStatus.SUCCESS,
            total_files=42,
            total_bytes=1048576,
            duration_seconds=5,
            snapshot_ref="/mnt/backup/snapshots/snap-20261104-120000",
        )
        json_str = snap.to_json()
        reconstructed = Snapshot.from_json(json_str)
        self.assertEqual(reconstructed.id, snap.id)
        self.assertEqual(reconstructed.status, SnapshotStatus.SUCCESS)
        self.assertEqual(reconstructed.total_files, 42)


if __name__ == "__main__":
    unittest.main()
