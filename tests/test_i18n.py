"""Test unitari per il sottosistema di localizzazione JSON condiviso `I18nManager`."""

from __future__ import annotations
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, Set

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from i18n import I18nManager


def _collect_dotted_keys(node: Dict[str, Any], prefix: str = "") -> Set[str]:
    """Raccoglie ricorsivamente tutte le chiavi foglia in notazione puntata di un catalogo JSON.

    # Parametri
    - `node`: Dizionario annidato del catalogo linguistico.
    - `prefix`: Prefisso accumulato durante la discesa ricorsiva.

    # Valore di ritorno
    Insieme di tutte le chiavi foglia (es. `{'app.window_title', 'daemon.btn_start', ...}`).
    """
    keys: Set[str] = set()
    for k, v in node.items():
        full_k = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            keys.update(_collect_dotted_keys(v, full_k))
        else:
            keys.add(full_k)
    return keys


class TestI18nManager(unittest.TestCase):
    """Verifica cataloghi `it.json`/`en.json`, parità chiavi, interpolazione e cambio lingua."""

    def test_catalog_loading_and_key_parity_it_en(self) -> None:
        """Verifica che `it.json` ed `en.json` siano caricati ed espongano esattamente le stesse chiavi.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        mgr = I18nManager()
        langs = [code for code, _, _ in mgr.get_available_languages()]
        self.assertIn("it", langs)
        self.assertIn("en", langs)

        it_keys = _collect_dotted_keys(mgr.get_raw_catalog("it"))
        en_keys = _collect_dotted_keys(mgr.get_raw_catalog("en"))

        missing_in_en = it_keys - en_keys
        missing_in_it = en_keys - it_keys
        self.assertEqual(missing_in_en, set(), f"Chiavi mancanti in en.json: {missing_in_en}")
        self.assertEqual(missing_in_it, set(), f"Chiavi mancanti in it.json: {missing_in_it}")

    def test_translation_interpolation_switch_and_fallback(self) -> None:
        """Verifica traduzione `it`/`en`, interpolazione parametri `{...}`, listener e fallback.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        mgr = I18nManager()
        notified: list[str] = []
        mgr.subscribe(notified.append)

        mgr.set_language("it", persist=False)
        self.assertEqual(mgr.translate("daemon.btn_start"), "Avvia Demone")
        self.assertEqual(
            mgr.translate("app.window_title", version="0.2.0"),
            "Vindex v0.2.0 - Garante dei Tuoi Dati",
        )

        mgr.set_language("en", persist=False)
        self.assertIn("en", notified)
        self.assertEqual(mgr.translate("daemon.btn_start"), "Start Daemon")
        self.assertEqual(
            mgr.translate("app.window_title", version="0.2.0"),
            "Vindex v0.2.0 - Guardian of Your Data",
        )

        # Chiave inesistente restituisce la chiave stessa senza sollevare eccezioni
        self.assertEqual(mgr.translate("chiave.non.esistente"), "chiave.non.esistente")
        self.assertFalse(mgr.set_language("xx_invalid", persist=False))


if __name__ == "__main__":
    unittest.main()
