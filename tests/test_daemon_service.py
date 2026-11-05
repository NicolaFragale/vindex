"""Tests for BackupService daemon methods and logic."""

import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from core.db import Database
from core.models import EngineType, Profile
from daemon.service import BackupService


class TestBackupService(unittest.TestCase):
    def test_backup_service_lifecycle_and_methods(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test_daemon.db"
            db = Database(db_path)

            dest_dir = Path(tmpdir) / "dest"
            dest_dir.mkdir()
            src_dir = Path(tmpdir) / "src"
            src_dir.mkdir()
            (src_dir / "sample.txt").write_text("Dato di prova per test demone")

            prof = Profile(
                id="test-daemon-prof",
                name="Profilo Daemon",
                engine=EngineType.RSYNC,
                source_paths=[str(src_dir)],
                destination_path=str(dest_dir),
            )
            db.save_profile(prof)

            service = BackupService(db)

            # 1. Test GetStatus initially
            state, pct, curr_file, speed, eta, active_prof = service.GetStatus()
            self.assertEqual(state, "IDLE")
            self.assertEqual(active_prof, "")

            # 2. Test ListProfiles
            profiles_json = service.ListProfiles()
            self.assertIn("test-daemon-prof", profiles_json)

            # 3. Test StartBackup
            started, msg = service.StartBackup("test-daemon-prof")
            self.assertTrue(started)

            # Wait for worker thread to finish
            if service._worker_thread:
                service._worker_thread.join(timeout=10)

            # 4. Status back to IDLE
            state, _, _, _, _, _ = service.GetStatus()
            self.assertEqual(state, "IDLE")

            # 5. Check snapshot was created and listed
            snaps_json = service.ListSnapshots("test-daemon-prof")
            self.assertIn("snap-", snaps_json)


if __name__ == "__main__":
    unittest.main()
