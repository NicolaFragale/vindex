"""Configurazione di sistema, esclusioni predefinite e rilevamento directory XDG per Vindex."""

from __future__ import annotations
import fnmatch
import os
import subprocess
from pathlib import Path
from typing import Dict, FrozenSet, List, Tuple
from core.models import Profile, EngineType

#: Nome identificativo interno dell'applicazione.
APP_NAME: str = "vindex"

#: Nome visualizzato dell'applicazione.
APP_DISPLAY_NAME: str = "Vindex"

#: Versione corrente del software Vindex (Semantic Versioning).
APP_VERSION: str = "0.2.0"

#: Nomi esatti di directory e file tecnici/build/dipendenze esclusi di default (confronto case-sensitive).
DEFAULT_EXCLUDED_EXACT_NAMES: FrozenSet[str] = frozenset({
    "target",
    "node_modules",
    "bower_components",
    "__pycache__",
    "__pypackages__",
    "venv",
    ".venv",
    "build",
    "dist",
    "out",
    "CMakeFiles",
    ".cache",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    ".parcel-cache",
    ".next",
    ".nuxt",
    ".svelte-kit",
    ".gradle",
    ".terraform",
    ".thumbnails",
    "Trash",
    "lost+found",
})

#: Nomi di directory/file esclusi di default in modo case-insensitive (temporanei, vecchi, copertura, PoC, privati).
DEFAULT_EXCLUDED_CASEFOLD_NAMES: FrozenSet[str] = frozenset({
    "tmp",
    "temp",
    "old",
    "bak",
    "lcov",
    "lcov-report",
    "lcov_report",
    "htmlcov",
    "poc",
    "pocs",
    "privato",
    "privati",
    "private",
    "doc_privati",
    "docs_privati",
    "doc-privati",
    "docs-privati",
    "doc privati",
    "docs privati",
    "documenti_privati",
    "documenti-privati",
    "documenti privati",
    "private_doc",
    "private_docs",
    "private-doc",
    "private-docs",
    "private doc",
    "private docs",
    "doc_private",
    "docs_private",
    "doc-private",
    "docs-private",
})

#: Suffissi composti di archivi compressi esclusi di default (controllati in minuscolo prima di `fnmatch`).
DEFAULT_EXCLUDED_COMPRESSED_SUFFIXES: Tuple[str, ...] = (
    ".zip",
    ".7z",
    ".7zip",
    ".rar",
    ".tar",
    ".tar.gz",
    ".tgz",
    ".tar.bz2",
    ".tbz",
    ".tbz2",
    ".tar.xz",
    ".txz",
    ".tar.zst",
    ".tzst",
    ".tar.lz",
    ".tar.lz4",
    ".gz",
    ".bz2",
    ".xz",
    ".zst",
    ".lz4",
    ".lzma",
    ".cab",
    ".arj",
    ".z",
)

#: Pattern glob (case-insensitive) per file/cartelle esclusi di default (temporanei, `audit*`, `lcov*`, `poc`, doc privati).
DEFAULT_EXCLUDED_NAME_GLOBS: Tuple[str, ...] = (
    "*.tmp",
    "*.temp",
    "*.bak",
    "*.old",
    "*.swp",
    "*.swo",
    "*~",
    "*.pyc",
    "*.pyo",
    "audit*",
    "lcov*",
    "*.lcov",
    "*lcov*.info",
    "poc_*",
    "poc-*",
    "poc.*",
    "*doc*privat*",
    "*privat*doc*",
)

