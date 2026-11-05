# TODO - Vindex Roadmap 📌

Elenco dei task pianificati per lo sviluppo di Vindex, organizzati per componente e fase di avanzamento.

---

## 📑 Fase 1: Documentazione e Architettura di Base
- [x] Redazione `README.md` con introduzione, etimologia di Vindex e architettura.
- [x] Redazione `INSTALL.md` con prerequisiti, pacchetti distro e guida a systemd.
- [x] Aggiunta file `LICENSE` (GPL-3.0).
- [x] Creazione `docs/architecture.md` (dettaglio architettura, flusso dati e processi).
- [x] Creazione `docs/dbus_api.md` (specifica interfaccia, tipi, metodi e segnali).
- [x] Creazione `docs/engines.md` (dettagli tecnici sui motori Rsync e Borg).

---

## 🗄️ Fase 2: Core Models, Configurazione e Database SQLite
- [x] Modelli dati (`Profile`, `Snapshot`, `BackupStatus`, `EngineType`).
- [x] Modulo `config.py`:
  - Rilevamento automatico cartelle XDG (`~/Documents`, `~/Pictures`, etc.).
  - Default include paths e default exclude patterns (`~/.cache`, `.tmp`, trash, etc.).
- [x] Modulo database SQLite `db.py`:
  - Creazione tabelle (`profiles`, `snapshots`, `logs`).
  - Salvataggio e aggiornamento profili.
  - Registrazione snapshot con timestamp, metriche (file, byte, durata) e stato (`SUCCESS`, `FAILED`, `CANCELLED`).
  - Query storico e recupero ultimo snapshot.

---

## ⚙️ Fase 3: Motori di Backup (Dual-Engine)
- [x] `core/engines/base.py`:
  - Interfaccia astratta `AbstractBackupEngine`.
  - Callback per aggiornamento progresso (`progress_callback`).
- [x] `core/engines/rsync_engine.py`:
  - Strategia snapshot ad hard-link (`--link-dest`).
  - Gestione rotazione e timestamp (`snap-YYYYMMDD-HHMMSS`).
  - Parser real-time dello stream `--info=progress2` (percentuale, velocità, file).
  - Implementazione procedura di restore (`rsync` selettivo o integrale).
- [x] `core/engines/borg_engine.py`:
  - Inizializzazione automatica repository se non presente (`borg init`).
  - Esecuzione backup con flag `--json --progress`.
  - Parser real-time dei messaggi JSON generati da Borg.
  - Implementazione procedura di ripristino (`borg extract`).

---

## 📡 Fase 4: Daemon & D-Bus Service Layer
- [x] Implementazione servizio D-Bus con `dasbus`:
  - Interfaccia `org.vindex.BackupService` su session bus.
  - Metodi:
    - `StartBackup(profile_id)`
    - `CancelBackup()`
    - `GetStatus()`
    - `ListProfiles()`
    - `SaveProfile(profile_json)`
    - `ListSnapshots(profile_id)`
    - `RestoreSnapshot(snapshot_id, target_dir, file_list)`
  - Segnali D-Bus:
    - `ProgressUpdated(progress_pct, current_file, speed, eta)`
    - `StatusChanged(state, message)`
- [x] Gestione thread di backup asincrono non bloccante.
- [x] File di unit `systemd --user` (`vindex.service`).

---

## 💻 Fase 5: Interfaccia a Riga di Comando (CLI)
- [x] Parser comandi da terminale:
  - `vindex status`
  - `vindex backup start [--profile ID]`
  - `vindex backup cancel`
  - `vindex snapshots list [--profile ID]`
  - `vindex restore --snapshot ID --target /path [--files ...]`
  - `vindex profiles list / add`
  - `vindex daemon run`

---

## 🎨 Fase 6: Frontend Grafico (GTK4 + Libadwaita)
- [x] Finestra principale `Adw.ApplicationWindow` con `Adw.ToolbarView` e `Adw.ViewSwitcher`.
- [x] **Vista Dashboard / Backup:**
  - Selettore motore (Rsync vs BorgBackup) con descrizione e badge.
  - Toggle cartelle XDG di default (Documenti, Download, Foto, etc.).
  - Toggle file nascosti / dotfiles.
  - Lista cartelle personalizzate con pulsante aggiungi (`Gtk.FileDialog`) e rimuovi.
  - Selettore cartella o disco di destinazione.
  - Sezione avanzamento in tempo reale con `Gtk.ProgressBar`, etichetta file e pulsante "Annulla".
- [x] **Vista Ripristino (Restore):**
  - Elenco cronologico degli snapshot con timestamp, motore utilizzato e dimensione.
  - Esploratore contenuti dello snapshot.
  - Selettore cartella destinazione di ripristino e pulsante "Ripristina".

---

## 🧪 Fase 7: Testing & Validazione
- [x] Test unitari schema e query database SQLite.
- [x] Test motore `RsyncEngine` (creazione snapshot, hard-link invariati, restore parziale).
- [x] Test motore `BorgEngine` (mocking / interfaccia).
- [x] Test integrazione chiamate D-Bus tra client e server.
- [x] Test CLI e interazione terminale.





