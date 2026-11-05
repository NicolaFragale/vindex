# Vindex 🛡️

> **Vindex** (*dal latino*): *Garante, protettore, colui che riscatta e rimette in sesto ciò che è stato danneggiato.*

Vindex è una soluzione moderna, modulare ed efficiente per il backup e il ripristino dei dati su sistemi Linux. Progettato specificamente per integrarsi nell'ambiente desktop Linux contemporaneo (GNOME / GTK4 / Libadwaita), adotta un'architettura disaccoppiata basata su **Demone di sistema utente (systemd --user)**, comunicazione **D-Bus su Session Bus**, e un'interfaccia a doppio binario: **CLI snella** da terminale e **GUI moderna GTK4 + Libadwaita**.

Vindex supporta due motori di backup selezionabili a seconda delle esigenze:
1. **Engine Rsync (Snapshot ad Hard-Link):** backup incrementale con directory navigabile in modo trasparente e immediato con qualsiasi file manager, senza tool proprietari.
2. **Engine BorgBackup (Deduplicazione CDC a blocchi variabili):** massima efficienza di archiviazione, compressione Zstandard e crittografia zero-knowledge integrata.

---

## 🌟 Caratteristiche Principali

- **Doppio Motore di Backup Selezionabile:**
  - `rsync`: snapshot con rotazione automatica e `--link-dest`, preserva inode invariati per spazio disco zero aggiuntivo.
  - `borg`: deduplicazione Content-Defined Chunking, crittografia autenticata e compressione avanzata.
- **Inclusione Intelligente dei Dati:**
  - Selezione rapida con toggle delle cartelle XDG standard (`Documenti`, `Immagini`, `Video`, `Scaricati`, `Musica`, `Scrivania`).
  - Inclusione o esclusione mirata della configurazione e dotfiles (`~/.config`, file nascosti).
  - Aggiunta libera di cartelle personalizzate tramite selettore file nativo (`Gtk.FileDialog`).
- **Esclusioni di Default Ottimizzate:**
  - Protezione automatica da cartelle effimere o cache di grandi dimensioni (`~/.cache/`, `~/.local/share/Trash/`, socket, FIFO, file `.tmp`).
  - Possibilità di definire pattern di esclusione personalizzati per profilo.
- **Architettura Disaccoppiata Client-Server:**
  - **Core Daemon** in background eseguito come servizio `systemd --user`: il backup non si interrompe se si chiude l'interfaccia grafica.
  - Bus IPC standard **D-Bus** (`org.vindex.BackupService` su Session Bus) con trasmissione in tempo reale di segnali di progresso (percentuale, velocità, file corrente, tempo stimato).
- **Tracciamento e Storico Locale:**
  - Database **SQLite** locale (`~/.local/share/vindex/history.db`) per la memorizzazione di profili, log e cronologia degli snapshot.
- **Ripristino Flessibile:**
  - Possibilità di ripristino integrale dello snapshot o ripristino selettivo di singoli file e cartelle in una destinazione personalizzata.
- **Interfaccia Grafica d'Eccellenza:**
  - Realizzata con **GTK4** e **Libadwaita**, rispetta le linee guida Human Interface Guidelines (HIG) di GNOME e supporta la modalità scura/chiara di sistema.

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
│  │    D-Bus Service      │ │   SQLite History & DB    │ │   Profile Manager    │  │
│  │ (Metodi, Segnali, IPC)│ │ (~/.local/share/vindex)  │ │ (Default & Custom)   │  │
│  └───────────┬───────────┘ └────────────┬─────────────┘ └──────────┬───────────┘  │
│              └────────────────────┬─────┴──────────────────────────┘              │
│                                   ▼                                               │
│                         ┌───────────────────┐                                     │
│                         │ Engine Controller │                                     │
│                         └─────────┬─────────┘                                     │
│                                   │                                               │
│                  ┌────────────────┴────────────────┐                              │
│                  ▼                                 ▼                              │
│       ┌─────────────────────┐           ┌─────────────────────┐                   │
│       │     RsyncEngine     │           │     BorgEngine      │                   │
│       │  --link-dest parser │           │  CDC & JSON stream  │                   │
│       └─────────────────────┘           └─────────────────────┘                   │
└───────────────────────────────────────────────────────────────────────────────────┘
```

---

## 📂 Struttura del Repository

- [`docs/`](file:///home/nicola/Progetti/tools/vindex/docs): Documentazione tecnica, architettura e specifiche delle API D-Bus.
  - [`docs/architecture.md`](file:///home/nicola/Progetti/tools/vindex/docs/architecture.md): Dettagli sull'architettura interna, ciclo di vita e gestione processi.
  - [`docs/dbus_api.md`](file:///home/nicola/Progetti/tools/vindex/docs/dbus_api.md): Specifica completa dell'interfaccia D-Bus `org.vindex.BackupService`.
  - [`docs/engines.md`](file:///home/nicola/Progetti/tools/vindex/docs/engines.md): Approfondimento sul funzionamento di Rsync (--link-dest) e Borg (FastCDC).
- [`src/`](file:///home/nicola/Progetti/tools/vindex/src): Codice sorgente Python del progetto.
  - `core/`: Logica di backup, gestione profili, storage SQLite e implementazione dei motori.
  - `daemon/`: Servizio D-Bus e unit systemd.
  - `cli/`: Interfaccia terminale.
  - `gui/`: Interfaccia grafica GTK4 + Libadwaita.
- [`tests/`](file:///home/nicola/Progetti/tools/vindex/tests): Suite di test unitari e di integrazione per database, motori e IPC.
- [`INSTALL.md`](file:///home/nicola/Progetti/tools/vindex/INSTALL.md): Guida all'installazione, dipendenze e configurazione del servizio systemd.
- [`TODO.md`](file:///home/nicola/Progetti/tools/vindex/TODO.md): Roadmap e task programmati.
- [`DONE.md`](file:///home/nicola/Progetti/tools/vindex/DONE.md): Registro delle funzionalità completate.
- [`LICENSE`](file:///home/nicola/Progetti/tools/vindex/LICENSE): Licenza di distribuzione (GPL-3.0).

---

## ⚡ Primi Passi Rapidi

Consulta [`INSTALL.md`](file:///home/nicola/Progetti/tools/vindex/INSTALL.md) per istruzioni dettagliate su come installare i pacchetti di sistema, configurare l'ambiente e registrare il demone `systemd --user`.

