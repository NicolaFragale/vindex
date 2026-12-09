# Progettazione Architetturale: Web GUI in Angular + `@nf/tessera`

> **Stato Documento:** Progetto Architetturale Esecutivo (Affiancamento Web alla GUI GTK4)  
> **Stack Frontend:** Angular (`>= 19 / 21`, Standalone + Signals) + Design System NovaForgers **`@nf/tessera`** (`/home/nicola/Progetti/NovaForgers/tessera`)  
> **Stack Backend:** Server HTTP REST + WebSocket leggero (`aiohttp`) integrato direttamente nel processo `vindex-daemon` esistente  
> **Localizzazione (i18n):** Cataloghi JSON unificati (`src/i18n/it.json`, `src/i18n/en.json`) condivisi tra GTK4 e Angular

---

## 1. Obiettivi e Visione Architetturale Dual-Frontend

L'obiettivo del progetto è affiancare all'attuale interfaccia desktop nativa **GTK4 + Libadwaita** (`vindex-gui`) una **Web Application in Angular + `@nf/tessera`** (`vindex-web`) che consenta di configurare profili, navigare l'albero selettivo Tar, avviare/monitorare backup in tempo reale, consultare i report `.log` ed eseguire ripristini direttamente da browser (in locale o in rete locale), mantenendo:

1. **Unico Processo Demone (`vindex-daemon`):** nessun servizio intermedio aggiuntivo da installare o gestire. Il demone Python esistente espone contemporaneamente sia l'interfaccia **D-Bus** (per CLI `vindex` e desktop `vindex-gui`) sia un endpoint **HTTP REST + WebSocket** integrato.
2. **Coerenza Visiva Nativa con Libadwaita tramite `@nf/tessera`:** la libreria `@nf/tessera` (`v1.1.0`) dispone già della suite Vindex/Libadwaita HIG (`<tsr-adw-shell>`, `<tsr-preferences-page>`, `<tsr-preferences-group>`, `<tsr-action-row>`, `<tsr-switch-row>`, `<tsr-combo-row>`, `<tsr-path-list>`, `<tsr-daemon-bar>`, `<tsr-job-runner>`, `<tsr-log-console>`, `<tsr-view-switcher>`), con **zero dipendenze UI esterne**, 113 icone SVG offline-ready e 4 temi runtime (`light`, `corporate`, `dark`, `ocean-night`).
3. **Single Source of Truth nel Core Python:** la logica di business (`RsyncEngine`, `BorgEngine`, `TarEngine`, `TarTreeSelection`, rilevamento `lstat` di hard-link/soft-link, esclusioni predefinite, SQLite WAL e cataloghi `src/i18n/*.json`) resta unica nel core Python, garantendo parità assoluta di comportamento tra CLI, GTK4 e Web.

```mermaid
flowchart TD
    subgraph Clients["Livello Presentazione (Triplo Canale)"]
        GTK["GUI Desktop Nativa\n(GTK4 + Libadwaita)"]
        CLI["CLI Terminale\n(vindex)"]
        WEB["Web GUI Browser\n(Angular + @nf/tessera)"]
    end

    subgraph Daemon["Processo Unico: vindex-daemon (systemd --user)"]
        DBUS["Adattatore D-Bus\n(dasbus · Session Bus)"]
        HTTP["Server HTTP REST + WebSocket + Static SPA\n(aiohttp · 127.0.0.1:8765)"]
        COORD["BackupCoordinator (Thread-Safe Core Facade)\nGestione Stato, Worker Thread & Event Broadcaster"]
    end

    subgraph Core["Vindex Core & Persistenza"]
        I18N["Cataloghi i18n Condivisi\n(src/i18n/it.json, en.json)"]
        TREE["TarTreeSelection & Config\n(Esclusioni v3 + Hard/Soft Link)"]
        DB["SQLite WAL\n(~/.local/share/vindex/history.db)"]
        ENG["Motori di Backup\n(RsyncEngine · BorgEngine · TarEngine + .log)"]
    end

    GTK <-->|"D-Bus IPC"| DBUS
    CLI <-->|"D-Bus IPC"| DBUS
    WEB <-->|"REST /api/v1/* + WS /ws/v1/events"| HTTP

    DBUS <--> COORD
    HTTP <--> COORD

    COORD --> I18N
    COORD --> TREE
    COORD --> DB
    COORD --> ENG
    GTK -.->|"Lettura diretta locale"| I18N
```

