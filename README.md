# Vindex 🛡️ — v0.2.0

> **Vindex** (*dal latino*): *Garante, protettore, colui che riscatta e rimette in sesto ciò che è stato danneggiato.*

Vindex è una soluzione moderna, modulare ed efficiente per il backup e il ripristino dei dati su sistemi Linux. Progettato specificamente per integrarsi nell'ambiente desktop Linux contemporaneo (GNOME / GTK4 / Libadwaita), adotta un'architettura disaccoppiata basata su **Demone di sistema utente (`systemd --user`)**, comunicazione **D-Bus su Session Bus**, e un'interfaccia a doppio binario: **CLI snella** da terminale e **GUI moderna GTK4 + Libadwaita**.

Vindex supporta **tre motori di backup** selezionabili a seconda delle esigenze:
1. **Engine Rsync (Snapshot ad Hard-Link):** backup incrementale con directory navigabile in modo trasparente e immediato con qualsiasi file manager, senza tool proprietari.
2. **Engine BorgBackup (Deduplicazione CDC a blocchi variabili):** massima efficienza di archiviazione, compressione Zstandard e crittografia zero-knowledge integrata.
3. **Engine Tar Compresso (`.tar.gz`, `.tar.bz2`, `.tar.xz`, `.tar.zst`) ad Albero Selettivo:** selezione di una directory radice con esplorazione ad albero lazy, inclusione/esclusione ricorsiva di sottocartelle e file tramite switch `On/Off` (`Sì`/`No`) e generazione automatica del report `.log` finale.

---

## 🌟 Caratteristiche Principali

- **Triplo Motore di Backup Selezionabile:**
  - `rsync`: snapshot con creazione atomica e `--link-dest`, preserva gli inode invariati con consumo zero di spazio disco aggiuntivo.
  - `borg`: deduplicazione Content-Defined Chunking, crittografia autenticata e compressione avanzata.
  - `tar`: creazione atomica di archivi `.tar.gz` (Gzip), `.tar.bz2` (Bzip2), `.tar.xz` (XZ/LZMA2) e `.tar.zst` (Zstandard) con avanzamento in tempo reale e file `.log` dedicato accanto all'archivio.
- **Albero Selettivo Ricorsivo Lazy (Modalità Tar):**
  - Vista ad albero virtualizzata (`Gtk.TreeListModel` + `Gtk.ListView`) con caricamento lazy istantaneo anche su directory di grandi dimensioni.
  - Switch `On/Off` (`Sì`/`No`) su ogni cartella e file: la selezione/deselezione si propaga ricorsivamente ai figli; disattivando singoli sotto-rami il padre resta `ON` finché almeno un figlio è `ON` e passa automaticamente a `OFF` quando tutti i figli vengono spenti.
  - Pulsanti rapidi `Default`, `Tutti Sì`, `Tutti No` e visualizzatore integrato del report `.log` generato.
