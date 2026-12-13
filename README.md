# Vindex 🛡️ — v0.3.0

> **Vindex** (*dal latino*): *Garante, protettore, colui che riscatta e rimette in sesto ciò che è stato danneggiato.*

Vindex è una soluzione moderna, modulare ed efficiente per il backup e il ripristino dei dati su sistemi Linux. Adotta un'architettura disaccoppiata basata su un **unico Demone di sistema utente (`systemd --user`)** che espone contemporaneamente:
- **D-Bus su Session Bus** (`org.vindex.BackupService`) per la **CLI da terminale (`vindex`)** e la **GUI desktop nativa GTK4 + Libadwaita (`vindex-gui`)**;
- **Server HTTP REST + WebSocket + SPA statica (`aiohttp`)** per la **Web GUI in Angular 21 + `@nf/tessera`** accessibile da qualsiasi browser su **`http://127.0.0.1:8765/`** (e opzionalmente in rete locale LAN con autenticazione **Argon2id**).

Vindex supporta **tre motori di backup** selezionabili a seconda delle esigenze:
1. **Engine Rsync (Snapshot ad Hard-Link):** backup incrementale con directory navigabile in modo trasparente e immediato con qualsiasi file manager, senza tool proprietari.
2. **Engine BorgBackup (Deduplicazione CDC a blocchi variabili):** massima efficienza di archiviazione, compressione Zstandard e crittografia zero-knowledge integrata.
3. **Engine Tar Compresso (`.tar.gz`, `.tar.bz2`, `.tar.xz`, `.tar.zst`) ad Albero Selettivo:** selezione di una directory radice con esplorazione ad albero lazy, inclusione/esclusione ricorsiva di sottocartelle e file tramite switch `On/Off` (`Sì`/`No`) e generazione automatica del report `.log` finale.

---

## 🌟 Caratteristiche Principali

- **Triplo Canale Utente Sincronizzato in Tempo Reale:**
  - **GUI Desktop GTK4 + Libadwaita** (`vindex-gui`), **Web GUI Browser Angular + `@nf/tessera`** (`http://127.0.0.1:8765/`) e **CLI (`vindex`)** condividono lo stesso `BackupCoordinator` nel demone: avviando un backup da CLI o da GTK4, l'avanzamento e i log compaiono in diretta anche sul browser via WebSocket (e viceversa).
  - **4 Temi Runtime `@nf/tessera` nella Web GUI** (`light`, `corporate`, `dark`, `ocean-night`) e **Localizzazione Condivisa (`it`, `en`)** tramite gli stessi cataloghi JSON (`src/i18n/`).
- **Triplo Motore di Backup Selezionabile:**
  - `rsync`: snapshot con creazione atomica e `--link-dest`, preserva gli inode invariati con consumo zero di spazio disco aggiuntivo.
  - `borg`: deduplicazione Content-Defined Chunking, crittografia autenticata e compressione avanzata.
  - `tar`: creazione atomica di archivi `.tar.gz` (Gzip), `.tar.bz2` (Bzip2), `.tar.xz` (XZ/LZMA2) e `.tar.zst` (Zstandard) con avanzamento in tempo reale e file `.log` dedicato accanto all'archivio.
- **Albero Selettivo Ricorsivo Lazy (Modalità Tar — sia in GTK4 sia nella Web GUI):**
  - Caricamento lazy istantaneo anche su directory di grandi dimensioni.
  - Switch `On/Off` (`Sì`/`No`) su ogni cartella e file: la selezione/deselezione si propaga ricorsivamente ai figli; disattivando singoli sotto-rami il padre resta `ON` finché almeno un figlio è `ON` e passa automaticamente a `OFF` quando tutti i figli vengono spenti.
  - Pulsanti rapidi `Default`, `Tutti Sì`, `Tutti No` e visualizzatore integrato del report `.log` generato.
