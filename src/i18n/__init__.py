"""Sottosistema di localizzazione (i18n) basato su cataloghi JSON condivisi tra GTK4 e Web Angular.

Carica i file di traduzione JSON presenti in `src/i18n/<codice_lingua>.json` (es. `it.json`, `en.json`),
supporta la risoluzione di chiavi annidate con notazione puntata (es. `"engine.group_title"`),
l'interpolazione di parametri nominali `{chiave}`, il rilevamento automatico della lingua di sistema
(`LC_ALL`, `LANG`) e la persistenza della preferenza utente in `~/.config/vindex/ui_settings.json`.
"""

from __future__ import annotations
import json
import locale
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from core.config import get_xdg_config_home
from core.logger import log_event

#: Lingua predefinita di fallback quando una chiave o una lingua non è disponibile.
DEFAULT_LANGUAGE: str = "it"

#: Directory contenente i cataloghi JSON condivisi (`it.json`, `en.json`, ...).
LOCALES_DIR: Path = Path(__file__).resolve().parent


class I18nManager:
    """Gestore centralizzato dei cataloghi di traduzione JSON e della lingua attiva della UI."""

    def __init__(self, locales_dir: Optional[Path] = None) -> None:
        """Inizializza il gestore caricando i cataloghi disponibili e la lingua preferita.

        # Parametri
        - `locales_dir`: Percorso opzionale della cartella contenente i file `*.json`.
        """
        self.locales_dir: Path = locales_dir or LOCALES_DIR
        self._catalogs: Dict[str, Dict[str, Any]] = {}
        self._listeners: List[Callable[[str], None]] = []
        self._current_lang: str = DEFAULT_LANGUAGE
        self.reload_catalogs()
        self._current_lang = self._detect_initial_language()

    def reload_catalogs(self) -> None:
        """Scansiona `self.locales_dir` e carica in memoria tutti i cataloghi linguistici JSON.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self._catalogs.clear()
        if not self.locales_dir.is_dir():
            log_event(
                "WARNING",
                "I18nManager.reload_catalogs",
                f"Directory cataloghi i18n non trovata: '{self.locales_dir}'.",
            )
            return

        for json_file in sorted(self.locales_dir.glob("*.json")):
            lang_code = json_file.stem.lower()
            try:
                data = json.loads(json_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._catalogs[lang_code] = data
            except Exception as ex:
                log_event(
                    "ERROR",
                    "I18nManager.reload_catalogs",
                    f"Errore caricamento catalogo lingua '{json_file}': {ex}",
                )

        log_event(
            "INFO",
            "I18nManager.reload_catalogs",
            f"Caricati {len(self._catalogs)} cataloghi i18n JSON: {', '.join(sorted(self._catalogs.keys()))}.",
        )

    def _settings_file_path(self) -> Path:
        """Restituisce il percorso del file JSON delle impostazioni UI utente (`ui_settings.json`).

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Percorso `Path` in `~/.config/vindex/ui_settings.json` (con fallback locale se sola lettura).
        """
        cfg_dir = get_xdg_config_home()
        try:
            cfg_dir.mkdir(parents=True, exist_ok=True)
            return cfg_dir / "ui_settings.json"
        except OSError:
            fallback = Path("./.vindex_data").resolve()
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback / "ui_settings.json"

    def _detect_initial_language(self) -> str:
        """Determina la lingua iniziale leggendo `ui_settings.json`, `VINDEX_LANG` o `LANG` di sistema.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Codice lingua a due lettere presente nei cataloghi caricati (default `"it"`).
        """
        # 1. Variabile d'ambiente esplicita VINDEX_LANG
        env_override = os.environ.get("VINDEX_LANG", "").strip().lower()
        if env_override:
            short = env_override.split("_")[0].split("-")[0]
            if short in self._catalogs:
                return short

        # 2. Preferenza salvata dall'utente in ui_settings.json
        settings_path = self._settings_file_path()
        if settings_path.is_file():
            try:
                saved = json.loads(settings_path.read_text(encoding="utf-8"))
                pref_lang = str(saved.get("language", "")).strip().lower()
                if pref_lang in self._catalogs:
                    return pref_lang
            except Exception:
                pass

        # 3. Locale di sistema (LC_ALL / LANG)
        for env_key in ("LC_ALL", "LC_MESSAGES", "LANG"):
            raw_loc = os.environ.get(env_key, "").strip()
            if raw_loc and raw_loc.upper() not in ("C", "POSIX", "C.UTF-8"):
                short = raw_loc.split(".")[0].split("_")[0].split("-")[0].lower()
                if short in self._catalogs:
                    return short

        try:
            sys_loc, _ = locale.getlocale()
            if sys_loc:
                short = sys_loc.split("_")[0].lower()
                if short in self._catalogs:
                    return short
        except Exception:
            pass

        return DEFAULT_LANGUAGE if DEFAULT_LANGUAGE in self._catalogs else next(iter(self._catalogs), "it")

    def get_available_languages(self) -> List[Tuple[str, str, str]]:
        """Restituisce l'elenco ordinato delle lingue disponibili nei cataloghi JSON.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Lista di tuple `(codice_lingua, nome_visualizzato, emoji_bandiera)`, con `"it"` in prima posizione.
        """
        langs: List[Tuple[str, str, str]] = []
        for code, data in self._catalogs.items():
            meta = data.get("_meta", {}) if isinstance(data.get("_meta"), dict) else {}
            name = str(meta.get("name", code.upper()))
            flag = str(meta.get("flag", "🌐"))
            langs.append((code, name, flag))

        langs.sort(key=lambda item: (0 if item[0] == DEFAULT_LANGUAGE else 1, item[0]))
        return langs

    def get_language(self) -> str:
        """Restituisce il codice della lingua attualmente attiva (es. `"it"` o `"en"`).

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Codice lingua corrente.
        """
        return self._current_lang

    def get_raw_catalog(self, lang_code: Optional[str] = None) -> Dict[str, Any]:
        """Restituisce il dizionario JSON integrale di una lingua (utile anche per endpoint HTTP Web).

        # Parametri
        - `lang_code`: Codice della lingua richiesta; se omesso usa la lingua corrente.

        # Valore di ritorno
        Dizionario completo del catalogo JSON richiesto (o del fallback `"it"`).
        """
        target = (lang_code or self._current_lang).lower()
        if target in self._catalogs:
            return dict(self._catalogs[target])
        return dict(self._catalogs.get(DEFAULT_LANGUAGE, {}))

    def set_language(self, lang_code: str, persist: bool = True) -> bool:
        """Imposta la lingua attiva della UI, salva la preferenza e notifica i listener registrati.

        # Parametri
        - `lang_code`: Codice della nuova lingua (es. `"it"`, `"en"`).
        - `persist`: Se `True`, memorizza la scelta in `ui_settings.json`.

        # Valore di ritorno
        `True` se la lingua esiste ed è stata attivata, `False` se il codice non è supportato.
        """
        clean = (lang_code or "").strip().lower()
        if clean not in self._catalogs:
            log_event(
                "WARNING",
                "I18nManager.set_language",
                f"Tentativo di impostare una lingua non supportata: '{lang_code}'.",
            )
            return False

        changed = clean != self._current_lang
        self._current_lang = clean

        if persist:
            settings_path = self._settings_file_path()
            try:
                existing: Dict[str, Any] = {}
                if settings_path.is_file():
                    existing = json.loads(settings_path.read_text(encoding="utf-8"))
                existing["language"] = clean
                settings_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
            except Exception as ex:
                log_event(
                    "WARNING",
                    "I18nManager.set_language",
                    f"Impossibile salvare la preferenza lingua in '{settings_path}': {ex}",
                )

        log_event(
            "INFO",
            "I18nManager.set_language",
            f"Lingua interfaccia impostata su '{clean}'.",
        )

        if changed:
            for cb in list(self._listeners):
                try:
                    cb(clean)
                except Exception as ex:
                    log_event(
                        "ERROR",
                        "I18nManager.set_language",
                        f"Errore durante la notifica cambio lingua al listener UI: {ex}",
                    )
        return True

    def subscribe(self, listener: Callable[[str], None]) -> None:
        """Registra una callback invocata automaticamente ad ogni cambio di lingua a runtime.

        # Parametri
        - `listener`: Funzione che riceve il nuovo `lang_code` come argomento.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if listener not in self._listeners:
            self._listeners.append(listener)

    def _lookup_nested(self, catalog: Dict[str, Any], dotted_key: str) -> Optional[str]:
        """Risolve una chiave puntata (es. `'engine.group_title'`) all'interno di un catalogo JSON.

        # Parametri
        - `catalog`: Dizionario radice del catalogo linguistico.
        - `dotted_key`: Percorso puntato della chiave di traduzione.

        # Valore di ritorno
        Stringa tradotta se trovata, altrimenti `None`.
        """
        node: Any = catalog
        for part in dotted_key.split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                return None
        return node if isinstance(node, str) else None

    def translate(self, key: str, **kwargs: Any) -> str:
        """Traduce una chiave puntata nella lingua corrente con fallback automatico sull'italiano.

        # Parametri
        - `key`: Chiave puntata del messaggio nel catalogo JSON (es. `'progress.status_running'`).
        - `**kwargs`: Variabili opzionali per l'interpolazione dei segnaposto `{nome}`.

        # Valore di ritorno
        Stringa localizzata e formattata (o la chiave stessa se assente in tutti i cataloghi).
        """
        active_cat = self._catalogs.get(self._current_lang, {})
        template = self._lookup_nested(active_cat, key)

        if template is None and self._current_lang != DEFAULT_LANGUAGE:
            fallback_cat = self._catalogs.get(DEFAULT_LANGUAGE, {})
            template = self._lookup_nested(fallback_cat, key)

        if template is None:
            return key

        if kwargs:
            try:
                return template.format(**kwargs)
            except (KeyError, ValueError):
                return template
        return template


#: Istanza singleton condivisa del gestore di localizzazione Vindex.
_GLOBAL_I18N: Optional[I18nManager] = None


def get_i18n() -> I18nManager:
    """Restituisce l'istanza singleton globale di `I18nManager`.

    # Parametri
    Nessun parametro richiesto.

    # Valore di ritorno
    Istanza `I18nManager` inizializzata.
    """
    global _GLOBAL_I18N
    if _GLOBAL_I18N is None:
        _GLOBAL_I18N = I18nManager()
    return _GLOBAL_I18N


def t(key: str, **kwargs: Any) -> str:
    """Funzione scorciatoia per tradurre una chiave localizzata tramite il singleton `I18nManager`.

    # Parametri
    - `key`: Chiave puntata nel catalogo JSON (es. `'daemon.btn_start'`).
    - `**kwargs`: Parametri opzionali da sostituire nei segnaposto `{...}`.

    # Valore di ritorno
    Testo tradotto nella lingua corrente.
    """
    return get_i18n().translate(key, **kwargs)
