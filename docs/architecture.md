# Architettura di Sistema - Vindex

Questo documento descrive l'architettura tecnica di **Vindex**, i suoi principi di progettazione, i componenti software, i pattern architetturali e i flussi di dati.

---

## 1. Principi di Progettazione

1. **Disaccoppiamento tra Interfaccia e Motore Esecutivo:**
   - I backup possono richiedere decine di minuti o ore. Un'interfaccia grafica non deve mai eseguire direttamente operazioni di backup I/O-intensive nel thread della UI né dipendere dalla persistenza della finestra aperta.
   - La chiusura dell'interfaccia o il logout grafico (se configurato con linger) non devono interrompere i backup in corso.
2. **Standard Linux Desktop First:**
   - Adozione dello standard **D-Bus** sul Session Bus utente (`DBUS_SESSION_BUS_ADDRESS`) per la comunicazione IPC nativa e asincrona.
   - Demone gestito tramite **`systemd --user`**.
   - Interfaccia grafica aderente alle linee guida GNOME Human Interface Guidelines (HIG) tramite **GTK4** e **Libadwaita**.
3. **Pluggable Engine Model (Dual-Engine):**
   - Il core non dipende da uno specifico backend di backup, ma offre un'interfaccia comune astratta (`AbstractBackupEngine`).
   - L'utente può scegliere per ogni profilo tra `rsync` (massima trasparenza e consultabilità immediata) e `borg` (massima compressione e deduplicazione a blocchi).
4. **Resilienza e Storico Atomico:**
   - I metadati, lo stato degli snapshot e i log sono salvati in transazioni atomiche su database locale **SQLite** (`~/.local/share/vindex/history.db`).
   - Gli snapshot incompleti o interrotti vengono contrassegnati come `FAILED` o `CANCELLED` per evitare ripristini da backup parziali o corrotti.

---

## 2. Componenti Architetturali

```
┌────────────────────────────────────────────────────────────────────────┐
│                        LIVELLO PRESENTAZIONE                           │
│                                                                        │
│   ┌────────────────────────────────┐  ┌────────────────────────────┐   │
│   │   GUI (GTK4 + Libadwaita)      │  │        CLI (vindex)        │   │
│   │  - Scheda Dashboard & Backup   │  │  - Backup start / cancel   │   │
│   │  - Scheda Ripristino Snapshots │  │  - Snapshot list & restore │   │
│   │  - Configurazione Profili      │  │  - Status monitor in tempo │   │
│   │  - Barra progresso reattiva    │  │    reale                   │   │
│   └───────────────┬────────────────┘  └─────────────┬──────────────┘   │
└───────────────────┼─────────────────────────────────┼──────────────────┘
                    │ D-Bus (Session Bus)             │ D-Bus (Session Bus)
                    ▼                                 ▼
┌────────────────────────────────────────────────────────────────────────┐
│               LIVELLO DI SERVIZIO (VINDEX DAEMON)                      │
│                                                                        │
│   ┌────────────────────────────────────────────────────────────────┐   │
│   │           D-Bus Service (org.vindex.BackupService)             │   │
│   │        - Metodi sincroni/asincroni                             │   │
│   │        - Segnali reattivi (ProgressUpdated, StatusChanged)     │   │
│   └───────────────────────────────┬────────────────────────────────┘   │
│                                   │                                    │
│   ┌───────────────────────────────┴────────────────────────────────┐   │
│   │                     Backup Coordinator                         │   │
│   │   - Esecuzione non bloccante (Worker Thread / Async Loop)      │   │
│   │   - Cancellazione pulita dei processi figli                    │   │
│   │   - Notifiche Desktop (org.freedesktop.Notifications)          │   │
│   └──────┬──────────────────────┬──────────────────────────┬───────┘   │
└──────────┼──────────────────────┼──────────────────────────┼───────────┘
           │                      │                          │
           ▼                      ▼                          ▼
┌──────────────────────┐ ┌──────────────────┐ ┌──────────────────────────┐
│ Profile & Config     │ │ SQLite DB        │ │ Engine Abstraction       │
│ Manager              │ │ (~/.local/share/ │ │ Layer                    │
│ - XDG Dirs           │ │  vindex/         │ │                          │
│ - Custom paths       │ │  history.db)     │ │ ┌──────────────┐ ┌─────┐ │
│ - Exclude filters    │ │ - Snapshots      │ │ │ RsyncEngine  │ │ Borg│ │
│ - Target devices     │ │ - Profiles & Logs│ │ └──────────────┘ └─────┘ │
└──────────────────────┘ └──────────────────┘ └──────────────────────────┘
```

---

## 3. Descrizione Dettagliata dei Componenti

### 3.1 Vindex Daemon (`vindex.daemon`)
- È il cuore dell'applicazione. Viene eseguito come servizio utente di systemd (`systemd --user`).
- All'avvio registra il nome D-Bus `org.vindex.BackupService` sul Session Bus.
- Mantiene l'istanza del `ProfileManager` e del database `SQLite`.
- Quando riceve una richiesta `StartBackup(profile_id)`:
  1. Carica il profilo da SQLite.
  2. Valida la disponibilità della cartella o del mount point di destinazione.
  3. Istanzia il motore corretto (`RsyncEngine` o `BorgEngine`).
  4. Lancia l'esecuzione in un thread di background per non bloccare l'event loop D-Bus.
  5. Intercetta stdout/stderr del processo di backup ed emette segnali D-Bus periodici (`ProgressUpdated`).
  6. Al termine, registra lo snapshot nella tabella `snapshots` di SQLite ed emette `BackupCompleted`.

### 3.2 Livello Motori (`vindex.core.engines`)
- **`AbstractBackupEngine`:** Classe base che definisce:
  - `backup(source_paths, destination, excludes, progress_callback, cancel_event)`
  - `restore(snapshot_ref, target_path, file_list, progress_callback)`
  - `list_snapshots(destination)`
- **`RsyncEngine`:** Esegue `rsync` configurato con `--archive`, `--hard-links`, `--acls`, `--xattrs`, `--delete`, `--link-dest=<ultimo_snapshot>`.
- **`BorgEngine`:** Verifica e inizializza il repository Borg se necessario (`borg init --encryption=none` o con passphrase), crea l'archivio (`borg create --json --progress`) e lo ripristina (`borg extract`).

### 3.3 Livello Storage & Dati (`vindex.core.db`)
Utilizza SQLite in modalità WAL (Write-Ahead Logging) per consentire letture concorrenti veloci senza bloccare le scritture.

Tabelle principali:
- `profiles`: profili configurati dall'utente (nome, motore, percorsi sorgente, esclusioni, destinazione).
- `snapshots`: metadati di ogni snapshot completato o tentato (timestamp, durata, file contati, byte trasferiti, percorso/identificativo archivio, esito).
- `logs`: log dettagliati per diagnosi e audit.

### 3.4 Interfacce Utente (`vindex.gui` e `vindex.cli`)
- **CLI (`vindex`):** Utilizza un client D-Bus per interrogare o comandare il demone. Include modalità di monitoraggio live con visualizzazione su console.
- **GUI (`vindex-gui`):** Sviluppata in GTK4 + Libadwaita. Sfrutta il ciclo degli eventi `GLib` e si connette al Session Bus per reagire istantaneamente ai segnali di avanzamento senza alcun polling timer a vuoto.

