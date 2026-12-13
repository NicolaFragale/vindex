# TODO - Vindex Roadmap 📌

Elenco dei task completati e delle evoluzioni future pianificate per lo sviluppo di Vindex.

---

## 📑 Fase 1: Documentazione e Architettura di Base (Completata)
- [x] Redazione `README.md`, `INSTALL.md` e `LICENSE` (GPL-3.0).
- [x] Documentazione tecnica in `docs/architecture.md`, `docs/dbus_api.md` e `docs/engines.md` (aggiornata a `v0.2.0`).

---

## 🗄️ Fase 2: Core Models, Configurazione, Logging e SQLite (Completata)
- [x] Modelli dati (`Profile`, `Snapshot`, `BackupProgress`, `EngineType`, `TarCompression`).
- [x] Modulo `config.py` con directory XDG ed esclusioni predefinite estese (dotfiles, link hard/soft, `target`, `node_modules`, `tmp`, `old`, `doc_privati`, `lcov`, archivi compressi, `audit*`, `poc`).
- [x] Logger strutturato centralizzato `logger.py` (`YYYY-MM-DD HH:MM:SS LEVEL [Contesto] messaggio`).
- [x] Database SQLite `db.py` in modalità WAL con auto-sincronizzazione da disco per snapshot `rsync`, `borg` e `tar`.

---

## ⚙️ Fase 3: Motori di Backup Multi-Engine (Completata)
- [x] `core/engines/base.py`: interfaccia astratta `AbstractBackupEngine`.
- [x] `core/engines/rsync_engine.py`: snapshot incrementali ad hard-link (`--link-dest`).
- [x] `core/engines/borg_engine.py`: deduplicazione a blocchi Content-Defined Chunking.
- [x] `core/engines/tar_engine.py` + `core/tar_tree.py`: archivi compressi selettivi (`.tar.gz`, `.tar.bz2`, `.tar.xz`, `.tar.zst`) con selezione ricorsiva ad albero e generazione report `<snapshot_id>.log`.

---

## 📡 Fase 4: Daemon & D-Bus Service Layer (Completata)
- [x] Servizio D-Bus `org.vindex.BackupService` su Session Bus con supporto a tutti e tre i motori (`rsync`, `borg`, `tar`).
- [x] Worker thread asincrono, segnali di progresso in tempo reale e unit `systemd --user`.

---

## 💻 Fase 5: Interfaccia a Riga di Comando - CLI (Completata)
- [x] Comandi `status`, `backup start/cancel`, `snapshots list`, `profiles list/delete`, `logs`, `restore`, `daemon run` e `--version`.

---

## 🎨 Fase 6: Frontend Grafico GTK4 + Libadwaita (Completata)
- [x] Gestione profili con import/export JSON.
- [x] Selettore motore (`rsync`, `BorgBackup`, `Tar Compresso`) + selettore formato compressione Tar.
- [x] Vista ad albero lazy virtualizzata (`Gtk.TreeListModel` + `Gtk.ListView`) con switch `On/Off` (`Sì`/`No`), propagazione padre/figli ed evidenziazione esclusioni predefinite.
- [x] Console Live Log strutturata e finestra integrata di lettura dei file `.log` generati.

---

## 🧪 Fase 7: Testing & Validazione (Completata)
- [x] Suite automatica `unittest` (21 test su modelli, DB, `RsyncEngine`, `TarTreeSelection`, `TarEngine` multi-formato, `I18nManager`, demone D-Bus, server Web REST/WebSocket e autenticazione Argon2id).

---

## 🚀 Fase 8: Porting Web Angular + `@nf/tessera` (Completata) ed Evoluzioni Future
- [x] Supporto localizzazione multilingua (`it`, `en`) condivisa (`src/i18n/`) con cambio lingua a caldo sia in GTK4 sia nella Web GUI Angular.
- [x] Progettazione architetturale completa della Web GUI in **Angular + `@nf/tessera`** con server HTTP REST + WebSocket integrato nel demone (`docs/web_gui_angular_tessera.md`).
- [x] **Fase W1:** Estrazione `BackupCoordinator` (`src/daemon/coordinator.py`) e implementazione server HTTP REST + WebSocket (`aiohttp`, `src/daemon/web_server.py`) nel processo `vindex-daemon` (`http://127.0.0.1:8765`).
- [x] **Fase W2:** Bootstrap workspace `web/` in Angular 21 + `@nf/tessera`, servizi Signals (`VindexApiService`, `VindexWsService`, `VindexI18nService`) e layout `<tsr-adw-shell>` con 4 temi runtime.
- [x] **Fase W3:** Implementazione scheda Web *Backup & Sorgenti*, selettore cartelle server-side `<vindex-folder-picker-dialog>` e componente albero selettivo lazy `<vindex-tar-tree>`.
- [x] **Fase W4:** Implementazione scheda Web *Ripristino Snapshot*, visualizzatore report `.log` (`<vindex-log-viewer-dialog>`), autenticazione Argon2id (`src/daemon/web_auth.py` + `<tsr-auth-layout>`) per accesso LAN e distribuzione statica da `vindex-daemon`.
- [ ] Pianificazione automatica ricorrente tramite timer `systemd --user` (`vindex-backup@.timer`).
- [ ] Politiche di retention e pulizia automatica (pruning) degli snapshot più vecchi per profilo.
- [ ] **Strategie di Backup Automatico Multi-Intervallo (GFS — Giornaliero / Settimanale / Mensile) e Cloud di Default:**
  - Progettare e implementare strategie di backup automatico con rotazione multi-livello: **giornaliero** (ogni giorno), **settimanale** (1 volta a settimana per la settimana) e **mensile** (1 volta al mese per le 4 settimane).
  - Studiare la letteratura tecnica sulle strategie di rotazione e retention (es. *Grandfather-Father-Son / GFS*, *Tower of Hanoi*, politiche `borg prune --keep-daily/weekly/monthly`) per definire la migliore architettura del demone e degli intervalli temporali.
  - Condizionare l'esecuzione e la retention allo **spazio disco/cloud disponibile** (controllo preventivo quota/spazio libero e pruning automatico intelligente prima/dopo il backup).
  - Configurare come destinazioni predefinite di questi backup automatici il salvataggio su **Google Drive** e/o **Dropbox** (es. tramite integrazione `rclone` / provider cloud nativi con gestione credenziali sicura).
