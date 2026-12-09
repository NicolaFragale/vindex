"""Esportazione delle implementazioni dei motori di backup di Vindex."""

from core.engines.base import AbstractBackupEngine
from core.engines.rsync_engine import RsyncEngine
from core.engines.borg_engine import BorgEngine
from core.engines.tar_engine import TarEngine

#: Elenco pubblico dei motori di backup esportati dal pacchetto `core.engines`.
__all__ = ["AbstractBackupEngine", "RsyncEngine", "BorgEngine", "TarEngine"]
