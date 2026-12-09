"""Gestione dell'albero selettivo gerarchico per il motore di backup Tar.

Implementa la logica di selezione/deselezione ricorsiva di directory e file
con caricamento lazy dei nodi figli ed esclusioni predefinite intelligenti:
- Di default risultano automaticamente esclusi (`OFF` / `No`):
  - cartelle e file nascosti (`.` quando `include_hidden=False`),
  - collegamenti simbolici (`soft-link`) e fisici (`hard-link` con `st_nlink > 1`),
  - `target`, `node_modules`, `tmp`, `temp`, `old`, `bak`, `__pycache__`, `venv`, `.venv`, `build`, `dist`,
  - documenti privati (`doc_privati`, `private_docs`, `privati`, `*doc*privat*`),
  - report `lcov`, file `audit*`, cartelle/file `poc`,
  - archivi già compressi (`*.zip`, `*.tar.*`, `*.gz`, `*.bz2`, `*.xz`, `*.zst`, `*.7z`, `*.rar`).
- Tutti gli elementi rimangono comunque visibili nell'albero con switch `No` (`OFF`)
  e possono essere attivati singolarmente (`Sì` / `ON`) dall'utente.
"""

from __future__ import annotations
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from core.config import is_name_excluded_by_default
from core.logger import log_event


@dataclass(frozen=True)
class TarTreeEntry:
    """Rappresenta una voce (file, sottodirectory o link) nell'albero della cartella radice.

    # Parametri
    - `rel_path`: Percorso relativo rispetto alla radice (con separatore `'/'`, `""` per la radice).
    - `name`: Nome base del file o della directory visualizzato nell'interfaccia.
    - `is_dir`: `True` se la voce è una directory reale (non symlink a directory), `False` altrimenti.
    - `is_symlink`: `True` se la voce è un collegamento simbolico (`soft-link`).
    - `is_hardlink`: `True` se la voce è un file regolare con più riferimenti inode (`st_nlink > 1`).
    - `nlink_count`: Numero di hard-link dell'inode (`st_nlink`).
    - `size_bytes`: Dimensione in byte del file (`0` per directory e symlink).
    - `is_default_excluded`: `True` se l'elemento è escluso per impostazione predefinita.
    """

    rel_path: str
    name: str
    is_dir: bool
    is_symlink: bool = False
    is_hardlink: bool = False
    nlink_count: int = 1
    size_bytes: int = 0
    is_default_excluded: bool = False


@dataclass
class TarWalkPlan:
    """Piano di archiviazione risolto a partire dall'albero selettivo su disco.

    # Parametri
    - `root_path`: Percorso assoluto risolto della directory radice.
    - `included_arcnames`: Lista ordinata dei percorsi relativi a `root_path.parent` da passare a `tar`.
    - `included_rel_paths`: Lista dei percorsi relativi rispetto a `root_path` inclusi nell'archivio.
    - `excluded_rel_paths`: Lista dei rami o file esclusi (di default o manualmente dall'utente).
    - `file_sizes`: Mappa `arcname -> dimensione in byte` per il calcolo dell'avanzamento in tempo reale.
    - `total_files`: Conteggio totale dei file (non directory) inclusi.
    - `total_dirs`: Conteggio totale delle directory incluse.
    - `total_bytes`: Somma totale in byte dei file inclusi prima della compressione.
    """

    root_path: Path
    included_arcnames: List[str]
    included_rel_paths: List[str]
    excluded_rel_paths: List[str]
    file_sizes: Dict[str, int]
    total_files: int
    total_dirs: int
    total_bytes: int


def normalize_rel_path(rel_path: str) -> str:
    """Normalizza un percorso relativo in formato POSIX privo di slash iniziali o finali.

    # Parametri
    - `rel_path`: Percorso relativo grezzo (es. `"./dati/tabella.csv"` o `""`).

    # Valore di ritorno
    Stringa normalizzata (es. `"dati/tabella.csv"`, oppure `""` per la radice).
    """
    if not rel_path or rel_path in (".", "/"):
        return ""
    cleaned = rel_path.replace("\\", "/").strip("/")
    if cleaned == ".":
        return ""
    return cleaned


def is_strict_descendant(candidate: str, ancestor: str) -> bool:
    """Verifica se `candidate` è un discendente stretto del percorso `ancestor`.

    # Parametri
    - `candidate`: Percorso relativo normalizzato del potenziale discendente.
    - `ancestor`: Percorso relativo normalizzato del potenziale antenato (`""` per la radice).

    # Valore di ritorno
    `True` se `candidate` si trova gerarchicamente sotto `ancestor` e non coincide con esso.
    """
    if ancestor == "":
        return candidate != ""
    return candidate.startswith(f"{ancestor}/")