---

## 2. Architettura Backend: HTTP/WebSocket Integrato nel Demone Python

### 2.1 Rifattorizzazione Interna Senza Regressioni (`BackupCoordinator`)
Attualmente `BackupService` in `src/daemon/service.py` contiene sia i decoratori `@dbus_interface` di `dasbus` sia la gestione del worker thread (`_run_backup_job`). Per esporre HTTP/WebSocket dallo stesso processo senza passare da chiamate loopback D-Bus:

1. **`src/daemon/coordinator.py` (`BackupCoordinator`)**:
   - Incapsula `self.db`, lo stato `_state`, `_current_progress`, `_current_engine`, il lock thread-safe e una lista di sottoscrittori di eventi `on_event(event_type: str, payload: dict)`.
   - Espone metodi Python puri tipizzati: `start_backup(profile_id)`, `cancel_backup()`, `get_status()`, `list_profiles()`, `save_profile(profile)`, `delete_profile(profile_id)`, `list_snapshots(profile_id, sync_disk)`, `restore_snapshot(snapshot_id, target_dir, file_list)`, `get_snapshot_log(snapshot_id)`.
2. **`src/daemon/service.py` (`BackupService`)**:
   - Mantiene il 100% della compatibilità con la specifica D-Bus `org.vindex.BackupService`, delegando le operazioni a `BackupCoordinator` e traducendo gli eventi del coordinatore nei segnali D-Bus `ProgressUpdated`, `StatusChanged` e `BackupCompleted`.
3. **`src/daemon/web_server.py` (`EmbeddedWebServer`)**:
   - Basato su **`aiohttp`** (singola dipendenza asincrona matura e leggerissima che gestisce nativamente sia REST JSON, sia WebSocket bidirezionali, sia il serving di file statici SPA con fallback `index.html`).
   - Avviato in un thread daemon dedicato con il proprio `asyncio.AbstractEventLoop` all'interno di `run_daemon()`, così da convivere senza alcun conflitto con il `GLib.MainLoop` usato da `dasbus`!
   - Quando `BackupCoordinator` emette un aggiornamento di progresso dal worker thread (es. da un backup lanciato via CLI o via GTK4!), `loop.call_soon_threadsafe(...)` trasmette immediatamente il frame JSON su tutti i WebSocket browser connessi: **GTK4, CLI e Browser Web si aggiornano in perfetta sincronia in tempo reale**.

### 2.2 Configurazione Rete e Sicurezza
Configurazione persistita in `~/.config/vindex/daemon.json` (con override da riga di comando `vindex daemon run --web-host 127.0.0.1 --web-port 8765 --no-web`):

| Modalità | Binding | Autenticazione & Protezioni |
| :--- | :--- | :--- |
| **Locale (Default)** | `127.0.0.1:8765` | Accessibile solo dall'utente locale sulla macchina; header CORS ristretti a `localhost:4200` (in dev) e `same-origin` (in prod); verifica token CSRF/Origin sui metodi mutanti (`POST`/`PUT`/`DELETE`). |
| **Rete Locale / Remota (Opzionale)** | `0.0.0.0:8765` (o IP specifico) | Obbligo di autenticazione tramite password hashata Argon2id in `daemon.json` → rilascio Session Token `Bearer` / Cookie `HttpOnly; SameSite=Strict`. Pagina di login renderizzata con `<tsr-auth-layout>` di `@nf/tessera`. |

