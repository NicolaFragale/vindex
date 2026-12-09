# Architettura di Sistema - Vindex (v0.2.0)

Questo documento descrive l'architettura tecnica di **Vindex**, i suoi principi di progettazione, i componenti software, il sottosistema di logging strutturato e i flussi di dati.

---

## 1. Principi di Progettazione

1. **Disaccoppiamento tra Interfaccia e Motore Esecutivo:**
   - I backup possono richiedere decine di minuti o ore. L'interfaccia grafica non esegue mai operazioni di I/O pesanti nel thread UI né dipende dalla permanenza della finestra aperta.
   - La chiusura della GUI non interrompe i backup gestiti dal demone `systemd --user`.
2. **Standard Linux Desktop First:**
   - Comunicazione IPC tramite **D-Bus** sul Session Bus utente (`org.vindex.BackupService`).
   - Interfaccia grafica aderente alle GNOME Human Interface Guidelines (HIG) tramite **GTK4** e **Libadwaita**, con viste virtualizzate `Gtk.ListView` + `Gtk.TreeListModel` per l'esplorazione fluida di alberi di directory arbitrariamente grandi.
3. **Pluggable Multi-Engine Model (Tri-Engine):**
   - Il core astrae i backend di salvataggio dietro l'interfaccia comune `AbstractBackupEngine`.
   - L'utente può scegliere per ciascun profilo tra:
     - `RsyncEngine`: snapshot incrementali trasparenti basati su hard-link (`--link-dest`).
     - `BorgEngine`: deduplicazione Content-Defined Chunking (FastCDC) e compressione a blocchi.
     - `TarEngine`: archiviazione selettiva ad albero compresso (`.tar.gz`, `.tar.bz2`, `.tar.xz`, `.tar.zst`) con manifesto esatto e report `.log` finale.
4. **Resilienza, Atomicità e Logging Strutturato:**
   - Tutti gli archivi e gli snapshot vengono scritti su file/cartelle temporanei `.incomplete-*` e rinominati atomicamente solo a completamento avvenuto con successo.
   - Ogni componente del sistema emette log strutturati nel formato tassativo `YYYY-MM-DD HH:MM:SS LEVEL [Contesto] messaggio` tramite `core.logger`.

---

## 2. Componenti Architetturali

```
┌────────────────────────────────────────────────────────────────────────────┐
│                           LIVELLO PRESENTAZIONE                            │
│                                                                            │
│   ┌──────────────────────────────────┐  ┌──────────────────────────────┐   │
│   │    GUI (GTK4 + Libadwaita)       │  │         CLI (vindex)         │   │
│   │  - Gestione Profili & JSON       │  │  - backup start / cancel     │   │
│   │  - Albero Selettivo Lazy (Tar)   │  │  - snapshots list & restore  │   │
│   │  - Live Log & Visualizzatore .log│  │  - profiles & logs list      │   │
│   │  - Scheda Ripristino Snapshot    │  │  - status & --version        │   │
│   └────────────────┬─────────────────┘  └──────────────┬───────────────┘   │
└────────────────────┼───────────────────────────────────┼───────────────────┘
                     │ D-Bus (Session Bus)               │ D-Bus (Session Bus)
                     ▼                                   ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                 LIVELLO DI SERVIZIO (VINDEX DAEMON)                        │
│                                                                            │
│   ┌────────────────────────────────────────────────────────────────────┐   │
│   │             D-Bus Service (org.vindex.BackupService)               │   │
│   │   Metodi: StartBackup, CancelBackup, GetStatus, ListProfiles,      │   │
│   │           SaveProfile, ListSnapshots, RestoreSnapshot, StopDaemon  │   │
│   │   Segnali: ProgressUpdated, StatusChanged, BackupCompleted         │   │
│   └─────────────────────────────────┬──────────────────────────────────┘   │
│                                     │                                      │
│   ┌─────────────────────────────────┴──────────────────────────────────┐   │
│   │                    Worker Thread Coordinator                       │   │
│   │   - Esecuzione asincrona non bloccante                             │   │
│   │   - Cancellazione pulita processi figli e pulizia file parziali    │   │
│   └────────┬────────────────────────┬─────────────────────────┬────────┘   │
└────────────┼────────────────────────┼─────────────────────────┼────────────┘
             │                        │                         │
             ▼                        ▼                         ▼
┌────────────────────────┐ ┌────────────────────┐ ┌──────────────────────────┐
│ Config & TarTree       │ │ SQLite DB (WAL)    │ │ Engine Abstraction Layer │
│ (core.config/tar_tree) │ │ (core.db)          │ │ (core.engines)           │
│ - XDG Standard Dirs    │ │ - profiles         │ │ - RsyncEngine            │
│ - Regole Albero Lazy   │ │ - snapshots        │ │ - BorgEngine             │
│ - Esclusioni Default   │ │ - logs             │ │ - TarEngine + .log report│
│ - Rilevamento Link     │ │ - Disk Auto-Sync   │ │                          │
└────────────────────────┘ └────────────────────┘ └──────────────────────────┘
```

