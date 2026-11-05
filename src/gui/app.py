"""Vindex GTK4 + Libadwaita Graphic User Interface.

Fornisce un'interfaccia ricca per:
- Elenco e configurazione delle cartelle (standard e personalizzate)
- Selezione motore (rsync con hard-link vs BorgBackup con deduplicazione CDC)
- Monitoraggio avanzamento in tempo reale (barra, velocità, file corrente)
- Finestra di log/console in tempo reale
- Storico e ripristino interattivo degli snapshot
"""

from __future__ import annotations
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, GObject, Gtk, Gio
from dasbus.connection import SessionMessageBus
from dasbus.error import DBusError
from core.config import get_standard_user_directories
from core.db import Database
from core.models import EngineType, Profile, Snapshot, SnapshotStatus
from core.engines.borg_engine import BorgEngine
from core.engines.rsync_engine import RsyncEngine
from daemon.service import DBUS_OBJECT_PATH, DBUS_SERVICE_NAME


def get_snapshot_contained_dirs(snapshot: Snapshot) -> List[str]:
    """Inspects snapshot_ref on disk or borg archive to find top-level directories contained in the backup."""
    if not snapshot.snapshot_ref:
        return []

    # Borg engine archive
    if "::" in snapshot.snapshot_ref or snapshot.engine == EngineType.BORG:
        import subprocess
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
                    if children:
                        top_dirs = children
                    else:
                        top_dirs = [curr]
                    break
        return sorted([p.name for p in top_dirs])
    except Exception:
        return []


