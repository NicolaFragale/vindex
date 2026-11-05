"""Tests for SQLite database storage in Vindex."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import tempfile
import unittest
from core.db import Database
from core.models import EngineType, Profile, Snapshot, SnapshotStatus


class TestDatabase(unittest.TestCase):
    def test_database_initialization_and_seeding(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test_history.db"
            db = Database(db_path)

            profiles = db.list_profiles()
            self.assertGreaterEqual(len(profiles), 1)
            self.assertEqual(profiles[0].id, "default")

    def test_save_and_retrieve_profile(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test_history.db"
            db = Database(db_path)

            custom = Profile(
                id="work-profile",
                name="Work Project Backup",
                engine=EngineType.BORG,
                source_paths=["/home/user/Work"],
                exclude_patterns=["node_modules/*"],
                destination_path="/run/media/user/Disk/vindex_borg",
                include_hidden=True,
            )
            db.save_profile(custom)

            retrieved = db.get_profile("work-profile")
            self.assertIsNotNone(retrieved)
            self.assertEqual(retrieved.name, "Work Project Backup")
            self.assertEqual(retrieved.engine, EngineType.BORG)
            self.assertEqual(retrieved.destination_path, "/run/media/user/Disk/vindex_borg")

    def test_save_and_retrieve_snapshot(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test_history.db"
            db = Database(db_path)

            snap = Snapshot(
                id="snap-1",
                profile_id="default",
                engine=EngineType.RSYNC,
                timestamp="2026-11-04T20:00:00Z",
                status=SnapshotStatus.SUCCESS,
                total_files=100,
                total_bytes=50000,
                duration_seconds=12,
                snapshot_ref="/tmp/snap-1",
            )
            db.save_snapshot(snap)

            retrieved = db.get_snapshot("snap-1")
            self.assertIsNotNone(retrieved)
            self.assertEqual(retrieved.id, "snap-1")
            self.assertEqual(retrieved.status, SnapshotStatus.SUCCESS)
            self.assertEqual(retrieved.total_files, 100)

            latest = db.get_latest_successful_snapshot("default")
            self.assertIsNotNone(latest)
            self.assertEqual(latest.id, "snap-1")

    def test_sync_snapshots_from_disk(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test_history.db"
            db = Database(db_path)

            dest_dir = Path(tmpdir) / "backups"
            snap_folder = dest_dir / "snapshots" / "snap-20261105-120000"
            snap_folder.mkdir(parents=True, exist_ok=True)
            (snap_folder / "file.txt").write_text("dummy test data")

            profile = Profile(
                id="disk-test",
                name="Disk Test",
                engine=EngineType.RSYNC,
                source_paths=[],
                destination_path=str(dest_dir),
            )
            db.save_profile(profile)

            # Sync from disk
            count = db.sync_snapshots_from_disk()
            self.assertGreaterEqual(count, 1)

            retrieved = db.get_snapshot("snap-20261105-120000")
            self.assertIsNotNone(retrieved)
            self.assertEqual(retrieved.status, SnapshotStatus.SUCCESS)
            self.assertGreaterEqual(retrieved.total_files, 1)

    def test_logs_recording_and_retrieval(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test_history.db"
            db = Database(db_path)

            db.log(None, "INFO", "Avvio del sistema Vindex.")
            db.log("snap-pending", "INFO", "Operazione in corso.")
            
            logs = db.list_logs()
            self.assertEqual(len(logs), 2)
            self.assertIn("Vindex", logs[1]["message"])
            self.assertIn("snap-pending", logs[0]["message"])


if __name__ == "__main__":
    unittest.main()
