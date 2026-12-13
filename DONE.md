# DONE - Vindex Changelog & Attività Completate ✅

Registro storico delle versioni e delle funzionalità completate nello sviluppo di Vindex.

---

## [2026-12-10] - Rilascio v0.3.0 (Web GUI Angular 21 + `@nf/tessera`, Server HTTP/WebSocket Unificato e Auth Argon2id)

### 1. Backend Unificato: `BackupCoordinator`, HTTP REST + WebSocket (`aiohttp`) e Argon2id
- [x] Estratto `BackupCoordinator` (`src/daemon/coordinator.py`) come facade thread-safe condivisa tra D-Bus (`BackupService`) e Web (`EmbeddedWebServer`), con sincronizzazione eventi in tempo reale tra CLI, GTK4 e Browser.
- [x] Implementato `EmbeddedWebServer` (`src/daemon/web_server.py`) nel processo `vindex-daemon` su **`http://127.0.0.1:8765/`** (REST `/api/v1/*`, WebSocket `ws://127.0.0.1:8765/ws/v1/events` e serving statico SPA `web/dist/vindex-web/browser`).
- [x] Implementato modulo di sicurezza `src/daemon/web_auth.py` con hashing **Argon2id**, sessioni `HttpOnly; SameSite=Strict` + token `Bearer`, protezione Origin/CSRF e comandi CLI `vindex web info` e `vindex web set-password`.

### 2. Web Application in Angular 21 + `@nf/tessera` (`web/`)
- [x] Creato workspace standalone Signals/Zoneless `web/` collegato a `@nf/tessera` (`<tsr-adw-shell>`, `<tsr-daemon-bar>`, `<tsr-view-switcher>`, `<tsr-preferences-page>`, `<tsr-preferences-group>`, `<tsr-job-runner>`, `<tsr-log-console>`, `<tsr-auth-layout>`).
- [x] Implementati `VindexApiService`, `VindexWsService` (con auto-reconnect esponenziale) e `VindexI18nService` + `VindexTranslatePipe` sui cataloghi JSON condivisi `src/i18n/it.json` ed `en.json`, oltre al selettore per i 4 temi runtime (`light`, `corporate`, `dark`, `ocean-night`).
- [x] Implementata pagina *Backup & Sorgenti* (`BackupPageComponent`), esploratore directory server-side (`FolderPickerDialogComponent`) e albero selettivo lazy Tar (`TarTreeComponent`).
- [x] Implementata pagina *Ripristino Snapshot* (`RestorePageComponent`) con ricerca/ordinamento, ripristino guidato e visualizzatore modale dei report `<snapshot_id>.log` (`LogViewerDialogComponent`).
- [x] Aggiornati `install.sh`, `README.md`, `INSTALL.md` e suite test (`tests/test_web_server.py`, 21/21 test superati).

---

## [2026-12-09] - Rilascio v0.2.0 (Motore Tar Selettivo ad Albero, Esclusioni Avanzate e Report Log)

### 1. Nuovo Motore `TarEngine` e Formati di Compressione
- [x] Aggiunti `EngineType.TAR` e `TarCompression` (`gz`, `bz2`, `xz`, `zst`) in `src/core/models.py`.
- [x] Implementato `TarEngine` (`src/core/engines/tar_engine.py`) con creazione atomica di archivi `.tar.gz`, `.tar.bz2`, `.tar.xz` e `.tar.zst` tramite manifesto `NUL`-delimited (`--no-recursion --null --verbatim-files-from`).
- [x] Calcolo in tempo reale di percentuale, velocità (`MB/s`), `ETA` e file corrente durante la compressione Tar.
- [x] Generazione automatica del report finale `<snapshot_id>.log` accanto all'archivio `.tar.*` con riepilogo metriche, rapporto di compressione, registro eventi strutturato ed elenco completo dei rami/file esclusi (`[OFF]`) e inclusi (`[ON]`).
- [x] Supporto completo al ripristino (`restore`) di archivi Tar da GUI, CLI e servizio D-Bus, oltre all'auto-scoperta su disco in `Database.sync_snapshots_from_disk()`.

### 2. Modello e Interfaccia ad Albero Selettivo Ricorsivo (GTK4 + Libadwaita)
- [x] Implementato `TarTreeSelection` (`src/core/tar_tree.py`) con caricamento lazy a singolo livello (`os.scandir`) per prestazioni istantanee anche su directory molto grandi.
- [x] Logica gerarchica bidirezionale degli switch `On/Off` (`Sì`/`No`):
  - Propagazione ricorsiva padre → figli.
  - Propagazione figli → padre: il padre rimane `ON` finché almeno un figlio/discendente è `ON` e passa automaticamente a `OFF` quando tutti i figli vengono spenti.
  - Persistenza completa della selezione ad albero in SQLite e nei file profilo `.json` esportati/importati.