---

## 3. Descrizione Dettagliata dei Componenti

### 3.1 Modello Albero Selettivo (`core.tar_tree.TarTreeSelection`)
- Gestisce la selezione ricorsiva di una directory radice tramite un dizionario compatto di regole `rules: Dict[str, bool]` (con `""` per la radice) combinato con le esclusioni predefinite di `core.config`.
- **Caricamento Lazy:** `list_direct_children(rel_dir)` interroga `os.scandir()` per un singolo livello alla volta, rilevando con una sola chiamata `lstat` tipo nodo, dimensione, `soft-link` (`S_ISLNK`) e `hard-link` (`S_ISREG` con `st_nlink > 1`).
- **Propagazione Bidirezionale:**
  - *Padre → Figli:* la modifica dello switch su una cartella azzera gli override dei discendenti, propagando il nuovo stato all'intero sottoalbero.
  - *Figli → Padre:* disattivando un singolo figlio i padri rimangono `ON`; quando **tutti** i figli di una cartella diventano `OFF`, lo switch del padre collassa automaticamente a `OFF`. Riattivando un nipote da albero `OFF`, si riattiva la catena degli antenati lasciando `OFF` i fratelli non selezionati.
- **Serializzazione:** lo stato dell'albero viene salvato in `Profile.options["tar_selection"]`, risultando persistente sia in SQLite sia nei file profilo `.json` esportati.

### 3.2 Livello Motori (`core.engines`)
- **`AbstractBackupEngine` (`base.py`):** definisce il contratto comune `is_available()`, `backup()`, `restore()` e `cancel()`.
- **`RsyncEngine` (`rsync_engine.py`):** esegue `rsync -aHAX --link-dest` verso `<dest>/snapshots/<snapshot_id>/`.
- **`BorgEngine` (`borg_engine.py`):** gestisce repository deduplicati `<dest>/borg_repo::<snapshot_id>`.
- **`TarEngine` (`tar_engine.py`):**
  1. Costruisce il piano `TarWalkPlan` potando immediatamente i rami `OFF` senza attraversarli.
  2. Scrive il manifesto esatto dei percorsi separati da byte `NUL` (`\0`) ed esegue GNU `tar --create <flag_compressione> --verbose --no-recursion --null --verbatim-files-from -T <manifest>`.
  3. Calcola in tempo reale percentuale, velocità (`MB/s`) ed ETA confrontando i byte dei file processati con il totale pre-calcolato nel piano.
  4. Genera `<dest>/snapshots/<snapshot_id>.log` contenente riepilogo metriche, rapporto di compressione, registro eventi strutturato ed elenco completo degli elementi `[OFF]` esclusi e `[ON]` inclusi.

### 3.3 Storage SQLite e Auto-Scoperta su Disco (`core.db.Database`)
- Opera in modalità **WAL (Write-Ahead Logging)** con lock thread-safe.
- Il metodo `sync_snapshots_from_disk()` scansiona automaticamente le destinazioni configurate e indicizza in SQLite:
  - cartelle snapshot `rsync`,
  - archivi compressi `.tar.gz`, `.tar.bz2`, `.tar.xz`, `.tar.zst` (estraendo numero di file, byte originali e durata direttamente dall'intestazione del file `<snapshot_id>.log` associato),
  - archivi presenti nei repository `borg`.

### 3.4 Sottosistema di Logging Strutturato (`core.logger`)
Tutti i moduli utilizzano `log_event(level, context, message)` che impone il formato:
```text
YYYY-MM-DD HH:MM:SS LEVEL [Classe.metodo] messaggio
```
garantendo tracciabilità uniforme tra `stderr` del demone, console *Live Log* della GUI, tabella `logs` di SQLite e report `.log` su disco.