- **Esclusioni Predefinite Intelligenti (con Override per Ramo):**
  - Per impostazione predefinita risultano esclusi (`OFF` / `No`), ma sempre visibili con etichetta `· escluso di default` e riattivabili singolarmente:
    - File e cartelle nascosti (dotfiles e dotdirs che iniziano con `.`, es. `.git`, `.config`, `.cache`, `.venv`).
    - Collegamenti simbolici (`soft-link`) e fisici (`hard-link` con `st_nlink > 1`).
    - Directory di build, dipendenze e cache (`target`, `node_modules`, `__pycache__`, `venv`, `.venv`, `build`, `dist`, `out`, `CMakeFiles`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.next`, `.nuxt`, `.gradle`, `.terraform`).
    - Cartelle temporanee e obsolete (`tmp`, `temp`, `old`, `bak`, `Trash`, `lost+found`) e file `*.tmp`, `*.temp`, `*.bak`, `*.old`, `*.swp`, `*~`, `*.pyc`.
    - Documenti privati (`doc_privati`, `docs_privati`, `private_docs`, `privati`, `private`, `*doc*privat*`), copertura `lcov`, file `audit*`, `poc` e archivi già compressi (`*.zip`, `*.tar.*`, `*.gz`, `*.bz2`, `*.xz`, `*.zst`, `*.7z`, `*.rar`).
- **Sicurezza Rete & Autenticazione Argon2id per Accesso LAN:**
  - Binding predefinito solo locale (`127.0.0.1:8765`) con protezione Origin/CSRF.
  - Quando esposto in rete locale (`0.0.0.0:8765` o IP LAN), obbligo automatico di login protetto da hashing **Argon2id** (`~/.config/vindex/daemon.json`, permessi `0600`) con cookie `HttpOnly; SameSite=Strict` e token Bearer.
- **Logging Capillare Strutturato & Persistenza SQLite WAL:**
  - Formato unificato `YYYY-MM-DD HH:MM:SS LEVEL [Contesto] messaggio` su backend Python, frontend TypeScript (`tsrUiLog`), SQLite (`~/.local/share/vindex/history.db`) e report `<snapshot_id>.log`.

---

## 🌐 Tabella Riepilogativa URI e Porte (Web GUI, API, WebSocket e Dev)

| Servizio / Canale | Protocollo | Host Default | Porta | URI Completo | Note |
| :--- | :--- | :--- | :---: | :--- | :--- |
| **Web GUI (Produzione)** | HTTP | `127.0.0.1` | **`8765`** | **`http://127.0.0.1:8765/`** | SPA Angular + `@nf/tessera` servita direttamente da `vindex-daemon` |
| **REST API JSON** | HTTP | `127.0.0.1` | **`8765`** | **`http://127.0.0.1:8765/api/v1/*`** | Es. `/api/v1/status`, `/api/v1/profiles`, `/api/v1/snapshots` |
| **Eventi Live Push** | WebSocket | `127.0.0.1` | **`8765`** | **`ws://127.0.0.1:8765/ws/v1/events`** | Streaming in tempo reale di avanzamento, stati e Live Log |
| **Web GUI in Rete LAN** *(opz.)* | HTTP / WS | `0.0.0.0` / `<IP_LAN>` | **`8765`** | **`http://<IP_LAN>:8765/`** | Richiede login protetto **Argon2id** (`vindex web set-password`) |
| **Angular Dev Server** *(solo sviluppo)* | HTTP | `127.0.0.1` | **`4200`** | **`http://127.0.0.1:4200/`** | `cd web && npm start` (proxy automatico `/api` e `/ws` verso `:8765`) |
| **Servizio D-Bus Desktop/CLI** | D-Bus IPC | Session Bus | — | `org.vindex.BackupService` (`/org/vindex/BackupService`) | Usato da `vindex-gui` (GTK4) e `vindex` (CLI) |

Per consultare in qualsiasi momento gli URI e le porte configurati sul sistema:
```bash
vindex web info
```

---

## 🏛️ Architettura ad Alto Livello

```
      ┌─────────────────────────────────────────────────────────────────────────┐
      │                    Interfacce Utente (Triplo Canale)                    │
      ├───────────────────────┬───────────────────────┬─────────────────────────┤
      │ GUI (GTK4/Libadwaita) │   CLI Terminale       │ Web GUI Browser         │
      │      vindex-gui       │       vindex          │ Angular + @nf/tessera   │
      └───────────┬───────────┴───────────┬───────────┴────────────┬────────────┘
                  │                       │                        │
                  └───────────┬───────────┘                        │ HTTP REST (/api/v1/*)
                              │ D-Bus (Session Bus)                │ + WebSocket (/ws/v1/events)
                              ▼                                    ▼
┌───────────────────────────────────────────────────────────────────────────────────┐
│                  VINDEX DAEMON UNIFICATO (systemd --user service)                 │
│                                                                                   │
│  ┌──────────────────────────────┐         ┌────────────────────────────────────┐  │
│  │        BackupService         │         │         EmbeddedWebServer          │  │
│  │ (org.vindex.BackupService)   │         │ (aiohttp · 127.0.0.1:8765 + SPA)   │  │
│  └──────────────┬───────────────┘         └─────────────────┬──────────────────┘  │
│                 └────────────────────┬──────────────────────┘                     │
│                                      ▼                                            │
│               ┌──────────────────────────────────────────────┐                    │
│               │   BackupCoordinator (Thread-Safe Facade)     │                    │
│               │ SQLite WAL · TarTreeSelection · i18n · Auth  │                    │
│               └──────────────────────┬───────────────────────┘                    │
│                                      │                                            │
│         ┌────────────────────────────┼────────────────────────────┐               │
│         ▼                            ▼                            ▼               │
│ ┌───────────────┐            ┌───────────────┐            ┌───────────────┐       │
│ │  RsyncEngine  │            │  BorgEngine   │            │   TarEngine   │       │
│ │  --link-dest  │            │ CDC & JSON    │            │ gz/bz2/xz/zst │       │
│ │  snapshots    │            │ deduplication │            │ + report .log │       │
│ └───────────────┘            └───────────────┘            └───────────────┘       │
└───────────────────────────────────────────────────────────────────────────────────┘
```

---

## 📂 Struttura del Repository

- [`docs/`](docs): Documentazione tecnica, architettura e specifiche API.
  - [`docs/architecture.md`](docs/architecture.md): Dettagli sull'architettura interna, ciclo di vita e logging strutturato.
  - [`docs/dbus_api.md`](docs/dbus_api.md): Specifica dell'interfaccia D-Bus `org.vindex.BackupService`.
  - [`docs/engines.md`](docs/engines.md): Approfondimento su `RsyncEngine`, `BorgEngine`, `TarEngine` e albero selettivo.
  - [`docs/web_gui_angular_tessera.md`](docs/web_gui_angular_tessera.md): Specifica architetturale e API REST/WebSocket della Web GUI in **Angular + `@nf/tessera`**.
- [`src/`](src): Codice sorgente Python del progetto.
  - `core/`: Modelli (`models.py`), configurazione ed esclusioni (`config.py`), albero selettivo Tar (`tar_tree.py`), logger strutturato (`logger.py`), database SQLite (`db.py`) e motori (`engines/`).
  - `i18n/`: Cataloghi JSON condivisi (`it.json`, `en.json`) tra GUI GTK4 e Web GUI Angular.
  - `daemon/`: Coordinatore centrale (`coordinator.py`), servizio D-Bus (`service.py`), server HTTP/WebSocket (`web_server.py`), autenticazione Argon2id (`web_auth.py`) e unit systemd (`vindex.service`).
  - `cli/`: Interfaccia a riga di comando (`main.py`), inclusi `vindex web info` e `vindex web set-password`.
  - `gui/`: Interfaccia grafica desktop GTK4 + Libadwaita (`app.py`).
- [`web/`](web): Applicazione Web **Angular 21 + `@nf/tessera`** (servizi Signals, `<vindex-backup-page>`, `<vindex-tar-tree>`, `<vindex-restore-page>`, selettore cartelle e viewer `.log`).
- [`tests/`](tests): Suite di 21 test automatici (`unittest`) su core, motori, i18n, D-Bus, REST/WebSocket e Argon2id.
- [`INSTALL.md`](INSTALL.md): Guida completa all'installazione, configurazione porte/LAN e `systemd --user`.
- [`TODO.md`](TODO.md) / [`DONE.md`](DONE.md): Roadmap e changelog delle versioni rilasciate (`v0.1.0`, `v0.2.0`, `v0.3.0`).

---

## ⚡ Installazione e Avvio Rapido

### 1. Installazione Automatica (Backend + GTK4 + Build Web GUI)
Dopo aver installato le dipendenze di sistema (vedi [`INSTALL.md`](INSTALL.md)), esegui dalla radice del repository:

```bash
./install.sh
```

Lo script installa `vindex`, `vindex-gui` e `vindex-daemon` in `~/.local/bin`, compila automaticamente il bundle di produzione della Web GUI (`web/dist/vindex-web/browser`), registra l'icona desktop e avvia il servizio utente `vindex.service`.

### 2. Utilizzo delle Tre Interfacce

- **🌐 Web GUI da Browser (Angular + `@nf/tessera`):**
  Con `vindex.service` attivo, apri nel browser:
  ```text
  http://127.0.0.1:8765/
  ```
  - Per cambiare porta o esporre la Web GUI in rete locale (LAN) con password Argon2id:
    ```bash
    vindex web set-password --username nicola --host 0.0.0.0 --port 8765
    systemctl --user restart vindex.service
    ```
- **🖥️ Interfaccia Desktop Nativa (GTK4 + Libadwaita):**
  Dal **Menu Applicazioni** cercando **"Vindex"**, oppure da terminale:
  ```bash
  vindex-gui
  ```
- **💻 Interfaccia a Riga di Comando (CLI):**
  ```bash
  vindex status
  vindex web info
  vindex --help
  ```

### 3. Consultazione dei Log in Tempo Reale
```bash
# Log del demone (D-Bus + Server Web HTTP/WebSocket)
journalctl --user -u vindex.service -f

# Log della GUI GTK4 lanciata dal menu applicazioni
journalctl --user -t org.vindex.GUI.desktop -f
```

Per tutti i dettagli sulle dipendenze, la personalizzazione di host/porta, l'autenticazione LAN Argon2id e lo sviluppo Angular su porta `4200`, consulta [`INSTALL.md`](INSTALL.md).
