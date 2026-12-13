"""Suite di test unitari per i rilievi di `vindex-bugs.md`.

Verifica il rilevamento del filesystem di destinazione, l'adattamento automatico dei flag
`rsync`, il parsing di `--info=progress2`, la classificazione strutturata degli errori `rsync`,
il drenaggio concorrente senza deadlock e la configurazione compressione di `BorgEngine`.
"""

from __future__ import annotations
import tempfile
import unittest
from pathlib import Path
from core.engines.borg_engine import BorgEngine
from core.engines.rsync_engine import RsyncEngine
from core.filesystem import FAT32_MAX_FILE_SIZE_BYTES, analyze_destination
from core.models import BorgCompression, EngineType, Profile, SnapshotStatus


class TestFilesystemAndBugFixes(unittest.TestCase):
    """Test di verifica per compatibilità filesystem, RsyncEngine e BorgEngine."""

    def test_analyze_destination_posix_vs_non_posix(self) -> None:
        """Verifica analisi filesystem per ext4, exfat, vfat con motori rsync e borg."""
        res_ext4 = analyze_destination("/tmp", engine=EngineType.RSYNC, fstype_override="ext4")
        self.assertTrue(res_ext4.is_posix)
        self.assertTrue(res_ext4.supports_hardlinks)
        self.assertTrue(res_ext4.has_journaling)
        self.assertEqual(res_ext4.warnings, [])

        res_exfat = analyze_destination("/tmp", engine=EngineType.RSYNC, fstype_override="exfat")
        self.assertFalse(res_exfat.is_posix)
        self.assertFalse(res_exfat.supports_hardlinks)
        self.assertFalse(res_exfat.has_journaling)
        self.assertTrue(len(res_exfat.warnings) >= 1)

        res_vfat = analyze_destination("/tmp", engine=EngineType.RSYNC, fstype_override="vfat")
        self.assertFalse(res_vfat.is_posix)
        self.assertEqual(res_vfat.max_file_size_bytes, FAT32_MAX_FILE_SIZE_BYTES)
        self.assertTrue(any("4 GiB" in w for w in res_vfat.warnings))

        res_borg_exfat = analyze_destination("/tmp", engine=EngineType.BORG, fstype_override="exfat")
        self.assertFalse(res_borg_exfat.has_journaling)
        self.assertTrue(any("journaling" in w.lower() for w in res_borg_exfat.warnings))

    def test_rsync_flags_adaptation_posix_and_exfat(self) -> None:
        """Verifica che i flag rsync vengano adattati automaticamente tra ext4 e exfat."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            excl = tmp / "excludes.txt"
            prev = tmp / "snap-prev"
            prev.mkdir()
            prof = Profile(id="p1", name="Test", engine=EngineType.RSYNC)

            an_posix = analyze_destination(str(tmp), engine=EngineType.RSYNC, fstype_override="ext4")
            cmd_posix = RsyncEngine.build_rsync_flags(an_posix, prof, excl, prev)
            self.assertIn("-aHAX", cmd_posix)
            self.assertTrue(any(arg.startswith("--link-dest=") for arg in cmd_posix))

            an_exfat = analyze_destination(str(tmp), engine=EngineType.RSYNC, fstype_override="exfat")
            cmd_exfat = RsyncEngine.build_rsync_flags(an_exfat, prof, excl, prev)
            self.assertNotIn("-aHAX", cmd_exfat)
            self.assertFalse(any(arg.startswith("--link-dest=") for arg in cmd_exfat))
            self.assertIn("--no-perms", cmd_exfat)
            self.assertIn("--no-links", cmd_exfat)
            self.assertIn("--modify-window=2", cmd_exfat)

            prof.options["rsync_non_posix_symlinks"] = "copy"
            cmd_exfat_copy = RsyncEngine.build_rsync_flags(an_exfat, prof, excl, prev)
            self.assertIn("--copy-links", cmd_exfat_copy)

    def test_rsync_progress_parsing(self) -> None:
        """Verifica il parsing di una riga reale emessa da `rsync --info=progress2`."""
        line = "  1,452,310,528  42%   54.12MB/s    0:00:35 (xfr#12, to-chk=88/100)"
        prog = RsyncEngine.parse_progress_line(line)
        self.assertIsNotNone(prog)
        assert prog is not None
        self.assertEqual(prog.bytes_transferred, 1452310528)
        self.assertEqual(prog.percentage, 42.0)
        self.assertEqual(prog.speed, "54.12MB/s")
        self.assertEqual(prog.eta, "0:00:35")
        self.assertEqual(prog.files_transferred, 12)

    def test_rsync_outcome_classification(self) -> None:
        """Verifica la distinzione tra SUCCESS, PARTIAL (23/24) e FAILED (ENOSPC, I/O)."""
        st_ok, msg_ok = RsyncEngine.classify_rsync_outcome(0, [])
        self.assertEqual(st_ok, SnapshotStatus.SUCCESS)
        self.assertIsNone(msg_ok)

        st_part, msg_part = RsyncEngine.classify_rsync_outcome(
            23, ["rsync: send_files failed to open '/root/x': Permission denied (13)"]
        )
        self.assertEqual(st_part, SnapshotStatus.PARTIAL)
        self.assertIsNotNone(msg_part)
        assert msg_part is not None
        self.assertIn("permessi negati", msg_part.lower())

        st_enospc, msg_enospc = RsyncEngine.classify_rsync_outcome(
            23, ["rsync: write failed on '/mnt/usb/model.gguf': No space left on device (28)"]
        )
        self.assertEqual(st_enospc, SnapshotStatus.FAILED)
        self.assertIsNotNone(msg_enospc)
        assert msg_enospc is not None
        self.assertIn("enospc", msg_enospc.lower())

        st_io, msg_io = RsyncEngine.classify_rsync_outcome(
            11, ["rsync: [receiver] write error: Input/output error (5)"]
        )
        self.assertEqual(st_io, SnapshotStatus.FAILED)
        self.assertIsNotNone(msg_io)
        assert msg_io is not None
        self.assertIn("errore i/o", msg_io.lower())

    def test_borg_compression_resolution(self) -> None:
        """Verifica la risoluzione sicura della compressione BorgBackup (`auto,lz4`, `none`, `zstd`)."""
        prof = Profile(id="b1", name="Borg", engine=EngineType.BORG)
        self.assertEqual(BorgEngine.resolve_compression(prof), BorgCompression.AUTO_LZ4.value)

        prof.options["borg_compression"] = "none"
        self.assertEqual(BorgEngine.resolve_compression(prof), "none")

        prof.options["borg_compression"] = "zstd"
        self.assertEqual(BorgEngine.resolve_compression(prof), "zstd")

        prof.options["borg_compression"] = "invalid_algo"
        self.assertEqual(BorgEngine.resolve_compression(prof), BorgCompression.AUTO_LZ4.value)

    def test_rsync_backup_end_to_end_non_posix_mode(self) -> None:
        """Verifica un backup rsync completo in modalità non-POSIX simulata (exFAT) con progress callback."""
        if not RsyncEngine.is_available():
            self.skipTest("rsync non installato")

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            src = root / "src_models"
            dest = root / "dest_exfat"
            src.mkdir()
            (src / "model.bin").write_bytes(b"0" * 4096)

            prof = Profile(
                id="exfat-test",
                name="ExFAT Test",
                engine=EngineType.RSYNC,
                source_paths=[str(src)],
                destination_path=str(dest),
                options={"_test_fstype_override": "exfat"},
            )
            progress_events = []
            engine = RsyncEngine()
            snap = engine.backup(prof, "snap-exfat-001", progress_cb=progress_events.append)

            self.assertEqual(snap.status, SnapshotStatus.SUCCESS)
            self.assertTrue(len(progress_events) >= 1)
            self.assertEqual(progress_events[-1].percentage, 100.0)
            self.assertTrue((Path(snap.snapshot_ref) / "src_models" / "model.bin").is_file())


if __name__ == "__main__":
    unittest.main()