#: Elenco predefinito di pattern di esclusione salvati nei profili Vindex (rsync, Borg, Tar).
DEFAULT_EXCLUDE_PATTERNS: List[str] = [
    ".cache",
    ".cache/*",
    ".local/share/Trash/*",
    ".var/app/*/cache/*",
    "**/.thumbnails/*",
    "**/target",
    "**/target/*",
    "**/node_modules",
    "**/node_modules/*",
    "**/tmp",
    "**/tmp/*",
    "**/temp",
    "**/temp/*",
    "**/old",
    "**/old/*",
    "**/bak",
    "**/bak/*",
    "**/venv",
    "**/venv/*",
    "**/.venv",
    "**/.venv/*",
    "**/build",
    "**/build/*",
    "**/dist",
    "**/dist/*",
    "**/__pycache__",
    "**/__pycache__/*",
    "**/.pytest_cache/*",
    "**/.mypy_cache/*",
    "**/.ruff_cache/*",
    "**/lcov",
    "**/lcov/*",
    "**/lcov*",
    "**/*.lcov",
    "**/poc",
    "**/poc/*",
    "**/pocs",
    "**/pocs/*",
    "**/poc_*",
    "**/poc-*",
    "**/poc.*",
    "**/audit*",
    "**/*doc*privat*",
    "**/*privat*doc*",
    "**/privati",
    "**/privati/*",
    "**/private",
    "**/private/*",
    "**/*.zip",
    "**/*.7z",
    "**/*.rar",
    "**/*.tar",
    "**/*.tar.gz",
    "**/*.tgz",
    "**/*.tar.bz2",
    "**/*.tbz2",
    "**/*.tar.xz",
    "**/*.txz",
    "**/*.tar.zst",
    "**/*.tzst",
    "**/*.gz",
    "**/*.bz2",
    "**/*.xz",
    "**/*.zst",
    "**/*~",
    "**/*.tmp",
    "**/*.temp",
    "**/*.bak",
    "**/*.old",
    "**/*.swp",
    "**/*.pyc",
]


def is_name_excluded_by_default(name: str, include_hidden: bool = False) -> bool:
    """Stabilisce se il nome base di un file o directory è escluso per impostazione predefinita.

    Esclude automaticamente:
    - File e cartelle nascosti che iniziano con `'.'` quando `include_hidden` è `False`.
    - Directory di build, dipendenze e cache (`target`, `node_modules`, `__pycache__`, `venv`, `build`, `dist`).
    - Directory temporanee o vecchie (`tmp`, `temp`, `old`, `bak`).
    - Report di copertura `lcov` (`lcov`, `lcov-report`, `lcov.info`, `*.lcov`).
    - Documenti e cartelle privati (`doc_privati`, `docs_privati`, `private_docs`, `*doc*privat*`, `privati`, `private`).
    - Cartelle e file Proof-of-Concept (`poc`, `pocs`, `poc_*`, `poc-*`, `poc.*`).
    - File e directory di audit (`audit*`).
    - Archivi già compressi (`*.zip`, `*.tar.*`, `*.tgz`, `*.gz`, `*.bz2`, `*.xz`, `*.zst`, `*.7z`, `*.rar`).
    - File temporanei, di backup o bytecode (`*.tmp`, `*.old`, `*.bak`, `*~`, `*.swp`, `*.pyc`).

    # Parametri
    - `name`: Nome base del file o della cartella.
    - `include_hidden`: Se `False` (predefinito), tutti gli elementi che iniziano con `'.'` sono esclusi.

    # Valore di ritorno
    `True` se il nome rientra tra le esclusioni predefinite (`OFF`), `False` altrimenti.
    """
    if not name:
        return False
    if not include_hidden and name.startswith("."):
        return True
    if name in DEFAULT_EXCLUDED_EXACT_NAMES:
        return True

    lower_name = name.casefold()
    if lower_name in DEFAULT_EXCLUDED_CASEFOLD_NAMES:
        return True
    for comp_ext in DEFAULT_EXCLUDED_COMPRESSED_SUFFIXES:
        if lower_name.endswith(comp_ext):
            return True
    for pat in DEFAULT_EXCLUDED_NAME_GLOBS:
        if fnmatch.fnmatch(lower_name, pat):
            return True
    return False


