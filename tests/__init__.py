"""Suite di test per Vindex."""

import sys
from pathlib import Path

# Assicura che la directory src sia nel sys.path per tutti i test
src_path = str(Path(__file__).resolve().parent.parent / "src")
if src_path not in sys.path:
    sys.path.insert(0, src_path)