**Sicurezza Esplorazione Filesystem (`/api/v1/fs/*`):**
- Risoluzione rigorosa con `Path.resolve()` e blocco di caratteri nulli; l'utente autenticato opera esclusivamente con i permessi POSIX dell'utente `systemd --user` proprietario del demone (mai `root`).

---

## 3. Specifica Completa API REST (`/api/v1`) e WebSocket (`/ws/v1/events`)

### 3.1 Endpoint REST JSON

| Metodo | Endpoint | Scopo | Payload / Query | Risposta Principale |
| :--- | :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/status` | Stato demone, versione, motori installati e progresso | — | `{ version, state, progress, engines: { rsync, borg, tar: { gz, bz2, xz, zst } } }` |
| `GET` | `/api/v1/i18n` | Elenco lingue disponibili nei cataloghi condivisi | — | `[ { code: "it", name: "Italiano", flag: "🇮🇹" }, { code: "en", ... } ]` |
| `GET` | `/api/v1/i18n/{lang}` | Restituisce direttamente `src/i18n/{lang}.json` | — | Oggetto JSON integrale delle traduzioni |
| `GET` | `/api/v1/profiles` | Elenco di tutti i profili salvati | — | `Profile[]` |
| `GET` | `/api/v1/profiles/{id}` | Dettaglio singolo profilo | — | `Profile` |
| `PUT` | `/api/v1/profiles/{id}` | Crea o aggiorna un profilo (incluse opzioni Tar) | `Profile` JSON | `{ success: true, profile }` |
| `DELETE` | `/api/v1/profiles/{id}` | Elimina un profilo dal database SQLite | — | `{ success: true }` |
| `GET` | `/api/v1/fs/xdg-dirs` | Elenco directory standard XDG dell'utente | — | `{ "Documenti": "/home/...", ... }` |
| `GET` | `/api/v1/fs/browse` | Navigazione cartelle server-side per selettore directory Web | `?path=/home/nicola&show_hidden=false` | `{ current_path, parent_path, directories: [...] }` |
| `POST` | `/api/v1/tar/tree-nodes` | Caricamento **lazy** di un livello dell'albero selettivo Tar | `{ root_path, rel_dir, include_hidden, apply_default_excludes, rules }` | `{ root_active, summary_key, summary_params, nodes: TarTreeWebNode[] }` |
| `POST` | `/api/v1/tar/toggle` | Applica `TarTreeSelection.set_state` sul server (Single Source of Truth) | `{ root_path, include_hidden, apply_default_excludes, rules, target_rel_path, active, loaded_rel_paths }` | `{ rules, apply_default_excludes, active_states: Record<string, boolean>, exclusions, inclusions }` |
| `POST` | `/api/v1/backup/start` | Avvia il backup per il profilo indicato | `{ profile_id: "default" }` | `{ success: boolean, message: string }` |
| `POST` | `/api/v1/backup/cancel` | Richiede l'annullamento del backup in corso | — | `{ success: boolean, message: string }` |
| `GET` | `/api/v1/snapshots` | Cronologia snapshot con cartelle rilevate e flag `.log` | `?profile_id=&sync_disk=false` | `SnapshotWebDto[]` |
| `POST` | `/api/v1/snapshots/sync` | Forza `sync_snapshots_from_disk()` | — | `{ imported_count: number, snapshots: SnapshotWebDto[] }` |
| `GET` | `/api/v1/snapshots/{id}/log` | Legge il file `<snapshot_id>.log` generato da `TarEngine` | — | `{ snapshot_id, log_path, content: string }` |
| `POST` | `/api/v1/snapshots/{id}/restore` | Ripristina uno snapshot (`rsync`, `borg`, `tar`) | `{ target_dir: "/...", file_list: [] }` | `{ success: boolean, message: string }` |
| `GET` | `/api/v1/logs` | Ultimi log strutturati salvati in SQLite | `?limit=200&snapshot_id=` | `LogRecord[]` |

### 3.2 Protocollo WebSocket (`/ws/v1/events`)
Alla connessione, il server invia immediatamente un frame `initial_state` seguito dagli eventi push in tempo reale:

```json
{
  "type": "progress_updated",
  "timestamp": "2026-12-09T12:50:10Z",
  "data": {
    "state": "RUNNING",
    "profile_id": "default",
    "percentage": 64.2,
    "current_file": "dummy/dati/tabella.csv",
    "speed": "48.5 MB/s",
    "eta": "00:04"
  }
}
```

Tipi di evento WebSocket emessi:
- `initial_state`: fotografia completa all'apertura socket.
- `status_changed`: `{ state, message }`.
- `progress_updated`: `{ percentage, current_file, speed, eta, bytes_transferred, files_transferred }`.
- `backup_completed`: `{ snapshot_id, engine, success, summary, log_available }`.
- `log_emitted`: `{ formatted_line, level, context, message }` (alimenta direttamente `<tsr-log-console>`).

---

## 4. Architettura Frontend Angular + `@nf/tessera`

### 4.1 Mappatura Puntuale 1:1 da GTK4/Libadwaita a `@nf/tessera`

Poiché `@nf/tessera` (`/home/nicola/Progetti/NovaForgers/tessera`) contiene già i componenti modellati sull'HIG di Vindex, la corrispondenza visiva e funzionale tra `src/gui/app.py` e la Web App è diretta:

| Elemento GUI GTK4 (`src/gui/app.py`) | Componente `@nf/tessera` (`@nf/tessera`) | Note di Integrazione |
| :--- | :--- | :--- |
| `Adw.ApplicationWindow` + `Adw.ToolbarView` + `Adw.HeaderBar` | `<tsr-adw-shell>` | Slot `[adwStart]`, `[adwTitle]`, `[adwEnd]`, `[adwBanner]` |
| Controlli Demone nell'HeaderBar | `<tsr-daemon-bar>` | Mostra stato connessione WS/Demone (`🟢 Attivo` / `⚪ Disconnesso`) |
| `Adw.ViewSwitcherTitle` | `<tsr-view-switcher>` | Schede `backup` (*Backup & Sorgenti*) e `restore` (*Ripristino Snapshot*) |
| Selettore Lingua + Tema nell'HeaderBar | `<tsr-actions>` / `<select>` compatti in `[adwEnd]` | Commuta a caldo lingua (`🇮🇹 IT` / `🇬🇧 EN`) e i 4 temi `[data-theme]` (`light`, `corporate`, `dark`, `ocean-night`) |
| `Adw.Banner` disconnessione | `<tsr-banner tone="warning">` | Mostrato automaticamente in `[adwBanner]` se il WebSocket cade, con riconnessione esponenziale |
| `Adw.PreferencesPage` | `<tsr-preferences-page>` | Colonna centrale calibrata `max-width: 840px` |
| `Adw.PreferencesGroup` (Gruppi `0..6`) | `<tsr-preferences-group>` | Boxed-list con titolo e descrizione localizzati |
| `Adw.ActionRow` (Profilo, Destinazione, Snapshot) | `<tsr-action-row>` | Supporta `[icon]`, `[monoSubtitle]="true"`, `[activatable]="true"`, `[accent]="isSelected"` |
| `Adw.ComboRow` (Motore & Compressione Tar) | `<tsr-combo-row>` | Selezione reattiva di `rsync` / `borg` / `tar` e `gz` / `bz2` / `xz` / `zst` |
| `Adw.SwitchRow` (Cartelle XDG & Dotfiles) | `<tsr-switch-row>` | Toggle immediato con auto-save del profilo via `PUT /api/v1/profiles/{id}` |
| `3. Cartelle Personalizzate` | `<tsr-path-list>` + `<vindex-folder-picker-dialog>` | Permette sia digitazione rapida del path sia esplorazione visuale delle cartelle del server |
| `2. Albero Selettivo Tar` (`Gtk.TreeListModel` + `Gtk.Switch`) | `<vindex-tar-tree>` *(nuovo componente basato su token `--tsr-*`)* | Espansione lazy via `/api/v1/tar/tree-nodes`, switch `<tsr-toggle>`, badge `<tsr-badge>` (`Sì`/`No` + `escluso di default`) |
| `5. Esecuzione e Stato Avanzamento` | `<tsr-job-runner>` | Barra `<tsr-progress>`, file corrente, velocità, ETA e pulsanti Pill *Avvia* / *Annulla* |
| `6. Live Console Log` | `<tsr-log-console>` | Riceve in streaming sia i log del demone via WS sia i log UI da `tsrUiLogHistory` |
| Visualizzatore `<snapshot_id>.log` & Selettore Cartelle | `<tsr-dialog size="lg">` | Finestra modale accessibile con viewer monospace per il report `.log` |
| Messaggi d'esito (Esportazione, Ripristino, Errori) | `showTsrToast(...)` + `<tsr-toast-host>` | Notifiche non bloccanti + tracciamento automatico in `tsrUiLog` |

---

### 4.2 Specifica del Componente `<vindex-tar-tree>` (Promuovibile in `@nf/tessera` come `<tsr-tree-select>`)

A differenza di `<tsr-tree-grid>` già presente in `tsr-nebular.component.ts` (orientato a tabelle gerarchiche statiche in sola lettura), l'albero Tar richiede **caricamento asincrono lazy** e **interruttori booleani ricorsivi `On/Off` (`Sì`/`No`)**:

- **Struttura Dati Nodo (`TarTreeWebNode`)**:
  ```ts
  /**
   * Rappresenta un nodo file, cartella o link nell'albero selettivo Tar Web.
   */
  export interface TarTreeWebNode {
    /** Percorso relativo POSIX rispetto alla radice (`""` per la radice). */
    relPath: string;
    /** Nome visualizzato del file o della sottocartella. */
    name: string;
    /** `true` se directory espandibile (non symlink). */
    isDir: boolean;
    /** `true` se collegamento simbolico (`soft-link`). */
    isSymlink: boolean;
    /** `true` se file regolare con più riferimenti inode (`st_nlink > 1`). */
    isHardlink: boolean;
    /** Conteggio hard-link dell'inode. */
    nlinkCount: number;
    /** Dimensione del file in byte. */
    sizeBytes: number;
    /** `true` se escluso per regola predefinita (dotfiles, link, target, node_modules, tmp, old, ecc.). */
    isDefaultExcluded: boolean;
    /** Stato corrente dello switch (`true` = Sì/On, `false` = No/Off). */
    active: boolean;
    /** Profondità gerarchica per l'indentazione CSS (`depth * 20px`). */
    depth: number;
    /** Stato di espansione UI nella vista corrente. */
    expanded?: boolean;
    /** Flag di caricamento lazy in corso per i figli. */
    loadingChildren?: boolean;
  }
  ```
- **Comportamento UX:**
  1. Alla selezione della directory radice (tramite `<vindex-folder-picker-dialog>`), il componente richiede `POST /api/v1/tar/tree-nodes` per `rel_dir = ""` ed espande automaticamente il primo livello.
  2. Cliccando sulla freccia d'espansione `<tsr-icon [name]="node.expanded ? 'chevron-down' : 'chevron-right'">` di una cartella non ancora caricata, effettua la chiamata lazy `POST /api/v1/tar/tree-nodes` per quel solo ramo.
  3. Commutando `<tsr-toggle>` su un qualsiasi nodo, invia `POST /api/v1/tar/toggle` passando la lista dei `loaded_rel_paths` attualmente visibili: il core Python aggiorna `TarTreeSelection.set_state(...)` (applicando cascata ai figli, collasso automatico del padre a `OFF` se tutti i figli sono `OFF` e preservazione delle esclusioni di default) e restituisce la mappa aggiornata `active_states`, sincronizzando istantaneamente tutti gli switch visibili e salvando il profilo!
  4. Per directory con migliaia di file nello stesso livello, il viewport scrollabile adotta virtual scrolling (`max-height: 400px`) mantenendo il rendering a 60 FPS.

---

### 4.3 Struttura della Directory `web/` nel Repository Vindex

Il progetto Angular risiederà nella sottocartella `web/` di Vindex (`/home/nicola/Progetti/tools/vindex/web`), collegandosi direttamente a `/home/nicola/Progetti/NovaForgers/tessera`:

```text
vindex/
├── src/
│   ├── core/                  # Modelli, config, logger, db, tar_tree, motori
│   ├── i18n/                  # Cataloghi condivisi GTK4 + Angular (it.json, en.json)
│   ├── daemon/
│   │   ├── coordinator.py     # Facade thread-safe condivisa tra D-Bus e HTTP/WS
│   │   ├── service.py         # Interfaccia D-Bus org.vindex.BackupService
│   │   └── web_server.py      # Server aiohttp REST + WebSocket + Static SPA
│   ├── cli/
│   └── gui/                   # GUI desktop GTK4 + Libadwaita
└── web/                       # Nuova Web GUI Angular + @nf/tessera
    ├── angular.json
    ├── package.json
    ├── tsconfig.json          # Path alias "@nf/tessera" -> "../../../NovaForgers/tessera/src/public-api"
    └── src/
        ├── index.html
        ├── main.ts
        ├── styles.scss        # @forward '../../../../NovaForgers/tessera/src/styles/tokens';
        └── app/
            ├── app.component.ts                 # <tsr-adw-shell>, <tsr-daemon-bar>, tema, lingua, <tsr-toast-host>
            ├── core/
            │   ├── models/vindex.models.ts      # DTO TypeScript speculari a src/core/models.py
            │   ├── services/vindex-api.service.ts   # Client HTTP REST verso /api/v1/*
            │   ├── services/vindex-ws.service.ts    # Client WebSocket reattivo con Signals e auto-reconnect
            │   └── services/vindex-i18n.service.ts  # Caricamento /api/v1/i18n/{lang} + VindexTranslatePipe
            └── features/
                ├── backup/
                │   ├── backup-page.component.ts     # Pagina 'Backup & Sorgenti' (Gruppi 0..6)
                │   └── tar-tree.component.ts        # Albero selettivo lazy <vindex-tar-tree>
                ├── restore/
                │   └── restore-page.component.ts    # Pagina 'Ripristino Snapshot' + modale report .log
                └── shared/
                    ├── folder-picker-dialog.component.ts # Esploratore cartelle server-side in <tsr-dialog>
                    └── log-viewer-dialog.component.ts    # Visualizzatore monospace report <snapshot_id>.log
