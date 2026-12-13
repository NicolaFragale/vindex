"""Interfaccia Grafica GTK4 + Libadwaita localizzata (i18n JSON) per Vindex.

Fornisce un'interfaccia utente desktop completa e multilingua (`it`, `en`, ...) per:
- Configurazione profili, cartelle standard/personalizzate e import/export JSON
- Selezione motore: `rsync` (snapshot ad hard-link), `BorgBackup` (deduplicazione CDC)
  e `Tar Compresso` (`.tar.gz`, `.tar.bz2`, `.tar.xz`, `.tar.zst`)
- Esplorazione ad albero lazy della directory radice per Tar con switch ricorsivi On/Off
- Commutazione dinamica in tempo reale della lingua tramite selettore nella `Adw.HeaderBar`
- Monitoraggio avanzamento in tempo reale e console Live Log strutturata
- Consultazione del file `.log` generato e ripristino interattivo degli snapshot
"""

from __future__ import annotations
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, GObject, Gtk, Gio, Pango
from dasbus.connection import SessionMessageBus
from core.config import (
    APP_VERSION,
    DEFAULT_EXCLUDE_PATTERNS,
    create_default_profile,
    get_standard_user_directories,
)
from core.db import Database
from core.engines.borg_engine import BorgEngine
from core.engines.rsync_engine import RsyncEngine
from core.engines.tar_engine import TarEngine, format_human_bytes
from core.filesystem import analyze_destination
from core.logger import log_event
from core.models import BorgCompression, EngineType, Profile, Snapshot, SnapshotStatus, TarCompression
from core.tar_tree import TarTreeSelection
from daemon.service import DBUS_OBJECT_PATH, DBUS_SERVICE_NAME
from i18n import get_i18n, t

#: Codici ordinati dei metodi di compressione Tar disponibili nel selettore GUI.
TAR_COMPRESSION_CODES: List[str] = [
    TarCompression.GZ.value,
    TarCompression.BZ2.value,
    TarCompression.XZ.value,
    TarCompression.ZST.value,
]

#: Codici ordinati dei metodi di compressione BorgBackup disponibili nel selettore GUI.
BORG_COMPRESSION_CODES: List[str] = [
    BorgCompression.AUTO_LZ4.value,
    BorgCompression.NONE.value,
    BorgCompression.ZSTD.value,
    BorgCompression.AUTO_ZSTD.value,
]


def get_tar_compression_label(code: str) -> str:
    """Restituisce l'etichetta localizzata per un metodo di compressione Tar.

    # Parametri
    - `code`: Codice del formato di compressione (`"gz"`, `"bz2"`, `"xz"`, `"zst"`).

    # Valore di ritorno
    Stringa localizzata tramite il catalogo JSON attivo, comprensiva di eventuale avviso se non installato.
    """
    label = t(f"engine.comp_{code}")
    if not TarEngine.is_compression_available(code):
        label += t("engine.compressor_missing_tag")
    return label