def parent_rel_path(rel_path: str) -> Optional[str]:
    """Restituisce il percorso relativo della directory padre di `rel_path`.

    # Parametri
    - `rel_path`: Percorso relativo normalizzato.

    # Valore di ritorno
    Percorso relativo del padre (`""` per i figli diretti della radice), oppure `None` se `rel_path == ""`.
    """
    norm = normalize_rel_path(rel_path)
    if norm == "":
        return None
    if "/" not in norm:
        return ""
    return norm.rsplit("/", 1)[0]


def detect_link_type(full_path: Path) -> Optional[str]:
    """Ispeziona tramite `lstat` se un percorso sul filesystem è un soft-link o un hard-link.

    # Parametri
    - `full_path`: Percorso completo sul disco dell'elemento da controllare.

    # Valore di ritorno
    `"soft-link"` per collegamenti simbolici, `"hard-link"` per file regolari con `st_nlink > 1`,
    oppure `None` per directory e file ordinari.
    """
    try:
        st = full_path.lstat()
    except OSError:
        return None

    if stat.S_ISLNK(st.st_mode):
        return "soft-link"
    if stat.S_ISREG(st.st_mode) and st.st_nlink > 1:
        return "hard-link"
    return None


class TarTreeSelection:
    """Modello di selezione gerarchica ricorsiva per directory e file di un archivio Tar.

    Mantiene un dizionario compatto di regole `rules: Dict[str, bool]` combinato con
    le regole di esclusione predefinite (file/cartelle nascosti, link hard/soft, `target`,
    `node_modules`, `tmp`, `old`, `doc_privati`, `lcov`, archivi compressi, `audit*`, `poc`),
    garantendo caricamento lazy e libertà di override manuale su ogni singolo elemento.
    """

    def __init__(
        self,
        root_path: str = "",
        include_hidden: bool = False,
        rules: Optional[Dict[str, bool]] = None,
        apply_default_excludes: bool = True,
    ) -> None:
        """Inizializza il modello di selezione ad albero per la directory radice indicata.

        # Parametri
        - `root_path`: Percorso sul filesystem della directory radice da archiviare.
        - `include_hidden`: Se `False` (default), i file/cartelle che iniziano con `'.'` sono esclusi di default.
        - `rules`: Mappa opzionale `rel_path -> bool` ripristinata da un profilo salvato.
        - `apply_default_excludes`: Se `True` (default), applica tutte le esclusioni automatiche predefinite.
        """
        self.root_path: str = str(Path(root_path).expanduser().resolve()) if root_path else ""
        self.include_hidden: bool = bool(include_hidden)
        self.apply_default_excludes: bool = bool(apply_default_excludes)
        self.rules: Dict[str, bool] = {"": True}
        if rules:
            loaded: Dict[str, bool] = {}
            for k, v in rules.items():
                loaded[normalize_rel_path(k)] = bool(v)
            if "" not in loaded:
                loaded[""] = True
            self.rules = loaded

    def is_excluded_by_default_rule(self, name: str) -> bool:
        """Verifica se il solo nome base di un file o cartella è escluso per regola predefinita.

        # Parametri
        - `name`: Nome base del file o della sottocartella.

        # Valore di ritorno
        `True` se le esclusioni predefinite sono attive e `name` vi rientra, `False` altrimenti.
        """
        if not self.apply_default_excludes:
            return False
        return is_name_excluded_by_default(name, include_hidden=self.include_hidden)

    def is_rel_path_excluded_by_default(self, norm_rel_path: str) -> bool:
        """Verifica se un percorso relativo è escluso di default per nome, pattern o link (hard/soft).

        # Parametri
        - `norm_rel_path`: Percorso relativo normalizzato rispetto a `self.root_path`.

        # Valore di ritorno
        `True` se l'elemento è escluso per impostazione predefinita, `False` altrimenti.
        """
        if not self.apply_default_excludes or norm_rel_path == "":
            return False
        base_name = norm_rel_path.rsplit("/", 1)[-1]
        if is_name_excluded_by_default(base_name, include_hidden=self.include_hidden):
            return True
        if self.root_path:
            link_kind = detect_link_type(Path(self.root_path) / norm_rel_path)
            if link_kind is not None:
                return True
        return False

    def set_root_path(self, root_path: str, reset_rules: bool = True) -> None:
        """Imposta o aggiorna la directory radice selezionata applicando le esclusioni di default.

        # Parametri
        - `root_path`: Nuovo percorso della directory radice.
        - `reset_rules`: Se `True`, reimposta la selezione standard (radice `ON`, esclusioni default `OFF`).

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        resolved = str(Path(root_path).expanduser().resolve()) if root_path else ""
        changed = resolved != self.root_path
        self.root_path = resolved
        if reset_rules or changed:
            self.apply_default_excludes = True
            self.rules = {"": True}
        log_event(
            "INFO",
            "TarTreeSelection.set_root_path",
            f"Impostata directory radice Tar: '{self.root_path}' (reset_rules={reset_rules}).",
        )

    def set_include_hidden(self, include_hidden: bool) -> None:
        """Aggiorna l'inclusione predefinita per file e cartelle nascosti (dotfiles `.`).

        # Parametri
        - `include_hidden`: `True` per includere di default i dotfiles, `False` per escluderli di default.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self.include_hidden = bool(include_hidden)
        log_event(
            "INFO",
            "TarTreeSelection.set_include_hidden",
            f"Inclusione predefinita file nascosti (dotfiles) impostata a: {self.include_hidden}.",
        )

    def reset_to_defaults(self) -> None:
        """Ripristina la selezione predefinita: radice attiva ed esclusioni standard (`OFF`) applicate.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self.apply_default_excludes = True
        self.rules = {"": True}
        log_event(
            "INFO",
            "TarTreeSelection.reset_to_defaults",
            "Ripristinata selezione predefinita (nascosti, link hard/soft, target, node_modules, tmp, old, doc privati, lcov, zip, audit*, poc esclusi).",
        )

    def select_all(self) -> None:
        """Forza l'attivazione (`ON`) di tutti i file, link e sottodirectory, inclusi gli esclusi di default.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self.apply_default_excludes = False
        self.rules = {"": True}
        log_event(
            "INFO",
            "TarTreeSelection.select_all",
            "Selezionati forzatamente tutti i rami dell'albero Tar (inclusi nascosti, link ed esclusi di default).",
        )

    def deselect_all(self) -> None:
        """Disattiva (`OFF`) l'intera directory radice e tutti i suoi sotto-rami e file.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self.apply_default_excludes = True
        self.rules = {"": False}
        log_event("INFO", "TarTreeSelection.deselect_all", "Deselezionati tutti i rami dell'albero Tar.")

    def get_subtree_default(self, rel_path: str) -> bool:
        """Determina lo stato predefinito di un nodo combinando override utente ed esclusioni di default.

        Risale da `rel_path` verso la radice `""`:
        - Se incontra una regola esplicita dell'utente in `self.rules`, restituisce tale valore.
        - Se incontra un elemento escluso di default (per nome/pattern o perché soft-link/hard-link)
          privo di override esplicito, restituisce `False`.

        # Parametri
        - `rel_path`: Percorso relativo del nodo rispetto a `root_path`.

        # Valore di ritorno
        `True` se il sottoalbero è attivo per default/override, `False` se escluso.
        """
        curr: Optional[str] = normalize_rel_path(rel_path)
        while curr is not None:
            if curr in self.rules:
                return self.rules[curr]
            if curr != "" and self.is_rel_path_excluded_by_default(curr):
                return False
            curr = parent_rel_path(curr)
        return True

    def _inherited_default_without_own_rule(self, norm_rel_path: str) -> bool:
        """Calcola lo stato che `norm_rel_path` avrebbe se non fosse presente in `self.rules`.

        # Parametri
        - `norm_rel_path`: Percorso relativo normalizzato non vuoto.

        # Valore di ritorno
        Valore booleano ereditato dal padre o dalle regole di esclusione predefinite.
        """
        if norm_rel_path == "":
            return True
        if self.is_rel_path_excluded_by_default(norm_rel_path):
            return False
        parent = parent_rel_path(norm_rel_path)
        return self.get_subtree_default(parent) if parent is not None else True

    def is_switch_active(self, rel_path: str) -> bool:
        """Calcola lo stato effettivo dello switch (`ON`/`OFF`) per un nodo dell'albero.

        Un nodo risulta `ON` (`True`) se il suo stato `get_subtree_default` è `True` oppure se
        contiene almeno un discendente esplicitamente attivato dall'utente (`True`). Risulta
        `OFF` (`False`) solo quando né il nodo stesso né alcuno dei suoi discendenti è attivo.

        # Parametri
        - `rel_path`: Percorso relativo del file o della sottodirectory (`""` per la radice).

        # Valore di ritorno
        `True` se il nodo deve risultare attivo/incluso (`ON`), `False` altrimenti (`OFF`).
        """
        norm = normalize_rel_path(rel_path)
        if self.get_subtree_default(norm):
            return True
        for k, v in self.rules.items():
            if v and is_strict_descendant(k, norm):
                return True
        return False

    def list_direct_children(self, rel_dir: str = "") -> List[TarTreeEntry]:
        """Elenca in modo lazy tutti i figli diretti di una directory nell'albero.

        Rileva tramite una singola chiamata `stat(follow_symlinks=False)` sia i soft-link
        sia gli hard-link (`st_nlink > 1`), contrassegnandoli come esclusi di default (`OFF`),
        pur lasciandoli visibili e attivabili singolarmente nell'interfaccia.

        # Parametri
        - `rel_dir`: Percorso relativo della directory da esplorare (`""` per la radice).

        # Valore di ritorno
        Lista ordinata di `TarTreeEntry` corrispondenti ai figli immediati di `rel_dir`.
        """
        if not self.root_path:
            return []

        norm_dir = normalize_rel_path(rel_dir)
        target_dir = Path(self.root_path) / norm_dir if norm_dir else Path(self.root_path)
        if not target_dir.exists() or not target_dir.is_dir():
            return []

        dirs_list: List[TarTreeEntry] = []
        files_list: List[TarTreeEntry] = []

        try:
            with os.scandir(target_dir) as it:
                for entry in it:
                    child_rel = f"{norm_dir}/{entry.name}" if norm_dir else entry.name
                    try:
                        st = entry.stat(follow_symlinks=False)
                        is_sym = stat.S_ISLNK(st.st_mode)
                        is_d = stat.S_ISDIR(st.st_mode)
                        is_reg = stat.S_ISREG(st.st_mode)
                        nlinks = int(st.st_nlink)
                        is_hard = is_reg and nlinks > 1
                        size = int(st.st_size) if is_reg else 0
                    except OSError:
                        is_sym = False
                        is_d = False
                        nlinks = 1
                        is_hard = False
                        size = 0

                    def_excl = self.apply_default_excludes and (
                        is_name_excluded_by_default(entry.name, include_hidden=self.include_hidden)
                        or is_sym
                        or is_hard
                    )
                    item = TarTreeEntry(
                        rel_path=child_rel,
                        name=entry.name,
                        is_dir=is_d,
                        is_symlink=is_sym,
                        is_hardlink=is_hard,
                        nlink_count=nlinks,
                        size_bytes=size,
                        is_default_excluded=def_excl,
                    )
                    if is_d:
                        dirs_list.append(item)
                    else:
                        files_list.append(item)
        except OSError as ex:
            log_event(
                "WARNING",
                "TarTreeSelection.list_direct_children",
                f"Impossibile leggere la directory '{target_dir}': {ex}",
            )
            return []

        dirs_list.sort(key=lambda e: (e.is_default_excluded, e.name.lower()))
        files_list.sort(key=lambda e: (e.is_default_excluded, e.name.lower()))
        return dirs_list + files_list

    def set_state(self, rel_path: str, active: bool) -> None:
        """Imposta lo stato `ON`/`OFF` di un nodo propagando la modifica a figli e antenati.

        # Parametri
        - `rel_path`: Percorso relativo del nodo modificato (`""` per la radice).
        - `active`: Nuovo stato booleano (`True` = `ON`/incluso, `False` = `OFF`/escluso).

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        norm = normalize_rel_path(rel_path)

        # 1. Propagazione verso il basso: rimuove tutte le regole sui discendenti stretti
        to_delete = [k for k in self.rules if is_strict_descendant(k, norm)]
        for k in to_delete:
            del self.rules[k]

        if norm == "":
            self.rules = {"": bool(active)}
            log_event(
                "INFO",
                "TarTreeSelection.set_state",
                f"Stato radice '{self.root_path}' impostato ricorsivamente a {'ON' if active else 'OFF'}.",
            )
            return

        self.rules[norm] = bool(active)
        self._simplify_rule_if_redundant(norm)

        # 2. Propagazione verso l'alto: verifica collasso automatico dei padri
        curr_parent = parent_rel_path(norm)
        while curr_parent is not None:
            children = self.list_direct_children(curr_parent)
            if children:
                all_off = all(not self.is_switch_active(c.rel_path) for c in children)
                if all_off:
                    desc = [k for k in self.rules if is_strict_descendant(k, curr_parent)]
                    for k in desc:
                        del self.rules[k]
                    self.rules[curr_parent] = False
                    self._simplify_rule_if_redundant(curr_parent)
                    curr_parent = parent_rel_path(curr_parent)
                    continue

                if not self.get_subtree_default(curr_parent):
                    standard_children = [c for c in children if not c.is_default_excluded]
                    if standard_children and all(
                        self.get_subtree_default(c.rel_path) for c in standard_children
                    ):
                        self.rules[curr_parent] = True
                        self._simplify_rule_if_redundant(curr_parent)
                        for c in children:
                            self._simplify_rule_if_redundant(c.rel_path)
                        curr_parent = parent_rel_path(curr_parent)
                        continue

            break

        log_event(
            "INFO",
            "TarTreeSelection.set_state",
            f"Nodo '{norm}' impostato a {'ON' if active else 'OFF'} (regole attive: {len(self.rules)}).",
        )

    def _simplify_rule_if_redundant(self, rel_path: str) -> None:
        """Elimina una regola da `self.rules` se coincide già con lo stato ereditato/predefinito.

        # Parametri
        - `rel_path`: Percorso relativo della regola da semplificare.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        norm = normalize_rel_path(rel_path)
        if norm == "" or norm not in self.rules:
            return
        if self.rules[norm] == self._inherited_default_without_own_rule(norm):
            del self.rules[norm]

    def count_custom_overrides(self) -> Tuple[int, int]:
        """Conta le modifiche manuali di esclusione ed inclusione effettuate dall'utente.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Tupla `(esclusioni_manuali, inclusioni_manuali)` presenti in `self.rules` oltre alla radice.
        """
        exclusions = sum(1 for k, v in self.rules.items() if k != "" and not v)
        inclusions = sum(1 for k, v in self.rules.items() if k != "" and v)
        return exclusions, inclusions

    def _format_default_exclusion_reason(self, rel_path: str, name: str, full_path: Path) -> str:
        """Produce l'etichetta descrittiva della ragione di esclusione per il report `.log`.

        # Parametri
        - `rel_path`: Percorso relativo dell'elemento escluso.
        - `name`: Nome base del file o della directory.
        - `full_path`: Percorso completo su disco.

        # Valore di ritorno
        Suffisso esplicativo (es. `" [soft-link escluso di default]"`, `" [hard-link escluso di default]"`
        o `" [escluso di default]"`), oppure stringa vuota se escluso manualmente dall'utente.
        """
        if rel_path in self.rules or not self.apply_default_excludes:
            return ""
        link_kind = detect_link_type(full_path)
        if link_kind == "soft-link":
            return " [soft-link escluso di default]"
        if link_kind == "hard-link":
            return " [hard-link escluso di default]"
        if is_name_excluded_by_default(name, include_hidden=self.include_hidden):
            return " [escluso di default]"
        return ""

    def build_walk_plan(self, exclude_patterns: Optional[List[str]] = None) -> TarWalkPlan:
        """Esplora il filesystem applicando le regole dell'albero e costruisce il piano per `tar`.

        Pota immediatamente qualsiasi ramo, file o link (hard/soft) con `is_switch_active == False`,
        annotando la ragione specifica dell'esclusione per il file `.log` finale.

        # Parametri
        - `exclude_patterns`: Parametro opzionale mantenuto per compatibilità d'interfaccia.

        # Valore di ritorno
        Istanza `TarWalkPlan` completa di percorsi, conteggi e dimensioni.

        # Errori
        Solleva `FileNotFoundError` se `self.root_path` non è impostato o non esiste sul disco.
        """
        _ = exclude_patterns
        if not self.root_path:
            raise FileNotFoundError("Nessuna directory radice specificata per l'archivio Tar.")

        root = Path(self.root_path).expanduser().resolve()
        if not root.exists() or not root.is_dir():
            raise FileNotFoundError(f"La directory radice '{root}' non esiste o non è una cartella.")

        root_name = root.name or "root"

        included_arcnames: List[str] = []
        included_rel_paths: List[str] = []
        excluded_rel_paths: List[str] = []
        file_sizes: Dict[str, int] = {}
        total_files = 0
        total_dirs = 0
        total_bytes = 0

        if not self.is_switch_active(""):
            excluded_rel_paths.append("/")
            return TarWalkPlan(
                root_path=root,
                included_arcnames=[],
                included_rel_paths=[],
                excluded_rel_paths=excluded_rel_paths,
                file_sizes={},
                total_files=0,
                total_dirs=0,
                total_bytes=0,
            )

        for current_root, dirs, files in os.walk(root, topdown=True, followlinks=False):
            curr_path = Path(current_root)
            rel_dir = "" if curr_path == root else curr_path.relative_to(root).as_posix()

            arc_dir = root_name if rel_dir == "" else f"{root_name}/{rel_dir}"
            included_arcnames.append(arc_dir)
            included_rel_paths.append("/" if rel_dir == "" else f"{rel_dir}/")
            total_dirs += 1

            # Filtra e ordina sottodirectory (e symlink a directory) potando subito i rami OFF
            dirs.sort(key=lambda d: d.lower())
            kept_dirs: List[str] = []
            for d_name in dirs:
                child_rel = f"{rel_dir}/{d_name}" if rel_dir else d_name
                full_child = curr_path / d_name

                if not self.is_switch_active(child_rel):
                    tag = self._format_default_exclusion_reason(child_rel, d_name, full_child)
                    excluded_rel_paths.append(f"{child_rel}/{tag}")
                    continue

                if full_child.is_symlink():
                    arc_sym = f"{root_name}/{child_rel}"
                    included_arcnames.append(arc_sym)
                    included_rel_paths.append(child_rel)
                    file_sizes[arc_sym] = 0
                    total_files += 1
                else:
                    kept_dirs.append(d_name)

            dirs[:] = kept_dirs

            # Filtra e ordina i file (inclusi soft-link a file e hard-link) nella directory corrente
            files.sort(key=lambda f: f.lower())
            for f_name in files:
                file_rel = f"{rel_dir}/{f_name}" if rel_dir else f_name
                full_file = curr_path / f_name

                if not self.is_switch_active(file_rel):
                    tag = self._format_default_exclusion_reason(file_rel, f_name, full_file)
                    excluded_rel_paths.append(f"{file_rel}{tag}")
                    continue

                try:
                    f_size = full_file.lstat().st_size if not full_file.is_symlink() else 0
                except OSError:
                    f_size = 0

                arc_file = f"{root_name}/{file_rel}"
                included_arcnames.append(arc_file)
                included_rel_paths.append(file_rel)
                file_sizes[arc_file] = f_size
                total_files += 1
                total_bytes += f_size

        log_event(
            "INFO",
            "TarTreeSelection.build_walk_plan",
            f"Piano Tar generato per '{root}': {total_files} file, {total_dirs} cartelle, "
            f"{total_bytes} byte inclusi, {len(excluded_rel_paths)} elementi esclusi.",
        )

        return TarWalkPlan(
            root_path=root,
            included_arcnames=included_arcnames,
            included_rel_paths=included_rel_paths,
            excluded_rel_paths=excluded_rel_paths,
            file_sizes=file_sizes,
            total_files=total_files,
            total_dirs=total_dirs,
            total_bytes=total_bytes,
        )

    def to_dict(self) -> Dict[str, Any]:
        """Serializza la selezione corrente in un dizionario salvabile in `Profile.options`.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Dizionario JSON-compatibile con `root_path`, `include_hidden`, `apply_default_excludes` e `rules`.
        """
        return {
            "root_path": self.root_path,
            "include_hidden": self.include_hidden,
            "apply_default_excludes": self.apply_default_excludes,
            "rules": dict(self.rules),
        }

    @classmethod
    def from_profile(cls, profile: Any) -> TarTreeSelection:
        """Costruisce un'istanza `TarTreeSelection` leggendo le opzioni di un `Profile`.

        # Parametri
        - `profile`: Istanza `Profile` da cui estrarre radice, `include_hidden` e regole albero.

        # Valore di ritorno
        Istanza `TarTreeSelection` sincronizzata con il profilo.
        """
        opts = getattr(profile, "options", {}) or {}
        saved_sel = opts.get("tar_selection") or {}
        root_path = (
            opts.get("tar_root_path")
            or saved_sel.get("root_path")
            or (
                profile.source_paths[0]
                if getattr(profile, "engine", None) == "tar" and getattr(profile, "source_paths", None)
                else ""
            )
        )
        rules = saved_sel.get("rules")
        apply_def = bool(saved_sel.get("apply_default_excludes", True))
        return cls(
            root_path=root_path,
            include_hidden=bool(getattr(profile, "include_hidden", False)),
            rules=rules if isinstance(rules, dict) else None,
            apply_default_excludes=apply_def,
        )
