"""Test di integrazione per `TarEngine`, esclusioni predefinite, report `.log`, SQLite e D-Bus."""

from __future__ import annotations
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from core.db import Database
from core.engines.tar_engine import TarEngine
from core.models import BackupProgress, EngineType, Profile, SnapshotStatus
from core.tar_tree import TarTreeSelection
from daemon.service import BackupService


class TestTarEngine(unittest.TestCase):
    """Verifica creazione archivi compressi Tar, esclusioni di default, report `.log` e ripristino."""

    def test_tar_selective_backup_log_and_restore_formats(self) -> None:
        """Verifica backup selettivo, esclusioni default, file `.log` e ripristino per `gz`, `bz2`, `xz`, `zst`.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        engine = TarEngine()
        self.assertTrue(engine.is_available())

        for comp in ("gz", "bz2", "xz", "zst"):
            if not engine.is_compression_available(comp):
                continue

            with self.subTest(compression=comp), tempfile.TemporaryDirectory() as tmpdir:
                base = Path(tmpdir)
                src_root = base / "cartella_sorgente"
                src_root.mkdir()
                dest_dir = base / "destinazione"
                dest_dir.mkdir()

                # File normali (inclusi di default)
                (src_root / "incluso con spazi.txt").write_text("Contenuto incluso 123", encoding="utf-8")

                # Elementi esclusi di default (nascosti, target, node_modules, tmp, old)
                (src_root / ".dotfile_nascosto").write_text("Escluso di default", encoding="utf-8")
                for auto_excl in ("target", "node_modules", "tmp", "old"):
                    d_ex = src_root / auto_excl
                    d_ex.mkdir()
                    (d_ex / "artefatto.bin").write_bytes(b"Z" * 512)

                dir_ok = src_root / "documenti"
                dir_ok.mkdir()
                (dir_ok / "nota.md").write_text("# Nota importante", encoding="utf-8")
                (dir_ok / "bozza_manuale.txt").write_text("Da escludere manualmente", encoding="utf-8")

                # Selezione di default (include_hidden=False): esclude automaticamente nascosti,
                # target, node_modules, tmp, old; inoltre escludiamo manualmente 'documenti/bozza_manuale.txt'
                sel = TarTreeSelection(root_path=str(src_root))
                sel.set_state("documenti/bozza_manuale.txt", False)

                profile = Profile(
                    id=f"prof-{comp}",
                    name=f"Test Tar {comp}",
                    engine=EngineType.TAR,
                    source_paths=[str(src_root)],
                    destination_path=str(dest_dir),
                    options={
                        "tar_compression": comp,
                        "tar_root_path": str(src_root),
                        "tar_selection": sel.to_dict(),
                    },
                )

                progress_updates: list[BackupProgress] = []
                snap_id = f"snap-20261209-12000{comp[0]}"
                snap = engine.backup(profile, snap_id, progress_cb=progress_updates.append)

                self.assertEqual(snap.status, SnapshotStatus.SUCCESS, snap.error_message)
                self.assertEqual(snap.engine, EngineType.TAR)
                self.assertEqual(snap.total_files, 2)
                self.assertGreater(len(progress_updates), 0)

                archive_path = Path(snap.snapshot_ref)
                self.assertTrue(archive_path.is_file())
                self.assertTrue(archive_path.name.endswith(f".tar.{comp}"))

                # Verifica esistenza e contenuto strutturato del file .log generato
                log_path = archive_path.parent / f"{snap_id}.log"
                self.assertTrue(log_path.is_file(), "Il file .log del risultato deve essere generato")
                log_content = log_path.read_text(encoding="utf-8")
                self.assertIn(f"TAR (tar.{comp})", log_content)
                self.assertIn("SUCCESS", log_content)
                self.assertIn("[TarEngine.backup]", log_content)
                self.assertIn("[OFF] target/ [escluso di default]", log_content)
                self.assertIn("[OFF] node_modules/ [escluso di default]", log_content)
                self.assertIn("[OFF] tmp/ [escluso di default]", log_content)
                self.assertIn("[OFF] old/ [escluso di default]", log_content)
                self.assertIn("[OFF] .dotfile_nascosto [escluso di default]", log_content)
                self.assertIn("[OFF] documenti/bozza_manuale.txt", log_content)
                self.assertIn("[ON]  documenti/nota.md", log_content)

                # Verifica ripristino dell'archivio
                restore_dir = base / "ripristino"
                ok = engine.restore(snap, str(restore_dir))
                self.assertTrue(ok)

                restored_root = restore_dir / "cartella_sorgente"
                self.assertTrue((restored_root / "incluso con spazi.txt").is_file())
                self.assertTrue((restored_root / "documenti" / "nota.md").is_file())
                self.assertFalse((restored_root / ".dotfile_nascosto").exists())
                self.assertFalse((restored_root / "target").exists())
                self.assertFalse((restored_root / "node_modules").exists())
                self.assertFalse((restored_root / "tmp").exists())
                self.assertFalse((restored_root / "old").exists())
                self.assertFalse((restored_root / "documenti" / "bozza_manuale.txt").exists())

    def test_daemon_and_disk_sync_with_tar_engine(self) -> None:
        """Verifica esecuzione di un backup Tar tramite `BackupService` e scoperta su disco in `Database`.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            db = Database(base / "daemon_tar.db")
            src_dir = base / "dati_utente"
            src_dir.mkdir()
            (src_dir / "relazione.txt").write_text("Test integrazione demone Tar", encoding="utf-8")
            (src_dir / ".nascosto").write_text("Non deve entrare di default", encoding="utf-8")
            dest_dir = base / "archivi_dest"
            dest_dir.mkdir()

            sel = TarTreeSelection(root_path=str(src_dir))
            prof = Profile(
                id="tar-daemon-p",
                name="Profilo Tar Daemon",
                engine=EngineType.TAR,
                source_paths=[str(src_dir)],
                destination_path=str(dest_dir),
                options={
                    "tar_compression": "gz",
                    "tar_root_path": str(src_dir),
                    "tar_selection": sel.to_dict(),
                },
            )
            db.save_profile(prof)

            service = BackupService(db)
            started, msg = service.StartBackup("tar-daemon-p")
            self.assertTrue(started, msg)
            if service._worker_thread:
                service._worker_thread.join(timeout=10)

            snaps = db.list_snapshots("tar-daemon-p", sync_disk=False)
            self.assertEqual(len(snaps), 1)
            self.assertEqual(snaps[0].status, SnapshotStatus.SUCCESS)
            self.assertEqual(snaps[0].engine, EngineType.TAR)
            self.assertEqual(snaps[0].total_files, 1)
            # Nome snapshot con prefisso progetto: <radice>-snap-YYYYMMDD-HHMMSS
            self.assertRegex(snaps[0].id, r"^dati_utente-snap-\d{8}-\d{6}$")
            self.assertTrue(Path(snaps[0].snapshot_ref).name.startswith("dati_utente-snap-"))
            self.assertTrue(Path(snaps[0].snapshot_ref).name.endswith(".tar.gz"))

            restore_target = base / "out_restore"
            ok, r_msg = service.RestoreSnapshot(snaps[0].id, str(restore_target), [])
            self.assertTrue(ok, r_msg)
            self.assertTrue((restore_target / "dati_utente" / "relazione.txt").is_file())
            self.assertFalse((restore_target / "dati_utente" / ".nascosto").exists())

            db2 = Database(base / "fresh.db")
            db2.save_profile(prof)
            imported = db2.sync_snapshots_from_disk()
            self.assertEqual(imported, 1)
            reindexed = db2.get_snapshot(snaps[0].id)
            self.assertIsNotNone(reindexed)
            self.assertEqual(reindexed.engine, EngineType.TAR)
            self.assertEqual(reindexed.total_files, 1)
            # Il timestamp deve essere ricavato dal nome con prefisso progetto
            self.assertEqual(reindexed.timestamp[:10].replace("-", ""), snaps[0].id.split("-snap-")[1][:8])

    def test_build_snapshot_id_naming(self) -> None:
        """Verifica il formato `<progetto>-snap-YYYYMMDD-HHMMSS` per Tar e `snap-...` per rsync/borg."""
        from datetime import datetime
        from daemon.coordinator import build_snapshot_id, sanitize_project_name

        when = datetime(2026, 12, 15, 12, 0, 0)
        tar_prof = Profile(
            id="t",
            name="T",
            engine=EngineType.TAR,
            source_paths=["/home/nicola/Progetti/NovaForgers/thalos"],
            options={"tar_compression": "bz2", "tar_root_path": "/home/nicola/Progetti/NovaForgers/thalos"},
        )
        self.assertEqual(build_snapshot_id(tar_prof, when), "thalos-snap-20261215-120000")

        rsync_prof = Profile(id="r", name="R", engine=EngineType.RSYNC)
        self.assertEqual(build_snapshot_id(rsync_prof, when), "snap-20261215-120000")

        self.assertEqual(sanitize_project_name("Mio Progetto!"), "Mio-Progetto")
        self.assertEqual(sanitize_project_name(""), "")


if __name__ == "__main__":
    unittest.main()