def get_snapshot_contained_dirs(snapshot: Snapshot) -> List[str]:
    """Ispeziona `snapshot_ref` su disco, archivio Borg o report Tar per estrarre le cartelle incluse.

    # Parametri
    - `snapshot`: Istanza `Snapshot` di cui individuare le directory principali.

    # Valore di ritorno
    Lista ordinata (fino a 5 elementi) dei nomi delle directory principali contenute nel backup.
    """
    if not snapshot.snapshot_ref:
        return []

    # Caso 1: Archivio BorgBackup
    if "::" in snapshot.snapshot_ref or snapshot.engine == EngineType.BORG:
        try:
            res = subprocess.run(
                ["borg", "list", snapshot.snapshot_ref],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode == 0:
                dirs = set()
                for line in res.stdout.splitlines():
                    parts = line.strip().split()
                    if parts and parts[0].startswith("d"):
                        path = parts[-1]
                        segments = [s for s in path.split("/") if s and not s.startswith(".")]
                        if segments:
                            dirs.add(segments[-1])
                return sorted(list(dirs))[:5]
        except Exception:
            return []

    ref_path = Path(snapshot.snapshot_ref)

    # Caso 2: Archivio Tar Compresso
    if snapshot.engine == EngineType.TAR or ref_path.is_file():
        companion_log = ref_path.parent / f"{snapshot.id}.log"
        if companion_log.is_file():
            try:
                with open(companion_log, "r", encoding="utf-8", errors="replace") as lf:
                    for _ in range(20):
                        line = lf.readline()
                        if not line:
                            break
                        if line.startswith("Radice Sorgente"):
                            parts = line.split(":", 1)
                            if len(parts) == 2:
                                root_str = parts[1].strip()
                                if root_str and root_str != "--":
                                    return [Path(root_str).name or root_str]
            except OSError:
                pass

        if ref_path.is_file() and shutil.which("tar"):
            try:
                proc = subprocess.Popen(
                    ["tar", "-tf", str(ref_path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                )
                top_names = set()
                if proc.stdout:
                    for idx, entry in enumerate(proc.stdout):
                        seg = entry.strip().split("/", 1)[0]
                        if seg:
                            top_names.add(seg)
                        if idx >= 30 or len(top_names) >= 5:
                            break
                proc.terminate()
                return sorted(list(top_names))[:5]
            except Exception:
                return []
        return []

    # Caso 3: Directory snapshot rsync
    if not ref_path.exists():
        return []
    try:
        top_dirs = [p for p in ref_path.iterdir() if p.is_dir() and not p.name.startswith(".")]
        if len(top_dirs) == 1 and top_dirs[0].name == "home":
            curr = top_dirs[0]
            while True:
                children = [p for p in curr.iterdir() if p.is_dir() and not p.name.startswith(".")]
                if len(children) == 1:
                    curr = children[0]
                else:
                    top_dirs = children if children else [curr]
                    break
        return sorted([p.name for p in top_dirs])
    except Exception:
        return []


class TarTreeNodeObject(GObject.Object):
    """Oggetto GObject che rappresenta un nodo (cartella o file) nel `Gtk.TreeListModel` di Tar."""

    rel_path = GObject.Property(type=str, default="")
    name = GObject.Property(type=str, default="")
    is_dir = GObject.Property(type=bool, default=False)
    size_label = GObject.Property(type=str, default="")
    active = GObject.Property(type=bool, default=True)

    def __init__(
        self,
        rel_path: str,
        name: str,
        is_dir: bool,
        size_label: str,
        active: bool,
    ) -> None:
        """Inizializza un nodo GObject per una riga della vista ad albero Tar.

        # Parametri
        - `rel_path`: Percorso relativo rispetto alla directory radice (`""` per la radice).
        - `name`: Nome visualizzato della cartella o del file.
        - `is_dir`: `True` se il nodo è una directory espandibile.
        - `size_label`: Etichetta secondaria con dimensione del file o tipo nodo.
        - `active`: Stato iniziale dello switch di inclusione (`True` = On, `False` = Off).
        """
        super().__init__(
            rel_path=rel_path,
            name=name,
            is_dir=is_dir,
            size_label=size_label,
            active=active,
        )


class VindexWindow(Adw.ApplicationWindow):
    """Finestra principale localizzata dell'applicazione desktop Vindex (GTK4 / Libadwaita)."""

    def __init__(self, **kwargs) -> None:
        """Costruisce la finestra principale, carica cataloghi i18n, profilo attivo e proxy D-Bus.

        # Parametri
        - `**kwargs`: Argomenti standard inoltrati a `Adw.ApplicationWindow`.
        """
        super().__init__(**kwargs)
        self.i18n = get_i18n()
        self.set_title(t("app.window_title", version=APP_VERSION))
        self.set_default_size(960, 820)

        self.db = Database()
        self.bus: Optional[SessionMessageBus] = None
        self.proxy = None
        self._is_loading_profile: bool = False
        self._is_switching_language: bool = False
        self._updating_tree_switches: bool = False
        self._syncing_hidden_switches: bool = False
        self._snapshot_rows: List[Gtk.Widget] = []
        self._rendered_snapshot_rows: List[Tuple[Adw.ActionRow, Snapshot]] = []
        self._custom_path_widgets: Dict[str, Adw.ActionRow] = {}
        self._custom_rm_buttons: Dict[str, Gtk.Button] = {}
        self._std_original_labels: Dict[str, str] = {}
        self._all_snapshots: List[Snapshot] = []
        self._selected_snapshot: Optional[Snapshot] = None
        self._last_daemon_state: Optional[bool] = None
        self._is_backup_running: bool = False
        self._last_tar_log_path: Optional[Path] = None
        self._available_langs: List[Tuple[str, str, str]] = self.i18n.get_available_languages()

        # Registro dei nodi GObject attualmente caricati in modo lazy nell'albero Tar
        self._loaded_tar_nodes: Dict[str, TarTreeNodeObject] = {}
        self._tar_item_bindings: Dict[Gtk.ListItem, Tuple] = {}

        self.profile: Profile = self.db.get_profile("default") or create_default_profile(
            destination_path=str(Path.home() / "Backup_Vindex")
        )
        self._ensure_default_profile_exclusions()

        self.tar_selection: TarTreeSelection = TarTreeSelection.from_profile(self.profile)

        std_paths = set(get_standard_user_directories().values())
        base_sources = (
            self.profile.options.get("non_tar_source_paths", self.profile.source_paths)
            if self.profile.engine == EngineType.TAR
            else self.profile.source_paths
        )
        self.custom_paths: List[str] = [p for p in base_sources if p not in std_paths]

        self._build_ui()
        self._init_dbus()
        self._load_profile_into_ui()
        self._refresh_snapshots()

        self.append_log(
            f"Vindex avviato (lingua UI: '{self.i18n.get_language()}'). Interfaccia GTK4 pronta.",
            level="INFO",
            context="VindexWindow.__init__",
        )
        if self._check_daemon_connection():
            self.append_log(
                "Connesso al servizio Demone Vindex su Session Bus.",
                level="INFO",
                context="VindexWindow.__init__",
            )
        else:
            self.append_log(
                "Demone Vindex non attivo. Verrà avviato automaticamente al primo backup.",
                level="INFO",
                context="VindexWindow.__init__",
            )

        GLib.timeout_add(500, self._poll_daemon_status)

    def _init_dbus(self) -> None:
        """Inizializza il proxy client D-Bus verso il servizio `org.vindex.BackupService`.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        try:
            self.bus = SessionMessageBus()
            self.proxy = self.bus.get_proxy(DBUS_SERVICE_NAME, DBUS_OBJECT_PATH)
        except Exception:
            self.proxy = None

    def _build_ui(self) -> None:
        """Costruisce la barra superiore con controlli demone, selettore lingua e pagine viste.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        toolbar_view = Adw.ToolbarView()
        self.set_content(toolbar_view)

        header_bar = Adw.HeaderBar()
        title_widget = Adw.ViewSwitcherTitle()
        header_bar.set_title_widget(title_widget)

        # Controlli stato Demone a sinistra nell'HeaderBar
        daemon_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        daemon_box.set_valign(Gtk.Align.CENTER)

        self.daemon_status_label = Gtk.Label(label=t("daemon.status_off"))
        self.daemon_status_label.set_margin_end(4)
        daemon_box.append(self.daemon_status_label)

        self.btn_start_daemon = Gtk.Button(label=t("daemon.btn_start"))
        self.btn_start_daemon.set_icon_name("media-playback-start-symbolic")
        self.btn_start_daemon.add_css_class("suggested-action")
        self.btn_start_daemon.connect("clicked", lambda _: self._start_daemon())
        daemon_box.append(self.btn_start_daemon)

        self.btn_stop_daemon = Gtk.Button(label=t("daemon.btn_stop"))
        self.btn_stop_daemon.set_icon_name("media-playback-stop-symbolic")
        self.btn_stop_daemon.add_css_class("destructive-action")
        self.btn_stop_daemon.set_sensitive(False)
        self.btn_stop_daemon.connect("clicked", lambda _: self._stop_daemon())
        daemon_box.append(self.btn_stop_daemon)

        header_bar.pack_start(daemon_box)

        # Selettore lingua UI a destra nell'HeaderBar
        lang_labels = [f"{flag} {name}" for _, name, flag in self._available_langs]
        self.lang_dropdown = Gtk.DropDown.new_from_strings(lang_labels)
        self.lang_dropdown.set_valign(Gtk.Align.CENTER)
        self.lang_dropdown.set_tooltip_text(t("app.lang_tooltip"))
        curr_lang = self.i18n.get_language()
        curr_idx = next(
            (i for i, (code, _, _) in enumerate(self._available_langs) if code == curr_lang),
            0,
        )
        self.lang_dropdown.set_selected(curr_idx)
        self.lang_dropdown.connect("notify::selected", self._on_language_dropdown_changed)
        header_bar.pack_end(self.lang_dropdown)

        toolbar_view.add_top_bar(header_bar)

        self.view_stack = Adw.ViewStack()
        if hasattr(title_widget, "set_view_stack"):
            title_widget.set_view_stack(self.view_stack)
        else:
            title_widget.set_stack(self.view_stack)

        toolbar_view.set_content(self.view_stack)

        self._backup_page_widget = self._build_backup_page()
        self.view_stack.add_titled_with_icon(
            self._backup_page_widget, "backup", t("app.tab_backup"), "document-save-symbolic"
        )

        self._restore_page_widget = self._build_restore_page()
        self.view_stack.add_titled_with_icon(
            self._restore_page_widget, "restore", t("app.tab_restore"), "edit-undo-symbolic"
        )
        self.view_stack.connect("notify::visible-child-name", self._on_page_changed)

        bottom_bar = Adw.ViewSwitcherBar()
        if hasattr(bottom_bar, "set_view_stack"):
            bottom_bar.set_view_stack(self.view_stack)
        else:
            bottom_bar.set_stack(self.view_stack)

        title_widget.bind_property(
            "title-visible", bottom_bar, "reveal", GObject.BindingFlags.SYNC_CREATE
        )
        toolbar_view.add_bottom_bar(bottom_bar)

    def _on_language_dropdown_changed(self, dropdown: Gtk.DropDown, _pspec: GObject.ParamSpec) -> None:
        """Gestisce il cambio di lingua dall'HeaderBar aggiornando l'intera GUI a caldo.

        # Parametri
        - `dropdown`: Widget `Gtk.DropDown` della lingua.
        - `_pspec`: Specifica della proprietà `selected`.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if self._is_switching_language:
            return
        idx = dropdown.get_selected()
        if 0 <= idx < len(self._available_langs):
            lang_code, lang_name, _ = self._available_langs[idx]
            if lang_code != self.i18n.get_language():
                self.i18n.set_language(lang_code, persist=True)
                self._apply_translations_to_ui()
                self.append_log(
                    f"Lingua dell'interfaccia grafica cambiata dinamicamente in: {lang_name} ({lang_code}).",
                    level="INFO",
                    context="VindexWindow._on_language_dropdown_changed",
                )

    def _build_engine_string_list(self) -> Gtk.StringList:
        """Costruisce il modello `Gtk.StringList` localizzato per il dropdown del motore di backup.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Istanza `Gtk.StringList` con le etichette localizzate di `rsync`, `BorgBackup` e `Tar`.
        """
        borg_label = t("engine.opt_borg")
        if not BorgEngine.is_available():
            borg_label += t("engine.not_installed_tag")
        tar_label = t("engine.opt_tar")
        if not TarEngine.is_available():
            tar_label += t("engine.not_installed_tag")
        return Gtk.StringList.new([
            t("engine.opt_rsync"),
            borg_label,
            tar_label,
        ])

    def _build_tar_compression_string_list(self) -> Gtk.StringList:
        """Costruisce il modello `Gtk.StringList` localizzato per i metodi di compressione Tar.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Istanza `Gtk.StringList` con le descrizioni di `tar.gz`, `tar.bz2`, `tar.xz` e `tar.zst`.
        """
        return Gtk.StringList.new([get_tar_compression_label(c) for c in TAR_COMPRESSION_CODES])

    def _build_sort_options_list(self) -> List[str]:
        """Restituisce la lista localizzata dei criteri di ordinamento nella scheda Ripristino.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Lista di stringhe tradotte per `self.snap_sort_dropdown`.
        """
        return [
            t("restore.sort_date_desc"),
            t("restore.sort_date_asc"),
            t("restore.sort_id_asc"),
            t("restore.sort_id_desc"),
            t("restore.sort_dir_asc"),
        ]

    def _apply_translations_to_ui(self) -> None:
        """Riapplica a caldo tutte le stringhe localizzate ai widget esistenti senza riavviare la finestra.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self._is_switching_language = True
        prev_loading = self._is_loading_profile
        self._is_loading_profile = True
        try:
            # Titolo finestra, tooltip lingua e titoli tab ViewStack
            self.set_title(t("app.window_title", version=APP_VERSION))
            self.lang_dropdown.set_tooltip_text(t("app.lang_tooltip"))

            backup_stack_page = self.view_stack.get_page(self._backup_page_widget)
            if backup_stack_page:
                backup_stack_page.set_title(t("app.tab_backup"))
            restore_stack_page = self.view_stack.get_page(self._restore_page_widget)
            if restore_stack_page:
                restore_stack_page.set_title(t("app.tab_restore"))

            # Stato Demone e Banner
            is_running = bool(self._last_daemon_state)
            self.daemon_status_label.set_text(
                t("daemon.status_on") if is_running else t("daemon.status_off")
            )
            self.btn_start_daemon.set_label(t("daemon.btn_start"))
            self.btn_stop_daemon.set_label(t("daemon.btn_stop"))
            self.banner.set_title(t("daemon.banner_disconnected"))
            self.banner.set_button_label(t("daemon.btn_start"))

            # Gruppo 0: Profilo
            self.profile_group.set_title(t("profile.group_title"))
            self.profile_group.set_description(t("profile.group_desc"))
            self.profile_action_row.set_title(t("profile.active_row"))
            self.btn_load_profile.set_label(t("profile.btn_load"))
            self.btn_load_profile.set_tooltip_text(t("profile.btn_load_tip"))
            self.btn_export_profile.set_label(t("profile.btn_export"))
            self.btn_export_profile.set_tooltip_text(t("profile.btn_export_tip"))

            # Gruppo 1: Motore e Compressione Tar
            self.engine_group.set_title(t("engine.group_title"))
            self.engine_group.set_description(t("engine.group_desc"))
            self.engine_combo.set_title(t("engine.tech_row"))
            saved_eng_idx = self.engine_combo.get_selected()
            self.engine_combo.set_model(self._build_engine_string_list())
            self.engine_combo.set_selected(saved_eng_idx)

            self.tar_compression_combo.set_title(t("engine.tar_comp_row"))
            self.tar_compression_combo.set_subtitle(t("engine.tar_comp_sub"))
            saved_comp_idx = self.tar_compression_combo.get_selected()
            self.tar_compression_combo.set_model(self._build_tar_compression_string_list())
            self.tar_compression_combo.set_selected(saved_comp_idx)

            # Gruppo 2A & 3A: Sorgenti Standard e Personalizzate
            self.std_group.set_title(t("sources.std_title"))
            self.std_group.set_description(t("sources.std_desc"))
            for path, row in self.std_switches.items():
                orig_lbl = self._std_original_labels.get(path, "")
                key = f"sources.xdg_{orig_lbl}"
                translated_xdg = t(key)
                row.set_title(orig_lbl if translated_xdg == key else translated_xdg)

            self.hidden_switch.set_title(t("sources.hidden_title"))
            self.hidden_switch.set_subtitle(t("sources.hidden_sub"))

            self.custom_group.set_title(t("sources.custom_title"))
            self.custom_group.set_description(t("sources.custom_desc"))
            self.custom_add_row.set_title(t("sources.custom_add_row"))
            self.custom_add_btn.set_label(t("sources.custom_add_btn"))
            for rm_btn in self._custom_rm_buttons.values():
                rm_btn.set_tooltip_text(t("sources.custom_rm_tip"))

            # Gruppo 2B: Albero Selettivo Tar
            self.tar_tree_group.set_title(t("tar_tree.group_title"))
            self.tar_tree_group.set_description(t("tar_tree.group_desc"))
            self.tar_root_row.set_title(t("tar_tree.root_row_title"))
            self.btn_select_tar_root.set_label(t("tar_tree.btn_select_root"))
            self.tar_hidden_switch.set_title(t("tar_tree.hidden_title"))
            self.tar_hidden_switch.set_subtitle(t("tar_tree.hidden_sub"))
            self.tar_summary_row.set_title(t("tar_tree.summary_row_title"))
            self.btn_tar_defaults.set_label(t("tar_tree.btn_default"))
            self.btn_tar_defaults.set_tooltip_text(t("tar_tree.btn_default_tip"))
            self.btn_tar_all_on.set_label(t("tar_tree.btn_all_yes"))
            self.btn_tar_all_on.set_tooltip_text(t("tar_tree.btn_all_yes_tip"))
            self.btn_tar_all_off.set_label(t("tar_tree.btn_all_no"))
            self.btn_tar_all_off.set_tooltip_text(t("tar_tree.btn_all_no_tip"))
            self.btn_tar_reload.set_tooltip_text(t("tar_tree.btn_reload_tip"))
            self._rebuild_tar_tree_view()

            # Gruppo 4: Destinazione
            self.dest_group.set_title(t("destination.group_title"))
            self.dest_group.set_description(t("destination.group_desc"))
            self.dest_row.set_title(t("destination.row_title"))
            self.change_dest_btn.set_label(t("destination.btn_browse"))

            # Gruppo 5 & 6: Avanzamento e Live Log
            self.progress_group.set_title(t("progress.group_title"))
            if not self._is_backup_running:
                self.status_label.set_text(t("progress.status_idle"))
                if self.progress_bar.get_fraction() == 0.0:
                    self.progress_bar.set_text(t("progress.bar_ready"))
                elif self.progress_bar.get_fraction() >= 1.0:
                    self.progress_bar.set_text(t("progress.bar_completed"))
                self.metrics_label.set_text(
                    t("progress.metrics_fmt", file="--", speed="--", eta="--")
                )
            self.start_btn.set_label(t("progress.btn_start"))
            self.cancel_btn.set_label(t("progress.btn_cancel"))
            self.view_tar_log_btn.set_label(t("progress.btn_view_tar_log"))

            self.log_group.set_title(t("log.group_title"))
            self.log_group.set_description(t("log.group_desc"))

            # Pagina Ripristino Snapshot
            self._restore_page_widget.set_title(t("restore.page_title"))
            self.filter_group.set_title(t("restore.filter_group_title"))
            self.filter_group.set_description(t("restore.filter_group_desc"))
            self.filter_row.set_title(t("restore.search_row"))
            self.snap_search_entry.set_placeholder_text(t("restore.search_placeholder"))
            self.sort_row.set_title(t("restore.sort_row"))
            saved_sort_idx = self.snap_sort_dropdown.get_selected()
            self.snap_sort_dropdown.set_model(Gtk.StringList.new(self._build_sort_options_list()))
            self.snap_sort_dropdown.set_selected(saved_sort_idx)
            self.refresh_disk_btn.set_label(t("restore.btn_refresh_disk"))

            self.selected_group.set_title(t("restore.detail_group_title"))
            self.selected_group.set_description(t("restore.detail_group_desc"))
            self.btn_view_selected_log.set_label(t("restore.btn_view_log"))
            self.btn_restore_selected.set_label(t("restore.btn_restore_selected"))

            self.snaps_group.set_title(t("restore.list_group_title"))
            self.snaps_group.set_description(t("restore.list_group_desc"))

            if self._selected_snapshot:
                self._render_selected_snapshot_details(self._selected_snapshot)
            else:
                self.selected_detail_row.set_title(t("restore.detail_none_title"))
                self.selected_detail_row.set_subtitle(t("restore.detail_none_sub"))

            self._apply_snapshot_filter_and_sort()
        finally:
            self._is_loading_profile = prev_loading
            self._is_switching_language = False

    def _build_backup_page(self) -> Adw.PreferencesPage:
        """Costruisce la pagina 'Backup & Sorgenti' localizzata con selezione motore, albero Tar e Live Log.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Widget `Adw.PreferencesPage` configurato.
        """
        prefs_page = Adw.PreferencesPage()

        self.banner = Adw.Banner()
        self.banner.set_title(t("daemon.banner_disconnected"))
        self.banner.set_button_label(t("daemon.btn_start"))
        self.banner.connect("button-clicked", lambda _: self._start_daemon())

        # Gruppo 0: Gestione Profilo
        self.profile_group = Adw.PreferencesGroup()
        self.profile_group.set_title(t("profile.group_title"))
        self.profile_group.set_description(t("profile.group_desc"))

        self.profile_action_row = Adw.ActionRow()
        self.profile_action_row.set_title(t("profile.active_row"))
        self.profile_name_label = Gtk.Label(label=f"{self.profile.name} ({self.profile.id})")
        self.profile_name_label.set_valign(Gtk.Align.CENTER)
        self.profile_action_row.add_suffix(self.profile_name_label)

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_valign(Gtk.Align.CENTER)

        self.btn_load_profile = Gtk.Button(label=t("profile.btn_load"))
        self.btn_load_profile.set_icon_name("document-open-symbolic")
        self.btn_load_profile.set_tooltip_text(t("profile.btn_load_tip"))
        self.btn_load_profile.connect("clicked", self._on_load_profile_dialog)
        btn_box.append(self.btn_load_profile)

        self.btn_export_profile = Gtk.Button(label=t("profile.btn_export"))
        self.btn_export_profile.set_icon_name("document-save-as-symbolic")
        self.btn_export_profile.set_tooltip_text(t("profile.btn_export_tip"))
        self.btn_export_profile.connect("clicked", self._on_export_profile_dialog)
        btn_box.append(self.btn_export_profile)

        self.profile_action_row.add_suffix(btn_box)
        self.profile_group.add(self.profile_action_row)
        prefs_page.add(self.profile_group)

        # Gruppo 1: Motore di Backup + Metodo di Compressione Tar
        self.engine_group = Adw.PreferencesGroup()
        self.engine_group.set_title(t("engine.group_title"))
        self.engine_group.set_description(t("engine.group_desc"))

        self.engine_combo = Adw.ComboRow()
        self.engine_combo.set_title(t("engine.tech_row"))
        self.engine_combo.set_model(self._build_engine_string_list())
        self.engine_combo.connect("notify::selected", self._on_engine_changed)
        self.engine_group.add(self.engine_combo)

        self.tar_compression_combo = Adw.ComboRow()
        self.tar_compression_combo.set_title(t("engine.tar_comp_row"))
        self.tar_compression_combo.set_subtitle(t("engine.tar_comp_sub"))
        self.tar_compression_combo.set_model(self._build_tar_compression_string_list())
        self.tar_compression_combo.connect("notify::selected", self._on_tar_compression_changed)
        self.tar_compression_combo.set_visible(False)
        self.engine_group.add(self.tar_compression_combo)

        self.borg_compression_combo = Adw.ComboRow()
        self.borg_compression_combo.set_title(t("engine.borg_comp_row"))
        self.borg_compression_combo.set_subtitle(t("engine.borg_comp_sub"))
        self.borg_compression_combo.set_model(self._build_borg_compression_string_list())
        self.borg_compression_combo.connect("notify::selected", self._on_borg_compression_changed)
        self.borg_compression_combo.set_visible(False)
        self.engine_group.add(self.borg_compression_combo)

        prefs_page.add(self.engine_group)

        # Gruppo 2A: Directory Standard della Home (visibile per rsync / Borg)
        self.std_group = Adw.PreferencesGroup()
        self.std_group.set_title(t("sources.std_title"))
        self.std_group.set_description(t("sources.std_desc"))
        self.std_switches: Dict[str, Adw.SwitchRow] = {}

        for label, path in get_standard_user_directories().items():
            row = Adw.SwitchRow()
            key = f"sources.xdg_{label}"
            tr_lbl = t(key)
            row.set_title(label if tr_lbl == key else tr_lbl)
            row.set_subtitle(path)
            row.set_active(not os.path.basename(path).startswith("."))
            row.connect("notify::active", self._on_std_switch_toggled)
            self.std_switches[path] = row
            self._std_original_labels[path] = label
            self.std_group.add(row)

        self.hidden_switch = Adw.SwitchRow()
        self.hidden_switch.set_title(t("sources.hidden_title"))
        self.hidden_switch.set_subtitle(t("sources.hidden_sub"))
        self.hidden_switch.set_active(False)
        self.hidden_switch.connect("notify::active", self._on_hidden_switch_toggled)
        self.std_group.add(self.hidden_switch)

        prefs_page.add(self.std_group)

        # Gruppo 3A: Cartelle Personalizzate (visibile per rsync / Borg)
        self.custom_group = Adw.PreferencesGroup()
        self.custom_group.set_title(t("sources.custom_title"))
        self.custom_group.set_description(t("sources.custom_desc"))

        self.custom_add_row = Adw.ActionRow()
        self.custom_add_row.set_title(t("sources.custom_add_row"))
        self.custom_add_btn = Gtk.Button(label=t("sources.custom_add_btn"))
        self.custom_add_btn.add_css_class("suggested-action")
        self.custom_add_btn.set_valign(Gtk.Align.CENTER)
        self.custom_add_btn.connect("clicked", self._on_add_custom_folder)
        self.custom_add_row.add_suffix(self.custom_add_btn)
        self.custom_add_row.set_activatable_widget(self.custom_add_btn)
        self.custom_group.add(self.custom_add_row)

        prefs_page.add(self.custom_group)

        # Gruppo 2B: Albero Selettivo Directory Radice (visibile solo per Tar Compresso)
        self.tar_tree_group = self._build_tar_tree_group()
        self.tar_tree_group.set_visible(False)
        prefs_page.add(self.tar_tree_group)

        # Gruppo 4: Destinazione
        self.dest_group = Adw.PreferencesGroup()
        self.dest_group.set_title(t("destination.group_title"))
        self.dest_group.set_description(t("destination.group_desc"))

        self.dest_row = Adw.ActionRow()
        self.dest_row.set_title(t("destination.row_title"))
        self.dest_row.set_subtitle(self.profile.destination_path)

        self.change_dest_btn = Gtk.Button(label=t("destination.btn_browse"))
        self.change_dest_btn.set_valign(Gtk.Align.CENTER)
        self.change_dest_btn.connect("clicked", self._on_change_destination)
        self.dest_row.add_suffix(self.change_dest_btn)
        self.dest_group.add(self.dest_row)

        self.dest_fs_warning_row = Adw.ActionRow()
        self.dest_fs_warning_row.set_title("")
        self.dest_fs_warning_row.set_subtitle("")
        self.dest_fs_warning_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
        self.dest_fs_warning_row.add_css_class("warning")
        self.dest_fs_warning_row.set_visible(False)
        self.dest_group.add(self.dest_fs_warning_row)

        prefs_page.add(self.dest_group)

        # Gruppo 5: Avanzamento e Controlli
        self.progress_group = Adw.PreferencesGroup()
        self.progress_group.set_title(t("progress.group_title"))

        self.status_label = Gtk.Label(label=t("progress.status_idle"))
        self.status_label.set_xalign(0.0)
        self.status_label.add_css_class("heading")

        self.metrics_label = Gtk.Label(
            label=t("progress.metrics_fmt", file="--", speed="--", eta="--")
        )
        self.metrics_label.set_xalign(0.0)
        self.metrics_label.add_css_class("caption")

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_show_text(True)
        self.progress_bar.set_fraction(0.0)
        self.progress_bar.set_text(t("progress.bar_ready"))

        action_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        action_btns.set_margin_top(8)

        self.start_btn = Gtk.Button(label=t("progress.btn_start"))
        self.start_btn.add_css_class("suggested-action")
        self.start_btn.add_css_class("pill")
        self.start_btn.connect("clicked", self._on_start_backup)

        self.cancel_btn = Gtk.Button(label=t("progress.btn_cancel"))
        self.cancel_btn.add_css_class("destructive-action")
        self.cancel_btn.add_css_class("pill")
        self.cancel_btn.set_sensitive(False)
        self.cancel_btn.connect("clicked", self._on_cancel_backup)

        self.view_tar_log_btn = Gtk.Button(label=t("progress.btn_view_tar_log"))
        self.view_tar_log_btn.set_icon_name("text-x-generic-symbolic")
        self.view_tar_log_btn.add_css_class("pill")
        self.view_tar_log_btn.set_visible(False)
        self.view_tar_log_btn.connect("clicked", self._on_view_last_tar_log)

        action_btns.append(self.start_btn)
        action_btns.append(self.cancel_btn)
        action_btns.append(self.view_tar_log_btn)

        prog_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        prog_box.set_margin_top(4)
        prog_box.set_margin_bottom(8)
        prog_box.append(self.status_label)
        prog_box.append(self.progress_bar)
        prog_box.append(self.metrics_label)
        prog_box.append(action_btns)

        self.progress_group.add(prog_box)
        prefs_page.add(self.progress_group)

        # Gruppo 6: Live Console Log
        self.log_group = Adw.PreferencesGroup()
        self.log_group.set_title(t("log.group_title"))
        self.log_group.set_description(t("log.group_desc"))

        scrolled_log = Gtk.ScrolledWindow()
        scrolled_log.set_min_content_height(150)
        scrolled_log.set_max_content_height(210)
        scrolled_log.set_has_frame(True)

        self.log_text_view = Gtk.TextView()
        self.log_text_view.set_editable(False)
        self.log_text_view.set_cursor_visible(False)
        self.log_text_view.set_monospace(True)
        self.log_text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_buffer = self.log_text_view.get_buffer()

        scrolled_log.set_child(self.log_text_view)
        self.log_group.add(scrolled_log)

        prefs_page.add(self.log_group)
        return prefs_page

    def _build_tar_tree_group(self) -> Adw.PreferencesGroup:
        """Costruisce il pannello localizzato 'Directory Radice e Selezione Albero (Tar)'.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Istanza `Adw.PreferencesGroup` contenente controlli della radice e albero file/sottodirectory.
        """
        group = Adw.PreferencesGroup()
        group.set_title(t("tar_tree.group_title"))
        group.set_description(t("tar_tree.group_desc"))

        self.tar_root_row = Adw.ActionRow()
        self.tar_root_row.set_title(t("tar_tree.root_row_title"))
        self.tar_root_row.set_subtitle(t("tar_tree.root_none_sub"))
        root_icon = Gtk.Image.new_from_icon_name("folder-open-symbolic")
        self.tar_root_row.add_prefix(root_icon)

        self.btn_select_tar_root = Gtk.Button(label=t("tar_tree.btn_select_root"))
        self.btn_select_tar_root.add_css_class("suggested-action")
        self.btn_select_tar_root.set_valign(Gtk.Align.CENTER)
        self.btn_select_tar_root.connect("clicked", self._on_select_tar_root_folder)
        self.tar_root_row.add_suffix(self.btn_select_tar_root)
        self.tar_root_row.set_activatable_widget(self.btn_select_tar_root)
        group.add(self.tar_root_row)

        self.tar_hidden_switch = Adw.SwitchRow()
        self.tar_hidden_switch.set_title(t("tar_tree.hidden_title"))
        self.tar_hidden_switch.set_subtitle(t("tar_tree.hidden_sub"))
        self.tar_hidden_switch.set_active(False)
        self.tar_hidden_switch.connect("notify::active", self._on_tar_hidden_switch_toggled)
        group.add(self.tar_hidden_switch)

        self.tar_summary_row = Adw.ActionRow()
        self.tar_summary_row.set_title(t("tar_tree.summary_row_title"))
        self.tar_summary_row.set_subtitle(t("tar_tree.summary_no_valid_root"))

        tree_tools_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tree_tools_box.set_valign(Gtk.Align.CENTER)

        self.btn_tar_defaults = Gtk.Button(label=t("tar_tree.btn_default"))
        self.btn_tar_defaults.set_tooltip_text(t("tar_tree.btn_default_tip"))
        self.btn_tar_defaults.connect("clicked", self._on_tar_reset_defaults)
        tree_tools_box.append(self.btn_tar_defaults)

        self.btn_tar_all_on = Gtk.Button(label=t("tar_tree.btn_all_yes"))
        self.btn_tar_all_on.set_tooltip_text(t("tar_tree.btn_all_yes_tip"))
        self.btn_tar_all_on.connect("clicked", self._on_tar_select_all)
        tree_tools_box.append(self.btn_tar_all_on)

        self.btn_tar_all_off = Gtk.Button(label=t("tar_tree.btn_all_no"))
        self.btn_tar_all_off.set_tooltip_text(t("tar_tree.btn_all_no_tip"))
        self.btn_tar_all_off.connect("clicked", self._on_tar_deselect_all)
        tree_tools_box.append(self.btn_tar_all_off)

        self.btn_tar_reload = Gtk.Button(icon_name="view-refresh-symbolic")
        self.btn_tar_reload.set_tooltip_text(t("tar_tree.btn_reload_tip"))
        self.btn_tar_reload.connect("clicked", lambda _: self._rebuild_tar_tree_view())
        tree_tools_box.append(self.btn_tar_reload)

        self.tar_summary_row.add_suffix(tree_tools_box)
        group.add(self.tar_summary_row)

        self.tar_root_store = Gio.ListStore.new(TarTreeNodeObject)
        self.tar_tree_model = Gtk.TreeListModel.new(
            self.tar_root_store,
            False,
            False,
            self._create_tar_child_model,
        )
        selection_wrapper = Gtk.NoSelection.new(self.tar_tree_model)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._on_tar_listitem_setup)
        factory.connect("bind", self._on_tar_listitem_bind)
        factory.connect("unbind", self._on_tar_listitem_unbind)

        self.tar_list_view = Gtk.ListView.new(selection_wrapper, factory)
        self.tar_list_view.add_css_class("rich-list")

        self.tar_tree_scrolled = Gtk.ScrolledWindow()
        self.tar_tree_scrolled.set_min_content_height(280)
        self.tar_tree_scrolled.set_max_content_height(400)
        self.tar_tree_scrolled.set_has_frame(True)
        self.tar_tree_scrolled.set_margin_top(8)
        self.tar_tree_scrolled.set_child(self.tar_list_view)
        group.add(self.tar_tree_scrolled)

        return group

    def _create_tar_child_model(self, item: GObject.Object) -> Optional[Gio.ListStore]:
        """Popola in modalità lazy i figli diretti di una directory quando viene espansa nell'albero.

        # Parametri
        - `item`: Istanza `TarTreeNodeObject` espansa dall'utente nel `Gtk.TreeExpander`.

        # Valore di ritorno
        `Gio.ListStore` contenente i figli diretti se `item` è una directory, altrimenti `None`.
        """
        if not isinstance(item, TarTreeNodeObject) or not item.is_dir:
            return None

        entries = self.tar_selection.list_direct_children(item.rel_path)
        child_store = Gio.ListStore.new(TarTreeNodeObject)

        for entry in entries:
            is_act = self.tar_selection.is_switch_active(entry.rel_path)
            if entry.is_symlink:
                size_lbl = t("tar_tree.kind_softlink")
            elif entry.is_dir:
                size_lbl = t("tar_tree.kind_folder")
            elif entry.is_hardlink:
                size_lbl = t(
                    "tar_tree.kind_hardlink",
                    size=self._format_size(entry.size_bytes),
                    count=entry.nlink_count,
                )
            else:
                size_lbl = self._format_size(entry.size_bytes)

            if entry.is_default_excluded and self.tar_selection.apply_default_excludes:
                size_lbl = t("tar_tree.default_excluded_tag", label=size_lbl)
            node_obj = TarTreeNodeObject(
                rel_path=entry.rel_path,
                name=entry.name,
                is_dir=entry.is_dir,
                size_label=size_lbl,
                active=is_act,
            )
            self._loaded_tar_nodes[entry.rel_path] = node_obj
            child_store.append(node_obj)

        log_event(
            "INFO",
            "VindexWindow._create_tar_child_model",
            f"Caricati in modo lazy {len(entries)} elementi per il ramo '{item.rel_path or '/'}'.",
        )
        return child_store

    def _on_tar_listitem_setup(self, factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
        """Inizializza i widget riutilizzabili di una singola riga dell'albero Tar.

        # Parametri
        - `factory`: Istanza `Gtk.SignalListItemFactory`.
        - `list_item`: Riga `Gtk.ListItem` da strutturare con expander, icona, nome e switch.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        _ = factory
        expander = Gtk.TreeExpander()

        row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row_box.set_margin_top(4)
        row_box.set_margin_bottom(4)
        row_box.set_margin_start(4)
        row_box.set_margin_end(12)

        icon = Gtk.Image()
        name_label = Gtk.Label(xalign=0.0, hexpand=True)
        name_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)

        meta_label = Gtk.Label(xalign=1.0)
        meta_label.add_css_class("dim-label")
        meta_label.add_css_class("caption")

        state_badge = Gtk.Label(label=t("tar_tree.badge_yes"), xalign=0.5)
        state_badge.set_width_chars(4)
        state_badge.add_css_class("caption")
        state_badge.add_css_class("heading")

        switch = Gtk.Switch()
        switch.set_valign(Gtk.Align.CENTER)
        switch.set_tooltip_text(t("tar_tree.switch_tip"))

        row_box.append(icon)
        row_box.append(name_label)
        row_box.append(meta_label)
        row_box.append(state_badge)
        row_box.append(switch)

        expander.set_child(row_box)
        list_item.set_child(expander)
        self._tar_item_bindings[list_item] = (
            expander,
            icon,
            name_label,
            meta_label,
            state_badge,
            switch,
            None,
            None,
            None,
        )

    def _on_tar_listitem_bind(self, factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
        """Collega i dati di un `TarTreeNodeObject` ai widget della riga virtualizzata.

        # Parametri
        - `factory`: Istanza `Gtk.SignalListItemFactory`.
        - `list_item`: `Gtk.ListItem` che entra nell'area visibile della `Gtk.ListView`.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        _ = factory
        widgets = self._tar_item_bindings.get(list_item)
        if not widgets:
            return
        expander, icon, name_label, meta_label, state_badge, switch, _, _, _ = widgets

        tree_row: Gtk.TreeListRow = list_item.get_item()
        node: TarTreeNodeObject = tree_row.get_item()

        expander.set_list_row(tree_row)
        expander.set_hide_expander(not node.is_dir)

        if node.rel_path == "":
            icon.set_from_icon_name("folder-open-symbolic")
        elif node.is_dir:
            icon.set_from_icon_name("folder-symbolic")
        else:
            icon.set_from_icon_name("text-x-generic-symbolic")

        name_label.set_text(node.name)
        full_tip = (
            self.tar_selection.root_path
            if node.rel_path == ""
            else str(Path(self.tar_selection.root_path) / node.rel_path)
        )
        name_label.set_tooltip_text(full_tip)
        meta_label.set_text(node.size_label)

        switch.set_tooltip_text(t("tar_tree.switch_tip"))
        switch.set_active(node.active)
        self._update_tar_badge_style(state_badge, node.active)

        def on_switch_toggled(
            sw: Gtk.Switch,
            _pspec,
            bound_node: TarTreeNodeObject = node,
            badge: Gtk.Label = state_badge,
        ) -> None:
            """Gestisce il clic dell'utente sullo switch On/Off della riga."""
            new_val = sw.get_active()
            self._update_tar_badge_style(badge, new_val)
            if self._updating_tree_switches:
                return
            self._on_tar_node_switch_toggled(bound_node, new_val)

        def on_node_active_changed(
            bound_node: TarTreeNodeObject,
            _pspec,
            sw: Gtk.Switch = switch,
            badge: Gtk.Label = state_badge,
        ) -> None:
            """Sincronizza widget switch ed etichetta localizzata quando lo stato del nodo cambia a cascata."""
            if sw.get_active() != bound_node.active:
                sw.set_active(bound_node.active)
            self._update_tar_badge_style(badge, bound_node.active)

        sw_id = switch.connect("notify::active", on_switch_toggled)
        node_id = node.connect("notify::active", on_node_active_changed)

        self._tar_item_bindings[list_item] = (
            expander,
            icon,
            name_label,
            meta_label,
            state_badge,
            switch,
            node,
            sw_id,
            node_id,
        )

    def _on_tar_listitem_unbind(self, factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
        """Scollega i gestori di segnale prima del riciclo della riga nella `Gtk.ListView`.

        # Parametri
        - `factory`: Istanza `Gtk.SignalListItemFactory`.
        - `list_item`: `Gtk.ListItem` rimosso dall'area visibile.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        _ = factory
        widgets = self._tar_item_bindings.get(list_item)
        if not widgets:
            return
        expander, icon, name_label, meta_label, state_badge, switch, bound_node, sw_id, node_id = widgets

        if sw_id is not None:
            try:
                switch.disconnect(sw_id)
            except Exception:
                pass
        if bound_node is not None and node_id is not None:
            try:
                bound_node.disconnect(node_id)
            except Exception:
                pass

        expander.set_list_row(None)
        self._tar_item_bindings[list_item] = (
            expander,
            icon,
            name_label,
            meta_label,
            state_badge,
            switch,
            None,
            None,
            None,
        )

    def _update_tar_badge_style(self, badge: Gtk.Label, is_active: bool) -> None:
        """Aggiorna il testo localizzato ('Sì'/'Yes' vs 'No') e lo stile CSS accanto allo switch.

        # Parametri
        - `badge`: Widget `Gtk.Label` da aggiornare.
        - `is_active`: `True` per stato incluso, `False` per stato escluso.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if is_active:
            badge.set_text(t("tar_tree.badge_yes"))
            badge.add_css_class("success")
            badge.remove_css_class("dim-label")
        else:
            badge.set_text(t("tar_tree.badge_no"))
            badge.remove_css_class("success")
            badge.add_css_class("dim-label")

    def _rebuild_tar_tree_view(self) -> None:
        """Ricostruisce la radice del `Gtk.TreeListModel` ed espande automaticamente il primo livello.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self._updating_tree_switches = True
        try:
            self.tar_root_store.remove_all()
            self._loaded_tar_nodes.clear()

            root_str = self.tar_selection.root_path
            if not root_str or not Path(root_str).is_dir():
                self.tar_root_row.set_subtitle(
                    root_str if root_str else t("tar_tree.root_none_sub")
                )
                self._refresh_tar_summary_label()
                return

            root_p = Path(root_str)
            self.tar_root_row.set_subtitle(str(root_p))
            root_active = self.tar_selection.is_switch_active("")
            root_node = TarTreeNodeObject(
                rel_path="",
                name=t("tar_tree.root_suffix", name=root_p.name or str(root_p)),
                is_dir=True,
                size_label=t("tar_tree.kind_root"),
                active=root_active,
            )
            self._loaded_tar_nodes[""] = root_node
            self.tar_root_store.append(root_node)

            first_row = self.tar_tree_model.get_row(0)
            if first_row is not None:
                first_row.set_expanded(True)

            self._refresh_tar_summary_label()
        finally:
            self._updating_tree_switches = False

    def _sync_loaded_tar_node_switches(self) -> None:
        """Sincronizza la proprietà `active` di tutti i nodi caricati con `self.tar_selection`.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self._updating_tree_switches = True
        try:
            for rel_p, node_obj in self._loaded_tar_nodes.items():
                expected = self.tar_selection.is_switch_active(rel_p)
                if node_obj.active != expected:
                    node_obj.active = expected
            self._refresh_tar_summary_label()
        finally:
            self._updating_tree_switches = False

    def _refresh_tar_summary_label(self) -> None:
        """Aggiorna il sottotitolo localizzato dello stato di selezione dell'albero Tar.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if not self.tar_selection.root_path or not Path(self.tar_selection.root_path).is_dir():
            self.tar_summary_row.set_subtitle(t("tar_tree.summary_no_valid_root"))
            return

        if not self.tar_selection.is_switch_active(""):
            self.tar_summary_row.set_subtitle(t("tar_tree.summary_root_off"))
            return

        exclusions, inclusions = self.tar_selection.count_custom_overrides()
        if not self.tar_selection.apply_default_excludes and exclusions == 0:
            self.tar_summary_row.set_subtitle(t("tar_tree.summary_forced_all"))
            return

        if self.tar_selection.get_subtree_default(""):
            if exclusions == 0 and inclusions == 0:
                self.tar_summary_row.set_subtitle(t("tar_tree.summary_default_clean"))
            else:
                details: List[str] = []
                if inclusions > 0:
                    details.append(t("tar_tree.summary_forced_inclusions", count=inclusions))
                if exclusions > 0:
                    details.append(t("tar_tree.summary_manual_exclusions", count=exclusions))
                self.tar_summary_row.set_subtitle(
                    t("tar_tree.summary_with_overrides", details=", ".join(details))
                )
        else:
            self.tar_summary_row.set_subtitle(
                t("tar_tree.summary_partial_targeted", count=inclusions)
            )

    def _on_tar_node_switch_toggled(self, node: TarTreeNodeObject, new_active: bool) -> None:
        """Applica la modifica On/Off di un nodo dell'albero propagando lo stato a figli e padri.

        # Parametri
        - `node`: Nodo `TarTreeNodeObject` il cui switch è stato commutato.
        - `new_active`: Nuovo stato booleano richiesto dall'utente.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self.tar_selection.set_state(node.rel_path, new_active)
        self._sync_loaded_tar_node_switches()
        self._save_profile_state()

        target_label = node.rel_path if node.rel_path else f"{self.tar_selection.root_path} (radice)"
        state_str = "SÌ (On - Incluso)" if new_active else "NO (Off - Escluso)"
        self.append_log(
            f"Albero Tar: '{target_label}' impostato su {state_str}.",
            level="INFO",
            context="VindexWindow._on_tar_node_switch_toggled",
        )

    def _ensure_default_profile_exclusions(self) -> None:
        """Aggiorna una tantum il profilo 'default' preesistente con le esclusioni standard v3.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if self.profile.id != "default" or self.profile.options.get("defaults_v3_applied"):
            return

        self.profile.include_hidden = False
        existing_pats = set(self.profile.exclude_patterns)
        for pat in DEFAULT_EXCLUDE_PATTERNS:
            if pat not in existing_pats:
                self.profile.exclude_patterns.append(pat)

        self.profile.source_paths = [
            p for p in self.profile.source_paths if not os.path.basename(p.rstrip("/")).startswith(".")
        ]
        if "tar_selection" in self.profile.options and isinstance(self.profile.options["tar_selection"], dict):
            self.profile.options["tar_selection"]["include_hidden"] = False
            self.profile.options["tar_selection"]["apply_default_excludes"] = True

        self.profile.options["defaults_v3_applied"] = True
        self.db.save_profile(self.profile)
        log_event(
            "INFO",
            "VindexWindow._ensure_default_profile_exclusions",
            "Applicate esclusioni predefinite v3 (dotfiles, link, target, node_modules, tmp, old, doc privati, lcov, zip, audit*, poc) al profilo 'default'.",
        )

    def _on_tar_reset_defaults(self, _btn: Gtk.Button) -> None:
        """Ripristina la selezione predefinita nell'albero Tar escludendo nascosti e cartelle tecniche.

        # Parametri
        - `_btn`: Pulsante 'Default'.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self._syncing_hidden_switches = True
        try:
            self.tar_hidden_switch.set_active(False)
            self.hidden_switch.set_active(False)
            self.tar_selection.set_include_hidden(False)
        finally:
            self._syncing_hidden_switches = False

        self.tar_selection.reset_to_defaults()
        self._rebuild_tar_tree_view()
        self._save_profile_state()
        self.append_log(
            "Ripristinata selezione predefinita albero Tar (nascosti, link, target, node_modules, tmp, old esclusi).",
            level="INFO",
            context="VindexWindow._on_tar_reset_defaults",
        )

    def _on_tar_select_all(self, _btn: Gtk.Button) -> None:
        """Forza l'attivazione di tutti i rami dell'albero Tar, inclusi gli esclusi di default.

        # Parametri
        - `_btn`: Riferimento al pulsante premuto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self.tar_selection.select_all()
        self._rebuild_tar_tree_view()
        self._save_profile_state()
        self.append_log(
            "Selezionati forzatamente tutti i file e le sottodirectory dell'albero Tar (Tutti Sì).",
            level="INFO",
            context="VindexWindow._on_tar_select_all",
        )

    def _on_tar_deselect_all(self, _btn: Gtk.Button) -> None:
        """Disattiva tutti i rami dell'albero Tar cliccando sul pulsante 'Tutti No'.

        # Parametri
        - `_btn`: Riferimento al pulsante premuto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self.tar_selection.deselect_all()
        self._sync_loaded_tar_node_switches()
        self._save_profile_state()
        self.append_log(
            "Deselezionati tutti i file e le sottodirectory dell'albero Tar (Tutti No).",
            level="INFO",
            context="VindexWindow._on_tar_deselect_all",
        )

    def _on_select_tar_root_folder(self, _btn: Gtk.Button) -> None:
        """Apre il selettore nativo di cartelle per scegliere la directory radice dell'archivio Tar.

        # Parametri
        - `_btn`: Pulsante che ha scatenato l'evento.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        dialog = Gtk.FileDialog()
        dialog.set_title(t("tar_tree.dialog_select_root"))
        if self.tar_selection.root_path and Path(self.tar_selection.root_path).is_dir():
            dialog.set_initial_folder(Gio.File.new_for_path(self.tar_selection.root_path))
        dialog.select_folder(self, None, self._on_tar_root_folder_selected)

    def _on_tar_root_folder_selected(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        """Callback asincrona eseguita alla conferma della directory radice per Tar.

        # Parametri
        - `dialog`: Istanza `Gtk.FileDialog`.
        - `result`: Risultato asincrono della selezione cartella.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        try:
            folder = dialog.select_folder_finish(result)
            if folder:
                path = folder.get_path()
                if path:
                    self.tar_selection.set_root_path(path, reset_rules=True)
                    self._rebuild_tar_tree_view()
                    self._save_profile_state()
                    self.append_log(
                        f"Selezionata nuova directory radice Tar: '{path}'.",
                        level="INFO",
                        context="VindexWindow._on_tar_root_folder_selected",
                    )
        except Exception:
            pass

    def _on_std_switch_toggled(self, _widget: GObject.Object, _pspec: GObject.ParamSpec) -> None:
        """Salva lo stato del profilo quando viene modificata una directory standard della Home.

        # Parametri
        - `_widget`: `Adw.SwitchRow` commutata.
        - `_pspec`: Specifica della proprietà notificata.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if self._is_loading_profile:
            return
        self._save_profile_state()

    def _on_hidden_switch_toggled(self, switch_row: Adw.SwitchRow, _pspec: GObject.ParamSpec) -> None:
        """Sincronizza il filtro dotfiles tra la vista standard e l'albero Tar.

        # Parametri
        - `switch_row`: `Adw.SwitchRow` dei dotfiles nella vista standard.
        - `_pspec`: Specifica della proprietà `active`.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if self._is_loading_profile or self._syncing_hidden_switches:
            return
        self._syncing_hidden_switches = True
        try:
            val = switch_row.get_active()
            self.tar_hidden_switch.set_active(val)
            self.tar_selection.set_include_hidden(val)
            self._save_profile_state()
        finally:
            self._syncing_hidden_switches = False

    def _on_tar_hidden_switch_toggled(self, switch_row: Adw.SwitchRow, _pspec: GObject.ParamSpec) -> None:
        """Aggiorna il filtro dotfiles nell'albero Tar e ricarica la vista dei nodi.

        # Parametri
        - `switch_row`: `Adw.SwitchRow` dei dotfiles nel gruppo Tar.
        - `_pspec`: Specifica della proprietà `active`.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if self._is_loading_profile or self._syncing_hidden_switches:
            return
        self._syncing_hidden_switches = True
        try:
            val = switch_row.get_active()
            self.hidden_switch.set_active(val)
            self.tar_selection.set_include_hidden(val)
            self._rebuild_tar_tree_view()
            self._save_profile_state()
            self.append_log(
                f"Filtro dotfiles nell'albero Tar impostato su: {'Inclusi' if val else 'Esclusi'}.",
                level="INFO",
                context="VindexWindow._on_tar_hidden_switch_toggled",
            )
        finally:
            self._syncing_hidden_switches = False

    def _on_tar_compression_changed(self, _widget: GObject.Object, _pspec: GObject.ParamSpec) -> None:
        """Aggiorna il metodo di compressione Tar (`gz`, `bz2`, `xz`, `zst`) nel profilo attivo.

        # Parametri
        - `_widget`: `Adw.ComboRow` del metodo di compressione.
        - `_pspec`: Specifica della proprietà `selected`.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if self._is_loading_profile:
            return
        idx = self.tar_compression_combo.get_selected()
        if 0 <= idx < len(TAR_COMPRESSION_CODES):
            code = TAR_COMPRESSION_CODES[idx]
            self.profile.options["tar_compression"] = code
            self._save_profile_state()
            if not TarEngine.is_compression_available(code):
                self.append_log(
                    f"Compressore per 'tar.{code}' non rilevato nel sistema.",
                    level="WARNING",
                    context="VindexWindow._on_tar_compression_changed",
                )
            else:
                self.append_log(
                    f"Metodo di compressione Tar impostato su: tar.{code}.",
                    level="INFO",
                    context="VindexWindow._on_tar_compression_changed",
                )

    def _update_engine_sections_visibility(self) -> None:
        """Mostra l'albero selettivo per `EngineType.TAR` oppure le directory standard per `rsync`/`borg`.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        is_tar = self.profile.engine == EngineType.TAR
        is_borg = self.profile.engine == EngineType.BORG
        self.tar_compression_combo.set_visible(is_tar)
        self.borg_compression_combo.set_visible(is_borg)
        if is_borg:
            cur_borg_comp = str(self.profile.options.get("borg_compression", BorgCompression.AUTO_LZ4.value))
            idx = BORG_COMPRESSION_CODES.index(cur_borg_comp) if cur_borg_comp in BORG_COMPRESSION_CODES else 0
            self.borg_compression_combo.set_selected(idx)
        self.tar_tree_group.set_visible(is_tar)
        self.std_group.set_visible(not is_tar)
        self.custom_group.set_visible(not is_tar)
        self._refresh_destination_fs_warning()

    def _build_borg_compression_string_list(self) -> Gtk.StringList:
        """Costruisce il modello `Gtk.StringList` localizzato per la compressione BorgBackup.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        `Gtk.StringList` ordinata coerentemente con `BORG_COMPRESSION_CODES`.
        """
        labels = [
            t("engine.borg_comp_auto_lz4"),
            t("engine.borg_comp_none"),
            t("engine.borg_comp_zstd"),
            t("engine.borg_comp_auto_zstd"),
        ]
        return Gtk.StringList.new(labels)

    def _on_borg_compression_changed(self, _widget: GObject.Object, _pspec: GObject.ParamSpec) -> None:
        """Salva la modalità di compressione BorgBackup selezionata nelle opzioni del profilo.

        # Parametri
        - `_widget`: `Adw.ComboRow` della compressione Borg.
        - `_pspec`: Specifica della proprietà `selected`.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if getattr(self, "_is_loading_profile", False):
            return
        idx = self.borg_compression_combo.get_selected()
        if 0 <= idx < len(BORG_COMPRESSION_CODES):
            comp = BORG_COMPRESSION_CODES[idx]
            self.profile.options["borg_compression"] = comp
            self._save_profile()
            self.append_log(
                f"Compressione BorgBackup impostata su: '{comp}'.",
                level="INFO",
                context="VindexWindow._on_borg_compression_changed",
            )

    def _refresh_destination_fs_warning(self) -> None:
        """Analizza il filesystem di destinazione corrente e aggiorna il banner di avviso nella GUI.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        dest = (self.profile.destination_path or "").strip()
        if not dest:
            self.dest_fs_warning_row.set_visible(False)
            return
        try:
            analysis = analyze_destination(
                destination_path=dest,
                engine=self.profile.engine,
                source_paths=self.profile.source_paths,
                check_oversized=False,
            )
            if analysis.warnings:
                self.dest_fs_warning_row.set_title(
                    t("destination.fs_warning_title", fstype=analysis.fstype)
                )
                self.dest_fs_warning_row.set_subtitle(" ".join(analysis.warnings))
                self.dest_fs_warning_row.set_visible(True)
            else:
                self.dest_fs_warning_row.set_visible(False)
        except Exception as ex:
            log_event("WARNING", "VindexWindow._refresh_destination_fs_warning", f"Analisi filesystem fallita: {ex}")
            self.dest_fs_warning_row.set_visible(False)

    def _format_size(self, num_bytes: int) -> str:
        """Formatta un conteggio in byte in stringa leggibile per le etichette della GUI.

        # Parametri
        - `num_bytes`: Dimensione in byte.

        # Valore di ritorno
        Stringa formattata con unità binaria (`B`, `KB`, `MB`, `GB`, `TB`).
        """
        return format_human_bytes(num_bytes)

    def _build_restore_page(self) -> Adw.PreferencesPage:
        """Costruisce la pagina 'Ripristino Snapshot' localizzata con ricerca, dettagli e log.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Widget `Adw.PreferencesPage` della cronologia snapshot.
        """
        prefs_page = Adw.PreferencesPage()
        prefs_page.set_title(t("restore.page_title"))

        self.filter_group = Adw.PreferencesGroup()
        self.filter_group.set_title(t("restore.filter_group_title"))
        self.filter_group.set_description(t("restore.filter_group_desc"))

        self.filter_row = Adw.ActionRow()
        self.filter_row.set_title(t("restore.search_row"))
        self.snap_search_entry = Gtk.SearchEntry()
        self.snap_search_entry.set_placeholder_text(t("restore.search_placeholder"))
        self.snap_search_entry.set_hexpand(True)
        self.snap_search_entry.connect("search-changed", lambda _: self._apply_snapshot_filter_and_sort())
        self.filter_row.add_suffix(self.snap_search_entry)

        self.sort_row = Adw.ActionRow()
        self.sort_row.set_title(t("restore.sort_row"))
        self.snap_sort_dropdown = Gtk.DropDown.new_from_strings(self._build_sort_options_list())
        self.snap_sort_dropdown.set_valign(Gtk.Align.CENTER)
        self.snap_sort_dropdown.connect("notify::selected", lambda *_: self._apply_snapshot_filter_and_sort())
        self.sort_row.add_suffix(self.snap_sort_dropdown)

        self.refresh_disk_btn = Gtk.Button(label=t("restore.btn_refresh_disk"))
        self.refresh_disk_btn.set_icon_name("view-refresh-symbolic")
        self.refresh_disk_btn.set_valign(Gtk.Align.CENTER)
        self.refresh_disk_btn.connect("clicked", lambda _: self._refresh_snapshots())
        self.sort_row.add_suffix(self.refresh_disk_btn)

        self.filter_group.add(self.filter_row)
        self.filter_group.add(self.sort_row)
        prefs_page.add(self.filter_group)

        self.selected_group = Adw.PreferencesGroup()
        self.selected_group.set_title(t("restore.detail_group_title"))
        self.selected_group.set_description(t("restore.detail_group_desc"))

        self.selected_detail_row = Adw.ActionRow()
        self.selected_detail_row.set_title(t("restore.detail_none_title"))
        self.selected_detail_row.set_subtitle(t("restore.detail_none_sub"))

        detail_btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        detail_btn_box.set_valign(Gtk.Align.CENTER)

        self.btn_view_selected_log = Gtk.Button(label=t("restore.btn_view_log"))
        self.btn_view_selected_log.set_icon_name("text-x-generic-symbolic")
        self.btn_view_selected_log.add_css_class("pill")
        self.btn_view_selected_log.set_visible(False)
        self.btn_view_selected_log.connect("clicked", self._on_view_selected_snapshot_log)
        detail_btn_box.append(self.btn_view_selected_log)

        self.btn_restore_selected = Gtk.Button(label=t("restore.btn_restore_selected"))
        self.btn_restore_selected.set_icon_name("document-revert-symbolic")
        self.btn_restore_selected.add_css_class("suggested-action")
        self.btn_restore_selected.add_css_class("pill")
        self.btn_restore_selected.set_sensitive(False)
        self.btn_restore_selected.connect("clicked", self._on_restore_selected_clicked)
        detail_btn_box.append(self.btn_restore_selected)

        self.selected_detail_row.add_suffix(detail_btn_box)
        self.selected_group.add(self.selected_detail_row)
        prefs_page.add(self.selected_group)

        self.snaps_group = Adw.PreferencesGroup()
        self.snaps_group.set_title(t("restore.list_group_title"))
        self.snaps_group.set_description(t("restore.list_group_desc"))
        prefs_page.add(self.snaps_group)

        return prefs_page

    def append_log(
        self,
        message: str,
        level: str = "INFO",
        context: str = "VindexWindow.append_log",
    ) -> None:
        """Emette una riga di log strutturata in italiano su console, Live Log GUI e SQLite.

        # Parametri
        - `message`: Messaggio descrittivo in italiano dell'evento.
        - `level`: Livello di severità (`"INFO"`, `"WARNING"`, `"ERROR"`).
        - `context`: Contesto esatto nel formato `"Classe.metodo"`.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        structured_line = log_event(level, context, message)
        end_iter = self.log_buffer.get_end_iter()
        self.log_buffer.insert(end_iter, f"{structured_line}\n")
        mark = self.log_buffer.create_mark(None, self.log_buffer.get_end_iter(), False)
        self.log_text_view.scroll_to_mark(mark, 0.0, True, 0.0, 1.0)
        try:
            self.db.log(None, level.upper(), structured_line)
        except Exception:
            pass

    def _load_profile_into_ui(self) -> None:
        """Sincronizza tutti i controlli dell'interfaccia grafica con l'oggetto `self.profile`.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self._is_loading_profile = True
        try:
            if hasattr(self, "profile_name_label"):
                self.profile_name_label.set_text(f"{self.profile.name} ({self.profile.id})")

            if self.profile.engine == EngineType.BORG:
                self.engine_combo.set_selected(1)
            elif self.profile.engine == EngineType.TAR:
                self.engine_combo.set_selected(2)
            else:
                self.engine_combo.set_selected(0)

            comp_code = str(self.profile.options.get("tar_compression", TarCompression.GZ.value)).lower()
            comp_idx = (
                TAR_COMPRESSION_CODES.index(comp_code)
                if comp_code in TAR_COMPRESSION_CODES
                else 0
            )
            self.tar_compression_combo.set_selected(comp_idx)

            std_paths = set(get_standard_user_directories().values())
            non_tar_sources = (
                self.profile.options.get("non_tar_source_paths", [])
                if self.profile.engine == EngineType.TAR
                else self.profile.source_paths
            )
            for path, switch in self.std_switches.items():
                switch.set_active(path in non_tar_sources)

            self.custom_paths = [p for p in non_tar_sources if p not in std_paths]

            self.hidden_switch.set_active(self.profile.include_hidden)
            self.tar_hidden_switch.set_active(self.profile.include_hidden)
            self.dest_row.set_subtitle(self.profile.destination_path)

            self.tar_selection = TarTreeSelection.from_profile(self.profile)
            self._refresh_custom_paths_ui()
            self._rebuild_tar_tree_view()
            self._update_engine_sections_visibility()
        finally:
            self._is_loading_profile = False

    def _refresh_custom_paths_ui(self) -> None:
        """Rigenera l'elenco delle righe relative alle cartelle personalizzate per rsync/Borg.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        for _, row in list(self._custom_path_widgets.items()):
            try:
                self.custom_group.remove(row)
            except Exception:
                pass
        self._custom_path_widgets.clear()
        self._custom_rm_buttons.clear()

        for path in self.custom_paths:
            self._add_custom_path_row(path)

    def _on_export_profile_dialog(self, _btn: Gtk.Button) -> None:
        """Apre la finestra di dialogo per esportare il profilo attivo su file JSON.

        # Parametri
        - `_btn`: Pulsante di esportazione profilo.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        dialog = Gtk.FileDialog()
        dialog.set_title(t("profile.dialog_export_title"))
        dialog.set_initial_name(f"{self.profile.id}.json")

        filt = Gtk.FileFilter()
        filt.set_name(t("profile.filter_json"))
        filt.add_pattern("*.json")
        store = Gio.ListStore.new(Gtk.FileFilter)
        store.append(filt)
        dialog.set_filters(store)

        dialog.save(self, None, self._on_export_profile_finish)

    def _on_export_profile_finish(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        """Scrive il profilo serializzato JSON sul file scelto dall'utente.

        # Parametri
        - `dialog`: Istanza `Gtk.FileDialog`.
        - `result`: Risultato dell'operazione di salvataggio file.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        try:
            target_file = dialog.save_finish(result)
            if target_file:
                target_path = target_file.get_path()
                if target_path:
                    self._save_profile_state()
                    with open(target_path, "w", encoding="utf-8") as f:
                        f.write(self.profile.to_json())
                    self.append_log(
                        f"Profilo esportato con successo in: {target_path}",
                        level="INFO",
                        context="VindexWindow._on_export_profile_finish",
                    )
        except Exception as ex:
            self.append_log(
                f"Errore esportazione profilo: {ex}",
                level="ERROR",
                context="VindexWindow._on_export_profile_finish",
            )

    def _on_load_profile_dialog(self, _btn: Gtk.Button) -> None:
        """Apre il selettore file per importare un profilo Vindex da file JSON.

        # Parametri
        - `_btn`: Pulsante di caricamento profilo.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        dialog = Gtk.FileDialog()
        dialog.set_title(t("profile.dialog_load_title"))

        filt = Gtk.FileFilter()
        filt.set_name(t("profile.filter_json"))
        filt.add_pattern("*.json")
        store = Gio.ListStore.new(Gtk.FileFilter)
        store.append(filt)
        dialog.set_filters(store)

        dialog.open(self, None, self._on_load_profile_finish)

    def _on_load_profile_finish(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        """Carica e applica alla GUI il profilo JSON selezionato dall'utente.

        # Parametri
        - `dialog`: Istanza `Gtk.FileDialog`.
        - `result`: Risultato asincrono dell'apertura file.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        try:
            selected_file = dialog.open_finish(result)
            if selected_file:
                path = selected_file.get_path()
                if path:
                    with open(path, "r", encoding="utf-8") as f:
                        content = f.read()
                    new_prof = Profile.from_json(content)
                    self.profile = new_prof
                    self.db.save_profile(self.profile)
                    self._load_profile_into_ui()
                    self.append_log(
                        f"Profilo '{new_prof.name}' ({new_prof.id}) caricato da {path}.",
                        level="INFO",
                        context="VindexWindow._on_load_profile_finish",
                    )
        except Exception as ex:
            self._show_alert(
                t("alerts.err_load_profile_title"),
                t("alerts.err_load_profile_body", error=ex),
            )
            self.append_log(
                f"Errore caricamento profilo: {ex}",
                level="ERROR",
                context="VindexWindow._on_load_profile_finish",
            )

    def _on_engine_changed(self, _widget: GObject.Object, _pspec: GObject.ParamSpec) -> None:
        """Gestisce il cambio di motore nel dropdown aggiornando i pannelli visibili e il profilo.

        # Parametri
        - `_widget`: `Adw.ComboRow` della tecnologia del motore.
        - `_pspec`: Specifica della proprietà `selected`.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if getattr(self, "_is_loading_profile", False):
            return

        prev_engine = self.profile.engine
        selected = self.engine_combo.get_selected()

        if prev_engine != EngineType.TAR and selected == 2:
            non_tar = [p for p, sw in self.std_switches.items() if sw.get_active()]
            for cp in self.custom_paths:
                if cp not in non_tar:
                    non_tar.append(cp)
            self.profile.options["non_tar_source_paths"] = non_tar

        if selected == 1:
            self.profile.engine = EngineType.BORG
            if not BorgEngine.is_available():
                self.append_log(
                    "BorgBackup non installato nel sistema ('borg' non trovato).",
                    level="WARNING",
                    context="VindexWindow._on_engine_changed",
                )
            else:
                self.append_log(
                    "Motore di backup impostato su: BorgBackup (deduplicazione CDC a blocchi).",
                    level="INFO",
                    context="VindexWindow._on_engine_changed",
                )
        elif selected == 2:
            self.profile.engine = EngineType.TAR
            comp_code, _, _, _ = TarEngine.get_compression_spec(self.profile)
            self.append_log(
                f"Motore di backup impostato su: Tar Compresso (formato tar.{comp_code}) con selezione ad albero.",
                level="INFO",
                context="VindexWindow._on_engine_changed",
            )
            self._rebuild_tar_tree_view()
        else:
            self.profile.engine = EngineType.RSYNC
            self.append_log(
                "Motore di backup impostato su: rsync (snapshot ad hard-link trasparente).",
                level="INFO",
                context="VindexWindow._on_engine_changed",
            )

        if prev_engine == EngineType.TAR and self.profile.engine != EngineType.TAR:
            saved_non_tar = self.profile.options.get("non_tar_source_paths")
            if isinstance(saved_non_tar, list) and saved_non_tar:
                self._is_loading_profile = True
                try:
                    std_paths = set(get_standard_user_directories().values())
                    for p, sw in self.std_switches.items():
                        sw.set_active(p in saved_non_tar)
                    self.custom_paths = [p for p in saved_non_tar if p not in std_paths]
                    self._refresh_custom_paths_ui()
                finally:
                    self._is_loading_profile = False

        self._update_engine_sections_visibility()
        self._save_profile_state()

    def _on_change_destination(self, _btn: Gtk.Button) -> None:
        """Apre il selettore di cartella per configurare la directory di destinazione dei backup.

        # Parametri
        - `_btn`: Pulsante di selezione destinazione.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        dialog = Gtk.FileDialog()
        dialog.set_title(t("destination.dialog_title"))
        dialog.select_folder(self, None, self._on_destination_folder_selected)

    def _on_destination_folder_selected(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        """Salva nel profilo la nuova directory di destinazione scelta dall'utente.

        # Parametri
        - `dialog`: Istanza `Gtk.FileDialog`.
        - `result`: Risultato asincrono della selezione.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        try:
            folder = dialog.select_folder_finish(result)
            if folder:
                path = folder.get_path()
                if path:
                    self.dest_row.set_subtitle(path)
                    self._refresh_destination_fs_warning()
                    self.profile.destination_path = path
                    self.append_log(
                        f"Nuova destinazione backup configurata: {path}",
                        level="INFO",
                        context="VindexWindow._on_destination_folder_selected",
                    )
                    self._save_profile_state()
        except Exception:
            pass

    def _on_add_custom_folder(self, _btn: Gtk.Button) -> None:
        """Apre il selettore di cartella per aggiungere una directory personalizzata (rsync/Borg).

        # Parametri
        - `_btn`: Pulsante di aggiunta cartella.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        dialog = Gtk.FileDialog()
        dialog.set_title(t("sources.dialog_add_custom"))
        dialog.select_folder(self, None, self._on_custom_folder_selected)

    def _on_custom_folder_selected(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        """Aggiunge la directory selezionata all'elenco dei percorsi personalizzati del profilo.

        # Parametri
        - `dialog`: Istanza `Gtk.FileDialog`.
        - `result`: Risultato asincrono della selezione.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        try:
            folder = dialog.select_folder_finish(result)
            if folder:
                path = folder.get_path()
                if path and path not in self.custom_paths:
                    self.custom_paths.append(path)
                    self._add_custom_path_row(path)
                    self.append_log(
                        f"Aggiunta directory personalizzata: {path}",
                        level="INFO",
                        context="VindexWindow._on_custom_folder_selected",
                    )
                    self._save_profile_state()
        except Exception:
            pass

    def _add_custom_path_row(self, path: str) -> None:
        """Crea e inserisce una riga `Adw.ActionRow` per una directory personalizzata.

        # Parametri
        - `path`: Percorso assoluto della cartella personalizzata.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        row = Adw.ActionRow()
        row.set_title(os.path.basename(path) or path)
        row.set_subtitle(path)

        folder_icon = Gtk.Image.new_from_icon_name("folder-symbolic")
        row.add_prefix(folder_icon)

        rm_btn = Gtk.Button(icon_name="user-trash-symbolic")
        rm_btn.add_css_class("flat")
        rm_btn.set_tooltip_text(t("sources.custom_rm_tip"))
        rm_btn.set_valign(Gtk.Align.CENTER)

        def remove_row(_: Gtk.Button) -> None:
            """Rimuove la cartella personalizzata dal profilo e dalla GUI."""
            if path in self.custom_paths:
                self.custom_paths.remove(path)
            self.custom_group.remove(row)
            self._custom_path_widgets.pop(path, None)
            self._custom_rm_buttons.pop(path, None)
            self.append_log(
                f"Rimossa directory personalizzata: {path}",
                level="INFO",
                context="VindexWindow._add_custom_path_row",
            )
            self._save_profile_state()

        rm_btn.connect("clicked", remove_row)
        row.add_suffix(rm_btn)
        self.custom_group.add(row)
        self._custom_path_widgets[path] = row
        self._custom_rm_buttons[path] = rm_btn

    def _save_profile_state(self) -> None:
        """Sincronizza le opzioni dell'interfaccia nell'oggetto `Profile` e lo salva in SQLite.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        comp_idx = self.tar_compression_combo.get_selected()
        if 0 <= comp_idx < len(TAR_COMPRESSION_CODES):
            self.profile.options["tar_compression"] = TAR_COMPRESSION_CODES[comp_idx]

        self.profile.include_hidden = (
            self.tar_hidden_switch.get_active()
            if self.profile.engine == EngineType.TAR
            else self.hidden_switch.get_active()
        )
        self.tar_selection.include_hidden = self.profile.include_hidden
        self.profile.options["tar_root_path"] = self.tar_selection.root_path
        self.profile.options["tar_selection"] = self.tar_selection.to_dict()

        if self.profile.engine == EngineType.TAR:
            if (
                self.tar_selection.root_path
                and Path(self.tar_selection.root_path).is_dir()
                and self.tar_selection.is_switch_active("")
            ):
                self.profile.source_paths = [self.tar_selection.root_path]
            else:
                self.profile.source_paths = []
        else:
            sources: List[str] = []
            for path, switch in self.std_switches.items():
                if switch.get_active():
                    sources.append(path)
            for cp in self.custom_paths:
                if cp not in sources:
                    sources.append(cp)
            self.profile.source_paths = sources
            self.profile.options["non_tar_source_paths"] = list(sources)

        self.db.save_profile(self.profile)

    def _start_daemon(self) -> bool:
        """Avvia il servizio demone Vindex tramite `systemctl --user` o processo diretto.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        `True` se il demone risulta attivo e raggiungibile via D-Bus, `False` altrimenti.
        """
        self.append_log(
            "Avvio del demone Vindex in corso...",
            level="INFO",
            context="VindexWindow._start_daemon",
        )

        if shutil.which("systemctl"):
            try:
                res = subprocess.run(
                    ["systemctl", "--user", "start", "vindex.service"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if res.returncode == 0:
                    for _ in range(8):
                        time.sleep(0.3)
                        self._init_dbus()
                        if self._check_daemon_connection():
                            self.append_log(
                                f"Demone Vindex avviato tramite systemd (--user) ({DBUS_SERVICE_NAME}).",
                                level="INFO",
                                context="VindexWindow._start_daemon",
                            )
                            self._update_daemon_ui_state(True)
                            return True
            except Exception:
                pass

        src_dir = str(Path(__file__).resolve().parent.parent)
        daemon_path = Path(src_dir) / "daemon" / "service.py"
        env = os.environ.copy()
        env["PYTHONPATH"] = src_dir

        try:
            self._daemon_process = subprocess.Popen(
                [sys.executable, str(daemon_path)],
                env=env,
                start_new_session=True,
            )
            for _ in range(8):
                time.sleep(0.3)
                if self._daemon_process.poll() is not None:
                    self.append_log(
                        f"Il processo demone è terminato prematuramente con codice {self._daemon_process.poll()}.",
                        level="ERROR",
                        context="VindexWindow._start_daemon",
                    )
                    return False
                self._init_dbus()
                if self._check_daemon_connection():
                    pid = self._daemon_process.pid if self._daemon_process else "attivo"
                    self.append_log(
                        f"Demone Vindex avviato e collegato (PID: {pid}, D-Bus: {DBUS_SERVICE_NAME}).",
                        level="INFO",
                        context="VindexWindow._start_daemon",
                    )
                    self._update_daemon_ui_state(True)
                    return True

            self.append_log(
                "Processo demone lanciato ma servizio D-Bus non ancora rilevato.",
                level="WARNING",
                context="VindexWindow._start_daemon",
            )
            return False
        except Exception as ex:
            self.append_log(
                f"Errore durante l'avvio del demone: {ex}",
                level="ERROR",
                context="VindexWindow._start_daemon",
            )
            return False

    def _stop_daemon(self) -> None:
        """Arresta il demone Vindex attivo tramite systemd, D-Bus e pulizia processi.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self.append_log(
            "Arresto del demone Vindex in corso...",
            level="INFO",
            context="VindexWindow._stop_daemon",
        )

        if shutil.which("systemctl"):
            try:
                subprocess.run(
                    ["systemctl", "--user", "stop", "vindex.service"],
                    capture_output=True,
                    check=False,
                )
            except Exception:
                pass

        if self.proxy:
            try:
                self.proxy.StopDaemon()
                self.append_log(
                    "Inviato segnale StopDaemon via D-Bus.",
                    level="INFO",
                    context="VindexWindow._stop_daemon",
                )
            except Exception:
                pass

        if hasattr(self, "_daemon_process") and self._daemon_process:
            try:
                self._daemon_process.terminate()
                self._daemon_process.wait(timeout=2)
            except Exception:
                try:
                    self._daemon_process.kill()
                except Exception:
                    pass

        try:
            subprocess.run(["pkill", "-f", "vindex.*daemon/service.py"], check=False)
            subprocess.run(["pkill", "-f", "vindex-daemon"], check=False)
        except Exception:
            pass

        time.sleep(0.4)
        self.proxy = None
        self._update_daemon_ui_state(False)
        self.append_log(
            "Demone Vindex fermato con successo.",
            level="INFO",
            context="VindexWindow._stop_daemon",
        )

    def _update_daemon_ui_state(self, is_running: bool) -> None:
        """Aggiorna gli indicatori visivi localizzati di connessione al demone nella barra superiore.

        # Parametri
        - `is_running`: `True` se il demone risponde su D-Bus, `False` altrimenti.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if is_running:
            self.daemon_status_label.set_text(t("daemon.status_on"))
            self.btn_start_daemon.set_sensitive(False)
            self.btn_stop_daemon.set_sensitive(True)
            self.banner.set_revealed(False)
            if self._last_daemon_state is not True:
                self.append_log(
                    "Servizio Demone Vindex ATTIVO e connesso su Session Bus.",
                    level="INFO",
                    context="VindexWindow._update_daemon_ui_state",
                )
                self._last_daemon_state = True
        else:
            self.daemon_status_label.set_text(t("daemon.status_off"))
            self.btn_start_daemon.set_sensitive(True)
            self.btn_stop_daemon.set_sensitive(False)
            self.banner.set_revealed(True)
            if self._last_daemon_state is not False:
                self.append_log(
                    "Servizio Demone Vindex DISCONNESSO o non ancora avviato.",
                    level="WARNING",
                    context="VindexWindow._update_daemon_ui_state",
                )
                self._last_daemon_state = False

    def _check_daemon_connection(self) -> bool:
        """Verifica se il demone D-Bus risponde alla chiamata `GetStatus()`.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        `True` se la connessione è operativa, `False` in caso contrario.
        """
        self._init_dbus()
        if self.proxy:
            try:
                self.proxy.GetStatus()
                self._update_daemon_ui_state(True)
                return True
            except Exception:
                pass
        self._update_daemon_ui_state(False)
        return False

    def _on_start_backup(self, _btn: Gtk.Button) -> None:
        """Valida la configurazione corrente e invia il comando `StartBackup` al demone D-Bus.

        # Parametri
        - `_btn`: Pulsante di avvio backup.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self._save_profile_state()

        if self.profile.engine == EngineType.TAR:
            if not self.tar_selection.root_path or not Path(self.tar_selection.root_path).is_dir():
                self._show_alert(t("alerts.no_tar_root_title"), t("alerts.no_tar_root_body"))
                return
            if not self.tar_selection.is_switch_active(""):
                self._show_alert(t("alerts.no_tar_items_title"), t("alerts.no_tar_items_body"))
                return
            comp_code, _, _, comp_bin = TarEngine.get_compression_spec(self.profile)
            if not TarEngine.is_compression_available(comp_code):
                self._show_alert(
                    t("alerts.missing_compressor_title"),
                    t("alerts.missing_compressor_body", code=comp_code, binary=comp_bin),
                )
                return
        elif not self.profile.source_paths:
            self._show_alert(t("alerts.no_folders_title"), t("alerts.no_folders_body"))
            return

        if self.profile.engine == EngineType.BORG and not BorgEngine.is_available():
            self._show_alert(t("alerts.borg_missing_title"), t("alerts.borg_missing_body"))
            self.append_log(
                "Impossibile avviare backup: motore BorgBackup selezionato ma 'borg' non installato.",
                level="ERROR",
                context="VindexWindow._on_start_backup",
            )
            return

        if not self._check_daemon_connection():
            self.append_log(
                "Avvio automatico del demone prima del backup...",
                level="INFO",
                context="VindexWindow._on_start_backup",
            )
            if not self._start_daemon():
                self._show_alert(t("alerts.daemon_down_title"), t("alerts.daemon_down_body"))
                return

        try:
            engine_desc = self.profile.engine.value.upper()
            if self.profile.engine == EngineType.TAR:
                comp_code, _, _, _ = TarEngine.get_compression_spec(self.profile)
                engine_desc = f"TAR.{comp_code.upper()}"

            self.append_log(
                f"Invio comando StartBackup per profilo '{self.profile.name}' [Motore: {engine_desc}]...",
                level="INFO",
                context="VindexWindow._on_start_backup",
            )
            success, msg = self.proxy.StartBackup(self.profile.id)
            if not success:
                self._show_alert(t("alerts.cannot_start_title"), msg)
                self.append_log(
                    f"Rifiuto avvio backup dal demone: {msg}",
                    level="ERROR",
                    context="VindexWindow._on_start_backup",
                )
            else:
                self.start_btn.set_sensitive(False)
                self.cancel_btn.set_sensitive(True)
                self.status_label.set_text(t("progress.status_starting", engine=engine_desc))
                self.append_log(
                    f"Backup avviato con successo verso '{self.profile.destination_path}'.",
                    level="INFO",
                    context="VindexWindow._on_start_backup",
                )
        except Exception as ex:
            self._show_alert(t("alerts.dbus_error_title"), str(ex))
            self.append_log(
                f"Errore chiamata D-Bus StartBackup: {ex}",
                level="ERROR",
                context="VindexWindow._on_start_backup",
            )

    def _on_cancel_backup(self, _btn: Gtk.Button) -> None:
        """Invia al demone la richiesta di annullamento dell'operazione in corso.

        # Parametri
        - `_btn`: Pulsante di annullamento.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if self.proxy:
            try:
                self.proxy.CancelBackup()
                self.append_log(
                    "Inviata richiesta di annullamento del backup in corso...",
                    level="WARNING",
                    context="VindexWindow._on_cancel_backup",
                )
            except Exception as ex:
                self.append_log(
                    f"Errore durante l'annullamento: {ex}",
                    level="ERROR",
                    context="VindexWindow._on_cancel_backup",
                )

    def _poll_daemon_status(self) -> bool:
        """Interroga periodicamente il demone D-Bus per aggiornare barra di avanzamento ed esito.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        `True` per mantenere attivo il timer `GLib.timeout_add`.
        """
        if not self.proxy:
            self._init_dbus()

        is_connected = False
        if self.proxy:
            try:
                state, pct, curr_file, speed, eta, _ = self.proxy.GetStatus()
                is_connected = True
                if state == "RUNNING":
                    if not self._is_backup_running:
                        self._is_backup_running = True
                        self.append_log(
                            "Elaborazione dati e creazione snapshot/archivio in corso...",
                            level="INFO",
                            context="VindexWindow._poll_daemon_status",
                        )

                    self.start_btn.set_sensitive(False)
                    self.cancel_btn.set_sensitive(True)
                    self.progress_bar.set_fraction(max(0.0, min(1.0, pct / 100.0)))
                    self.progress_bar.set_text(f"{pct:.1f}%")

                    self.status_label.set_text(
                        t("progress.status_running", pct=f"{pct:.1f}")
                    )
                    file_name = os.path.basename(curr_file) if curr_file else "--"
                    self.metrics_label.set_text(
                        t(
                            "progress.metrics_fmt",
                            file=file_name,
                            speed=speed or "--",
                            eta=eta or "--",
                        )
                    )
                else:
                    if self._is_backup_running or not self.start_btn.get_sensitive():
                        self._is_backup_running = False
                        self.start_btn.set_sensitive(True)
                        self.cancel_btn.set_sensitive(False)
                        self._handle_backup_finished_ui()
            except Exception:
                is_connected = False
                self.proxy = None

        self._update_daemon_ui_state(is_connected)
        return True

    def _handle_backup_finished_ui(self) -> None:
        """Aggiorna stato localizzato, Live Log e pulsante del report `.log` al termine di un backup.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self._refresh_snapshots()
        recent = self.db.list_snapshots(self.profile.id, sync_disk=False)
        latest = recent[0] if recent else None

        if latest and latest.status == SnapshotStatus.SUCCESS:
            self.status_label.set_text(t("progress.status_success"))
            self.progress_bar.set_fraction(1.0)
            self.progress_bar.set_text(t("progress.bar_completed"))

            if latest.engine == EngineType.TAR and latest.snapshot_ref:
                arch_path = Path(latest.snapshot_ref)
                log_path = arch_path.parent / f"{latest.id}.log"
                if log_path.is_file():
                    self._last_tar_log_path = log_path
                    self.view_tar_log_btn.set_visible(True)
                self.append_log(
                    f"Archivio Tar creato: '{arch_path}' ({latest.total_files} file, "
                    f"{self._format_size(latest.total_bytes)}) | Report Log generato in: '{log_path}'.",
                    level="INFO",
                    context="VindexWindow._handle_backup_finished_ui",
                )
            else:
                self.append_log(
                    f"Operazione di backup '{latest.id}' completata con successo ({latest.total_files} file).",
                    level="INFO",
                    context="VindexWindow._handle_backup_finished_ui",
                )
        elif latest and latest.status == SnapshotStatus.PARTIAL:
            self.status_label.set_text(t("progress.status_partial"))
            self.progress_bar.set_fraction(1.0)
            self.progress_bar.set_text(t("progress.bar_partial"))
            self.append_log(
                f"Backup '{latest.id}' completato con avvisi ({latest.total_files} file): "
                f"{latest.error_message or 'alcuni file sono stati saltati'}.",
                level="WARNING",
                context="VindexWindow._handle_backup_finished_ui",
            )
        elif latest and latest.status == SnapshotStatus.CANCELLED:
            self.status_label.set_text(t("progress.status_cancelled"))
            self.progress_bar.set_fraction(0.0)
            self.progress_bar.set_text(t("progress.bar_cancelled"))
            self.append_log(
                f"Backup '{latest.id}' annullato dall'utente.",
                level="WARNING",
                context="VindexWindow._handle_backup_finished_ui",
            )
        elif latest and latest.status == SnapshotStatus.FAILED:
            self.status_label.set_text(t("progress.status_failed"))
            self.progress_bar.set_fraction(0.0)
            self.progress_bar.set_text(t("progress.bar_error"))
            self.append_log(
                f"Backup '{latest.id}' fallito: {latest.error_message or 'errore sconosciuto'}.",
                level="ERROR",
                context="VindexWindow._handle_backup_finished_ui",
            )
        else:
            self.status_label.set_text(t("progress.status_waiting"))
            self.progress_bar.set_fraction(1.0)
            self.progress_bar.set_text(t("progress.bar_done"))

    def _on_view_last_tar_log(self, _btn: Gtk.Button) -> None:
        """Mostra in una finestra di dialogo il report `.log` dell'ultimo backup Tar eseguito.

        # Parametri
        - `_btn`: Pulsante di apertura ultimo log.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if self._last_tar_log_path and self._last_tar_log_path.is_file():
            self._present_log_file_dialog(self._last_tar_log_path)
        else:
            self._show_alert(t("alerts.log_not_found_title"), t("alerts.log_not_found_body"))

    def _on_view_selected_snapshot_log(self, _btn: Gtk.Button) -> None:
        """Apre la finestra di consultazione del file `.log` associato allo snapshot Tar selezionato.

        # Parametri
        - `_btn`: Pulsante di visualizzazione log.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if not self._selected_snapshot:
            return
        log_path = self._find_snapshot_log_file(self._selected_snapshot)
        if log_path and log_path.is_file():
            self._present_log_file_dialog(log_path)
        else:
            self._show_alert(t("alerts.log_unavailable_title"), t("alerts.log_unavailable_body"))

    def _find_snapshot_log_file(self, snap: Snapshot) -> Optional[Path]:
        """Individua su disco il file `<snapshot_id>.log` generato accanto a un archivio Tar.

        # Parametri
        - `snap`: Istanza `Snapshot` da verificare.

        # Valore di ritorno
        Percorso `Path` del file `.log` se esistente, altrimenti `None`.
        """
        if snap.snapshot_ref:
            candidate = Path(snap.snapshot_ref).parent / f"{snap.id}.log"
            if candidate.is_file():
                return candidate
        if self.profile.destination_path:
            fallback = Path(self.profile.destination_path).expanduser().resolve() / "snapshots" / f"{snap.id}.log"
            if fallback.is_file():
                return fallback
        return None

    def _present_log_file_dialog(self, log_path: Path) -> None:
        """Apre una finestra modale scorrevole per leggere il contenuto completo del report `.log`.

        # Parametri
        - `log_path`: Percorso del file `.log` da visualizzare.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        try:
            content = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError as ex:
            self._show_alert(
                t("alerts.log_read_err_title"),
                t("alerts.log_read_err_body", path=log_path, error=ex),
            )
            return

        win = Adw.Window(transient_for=self, modal=True)
        win.set_title(t("log.dialog_title", filename=log_path.name))
        win.set_default_size(820, 580)

        tview = Adw.ToolbarView()
        hbar = Adw.HeaderBar()
        tview.add_top_bar(hbar)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        path_lbl = Gtk.Label(
            label=t("log.dialog_path_label", path=log_path),
            xalign=0.0,
        )
        path_lbl.set_selectable(True)
        path_lbl.add_css_class("caption")
        box.append(path_lbl)

        scrolled = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scrolled.set_has_frame(True)

        tv = Gtk.TextView()
        tv.set_editable(False)
        tv.set_monospace(True)
        tv.set_wrap_mode(Gtk.WrapMode.NONE)
        tv.get_buffer().set_text(content)
        scrolled.set_child(tv)
        box.append(scrolled)

        tview.set_content(box)
        win.set_content(tview)
        win.present()

        self.append_log(
            f"Aperto visualizzatore report di log: '{log_path}'.",
            level="INFO",
            context="VindexWindow._present_log_file_dialog",
        )

    def _on_page_changed(self, stack: Adw.ViewStack, _pspec: GObject.ParamSpec) -> None:
        """Ricarica l'elenco degli snapshot quando l'utente passa alla scheda di ripristino.

        # Parametri
        - `stack`: `Adw.ViewStack` principale.
        - `_pspec`: Specifica della proprietà notificata.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if stack.get_visible_child_name() == "restore":
            self._refresh_snapshots()

    def _render_selected_snapshot_details(self, snap: Snapshot) -> None:
        """Aggiorna le etichette localizzate del pannello dettagli dello snapshot selezionato.

        # Parametri
        - `snap`: Oggetto `Snapshot` da mostrare nel riquadro dettagli.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        log_file = self._find_snapshot_log_file(snap)
        self.btn_view_selected_log.set_visible(log_file is not None)

        dt_str = snap.timestamp.replace("T", " ")[:19]
        dirs = get_snapshot_contained_dirs(snap)
        dirs_line = t("restore.detail_dirs_line", dirs=", ".join(dirs)) if dirs else ""
        log_line = t("restore.detail_log_line", path=log_file) if log_file else ""
        size_str = self._format_size(snap.total_bytes)

        self.selected_detail_row.set_title(
            t("restore.detail_selected_title", id=snap.id, engine=snap.engine.value.upper())
        )
        self.selected_detail_row.set_subtitle(
            t(
                "restore.detail_selected_sub",
                date=dt_str,
                files=snap.total_files,
                size=size_str,
                ref=snap.snapshot_ref,
                dirs_line=dirs_line,
                log_line=log_line,
            )
        )

    def _select_snapshot(self, snap: Snapshot) -> None:
        """Evidenzia uno snapshot nella scheda di ripristino e ne mostra i dettagli completi.

        # Parametri
        - `snap`: Oggetto `Snapshot` selezionato dall'utente.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self._selected_snapshot = snap
        is_success = snap.status == SnapshotStatus.SUCCESS
        self.btn_restore_selected.set_sensitive(is_success)
        self._render_selected_snapshot_details(snap)

        self.append_log(
            f"Selezionato snapshot '{snap.id}' [{snap.engine.value.upper()}] per visualizzazione/ripristino.",
            level="INFO",
            context="VindexWindow._select_snapshot",
        )

        for row, r_snap in self._rendered_snapshot_rows:
            if r_snap.id == snap.id:
                row.add_css_class("accent")
            else:
                row.remove_css_class("accent")

    def _on_restore_selected_clicked(self, _btn: Gtk.Button) -> None:
        """Avvia la procedura di ripristino per lo snapshot attualmente selezionato.

        # Parametri
        - `_btn`: Pulsante di ripristino snapshot selezionato.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if self._selected_snapshot:
            self._on_restore_snapshot_clicked(self._selected_snapshot)

    def _refresh_snapshots(self) -> None:
        """Aggiorna la lista interna degli snapshot interrogando il demone D-Bus o SQLite.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        snapshots: List[Snapshot] = []
        if self.proxy:
            try:
                raw_json = self.proxy.ListSnapshots("")
                data = json.loads(raw_json)
                snapshots = [Snapshot.from_dict(d) for d in data]
            except Exception:
                snapshots = self.db.list_snapshots()
        else:
            snapshots = self.db.list_snapshots()

        self._all_snapshots = snapshots
        self._apply_snapshot_filter_and_sort()

    def _apply_snapshot_filter_and_sort(self) -> None:
        """Filtra, ordina e renderizza le righe localizzate degli snapshot nella pagina di ripristino.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        query = self.snap_search_entry.get_text().strip().lower() if hasattr(self, "snap_search_entry") else ""
        sort_mode = self.snap_sort_dropdown.get_selected() if hasattr(self, "snap_sort_dropdown") else 0

        snap_dirs_map: Dict[str, List[str]] = {}
        for s in self._all_snapshots:
            snap_dirs_map[s.id] = get_snapshot_contained_dirs(s)

        filtered: List[Snapshot] = []
        for s in self._all_snapshots:
            dirs = snap_dirs_map.get(s.id, [])
            dirs_str = " ".join(dirs).lower()
            if query:
                match = (
                    query in s.id.lower()
                    or query in s.timestamp.lower()
                    or query in s.engine.value.lower()
                    or query in s.status.value.lower()
                    or query in dirs_str
                )
                if not match:
                    continue
            filtered.append(s)

        if sort_mode == 0:
            filtered.sort(key=lambda s: s.timestamp, reverse=True)
        elif sort_mode == 1:
            filtered.sort(key=lambda s: s.timestamp, reverse=False)
        elif sort_mode == 2:
            filtered.sort(key=lambda s: s.id.lower(), reverse=False)
        elif sort_mode == 3:
            filtered.sort(key=lambda s: s.id.lower(), reverse=True)
        elif sort_mode == 4:
            filtered.sort(key=lambda s: " ".join(snap_dirs_map.get(s.id, [])).lower())

        for row in self._snapshot_rows:
            try:
                self.snaps_group.remove(row)
            except Exception:
                pass
        self._snapshot_rows = []
        self._rendered_snapshot_rows = []

        if not filtered:
            empty_row = Adw.ActionRow()
            empty_row.set_title(t("restore.empty_title"))
            empty_row.set_subtitle(t("restore.empty_sub"))
            self.snaps_group.add(empty_row)
            self._snapshot_rows.append(empty_row)
            return

        for snap in filtered:
            row = Adw.ActionRow()
            engine_badge = snap.engine.value.upper()
            if snap.engine == EngineType.TAR and snap.snapshot_ref:
                ref_name = Path(snap.snapshot_ref).name.lower()
                for ext_tag in ("tar.gz", "tar.bz2", "tar.xz", "tar.zst"):
                    if ref_name.endswith(ext_tag):
                        engine_badge = ext_tag.upper()
                        break

            row.set_title(f"{snap.id}  [{engine_badge}]")
            dt_str = snap.timestamp.replace("T", " ")[:19]
            dirs = snap_dirs_map.get(snap.id, [])
            dirs_part = t("restore.row_dirs_part", dirs=", ".join(dirs)) if dirs else ""
            size_str = self._format_size(snap.total_bytes) if snap.total_bytes else ""
            size_part = f" ({size_str})" if size_str else ""

            sub = t(
                "restore.row_sub_fmt",
                date=dt_str,
                files=snap.total_files,
                size_part=size_part,
                status=snap.status.value,
                dirs_part=dirs_part,
            )
            row.set_subtitle(sub)

            if snap.status == SnapshotStatus.SUCCESS:
                ok_icon = Gtk.Image.new_from_icon_name("emblem-ok-symbolic")
                row.add_prefix(ok_icon)
            else:
                err_icon = Gtk.Image.new_from_icon_name("dialog-error-symbolic")
                row.add_prefix(err_icon)

            row.set_activatable(True)
            row.connect("activated", lambda _, s=snap: self._select_snapshot(s))

            log_path = self._find_snapshot_log_file(snap)
            if log_path is not None:
                log_btn = Gtk.Button(label=t("restore.btn_row_log"))
                log_btn.set_icon_name("text-x-generic-symbolic")
                log_btn.set_valign(Gtk.Align.CENTER)
                log_btn.set_tooltip_text(t("restore.btn_row_log_tip", name=log_path.name))
                log_btn.connect("clicked", lambda _, lp=log_path: self._present_log_file_dialog(lp))
                row.add_suffix(log_btn)

            if snap.status == SnapshotStatus.SUCCESS:
                quick_btn = Gtk.Button(label=t("restore.btn_row_restore"))
                quick_btn.add_css_class("suggested-action")
                quick_btn.set_valign(Gtk.Align.CENTER)
                quick_btn.connect("clicked", lambda _, s=snap: self._on_restore_snapshot_clicked(s))
                row.add_suffix(quick_btn)

            if self._selected_snapshot and self._selected_snapshot.id == snap.id:
                row.add_css_class("accent")

            self.snaps_group.add(row)
            self._snapshot_rows.append(row)
            self._rendered_snapshot_rows.append((row, snap))

    def _on_restore_snapshot_clicked(self, snap: Snapshot) -> None:
        """Apre il selettore cartella per scegliere dove estrarre/ripristinare lo snapshot.

        # Parametri
        - `snap`: Oggetto `Snapshot` da ripristinare.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        dialog = Gtk.FileDialog()
        dialog.set_title(t("restore.dialog_select_target", id=snap.id))
        dialog.select_folder(self, None, lambda d, r: self._on_restore_folder_selected(d, r, snap))

    def _on_restore_folder_selected(
        self, dialog: Gtk.FileDialog, result: Gio.AsyncResult, snap: Snapshot
    ) -> None:
        """Esegue il ripristino dello snapshot tramite D-Bus o fallback diretto sul motore locale.

        # Parametri
        - `dialog`: Istanza `Gtk.FileDialog`.
        - `result`: Risultato asincrono della selezione cartella.
        - `snap`: Snapshot da ripristinare.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        try:
            folder = dialog.select_folder_finish(result)
            if not folder:
                return
            target_path = folder.get_path()
            if not target_path:
                return

            self.append_log(
                f"Avvio ripristino dello snapshot '{snap.id}' [{snap.engine.value.upper()}] verso '{target_path}'...",
                level="INFO",
                context="VindexWindow._on_restore_folder_selected",
            )

            if self.proxy:
                try:
                    success, msg = self.proxy.RestoreSnapshot(snap.id, target_path, [])
                    if success:
                        self.append_log(
                            f"Ripristino completato con successo in '{target_path}'.",
                            level="INFO",
                            context="VindexWindow._on_restore_folder_selected",
                        )
                        self._show_alert(
                            t("alerts.restore_ok_title"),
                            t("alerts.restore_ok_body", path=target_path),
                        )
                    else:
                        self.append_log(
                            f"Errore durante il ripristino: {msg}",
                            level="ERROR",
                            context="VindexWindow._on_restore_folder_selected",
                        )
                        self._show_alert(t("alerts.restore_err_title"), msg)
                    return
                except Exception:
                    pass

            if snap.engine == EngineType.RSYNC:
                engine = RsyncEngine()
            elif snap.engine == EngineType.TAR:
                engine = TarEngine()
            else:
                engine = BorgEngine()

            ok = engine.restore(snap, target_path)
            if ok:
                self.append_log(
                    f"Ripristino diretto completato con successo in '{target_path}'.",
                    level="INFO",
                    context="VindexWindow._on_restore_folder_selected",
                )
                self._show_alert(
                    t("alerts.restore_ok_title"),
                    t("alerts.restore_ok_body", path=target_path),
                )
            else:
                self.append_log(
                    "Errore durante il ripristino diretto dello snapshot.",
                    level="ERROR",
                    context="VindexWindow._on_restore_folder_selected",
                )
                self._show_alert(t("alerts.restore_err_title"), t("alerts.restore_err_body"))
        except Exception as ex:
            self._show_alert(t("alerts.generic_err_title"), str(ex))

    def _show_alert(self, title: str, body: str) -> None:
        """Presenta una finestra modale `Adw.MessageDialog` localizzata di avviso o errore.

        # Parametri
        - `title`: Intestazione principale del messaggio.
        - `body`: Testo di dettaglio del messaggio.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=title,
            body=body,
        )
        dialog.add_response("ok", t("alerts.ok"))
        dialog.present()


class VindexApplication(Adw.Application):
    """Classe applicazione GTK4/Libadwaita principale registrata come `org.vindex.GUI`."""

    def __init__(self) -> None:
        """Inizializza l'applicazione `Adw.Application` con il proprio `application_id`.

        # Parametri
        Nessun parametro richiesto.
        """
        super().__init__(
            application_id="org.vindex.GUI",
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )

    def do_activate(self) -> None:
        """Crea o porta in primo piano la finestra principale `VindexWindow`.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        win = self.props.active_window
        if not win:
            win = VindexWindow(application=self)
        win.present()


def main() -> int:
    """Punto d'ingresso principale per l'avvio dell'interfaccia grafica Vindex.

    # Parametri
    Nessun parametro richiesto.

    # Valore di ritorno
    Codice di uscita intero restituito da `Adw.Application.run()`.
    """
    log_event("INFO", "app.main", "Inizializzazione applicazione grafica localizzata VindexApplication.")
    app = VindexApplication()
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
