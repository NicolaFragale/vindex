# DONE - Vindex Changelog & Attività Completate ✅

Registro delle attività completate nello sviluppo del progetto Vindex.

---

## [2026-11-04] - Rilascio v0.1.0 (Core, Motori, Daemon, CLI e GUI GTK4)

### 1. Documentazione e Fondamenta
- [x] Scelto e documentato il nome **Vindex** (*Garante, protettore, colui che riscatta e rimette in sesto ciò che è stato danneggiato*).
- [x] Redatto `README.md` completo di etimologia, panoramica, architettura, dual-engine e quick start.
- [x] Redatto `INSTALL.md` con prerequisiti distro Linux (Fedora, Debian/Ubuntu, Arch) e configurazione `systemd --user`.
- [x] Aggiunta licenza GNU General Public License v3.0 in `LICENSE`.
- [x] Creato `docs/architecture.md` con il diagramma architetturale completo e flusso dati.
- [x] Creato `docs/dbus_api.md` con la specifica dettagliata dell'interfaccia D-Bus `org.vindex.BackupService` (metodi, segnali, tipi).
- [x] Creato `docs/engines.md` con analisi approfondita del funzionamento di `rsync` (--link-dest) e `BorgBackup` (FastCDC).

### 2. Modelli e Database SQLite
- [x] Implementati modelli dati (`Profile`, `Snapshot`, `BackupProgress`, `EngineType`, `SnapshotStatus`, `BackupState`) in `vindex/core/models.py`.
- [x] Implementato rilevamento directory utente XDG e default exclude patterns in `vindex/core/config.py`.
- [x] Implementato storage database SQLite (`~/.local/share/vindex/history.db`) in `vindex/core/db.py` con supporto WAL, migrazioni automatiche e gestione profili/snapshot.

### 3. Motori di Backup (Dual-Engine)
- [x] Interfaccia astratta unificata `AbstractBackupEngine` in `vindex/core/engines/base.py`.
- [x] Motore `RsyncEngine` (`vindex/core/engines/rsync_engine.py`):
  - Snapshot incrementali atomici (`.incomplete-snap-*` -> `snap-*`).
  - Utilizzo di `--link-dest` per deduplicazione trasparente a livello di inode filesystem (spazio aggiuntivo zero per file invariati).
  - Gestione corretta dei file cancellati nella sorgente (non presenti nel nuovo snapshot, ma preservati negli snapshot precedenti).
  - Inclusione nativa di file nascosti (dotfiles).
  - Parser real-time dello stream `--info=progress2`.
  - Ripristino integrale o selettivo (`restore()`).
- [x] Motore `BorgEngine` (`vindex/core/engines/borg_engine.py`):
  - Inizializzazione automatica del repository deduplicato.
  - Esecuzione `borg create` con parsing in tempo reale dei log JSON di progresso.
  - Estrazione e ripristino con `borg extract`.

### 4. Demone di Sistema & IPC D-Bus
- [x] Servizio D-Bus `org.vindex.BackupService` su Session Bus utente (`vindex/daemon/service.py`) con `dasbus`.
- [x] Metodi D-Bus: `StartBackup`, `CancelBackup`, `GetStatus`, `ListProfiles`, `SaveProfile`, `ListSnapshots`, `RestoreSnapshot`.
- [x] Segnali D-Bus in tempo reale: `ProgressUpdated`, `StatusChanged`, `BackupCompleted`.
- [x] Esecuzione asincrona del backup su worker thread (non bloccante per UI e bus).
- [x] Unit file systemd per utente (`vindex/daemon/vindex.service`).

### 5. Interfaccia a Riga di Comando (CLI)
- [x] Tool CLI `vindex` in `vindex/cli/main.py`:
  - `vindex status`: interrogazione D-Bus e fallback locale DB.
  - `vindex backup start [-p PROFILE] [-w]`: avvio con monitoraggio a barra animata in console.
  - `vindex backup cancel`: richiesta annullamento pulito.
  - `vindex snapshots list`: tabella formattata degli snapshot storici.
  - `vindex profiles list`: visualizzazione dei profili registrati.
  - `vindex restore -s SNAPSHOT -t TARGET [-f FILES]`: ripristino da terminale.
  - `vindex daemon run`: esecuzione demone in primo piano per debug.

### 6. Interfaccia Grafica GTK4 + Libadwaita
- [x] GUI moderna GNOME/Libadwaita in `vindex/gui/app.py`:
  - `Adw.ApplicationWindow` con `Adw.ToolbarView` e `Adw.ViewSwitcher`.
  - Scheda Backup:
    - Selettore del motore (rsync vs BorgBackup) tramite `Adw.ComboRow`.
    - Switch per cartelle standard XDG (Documenti, Immagini, Video, etc.).
    - Switch per inclusione file nascosti (dotfiles).
    - Lista dinamica cartelle personalizzate con selettore `Gtk.FileDialog` e rimozione rapida.
    - Selettore cartella/disco di destinazione.
    - Sezione avanzamento in tempo reale con barra `Gtk.ProgressBar`, file corrente, velocità ed ETA.
    - Pulsante Annulla operativo durante il backup.
  - Scheda Ripristino:
    - Esploratore snapshot storici con motore, timestamp, numero file e stato.
    - Azione di ripristino interattiva con selezione cartella di destinazione.

### 7. Test Suite
- [x] Suite completa in `tests/` con `unittest`:
  - `test_models.py`: serializzazione e deserializzazione.
  - `test_db.py`: inizializzazione tabelle, profili e snapshot.
  - `test_rsync_engine.py`: test su filesystem temporaneo con verifica di inclusione dotfiles, creazione hard-link per file invariati (`st_ino` identico) e permanenza dei file cancellati nello snapshot precedente.
  - `test_daemon_service.py`: ciclo di vita del servizio D-Bus e worker thread.
- [x] Tutti i 7 test eseguiti e superati con successo (`OK`).