class VindexWindow(Adw.ApplicationWindow):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.set_title("Vindex - Garante dei Tuoi Dati")
        self.set_default_size(920, 780)

        self.db = Database()
        self.bus = None
        self.proxy = None
        self._snapshot_rows = []
        self._rendered_snapshot_rows = []
        self._all_snapshots: List[Snapshot] = []
        self._selected_snapshot: Optional[Snapshot] = None
        self._last_daemon_state: Optional[bool] = None
        self._is_backup_running: bool = False

        self.profile: Profile = self.db.get_profile("default") or Profile(
            id="default", name="Default", destination_path=str(Path.home() / "Backup_Vindex")
        )

        # Separate custom paths from standard XDG paths
        std_paths = set(get_standard_user_directories().values())
        self.custom_paths: List[str] = [
            p for p in self.profile.source_paths if p not in std_paths
        ]

        self._build_ui()
        self._init_dbus()
        self._load_profile_into_ui()
        self._refresh_snapshots()

        # Append initial log
        self.append_log("Vindex avviato. Interfaccia GTK4 pronta.")
        if self._check_daemon_connection():
            self.append_log("Connesso al servizio Demone Vindex su Session Bus.")
        else:
            self.append_log("Demone Vindex non attivo. Verrà avviato automaticamente al primo backup.")

        # Polling timer for live progress
        GLib.timeout_add(500, self._poll_daemon_status)

    def _init_dbus(self):
        try:
            self.bus = SessionMessageBus()
            self.proxy = self.bus.get_proxy(DBUS_SERVICE_NAME, DBUS_OBJECT_PATH)
        except Exception:
            self.proxy = None

    def _build_ui(self):
        toolbar_view = Adw.ToolbarView()
        self.set_content(toolbar_view)

        # Top Header Bar
        header_bar = Adw.HeaderBar()
        title_widget = Adw.ViewSwitcherTitle()
        header_bar.set_title_widget(title_widget)

        # Header controls for Daemon start/stop
        daemon_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        daemon_box.set_valign(Gtk.Align.CENTER)

        self.daemon_status_label = Gtk.Label(label="⚪ Demone: Spento")
        self.daemon_status_label.set_margin_end(4)
        daemon_box.append(self.daemon_status_label)

        self.btn_start_daemon = Gtk.Button(label="Avvia Demone")
        self.btn_start_daemon.set_icon_name("media-playback-start-symbolic")
        self.btn_start_daemon.add_css_class("suggested-action")
        self.btn_start_daemon.connect("clicked", lambda _: self._start_daemon())
        daemon_box.append(self.btn_start_daemon)

        self.btn_stop_daemon = Gtk.Button(label="Ferma Demone")
        self.btn_stop_daemon.set_icon_name("media-playback-stop-symbolic")
        self.btn_stop_daemon.add_css_class("destructive-action")
        self.btn_stop_daemon.set_sensitive(False)
        self.btn_stop_daemon.connect("clicked", lambda _: self._stop_daemon())
        daemon_box.append(self.btn_stop_daemon)

        header_bar.pack_start(daemon_box)
        toolbar_view.add_top_bar(header_bar)

        # View Stack containing the pages
        self.view_stack = Adw.ViewStack()
        if hasattr(title_widget, "set_view_stack"):
            title_widget.set_view_stack(self.view_stack)
        else:
            title_widget.set_stack(self.view_stack)

        # CRITICAL: Connect view_stack as the central content of ToolbarView!
        toolbar_view.set_content(self.view_stack)

        # Page 1: Backup & Dashboard
        backup_page = self._build_backup_page()
        self.view_stack.add_titled_with_icon(
            backup_page, "backup", "Backup & Sorgenti", "document-save-symbolic"
        )

        # Page 2: Restore / Snapshot history
        restore_page = self._build_restore_page()
        self.view_stack.add_titled_with_icon(
            restore_page, "restore", "Ripristino Snapshot", "edit-undo-symbolic"
        )
        self.view_stack.connect("notify::visible-child-name", self._on_page_changed)

        # Bottom Bar for responsive switcher
        bottom_bar = Adw.ViewSwitcherBar()
        if hasattr(bottom_bar, "set_view_stack"):
            bottom_bar.set_view_stack(self.view_stack)
        else:
            bottom_bar.set_stack(self.view_stack)

        title_widget.bind_property(
            "title-visible", bottom_bar, "reveal", GObject.BindingFlags.SYNC_CREATE
        )
        toolbar_view.add_bottom_bar(bottom_bar)

    def _build_backup_page(self) -> Gtk.Widget:
        prefs_page = Adw.PreferencesPage()

        # Banner for Daemon Status
        self.banner = Adw.Banner()
        self.banner.set_title("Demone Vindex non collegato al Session Bus.")
        self.banner.set_button_label("Avvia Demone")
        self.banner.connect("button-clicked", lambda _: self._start_daemon())

        # Group 1: Motore di Backup
        engine_group = Adw.PreferencesGroup()
        engine_group.set_title("1. Motore di Backup")
        engine_group.set_description(
            "rsync: directory trasparente con snapshot ad hard-link | BorgBackup: deduplicazione a blocchi (CAS) e compressione."
        )

        self.engine_combo = Adw.ComboRow()
        self.engine_combo.set_title("Tecnologia del Motore")
        borg_label = "BorgBackup - Deduplicazione a blocchi (FastCDC)"
        if not BorgEngine.is_available():
            borg_label += " [NON INSTALLATO]"

        engine_model = Gtk.StringList.new([
            "rsync - Snapshot ad Hard-Link (Trasparente, navigabile da file manager)",
            borg_label
        ])
        self.engine_combo.set_model(engine_model)
        self.engine_combo.connect("notify::selected", self._on_engine_changed)
        engine_group.add(self.engine_combo)
        prefs_page.add(engine_group)

        # Group 2: Cartelle Sorgente (Standard)
        std_group = Adw.PreferencesGroup()
        std_group.set_title("2. Directory Standard della Home")
        std_group.set_description("Attiva o disattiva le cartelle predefinite che desideri includere nel salvataggio.")
        self.std_switches: Dict[str, Adw.SwitchRow] = {}

        for label, path in get_standard_user_directories().items():
            row = Adw.SwitchRow()
            row.set_title(label)
            row.set_subtitle(path)
            row.set_active(True)
            self.std_switches[path] = row
            std_group.add(row)

        self.hidden_switch = Adw.SwitchRow()
        self.hidden_switch.set_title("Includi File e Cartelle Nascoste (Dotfiles)")
        self.hidden_switch.set_subtitle("Copia elementi che iniziano con '.' (es. .bashrc, .config, .dotfolder)")
        self.hidden_switch.set_active(True)
        std_group.add(self.hidden_switch)

        prefs_page.add(std_group)

        # Group 3: Cartelle Personalizzate (Elenco Directory Aggiuntive)
        self.custom_group = Adw.PreferencesGroup()
        self.custom_group.set_title("3. Cartelle Personalizzate")
        self.custom_group.set_description(
            "Elenco di ulteriori directory specifiche da includere nel backup (es. cartella dummy per test)."
        )

        add_btn_row = Adw.ActionRow()
        add_btn_row.set_title("Aggiungi una nuova cartella...")
        add_btn = Gtk.Button(label="Seleziona Cartella")
        add_btn.add_css_class("suggested-action")
        add_btn.set_valign(Gtk.Align.CENTER)
        add_btn.connect("clicked", self._on_add_custom_folder)
        add_btn_row.add_suffix(add_btn)
        add_btn_row.set_activatable_widget(add_btn)
        self.custom_group.add(add_btn_row)

        prefs_page.add(self.custom_group)

        # Group 4: Destinazione
        dest_group = Adw.PreferencesGroup()
        dest_group.set_title("4. Destinazione del Backup")
        dest_group.set_description("Cartella locale o mount point di una chiavetta/disco USB esterno.")

        self.dest_row = Adw.ActionRow()
        self.dest_row.set_title("Cartella di Destinazione")
        self.dest_row.set_subtitle(self.profile.destination_path)

        change_dest_btn = Gtk.Button(label="Sfoglia...")
        change_dest_btn.set_valign(Gtk.Align.CENTER)
        change_dest_btn.connect("clicked", self._on_change_destination)
        self.dest_row.add_suffix(change_dest_btn)
        dest_group.add(self.dest_row)

        prefs_page.add(dest_group)

        # Group 5: Avanzamento e Controlli
        progress_group = Adw.PreferencesGroup()
        progress_group.set_title("5. Esecuzione e Stato Avanzamento")

        # Status & Metrics
        self.status_label = Gtk.Label(label="Stato: In attesa di avvio")
        self.status_label.set_xalign(0.0)
        self.status_label.add_css_class("heading")

        self.metrics_label = Gtk.Label(label="File: -- | Velocità: -- | ETA: --")
        self.metrics_label.set_xalign(0.0)
        self.metrics_label.add_css_class("caption")

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_show_text(True)
        self.progress_bar.set_fraction(0.0)
        self.progress_bar.set_text("Pronto (0%)")

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        btn_box.set_margin_top(8)

        self.start_btn = Gtk.Button(label="Avvia Backup Ora")
        self.start_btn.add_css_class("suggested-action")
        self.start_btn.add_css_class("pill")
        self.start_btn.connect("clicked", self._on_start_backup)

        self.cancel_btn = Gtk.Button(label="Annulla Operazione")
        self.cancel_btn.add_css_class("destructive-action")
        self.cancel_btn.add_css_class("pill")
        self.cancel_btn.set_sensitive(False)
        self.cancel_btn.connect("clicked", self._on_cancel_backup)

        btn_box.append(self.start_btn)
        btn_box.append(self.cancel_btn)

        prog_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        prog_box.set_margin_top(4)
        prog_box.set_margin_bottom(8)
        prog_box.append(self.status_label)
        prog_box.append(self.progress_bar)
        prog_box.append(self.metrics_label)
        prog_box.append(btn_box)

        progress_group.add(prog_box)
        prefs_page.add(progress_group)

        # Group 6: Live Console Log (Riquadro Log in tempo reale)
        log_group = Adw.PreferencesGroup()
        log_group.set_title("6. Registro Operazioni in Tempo Reale (Live Log)")
        log_group.set_description("Monitoraggio dettagliato degli eventi di backup e ripristino.")

        scrolled_log = Gtk.ScrolledWindow()
        scrolled_log.set_min_content_height(140)
        scrolled_log.set_max_content_height(200)
        scrolled_log.set_has_frame(True)

        self.log_text_view = Gtk.TextView()
        self.log_text_view.set_editable(False)
        self.log_text_view.set_cursor_visible(False)
        self.log_text_view.set_monospace(True)
        self.log_text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_buffer = self.log_text_view.get_buffer()

        scrolled_log.set_child(self.log_text_view)
        log_group.add(scrolled_log)

        prefs_page.add(log_group)
        return prefs_page

    def _format_size(self, num_bytes: int) -> str:
        if not num_bytes:
            return "0 B"
        b = float(num_bytes)
        for unit in ["B", "KB", "MB", "GB", "TB"]:
            if abs(b) < 1024.0:
                return f"{b:3.1f} {unit}"
            b /= 1024.0
        return f"{b:.1f} PB"

    def _build_restore_page(self) -> Gtk.Widget:
        prefs_page = Adw.PreferencesPage()
        prefs_page.set_title("Cronologia Snapshot e Ripristino")

        # Group 1: Filtri di Ricerca e Ordinamento
        filter_group = Adw.PreferencesGroup()
        filter_group.set_title("1. Ricerca e Ordinamento Snapshot")
        filter_group.set_description("Filtra e ordina gli snapshot per data, ID o cartelle contenute.")

        filter_row = Adw.ActionRow()
        filter_row.set_title("Cerca:")
        self.snap_search_entry = Gtk.SearchEntry()
        self.snap_search_entry.set_placeholder_text("Cerca per ID, data o cartella (es. dummy, Documenti)...")
        self.snap_search_entry.set_hexpand(True)
        self.snap_search_entry.connect("search-changed", lambda _: self._apply_snapshot_filter_and_sort())
        filter_row.add_suffix(self.snap_search_entry)

        sort_row = Adw.ActionRow()
        sort_row.set_title("Ordina per:")
        self.snap_sort_dropdown = Gtk.DropDown.new_from_strings([
            "Data: Più recenti prima (Decrescente)",
            "Data: Meno recenti prima (Crescente)",
            "Nome / ID snapshot (A-Z)",
            "Nome / ID snapshot (Z-A)",
            "Cartella / Directory (A-Z)",
        ])
        self.snap_sort_dropdown.set_valign(Gtk.Align.CENTER)
        self.snap_sort_dropdown.connect("notify::selected", lambda *_: self._apply_snapshot_filter_and_sort())
        sort_row.add_suffix(self.snap_sort_dropdown)

        refresh_btn = Gtk.Button(label="Ricarica da Disco")
        refresh_btn.set_icon_name("view-refresh-symbolic")
        refresh_btn.set_valign(Gtk.Align.CENTER)
        refresh_btn.connect("clicked", lambda _: self._refresh_snapshots())
        sort_row.add_suffix(refresh_btn)

        filter_group.add(filter_row)
        filter_group.add(sort_row)
        prefs_page.add(filter_group)

        # Group 2: Dettagli Snapshot Selezionato
        self.selected_group = Adw.PreferencesGroup()
        self.selected_group.set_title("2. Dettagli Snapshot Selezionato")
        self.selected_group.set_description("Seleziona uno snapshot dall'elenco per visualizzarne il riepilogo.")

        self.selected_detail_row = Adw.ActionRow()
        self.selected_detail_row.set_title("Nessuno snapshot selezionato")
        self.selected_detail_row.set_subtitle("Fai clic su uno snapshot nell'elenco sottostante per selezionarlo.")

        self.btn_restore_selected = Gtk.Button(label="Ripristina Snapshot Selezionato...")
        self.btn_restore_selected.set_icon_name("document-revert-symbolic")
        self.btn_restore_selected.add_css_class("suggested-action")
        self.btn_restore_selected.add_css_class("pill")
        self.btn_restore_selected.set_valign(Gtk.Align.CENTER)
        self.btn_restore_selected.set_sensitive(False)
        self.btn_restore_selected.connect("clicked", self._on_restore_selected_clicked)
        self.selected_detail_row.add_suffix(self.btn_restore_selected)
        self.selected_group.add(self.selected_detail_row)
        prefs_page.add(self.selected_group)

        # Group 3: Elenco Snapshot
        self.snaps_group = Adw.PreferencesGroup()
        self.snaps_group.set_title("3. Tutti gli Snapshot Disponibili")
        self.snaps_group.set_description("Elenco degli snapshot registrati in SQLite e rilevati sul disco.")
        prefs_page.add(self.snaps_group)

        return prefs_page

    def append_log(self, message: str):
        now = datetime.now().strftime("%H:%M:%S")
        line = f"[{now}] {message}\n"
        end_iter = self.log_buffer.get_end_iter()
        self.log_buffer.insert(end_iter, line)
        # Scroll to bottom
        mark = self.log_buffer.create_mark(None, self.log_buffer.get_end_iter(), False)
        self.log_text_view.scroll_to_mark(mark, 0.0, True, 0.0, 1.0)
        try:
            self.db.log(None, "INFO", message)
        except Exception:
            pass

    def _load_profile_into_ui(self):
        # Engine
        if self.profile.engine == EngineType.BORG:
            self.engine_combo.set_selected(1)
        else:
            self.engine_combo.set_selected(0)

        # Standard dirs
        for path, switch in self.std_switches.items():
            switch.set_active(path in self.profile.source_paths)

        self.hidden_switch.set_active(self.profile.include_hidden)
        self.dest_row.set_subtitle(self.profile.destination_path)
        self._refresh_custom_paths_ui()

    def _refresh_custom_paths_ui(self):
        for path in self.custom_paths:
            self._add_custom_path_row(path)

    def _on_engine_changed(self, widget, pspec):
        selected = self.engine_combo.get_selected()
        if selected == 1:
            self.profile.engine = EngineType.BORG
            if not BorgEngine.is_available():
                self.append_log("⚠️ ATTENZIONE: BorgBackup non è installato nel sistema ('borg' non trovato). Seleziona 'rsync' o installa il pacchetto 'borgbackup'.")
            else:
                self.append_log("Motore di backup impostato su: BorgBackup (deduplicazione CDC a blocchi).")
        else:
            self.profile.engine = EngineType.RSYNC
            self.append_log("Motore di backup impostato su: rsync (snapshot ad hard-link trasparente).")
        self._save_profile_state()

    def _on_change_destination(self, btn):
        dialog = Gtk.FileDialog()
        dialog.set_title("Seleziona Cartella di Destinazione del Backup")
        dialog.select_folder(self, None, self._on_destination_folder_selected)

    def _on_destination_folder_selected(self, dialog, result):
        try:
            folder = dialog.select_folder_finish(result)
            if folder:
                path = folder.get_path()
                self.dest_row.set_subtitle(path)
                self.profile.destination_path = path
                self.append_log(f"Nuova destinazione backup configurata: {path}")
                self._save_profile_state()
        except Exception:
            pass

    def _on_add_custom_folder(self, btn):
        dialog = Gtk.FileDialog()
        dialog.set_title("Seleziona Directory da Aggiungere al Backup")
        dialog.select_folder(self, None, self._on_custom_folder_selected)

    def _on_custom_folder_selected(self, dialog, result):
        try:
            folder = dialog.select_folder_finish(result)
            if folder:
                path = folder.get_path()
                if path not in self.custom_paths:
                    self.custom_paths.append(path)
                    self._add_custom_path_row(path)
                    self.append_log(f"Aggiunta directory personalizzata: {path}")
                    self._save_profile_state()
        except Exception:
            pass

    def _add_custom_path_row(self, path: str):
        row = Adw.ActionRow()
        row.set_title(os.path.basename(path) or path)
        row.set_subtitle(path)

        folder_icon = Gtk.Image.new_from_icon_name("folder-symbolic")
        row.add_prefix(folder_icon)

        rm_btn = Gtk.Button(icon_name="user-trash-symbolic")
        rm_btn.add_css_class("flat")
        rm_btn.set_tooltip_text("Rimuovi questa directory dal backup")
        rm_btn.set_valign(Gtk.Align.CENTER)

        def remove_row(_):
            if path in self.custom_paths:
                self.custom_paths.remove(path)
            self.custom_group.remove(row)
            self.append_log(f"Rimossa directory personalizzata: {path}")
            self._save_profile_state()

        rm_btn.connect("clicked", remove_row)
        row.add_suffix(rm_btn)
        self.custom_group.add(row)

    def _save_profile_state(self):
        sources = []
        for path, switch in self.std_switches.items():
            if switch.get_active():
                sources.append(path)
        for cp in self.custom_paths:
            if cp not in sources:
                sources.append(cp)

        self.profile.source_paths = sources
        self.profile.include_hidden = self.hidden_switch.get_active()
        self.db.save_profile(self.profile)

    def _start_daemon(self):
        import subprocess
        src_dir = str(Path(__file__).resolve().parent.parent)
        daemon_path = Path(src_dir) / "daemon" / "service.py"
        env = os.environ.copy()
        env["PYTHONPATH"] = src_dir

        try:
            self.append_log("Avvio del demone Vindex in corso...")
            self._daemon_process = subprocess.Popen(
                [sys.executable, str(daemon_path)],
                env=env,
                start_new_session=True,
            )
            # Give it time to register on Session Bus
            for i in range(8):
                time.sleep(0.3)
                if self._daemon_process.poll() is not None:
                    self.append_log(f"Errore: Il processo demone è terminato con codice {self._daemon_process.poll()}.")
                    return False
                self._init_dbus()
                if self._check_daemon_connection():
                    pid = self._daemon_process.pid if hasattr(self, "_daemon_process") and self._daemon_process else "attivo"
                    self.append_log(f"Demone Vindex avviato e collegato (PID: {pid}, D-Bus: {DBUS_SERVICE_NAME}).")
                    self._update_daemon_ui_state(True)
                    return True

            self.append_log("Attenzione: Processo demone lanciato ma D-Bus non ancora rilevato.")
            return False
        except Exception as ex:
            self.append_log(f"Errore durante l'avvio del demone: {ex}")
            return False

    def _stop_daemon(self):
        self.append_log("Arresto del demone Vindex in corso...")
        if self.proxy:
            try:
                self.proxy.StopDaemon()
                self.append_log("Inviato segnale StopDaemon via D-Bus.")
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

        # Cleanup any background python daemon instances
        import subprocess
        try:
            subprocess.run(["pkill", "-f", "vindex.*daemon/service.py"], check=False)
        except Exception:
            pass

        time.sleep(0.4)
        self.proxy = None
        self._update_daemon_ui_state(False)
        self.append_log("Demone Vindex fermato con successo.")

    def _update_daemon_ui_state(self, is_running: bool):
        if is_running:
            self.daemon_status_label.set_text("🟢 Demone: Attivo")
            self.btn_start_daemon.set_sensitive(False)
            self.btn_stop_daemon.set_sensitive(True)
            self.banner.set_revealed(False)
            if self._last_daemon_state is not True:
                self.append_log("Demone Vindex: Servizio ATTIVO e connesso su D-Bus (Session Bus).")
                self._last_daemon_state = True
        else:
            self.daemon_status_label.set_text("⚪ Demone: Spento")
            self.btn_start_daemon.set_sensitive(True)
            self.btn_stop_daemon.set_sensitive(False)
            self.banner.set_revealed(True)
            if self._last_daemon_state is not False:
                self.append_log("Demone Vindex: Servizio DISCONNESSO o non ancora avviato.")
                self._last_daemon_state = False

    def _check_daemon_connection(self):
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

    def _on_start_backup(self, btn):
        self._save_profile_state()
        if not self.profile.source_paths:
            self._show_alert("Nessuna Cartella Selezionata", "Seleziona almeno una directory da salvare.")
            return

        # Check engine availability
        if self.profile.engine == EngineType.BORG and not BorgEngine.is_available():
            self._show_alert(
                "BorgBackup Non Installato",
                "Il motore BorgBackup richiede il binario 'borg' nel sistema.\n\nPuoi:\n1. Selezionare 'rsync' nel menu a tendina.\n2. Installare il pacchetto 'borgbackup' da terminale:\n   sudo dnf install borgbackup   (Fedora)\n   sudo apt install borgbackup   (Ubuntu/Debian)"
            )
            self.append_log("Errore avvio backup: Motore BorgBackup selezionato ma 'borg' non è installato. Seleziona 'rsync' dal menu a tendina.")
            return

        if not self._check_daemon_connection():
            self.append_log("Tentativo di avvio automatico del demone prima del backup...")
            if not self._start_daemon():
                self._show_alert("Demone Non Attivo", "Il servizio Vindex non risponde sul bus D-Bus.\nPuoi avviarlo con: python3 src/daemon/service.py")
                return

        try:
            self.append_log(f"Invio comando avvio backup per profilo '{self.profile.name}' [Motore: {self.profile.engine.value.upper()}]...")
            success, msg = self.proxy.StartBackup(self.profile.id)
            if not success:
                self._show_alert("Impossibile Avviare", msg)
                self.append_log(f"Errore avvio backup: {msg}")
            else:
                self.start_btn.set_sensitive(False)
                self.cancel_btn.set_sensitive(True)
                self.status_label.set_text("Stato: Backup in esecuzione...")
                self.append_log(f"Backup avviato con successo. Cartelle: {len(self.profile.source_paths)} | Destinazione: {self.profile.destination_path}")
        except Exception as ex:
            self._show_alert("Errore D-Bus", str(ex))
            self.append_log(f"Errore D-Bus: {ex}")

    def _on_cancel_backup(self, btn):
        if self.proxy:
            try:
                self.proxy.CancelBackup()
                self.append_log("Inviata richiesta di annullamento del backup in corso...")
            except Exception as ex:
                self.append_log(f"Errore durante l'annullamento: {ex}")

    def _poll_daemon_status(self) -> bool:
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
                        self.append_log("Elaborazione dati e trasferimento file in corso...")

                    self.start_btn.set_sensitive(False)
                    self.cancel_btn.set_sensitive(True)
                    self.progress_bar.set_fraction(max(0.0, min(1.0, pct / 100.0)))
                    self.progress_bar.set_text(f"{pct:.1f}%")

                    self.status_label.set_text(f"Stato: In esecuzione ({pct:.1f}%)")
                    file_name = os.path.basename(curr_file) if curr_file else "--"
                    self.metrics_label.set_text(
                        f"File: {file_name} | Velocità: {speed or '--'} | ETA: {eta or '--'}"
                    )
                else:
                    if self._is_backup_running or not self.start_btn.get_sensitive():
                        self._is_backup_running = False
                        self.start_btn.set_sensitive(True)
                        self.cancel_btn.set_sensitive(False)
                        self.status_label.set_text("Stato: Backup completato (In attesa)")
                        self.progress_bar.set_fraction(1.0)
                        self.progress_bar.set_text("Completato 100%")
                        self.append_log("Operazione di backup completata con successo! Nuovo snapshot registrato.")
                        self._refresh_snapshots()
            except Exception:
                is_connected = False
                self.proxy = None

        self._update_daemon_ui_state(is_connected)
        return True

    def _on_page_changed(self, stack, pspec):
        if stack.get_visible_child_name() == "restore":
            self._refresh_snapshots()

    def _select_snapshot(self, snap: Snapshot):
        self._selected_snapshot = snap
        is_success = snap.status == SnapshotStatus.SUCCESS
        self.btn_restore_selected.set_sensitive(is_success)

        dt_str = snap.timestamp.replace("T", " ")[:19]
        dirs = get_snapshot_contained_dirs(snap)
        dirs_label = f"\n📁 Cartelle rilevate nel backup: {', '.join(dirs)}" if dirs else ""
        size_str = self._format_size(snap.total_bytes)

        self.selected_detail_row.set_title(f"Selezionato: {snap.id}  [{snap.engine.value.upper()}]")
        self.selected_detail_row.set_subtitle(
            f"📅 Data: {dt_str} | 📄 File: {snap.total_files} | 💾 Dimensione: {size_str}\n"
            f"📍 Percorso archivio: {snap.snapshot_ref}{dirs_label}"
        )
        self.append_log(f"Selezionato snapshot {snap.id} [{snap.engine.value.upper()}] per visualizzazione/ripristino.")

        # Aggiorna stile per evidenziare visivamente la riga selezionata
        for row, r_snap in getattr(self, "_rendered_snapshot_rows", []):
            if r_snap.id == snap.id:
                row.add_css_class("accent")
            else:
                row.remove_css_class("accent")

    def _on_restore_selected_clicked(self, btn):
        if self._selected_snapshot:
            self._on_restore_snapshot_clicked(self._selected_snapshot)

    def _refresh_snapshots(self):
        snapshots = []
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

    def _apply_snapshot_filter_and_sort(self):
        query = self.snap_search_entry.get_text().strip().lower() if hasattr(self, "snap_search_entry") else ""
        sort_mode = self.snap_sort_dropdown.get_selected() if hasattr(self, "snap_sort_dropdown") else 0

        # Cache cartelle contenute
        snap_dirs_map = {}
        for s in self._all_snapshots:
            snap_dirs_map[s.id] = get_snapshot_contained_dirs(s)

        filtered = []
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

        # Criteri di ordinamento:
        # 0: Data decrescente (più recenti prima)
        # 1: Data crescente (meno recenti prima)
        # 2: Nome / ID A-Z
        # 3: Nome / ID Z-A
        # 4: Directory / Cartelle A-Z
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

        # Rimuovi righe precedenti
        for row in getattr(self, "_snapshot_rows", []):
            try:
                self.snaps_group.remove(row)
            except Exception:
                pass
        self._snapshot_rows = []
        self._rendered_snapshot_rows = []

        if not filtered:
            empty_row = Adw.ActionRow()
            empty_row.set_title("Nessuno snapshot corrispondente")
            empty_row.set_subtitle("Nessun backup trovato con i filtri o la ricerca specificata.")
            self.snaps_group.add(empty_row)
            self._snapshot_rows.append(empty_row)
            return

        for snap in filtered:
            row = Adw.ActionRow()
            row.set_title(f"{snap.id}  [{snap.engine.value.upper()}]")
            dt_str = snap.timestamp.replace("T", " ")[:19]
            dirs = snap_dirs_map.get(snap.id, [])
            dirs_label = f" | Cartelle: {', '.join(dirs)}" if dirs else ""
            size_str = self._format_size(snap.total_bytes) if snap.total_bytes else ""
            size_label = f" ({size_str})" if size_str else ""

            sub = f"Data: {dt_str} | File: {snap.total_files}{size_label} | Stato: {snap.status.value}{dirs_label}"
            row.set_subtitle(sub)

            # Icona prefisso
            if snap.status == SnapshotStatus.SUCCESS:
                ok_icon = Gtk.Image.new_from_icon_name("emblem-ok-symbolic")
                row.add_prefix(ok_icon)
            else:
                err_icon = Gtk.Image.new_from_icon_name("dialog-error-symbolic")
                row.add_prefix(err_icon)

            # Selezione tramite clic sulla riga
            row.set_activatable(True)
            row.connect("activated", lambda _, s=snap: self._select_snapshot(s))

            if snap.status == SnapshotStatus.SUCCESS:
                quick_btn = Gtk.Button(label="Ripristina...")
                quick_btn.add_css_class("suggested-action")
                quick_btn.set_valign(Gtk.Align.CENTER)
                quick_btn.connect("clicked", lambda _, s=snap: self._on_restore_snapshot_clicked(s))
                row.add_suffix(quick_btn)

            if self._selected_snapshot and self._selected_snapshot.id == snap.id:
                row.add_css_class("accent")

            self.snaps_group.add(row)
            self._snapshot_rows.append(row)
            self._rendered_snapshot_rows.append((row, snap))

    def _on_restore_snapshot_clicked(self, snap):
        dialog = Gtk.FileDialog()
        dialog.set_title(f"Seleziona Directory di Ripristino per {snap.id}")
        dialog.select_folder(self, None, lambda d, r: self._on_restore_folder_selected(d, r, snap))

    def _on_restore_folder_selected(self, dialog, result, snap):
        try:
            folder = dialog.select_folder_finish(result)
            if not folder:
                return
            target_path = folder.get_path()
            self.append_log(f"Avvio ripristino dello snapshot {snap.id} verso {target_path}...")

            if self.proxy:
                try:
                    success, msg = self.proxy.RestoreSnapshot(snap.id, target_path, [])
                    if success:
                        self.append_log(f"Ripristino completato con successo in {target_path}")
                        self._show_alert("Ripristino Riuscito", f"Tutti i file sono stati ripristinati in:\n{target_path}")
                    else:
                        self.append_log(f"Errore durante il ripristino: {msg}")
                        self._show_alert("Errore Ripristino", msg)
                    return
                except Exception:
                    pass

            # Fallback locale diretto
            from core.engines.rsync_engine import RsyncEngine
            from core.engines.borg_engine import BorgEngine
            engine = RsyncEngine() if snap.engine == EngineType.RSYNC else BorgEngine()
            ok = engine.restore(snap, target_path)
            if ok:
                self.append_log(f"Ripristino completato con successo in {target_path}")
                self._show_alert("Ripristino Riuscito", f"Tutti i file sono stati ripristinati in:\n{target_path}")
            else:
                self.append_log("Errore durante il ripristino diretto.")
                self._show_alert("Errore Ripristino", "Impossibile completare il ripristino dei file.")
        except Exception as ex:
            self._show_alert("Errore", str(ex))

    def _show_alert(self, title: str, body: str):
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=title,
            body=body,
        )
        dialog.add_response("ok", "OK")
        dialog.present()


class VindexApplication(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id="org.vindex.GUI",
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )

    def do_activate(self):
        win = self.props.active_window
        if not win:
            win = VindexWindow(application=self)
        win.present()


def main():
    app = VindexApplication()
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
