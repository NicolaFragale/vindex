"""Tests for RsyncEngine incremental backups, hard-links, and deletions."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from core.engines.rsync_engine import RsyncEngine
from core.models import EngineType, Profile, SnapshotStatus


class TestRsyncEngine(unittest.TestCase):
    def test_rsync_incremental_hardlinks_and_deletions(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            source_dir = base / "source"
            source_dir.mkdir()
            dest_dir = base / "backup_dest"
            dest_dir.mkdir()

            # 1. Create initial files in source, including a hidden dotfile
            file_keep = source_dir / "keep.txt"
            file_keep.write_text("Dato immutato che deve condividere inode con hard-link")

            file_to_delete = source_dir / "to_delete.txt"
            file_to_delete.write_text("Questo file verrà cancellato prima del secondo snapshot")

            hidden_file = source_dir / ".hidden_config"
            hidden_file.write_text("File di configurazione nascosto dotfile")

            profile = Profile(
                id="test-p",
                name="Test",
                engine=EngineType.RSYNC,
                source_paths=[str(source_dir)],
                exclude_patterns=[],
                destination_path=str(dest_dir),
                include_hidden=True,
            )

            engine = RsyncEngine()
            self.assertTrue(engine.is_available())

            # 2. Execute Snapshot 1
            snap1 = engine.backup(profile, "snap-001")
            self.assertEqual(snap1.status, SnapshotStatus.SUCCESS)
            snap1_path = Path(snap1.snapshot_ref)
            self.assertTrue(snap1_path.exists())

            # Find files in snapshot 1
            snap1_keep = None
            snap1_del = None
            snap1_hidden = None
            for root, _, files in os.walk(snap1_path):
                for f in files:
                    p = Path(root) / f
                    if f == "keep.txt":
                        snap1_keep = p
                    elif f == "to_delete.txt":
                        snap1_del = p
                    elif f == ".hidden_config":
                        snap1_hidden = p

            self.assertIsNotNone(snap1_keep, "keep.txt deve essere presente nello snapshot 1")
            self.assertIsNotNone(snap1_del, "to_delete.txt deve essere presente nello snapshot 1")
            self.assertIsNotNone(snap1_hidden, ".hidden_config (file nascosto) deve essere presente!")

            initial_keep_stat = snap1_keep.stat()

            # 3. Simulate user changes: delete to_delete.txt, add a new file
            file_to_delete.unlink()
            file_new = source_dir / "new_file.txt"
            file_new.write_text("Nuovo file aggiunto prima del secondo snapshot")

            # 4. Execute Snapshot 2
            snap2 = engine.backup(profile, "snap-002")
            self.assertEqual(snap2.status, SnapshotStatus.SUCCESS)
            snap2_path = Path(snap2.snapshot_ref)

            snap2_keep = None
            snap2_del = None
            snap2_new = None
            for root, _, files in os.walk(snap2_path):
                for f in files:
                    p = Path(root) / f
                    if f == "keep.txt":
                        snap2_keep = p
                    elif f == "to_delete.txt":
                        snap2_del = p
                    elif f == "new_file.txt":
                        snap2_new = p

            self.assertIsNotNone(snap2_keep, "keep.txt deve essere presente nello snapshot 2")
            self.assertIsNotNone(snap2_new, "new_file.txt deve essere presente nello snapshot 2")

            # Verification of core question:
            # File deleted in source is NOT in snapshot 2:
            self.assertIsNone(snap2_del, "to_delete.txt non deve essere presente nel secondo snapshot")
            # BUT still completely intact in snapshot 1:
            self.assertTrue(snap1_del.exists(), "to_delete.txt DEVE rimanere intatto nel primo snapshot!")

            # Verification of hard-links:
            # snap1_keep and snap2_keep share the exact same inode number (st_ino)!
            second_keep_stat = snap2_keep.stat()
            self.assertEqual(
                initial_keep_stat.st_ino,
                second_keep_stat.st_ino,
                "I file non modificati devono condividere l'inode (hard-link, 0 spazio)",
            )
            self.assertGreaterEqual(
                second_keep_stat.st_nlink,
                2,
                "Il contatore degli hard-link deve essere almeno 2",
            )

            # 5. Test Restore
            restore_dir = base / "restored"
            restore_dir.mkdir()
            restore_ok = engine.restore(snap1, str(restore_dir))
            self.assertTrue(restore_ok)
            restored_files = [f.name for f in Path(restore_dir).rglob("*") if f.is_file()]
            self.assertIn("to_delete.txt", restored_files)
            self.assertIn(".hidden_config", restored_files)


if __name__ == "__main__":
    unittest.main()