- **Esclusioni Predefinite Intelligenti (con Override per Ramo):**
  - Per impostazione predefinita risultano esclusi (`OFF` / `No`):
    - File e cartelle nascosti (dotfiles e dotdirs che iniziano con `.`, es. `.git`, `.config`, `.cache`, `.venv`).
    - Collegamenti simbolici (`soft-link`) e fisici (`hard-link` con `st_nlink > 1`).
    - Directory di build, dipendenze e cache (`target`, `node_modules`, `__pycache__`, `venv`, `.venv`, `build`, `dist`, `out`, `CMakeFiles`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.next`, `.nuxt`, `.gradle`, `.terraform`).
    - Cartelle temporanee e obsolete (`tmp`, `temp`, `old`, `bak`, `Trash`, `lost+found`) e file `*.tmp`, `*.temp`, `*.bak`, `*.old`, `*.swp`, `*~`, `*.pyc`.
    - Documenti privati (`doc_privati`, `docs_privati`, `private_docs`, `privati`, `private`, `*doc*privat*`).
    - Report di copertura `lcov` (`lcov`, `lcov-report`, `htmlcov`, `lcov*`, `*.lcov`).
    - File e cartelle di audit (`audit*`) e Proof-of-Concept (`poc`, `pocs`, `poc_*`, `poc-*`, `poc.*`).
    - Archivi già compressi (`*.zip`, `*.tar.*`, `*.tgz`, `*.tbz2`, `*.txz`, `*.tzst`, `*.gz`, `*.bz2`, `*.xz`, `*.zst`, `*.7z`, `*.rar`).
  - Nell'albero Tar gli elementi esclusi di default restano visibili con etichetta `· escluso di default` e possono sempre essere riattivati singolarmente dall'utente.
- **Gestione Profili e Import/Export JSON:**
  - Salvataggio su SQLite ed esportazione/importazione di profili completi in formato JSON modificabile.
- **Architettura Disaccoppiata Client-Server & Logging Strutturato:**
  - **Core Daemon** in background eseguito come servizio `systemd --user` su bus IPC **D-Bus** (`org.vindex.BackupService`).
  - Logging capillare e strutturato nel formato `YYYY-MM-DD HH:MM:SS LEVEL [Contesto] messaggio` su console, Live Log GUI, SQLite e report `.log`.
- **Tracciamento, Sincronizzazione Disco e Ripristino Flessibile:**
  - Database **SQLite** locale (`~/.local/share/vindex/history.db`) con auto-scoperta su disco degli snapshot `rsync`, repository `borg` e archivi `.tar.*` + `.log`.
  - Ripristino integrale o selettivo da GUI e CLI per tutti e tre i motori.

---

## 🏛️ Architettura ad Alto Livello

```
                 ┌──────────────────────────────────────────────────┐
                 │                Interfacce Utente                 │
                 ├────────────────────────┬─────────────────────────┤
                 │  GUI (GTK4/Libadwaita) │   CLI Terminale (vindex)│
                 └───────────┬────────────┴────────────┬────────────┘
                             │                         │
                             └────────────┬────────────┘
                                          │ IPC (D-Bus Session Bus)
                                          ▼
┌───────────────────────────────────────────────────────────────────────────────────┐
│                    VINDEX DAEMON (systemd --user service)                         │
│                                                                                   │
│  ┌───────────────────────┐ ┌──────────────────────────┐ ┌──────────────────────┐  │
│  │    D-Bus Service      │ │   SQLite History & DB    │ │  Profile & TarTree   │  │
│  │ (Metodi, Segnali, IPC)│ │ (~/.local/share/vindex)  │ │ (Regole & Esclusioni)│  │
│  └───────────┬───────────┘ └────────────┬─────────────┘ └──────────┬───────────┘  │
│              └────────────────────┬─────┴──────────────────────────┘              │
│                                   ▼                                               │
│                         ┌───────────────────┐                                     │
│                         │ Engine Controller │                                     │
│                         └─────────┬─────────┘                                     │
│                                   │                                               │
│         ┌─────────────────────────┼─────────────────────────┐                     │
│         ▼                         ▼                         ▼                     │
│ ┌───────────────┐         ┌───────────────┐         ┌───────────────┐             │
│ │  RsyncEngine  │         │  BorgEngine   │         │   TarEngine   │             │
│ │  --link-dest  │         │ CDC & JSON    │         │ gz/bz2/xz/zst │             │
│ │  snapshots    │         │ deduplication │         │ + report .log │             │
│ └───────────────┘         └───────────────┘         └───────────────┘             │
└───────────────────────────────────────────────────────────────────────────────────┘
```

---

## 📂 Struttura del Repository

- [`docs/`](docs): Documentazione tecnica, architettura e specifiche delle API D-Bus.
  - [`docs/architecture.md`](docs/architecture.md): Dettagli sull'architettura interna, ciclo di vita, logging strutturato e gestione processi.
  - [`docs/dbus_api.md`](docs/dbus_api.md): Specifica completa dell'interfaccia D-Bus `org.vindex.BackupService`.
  - [`docs/engines.md`](docs/engines.md): Approfondimento su `RsyncEngine`, `BorgEngine`, `TarEngine`, albero selettivo ed esclusioni predefinite.
  - [`docs/web_gui_angular_tessera.md`](docs/web_gui_angular_tessera.md): Progettazione architetturale del porting Web in **Angular + `@nf/tessera`** con server HTTP/WebSocket integrato nel demone.
- [`src/`](src): Codice sorgente Python del progetto.
  - `core/`: Modelli (`models.py`), configurazione ed esclusioni (`config.py`), albero selettivo Tar (`tar_tree.py`), logger strutturato (`logger.py`), database SQLite (`db.py`) e motori (`engines/`).
  - `i18n/`: Cataloghi di localizzazione JSON condivisi (`it.json`, `en.json`) tra GUI GTK4 e futura Web UI Angular.
  - `daemon/`: Servizio D-Bus (`service.py`) e unit systemd (`vindex.service`).
  - `cli/`: Interfaccia a riga di comando (`main.py`).
  - `gui/`: Interfaccia grafica GTK4 + Libadwaita (`app.py`).
- [`tests/`](tests): Suite completa di 16 test unitari e di integrazione (`unittest`).
- [`INSTALL.md`](INSTALL.md): Guida all'installazione, dipendenze e configurazione del servizio `systemd --user`.
- [`TODO.md`](TODO.md): Roadmap e fasi completate/pianificate.
- [`DONE.md`](DONE.md): Changelog dettagliato delle versioni rilasciate (`v0.1.0`, `v0.2.0`).
- [`LICENSE`](LICENSE): Licenza di distribuzione (GPL-3.0-or-later).

---

## ⚡ Primi Passi Rapidi

Consulta [`INSTALL.md`](INSTALL.md) per istruzioni dettagliate su come installare i pacchetti di sistema, configurare l'ambiente e registrare il demone `systemd --user`.