def get_xdg_data_home() -> Path:
    """Restituisce la directory dati XDG dedicata a Vindex (`~/.local/share/vindex`).

    # Parametri
    Nessun parametro richiesto.

    # Valore di ritorno
    Percorso `Path` della cartella dati utente per Vindex.
    """
    data_home = os.environ.get("XDG_DATA_HOME")
    if data_home:
        return Path(data_home) / APP_NAME
    return Path.home() / ".local" / "share" / APP_NAME


def get_xdg_config_home() -> Path:
    """Restituisce la directory di configurazione XDG dedicata a Vindex (`~/.config/vindex`).

    # Parametri
    Nessun parametro richiesto.

    # Valore di ritorno
    Percorso `Path` della cartella di configurazione utente.
    """
    config_home = os.environ.get("XDG_CONFIG_HOME")
    if config_home:
        return Path(config_home) / APP_NAME
    return Path.home() / ".config" / APP_NAME


def get_db_path() -> Path:
    """Determina e inizializza il percorso del file database SQLite `history.db`.

    # Parametri
    Nessun parametro richiesto.

    # Valore di ritorno
    Percorso `Path` completo al file `history.db` (con fallback locale in caso di XDG sola lettura).
    """
    data_dir = get_xdg_data_home()
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        data_dir = Path("./.vindex_data").resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "history.db"


def get_standard_user_directories() -> Dict[str, str]:
    """Rileva le directory utente standard XDG (Documenti, Immagini, Scaricati, ecc.).

    # Parametri
    Nessun parametro richiesto.

    # Valore di ritorno
    Dizionario ordinato `etichetta_italiana -> percorso_assoluto`.
    """
    home = Path.home()
    dirs = {
        "Documenti": str(home / "Documenti" if (home / "Documenti").exists() else home / "Documents"),
        "Immagini": str(home / "Immagini" if (home / "Immagini").exists() else home / "Pictures"),
        "Scaricati": str(home / "Scaricati" if (home / "Scaricati").exists() else home / "Downloads"),
        "Scrivania": str(home / "Scrivania" if (home / "Scrivania").exists() else home / "Desktop"),
        "Musica": str(home / "Musica" if (home / "Musica").exists() else home / "Music"),
        "Video": str(home / "Video" if (home / "Video").exists() else home / "Videos"),
        "Configurazioni (.config)": str(home / ".config"),
    }

    xdg_keys = [
        ("DOCUMENTS", "Documenti"),
        ("PICTURES", "Immagini"),
        ("DOWNLOAD", "Scaricati"),
        ("DESKTOP", "Scrivania"),
        ("MUSIC", "Musica"),
        ("VIDEOS", "Video"),
    ]
    for key, label in xdg_keys:
        try:
            res = subprocess.run(
                ["xdg-user-dir", key],
                capture_output=True,
                text=True,
                check=False,
                timeout=2,
            )
            if res.returncode == 0:
                p = res.stdout.strip()
                if p and os.path.isdir(p) and p != str(home):
                    dirs[label] = p
        except Exception:
            pass

    return dirs


def create_default_profile(destination_path: str = "") -> Profile:
    """Crea il profilo predefinito escludendo di default file/cartelle nascosti e cartelle tecniche.

    # Parametri
    - `destination_path`: Percorso opzionale della cartella di destinazione (default `~/Backup_Vindex`).

    # Valore di ritorno
    Istanza `Profile` configurata con `include_hidden=False` ed esclusioni standard v3 attive.
    """
    std_dirs = get_standard_user_directories()
    sources = [
        p
        for p in std_dirs.values()
        if os.path.exists(p) and not os.path.basename(p).startswith(".")
    ]

    if not destination_path:
        destination_path = str(Path.home() / "Backup_Vindex")

    return Profile(
        id="default",
        name="Backup Standard Home",
        engine=EngineType.RSYNC,
        source_paths=sources,
        exclude_patterns=list(DEFAULT_EXCLUDE_PATTERNS),
        destination_path=destination_path,
        include_hidden=False,
        options={"defaults_v3_applied": True},
    )