```

#### Configurazione `web/tsconfig.json` per `@nf/tessera`
Dato che Vindex si trova in `/home/nicola/Progetti/tools/vindex` e Tessera in `/home/nicola/Progetti/NovaForgers/tessera`, il path relativo da `vindex/web` è `../../../NovaForgers/tessera`:

```json
{
  "compilerOptions": {
    "baseUrl": ".",
    "paths": {
      "@nf/tessera": ["../../../NovaForgers/tessera/src/public-api"],
      "@nf/tessera/*": ["../../../NovaForgers/tessera/src/*"]
    }
  }
}
```

E in `web/src/styles.scss`:
```scss
@forward '../../../../NovaForgers/tessera/src/styles/tokens';
```

---

### 4.4 Condivisione della Localizzazione (`VindexI18nService`)

Il servizio Angular carica all'avvio gli stessi identici file `src/i18n/it.json` ed `en.json` usati dalla GUI GTK4 tramite `GET /api/v1/i18n/{lang}`:

```ts
/**
 * Risolve una chiave puntata (es. `'tar_tree.group_title'`) nel catalogo attivo
 * sostituendo eventuali segnaposto `{chiave}` con lo stesso formato di Python `str.format`.
 *
 * @param key Chiave puntata nel catalogo JSON condiviso.
 * @param params Mappa opzionale di parametri per l'interpolazione.
 * @returns Testo tradotto nella lingua attiva.
 */
