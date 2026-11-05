"""System configuration and XDG directory detection for Vindex."""

from __future__ import annotations
import os
import subprocess
from pathlib import Path
from typing import Dict, List
from core.models import Profile, EngineType

APP_NAME = "vindex"
APP_DISPLAY_NAME = "Vindex"

DEFAULT_EXCLUDE_PATTERNS = [
    ".cache",
    ".cache/*",
    ".local/share/Trash/*",
    ".var/app/*/cache/*",
    "**/.thumbnails/*",
    "**/*~",
    "**/*.tmp",
    "**/.pytest_cache/*",
    "**/__pycache__/*",
]


def get_xdg_data_home() -> Path:
    data_home = os.environ.get("XDG_DATA_HOME")
    if data_home:
        return Path(data_home) / APP_NAME
    return Path.home() / ".local" / "share" / APP_NAME


def get_xdg_config_home() -> Path:
    config_home = os.environ.get("XDG_CONFIG_HOME")
    if config_home:
        return Path(config_home) / APP_NAME
    return Path.home() / ".config" / APP_NAME


def get_db_path() -> Path:
    data_dir = get_xdg_data_home()
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        # Fallback in caso di ambiente con ~/.local/share in sola lettura (sandbox, container)
        data_dir = Path("./.vindex_data").resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "history.db"


def get_standard_user_directories() -> Dict[str, str]:
    """Detects standard XDG user directories (Documents, Downloads, Pictures, etc.)

    Falls back to convention in ~/.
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

    # Try xdg-user-dir command if available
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
    """Creates a sensible default profile for the user's home."""
    std_dirs = get_standard_user_directories()
    # Filter to only existing directories
    sources = [p for p in std_dirs.values() if os.path.exists(p)]

    if not destination_path:
        # Default destination: ~/Backup_Vindex if nothing else is specified
        destination_path = str(Path.home() / "Backup_Vindex")

    return Profile(
        id="default",
        name="Backup Standard Home",
        engine=EngineType.RSYNC,
        source_paths=sources,
        exclude_patterns=list(DEFAULT_EXCLUDE_PATTERNS),
        destination_path=destination_path,
        include_hidden=True,
        options={},
    )