- [x] Aggiornata `VindexWindow` (`src/gui/app.py`) con:
  - Voce **Tar Compresso** nel selettore motore + secondo dropdown *Metodo di Compressione Tar*.
  - Sostituzione dinamica delle cartelle standard/personalizzate con la vista virtualizzata `Gtk.TreeListModel` + `Gtk.ListView` munita di switch `On/Off` (`Sì`/`No`) e pulsanti rapidi `Default`, `Tutti Sì`, `Tutti No`.
  - Finestra modale integrata per consultare direttamente il report `.log` generato (*Apri Ultimo Log Tar...* e pulsante *Log* nella scheda *Ripristino Snapshot*).

### 3. Esclusioni Predefinite Estese (v3)
- [x] Impostato `include_hidden = False` di default: file e cartelle nascosti (`.`) esclusi per impostazione predefinita.
- [x] Rilevamento ed esclusione automatica di default dei collegamenti simbolici (`soft-link`) e fisici (`hard-link` con `st_nlink > 1`).
- [x] Aggiunte alle esclusioni predefinite (`src/core/config.py`):
  - `target`, `node_modules`, `tmp`, `temp`, `old`, `bak`, `venv`, `.venv`, `__pycache__`, `build`, `dist`, `out`, `CMakeFiles` e cache di sviluppo;
  - documenti privati (`doc_privati`, `docs_privati`, `private_docs`, `privati`, `private`, `*doc*privat*`);
  - copertura `lcov` (`lcov`, `lcov-report`, `htmlcov`, `lcov*`, `*.lcov`);
  - archivi già compressi (`*.zip`, `*.tar.*`, `*.tgz`, `*.gz`, `*.bz2`, `*.xz`, `*.zst`, `*.7z`, `*.rar`);
  - file e cartelle `audit*` e Proof-of-Concept (`poc`, `pocs`, `poc_*`, `poc-*`, `poc.*`).
- [x] Visibilità trasparente nell'albero Tar con etichetta `· escluso di default` e possibilità di riattivazione manuale per singolo elemento.

### 4. Standard di Logging Capillare, Docstring e Test
- [x] Introdotto `src/core/logger.py` con formato strutturato `YYYY-MM-DD HH:MM:SS LEVEL [Contesto] messaggio`.
- [x] Implementato sottosistema di localizzazione `src/i18n/` (`I18nManager` + cataloghi JSON condivisi `it.json`, `en.json`) con selettore di lingua dinamico a caldo nella `Adw.HeaderBar` della GUI GTK4.
- [x] Redatta progettazione architetturale esecutiva per la Web GUI in **Angular + `@nf/tessera`** con server HTTP/WebSocket integrato nel demone (`docs/web_gui_angular_tessera.md`).
- [x] Documentazione esaustiva in italiano (docstring di moduli, classi, metodi e funzioni + manualistica Markdown aggiornata alla `v0.2.0`).
- [x] Aggiunti `tests/test_tar_tree.py`, `tests/test_tar_engine.py` e `tests/test_i18n.py` (18/18 test automatici superati).

---

## [2026-11-04] - Rilascio v0.1.0 (Core, Motori Rsync/Borg, Daemon, CLI e GUI GTK4)

### 1. Documentazione e Fondamenta
- [x] Scelto e documentato il nome **Vindex** (*Garante, protettore, colui che riscatta e rimette in sesto ciò che è stato danneggiato*).
- [x] Redatti `README.md`, `INSTALL.md`, `LICENSE` (GPL-3.0) e specifiche in `docs/`.

### 2. Modelli e Database SQLite
- [x] Implementati modelli dati (`Profile`, `Snapshot`, `BackupProgress`, `EngineType`, `SnapshotStatus`, `BackupState`).
- [x] Implementato storage database SQLite (`~/.local/share/vindex/history.db`) con modalità WAL.

### 3. Motori di Backup (`RsyncEngine` e `BorgEngine`)
- [x] Interfaccia astratta unificata `AbstractBackupEngine`.
- [x] `RsyncEngine` con snapshot incrementali atomici (`--link-dest`) e parser `--info=progress2`.
- [x] `BorgEngine` con repository deduplicato CDC e stream di avanzamento JSON.

### 4. Demone D-Bus, CLI e GUI GTK4 + Libadwaita
- [x] Servizio D-Bus `org.vindex.BackupService` su Session Bus utente e unit `vindex.service`.
- [x] Interfaccia CLI `vindex` e interfaccia grafica `vindex-gui` in GTK4 / Libadwaita.