translate(key: string, params?: Record<string, string | number>): string {
  // Risoluzione su signal catalog() + sostituzione /\{(\w+)\}/g
}
```
Aggiungendo una nuova lingua (es. `src/i18n/es.json` o `de.json`), **sia `vindex-gui` (GTK4) sia `vindex-web` (Angular + `@nf/tessera`) la rilevano e la espongono automaticamente nel selettore lingua senza toccare codice**.

---

### 4.5 Standard di Documentazione JSDoc e Logging Capillare Frontend

In conformità alle linee guida globali di sviluppo:
1. **Documentazione Esaustiva TypeScript:** ogni file, interfaccia, tipo, costante, servizio, pipe, componente e metodo in `web/src/` sarà documentato con JSDoc `/** ... */` in lingua italiana specificando scopo, `@param`, `@returns` ed eventuali `@throws`.
2. **Logging Capillare Strutturato:** ogni interazione utente nei componenti Angular, chiamata HTTP REST, evento WebSocket ed errore utilizzerà direttamente `tsrUiLog(level, 'NomeClasse.metodo', 'messaggio in italiano')` esportato da `@nf/tessera`, mantenendo l'esatto formato `YYYY-MM-DD HH:mm:ss LEVEL [Classe.metodo] messaggio` già adottato dal backend Python e dai componenti interni di `@nf/tessera`.

---

## 5. Piano di Implementazione Incrementale (Roadmap Esecutiva)

| Fase | Attività | Output Verificabile |
| :--- | :--- | :--- |
| **Fase W1 — Refactoring Coordinator & Server HTTP/WS nel Demone** | Estrarre `BackupCoordinator` da `BackupService`, aggiungere `aiohttp` alle dipendenze e implementare `src/daemon/web_server.py` con tutti gli endpoint `/api/v1/*` e `/ws/v1/events`. | Test automatici Python (`tests/test_web_server.py`) su REST, esplorazione lazy albero Tar e streaming WebSocket live; zero regressioni D-Bus. |
| **Fase W2 — Bootstrap Workspace Angular + `@nf/tessera` + i18n** | Inizializzare `web/` (Angular standalone + Signals), collegare `@nf/tessera` e `_tokens.scss`, implementare `VindexApiService`, `VindexWsService`, `VindexI18nService` e lo shell `<tsr-adw-shell>` con selettore tema e lingua. | Build `ng build` funzionante, cambio lingua `IT`/`EN` da `/api/v1/i18n/{lang}`, cambio tema runtime (`light`/`corporate`/`dark`/`ocean-night`) e stato demone live in `<tsr-daemon-bar>`. |
| **Fase W3 — Pagina Backup & Albero Selettivo `<vindex-tar-tree>`** | Implementare `BackupPageComponent` (Gruppi `0..6`), `<vindex-folder-picker-dialog>` e `<vindex-tar-tree>` con espansione lazy, switch ricorsivi e badge esclusioni di default. | Parità completa con la scheda *Backup & Sorgenti* GTK4: creazione backup `rsync`, `borg` e `tar` (`gz`/`bz2`/`xz`/`zst`) con progresso WebSocket in `<tsr-job-runner>` e `<tsr-log-console>`. |
| **Fase W4 — Pagina Ripristino, Viewer `.log` & Packaging Unificato** | Implementare `RestorePageComponent`, ricerca/ordinamento snapshot, modale di lettura `<snapshot_id>.log`, ripristino guidato e serving automatico di `web/dist/` da `vindex-daemon` (più autenticazione Argon2 opzionale per uso LAN). | Apertura `http://127.0.0.1:8765` servita direttamente da `vindex.service`, consultazione `.log`, ripristino end-to-end e aggiornamento `install.sh` + documentazione. |
