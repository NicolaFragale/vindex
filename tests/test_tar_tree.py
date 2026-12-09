"""Test unitari per la selezione gerarchica `TarTreeSelection` e le esclusioni predefinite."""

from __future__ import annotations
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from core.config import create_default_profile
from core.models import EngineType, Profile
from core.tar_tree import TarTreeSelection


class TestTarTreeSelection(unittest.TestCase):
    """Verifica esclusioni predefinite, propagazione padre/figli, caricamento lazy e serializzazione."""

    def _populate_sample_tree(self, root: Path) -> None:
        """Crea una gerarchia di directory e file inclusi ed esclusi di default in `root`.

        # Parametri
        - `root`: Directory temporanea in cui generare la struttura di test.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        (root / "readme.md").write_text("Documento principale", encoding="utf-8")
        (root / ".env_secret").write_text("SECRET=1", encoding="utf-8")
        (root / "bozza.tmp").write_text("Temporaneo", encoding="utf-8")

        for excl_dir in ("target", "node_modules", "tmp", "old", ".git"):
            d = root / excl_dir
            d.mkdir()
            (d / "interno.txt").write_text(f"Dato dentro {excl_dir}", encoding="utf-8")

        sub_a = root / "ramo_a"
        sub_a.mkdir()
        (sub_a / "a1.txt").write_text("File A1", encoding="utf-8")
        (sub_a / "a2.txt").write_text("File A2", encoding="utf-8")
        nested_nm = sub_a / "node_modules"
        nested_nm.mkdir()
        (nested_nm / "pkg.js").write_text("module.exports = {}", encoding="utf-8")

        sub_b = root / "ramo_b"
        sub_b.mkdir()
        nested = sub_b / "profondo"
        nested.mkdir()
        (nested / "codice.py").write_text("print('ciao')", encoding="utf-8")

    def test_default_exclusions_and_manual_override(self) -> None:
        """Verifica che nascosti, `target`, `node_modules`, `tmp`, `old` siano OFF di default ma attivabili.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        def_prof = create_default_profile()
        self.assertFalse(def_prof.include_hidden)

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "progetto"
            root.mkdir()
            self._populate_sample_tree(root)

            # Inizializzazione con i nuovi valori di default (include_hidden=False, apply_default_excludes=True)
            sel = TarTreeSelection(root_path=str(root))

            # Gli elementi standard sono ON
            self.assertTrue(sel.is_switch_active(""))
            self.assertTrue(sel.is_switch_active("readme.md"))
            self.assertTrue(sel.is_switch_active("ramo_a"))
            self.assertTrue(sel.is_switch_active("ramo_a/a1.txt"))
            self.assertTrue(sel.is_switch_active("ramo_b/profondo/codice.py"))

            # Gli elementi nascosti, target, node_modules (anche annidato), tmp, old e *.tmp sono OFF di default
            for excluded_rel in (
                ".env_secret",
                ".git",
                ".git/interno.txt",
                "target",
                "target/interno.txt",
                "node_modules",
                "ramo_a/node_modules",
                "ramo_a/node_modules/pkg.js",
                "tmp",
                "old",
                "bozza.tmp",
            ):
                self.assertFalse(
                    sel.is_switch_active(excluded_rel),
                    f"'{excluded_rel}' deve essere escluso (OFF) di default",
                )

            # Ma rimangono visibili nell'elenco lazy dell'albero con switch OFF per permetterne la selezione
            children_names = [e.name for e in sel.list_direct_children("")]
            self.assertIn("target", children_names)
            self.assertIn("node_modules", children_names)
            self.assertIn("tmp", children_names)
            self.assertIn("old", children_names)
            self.assertIn(".env_secret", children_names)

            # L'utente decide manualmente di includere 'old' e '.env_secret'
            sel.set_state("old", True)
            sel.set_state(".env_secret", True)
            self.assertTrue(sel.is_switch_active("old"))
            self.assertTrue(sel.is_switch_active("old/interno.txt"))
            self.assertTrue(sel.is_switch_active(".env_secret"))
            # Gli altri esclusi restano OFF
            self.assertFalse(sel.is_switch_active("target"))
            self.assertFalse(sel.is_switch_active("node_modules"))
            self.assertFalse(sel.is_switch_active("tmp"))

            plan = sel.build_walk_plan()
            self.assertIn("old/interno.txt", plan.included_rel_paths)
            self.assertIn(".env_secret", plan.included_rel_paths)
            self.assertNotIn("target/interno.txt", plan.included_rel_paths)
            self.assertNotIn("node_modules/interno.txt", plan.included_rel_paths)
            self.assertNotIn("ramo_a/node_modules/pkg.js", plan.included_rel_paths)
            self.assertNotIn("tmp/interno.txt", plan.included_rel_paths)

    def test_root_cascade_and_selective_branch_exclusion(self) -> None:
        """Verifica cascata dalla radice, esclusione selettiva di un ramo e collasso del padre a OFF.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "progetto"
            root.mkdir()
            self._populate_sample_tree(root)

            sel = TarTreeSelection(root_path=str(root))

            # Disattivando un singolo file (ramo_a/a1.txt), il padre ramo_a e la radice restano ON
            sel.set_state("ramo_a/a1.txt", False)
            self.assertFalse(sel.is_switch_active("ramo_a/a1.txt"))
            self.assertTrue(sel.is_switch_active("ramo_a/a2.txt"))
            self.assertTrue(sel.is_switch_active("ramo_a"))
            self.assertTrue(sel.is_switch_active(""))

            # Disattivando anche a2.txt (mentre ramo_a/node_modules è già OFF di default), ramo_a passa a OFF!
            sel.set_state("ramo_a/a2.txt", False)
            self.assertFalse(sel.is_switch_active("ramo_a"))
            self.assertTrue(sel.is_switch_active(""))

            # Disattivando gli ultimi figli attivi (ramo_b e readme.md), anche la radice passa automaticamente a OFF
            sel.set_state("ramo_b", False)
            sel.set_state("readme.md", False)
            self.assertFalse(sel.is_switch_active(""))

    def test_cherry_pick_deep_child_when_root_is_off(self) -> None:
        """Verifica che riattivando un singolo nipote da albero OFF si attivino i padri ma non i fratelli.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "progetto"
            root.mkdir()
            self._populate_sample_tree(root)

            sel = TarTreeSelection(root_path=str(root))
            sel.set_state("", False)
            self.assertFalse(sel.is_switch_active(""))

            sel.set_state("ramo_a/a1.txt", True)
            self.assertTrue(sel.is_switch_active("ramo_a/a1.txt"))
            self.assertFalse(sel.is_switch_active("ramo_a/a2.txt"))
            self.assertTrue(sel.is_switch_active("ramo_a"))
            self.assertFalse(sel.is_switch_active("ramo_b"))
            self.assertTrue(sel.is_switch_active(""))

            plan = sel.build_walk_plan()
            self.assertEqual(plan.total_files, 1)
            self.assertIn("ramo_a/a1.txt", plan.included_rel_paths)

    def test_profile_roundtrip_preserves_overrides_and_defaults(self) -> None:
        """Verifica la persistenza JSON di esclusioni di default e override nel profilo.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "progetto"
            root.mkdir()
            self._populate_sample_tree(root)

            sel = TarTreeSelection(root_path=str(root))
            sel.set_state("ramo_b", False)
            sel.set_state("old", True)

            prof = Profile(
                id="tar-prof",
                name="Profilo Tar",
                engine=EngineType.TAR,
                source_paths=[str(root)],
                destination_path="/tmp/out",
                options={
                    "tar_compression": "bz2",
                    "tar_root_path": str(root),
                    "tar_selection": sel.to_dict(),
                },
            )

            restored_prof = Profile.from_json(prof.to_json())
            restored_sel = TarTreeSelection.from_profile(restored_prof)
            self.assertFalse(restored_sel.is_switch_active("ramo_b"))
            self.assertFalse(restored_sel.is_switch_active("target"))
            self.assertFalse(restored_sel.is_switch_active("node_modules"))
            self.assertTrue(restored_sel.is_switch_active("old"))
            self.assertTrue(restored_sel.is_switch_active("ramo_a"))

    def test_links_private_docs_lcov_compressed_audit_and_poc_exclusions(self) -> None:
        """Verifica esclusione di default per link hard/soft, doc privati, lcov, zip, audit* e poc.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            outside_target = base / "esterno.txt"
            outside_target.write_text("File esterno per hard-link e soft-link", encoding="utf-8")

            root = base / "workspace"
            root.mkdir()

            # File ordinari che DEVONO restare inclusi (ON), incluso 'pocket.txt' (non è 'poc')
            (root / "codice_valido.rs").write_text("fn main() {}", encoding="utf-8")
            (root / "pocket.txt").write_text("Non deve essere confuso con poc", encoding="utf-8")

            # 1. Soft-link a file e soft-link a directory
            os.symlink(outside_target, root / "link_simbolico.txt")
            ext_dir = base / "cartella_esterna"
            ext_dir.mkdir()
            (ext_dir / "x.txt").write_text("x", encoding="utf-8")
            os.symlink(ext_dir, root / "dir_symlink")

            # 2. Hard-link (st_nlink == 2)
            os.link(outside_target, root / "link_fisico.txt")

            # 3. Doc privati, lcov, poc e audit*
            for d_name in ("doc_privati", "private_docs", "privati", "lcov", "lcov-report", "poc", "pocs", "audits"):
                d = root / d_name
                d.mkdir()
                (d / "segreto.md").write_text("Escluso", encoding="utf-8")

            for f_name in (
                "documento_privato.pdf",
                "lcov.info",
                "coverage.lcov",
                "audit.log",
                "AUDIT_2026.md",
                "poc_auth.py",
                "poc-demo.sh",
                "poc.rs",
                "archivio.zip",
                "release.tar.gz",
                "pacchetto.7z",
                "dati.rar",
                "dump.bz2",
            ):
                (root / f_name).write_text("Contenuto escluso di default", encoding="utf-8")

            sel = TarTreeSelection(root_path=str(root))

            # Verifica file validi inclusi
            self.assertTrue(sel.is_switch_active("codice_valido.rs"))
            self.assertTrue(sel.is_switch_active("pocket.txt"))

            # Verifica esclusione automatica di tutte le nuove categorie
            for must_exclude in (
                "link_simbolico.txt",
                "dir_symlink",
                "link_fisico.txt",
                "doc_privati",
                "private_docs",
                "privati",
                "documento_privato.pdf",
                "lcov",
                "lcov-report",
                "lcov.info",
                "coverage.lcov",
                "audit.log",
                "AUDIT_2026.md",
                "audits",
                "poc",
                "pocs",
                "poc_auth.py",
                "poc-demo.sh",
                "poc.rs",
                "archivio.zip",
                "release.tar.gz",
                "pacchetto.7z",
                "dati.rar",
                "dump.bz2",
            ):
                self.assertFalse(
                    sel.is_switch_active(must_exclude),
                    f"'{must_exclude}' deve essere escluso (OFF) di default",
                )

            plan = sel.build_walk_plan()
            self.assertEqual(plan.total_files, 2)
            self.assertIn("codice_valido.rs", plan.included_rel_paths)
            self.assertIn("pocket.txt", plan.included_rel_paths)
            self.assertIn("link_simbolico.txt [soft-link escluso di default]", plan.excluded_rel_paths)
            self.assertIn("dir_symlink/ [soft-link escluso di default]", plan.excluded_rel_paths)
            self.assertIn("link_fisico.txt [hard-link escluso di default]", plan.excluded_rel_paths)
            self.assertIn("archivio.zip [escluso di default]", plan.excluded_rel_paths)
            self.assertIn("audit.log [escluso di default]", plan.excluded_rel_paths)
            self.assertIn("doc_privati/ [escluso di default]", plan.excluded_rel_paths)
            self.assertIn("lcov/ [escluso di default]", plan.excluded_rel_paths)
            self.assertIn("poc/ [escluso di default]", plan.excluded_rel_paths)

            # Verifica che l'utente possa comunque forzare manualmente l'inclusione di un link o zip
            sel.set_state("link_fisico.txt", True)
            sel.set_state("archivio.zip", True)
            plan_override = sel.build_walk_plan()
            self.assertIn("link_fisico.txt", plan_override.included_rel_paths)
            self.assertIn("archivio.zip", plan_override.included_rel_paths)


if __name__ == "__main__":
    unittest.main()
