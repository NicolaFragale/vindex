# Guida all'Installazione e Configurazione di Vindex (v0.2.0)

Questo documento descrive i requisiti, la procedura di installazione nel sistema (desktop, icona e comandi) e la configurazione del servizio utente `systemd --user` per l'avvio automatico al boot/login.

---

## 📋 Requisiti di Sistema

### 1. Pacchetti di Sistema per GTK4, D-Bus e Motori di Backup (`rsync`, `borg`, `tar`)

Per supportare tutti i motori di backup e tutti i metodi di compressione dell'archivio Tar (`tar.gz`, `tar.bz2`, `tar.xz`, `tar.zst`), installa i seguenti pacchetti:

Su distribuzioni basate su RPM (Fedora, RHEL):
```bash
sudo dnf install -y python3-gobject gtk4 libadwaita rsync borgbackup tar gzip bzip2 xz zstd python3-dasbus
```

Su distribuzioni basate su DEB (Ubuntu, Debian):
```bash
sudo apt update
sudo apt install -y python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 rsync borgbackup tar gzip bzip2 xz-utils zstd python3-dasbus
```

Su Arch Linux:
```bash
sudo pacman -S python-gobject gtk4 libadwaita rsync borg tar gzip bzip2 xz zstd python-dasbus
```

---

## ⚡ Installazione Rapida (Tutto Automatico)

È disponibile uno script per installare gli eseguibili, la voce nel menu desktop delle applicazioni e configurare il servizio `systemd --user`:

```bash
./install.sh
```

Lo script effettua:
1. `pip install --user -e .` (eseguibili `vindex`, `vindex-gui`, `vindex-daemon` registrati in `~/.local/bin`)
2. Copia dell'icona vettoriale in `~/.local/share/icons/hicolor/scalable/apps/org.vindex.GUI.svg`
3. Copia del file `.desktop` in `~/.local/share/applications/org.vindex.GUI.desktop`
4. Registrazione e avvio del demone utente `vindex.service` in `~/.config/systemd/user/` con `systemctl --user enable --now vindex.service`.

> **Nota sul PATH:** Assicurati che `~/.local/bin` sia nel tuo `PATH`. In caso contrario, aggiungi in `~/.bashrc` o `~/.zshrc`:
> ```bash
> export PATH="$HOME/.local/bin:$PATH"
> ```

> **Aggiornamento da v0.1.0 a v0.2.0:** Dopo l'aggiornamento del codice sorgente, riavvia il servizio utente per caricare il nuovo motore `TarEngine`:
> ```bash
> systemctl --user restart vindex.service
> ```

---

## ⚙️ Dettagli sull'Avvio e Installazione nella Home (`~`)

Linux segue lo standard XDG per le configurazioni e i binari utente nella home:
- **Servizi utente systemd:** `~/.config/systemd/user/`
- **Database storico e metadati SQLite:** `~/.local/share/vindex/history.db`
- **Desktop Entry (Menu Applicazioni):** `~/.local/share/applications/`
- **Icone:** `~/.local/share/icons/hicolor/scalable/apps/`
- **Eseguibili utente:** `~/.local/bin/`

### Avvio del Servizio al Boot / Login
Il demone è strutturato come servizio di sessione `systemd --user`.
1. Viene avviato automaticamente al login dell'utente tramite `WantedBy=default.target`.
2. Se desideri che il servizio parta al boot anche prima del login grafico (utile per server o backup headless pianificati), abilita il lingering su systemd:
   ```bash
   loginctl enable-linger $USER
   ```

### Gestione Manuale del Servizio e Verifica Versione
```bash
# Verifica versione CLI installata
vindex --version

# Avvio / Arresto / Riavvio del demone
systemctl --user start vindex.service
systemctl --user stop vindex.service
systemctl --user restart vindex.service

# Verifica dello stato del servizio
systemctl --user status vindex.service
vindex status
```

---

## 🖥️ Utilizzo dell'Interfaccia Grafica (GUI)

- **Dal Menu Applicazioni:** Cerca **"Vindex"** tra i programmi del tuo desktop environment (GNOME, KDE, ecc.).
- **Da Terminale:**
  ```bash
  vindex-gui
  ```

### Funzionalità Principali nella GUI v0.2.0
1. **Gestione Profili JSON:** carica o esporta profili completi (inclusa la configurazione dell'albero selettivo Tar) con i pulsanti **Carica Profilo...** ed **Esporta JSON...**.
2. **Scelta Motore e Compressione Tar:** selezionando **Tar Compresso** nel dropdown *Tecnologia del Motore*, compare il selettore del formato (`tar.gz`, `tar.bz2`, `tar.xz`, `tar.zst`) e il pannello **Directory Radice e Selezione Albero** sostituisce le directory standard della Home.
3. **Albero Selettivo con Switch `On/Off` (`Sì`/`No`):** espandi in modo lazy qualsiasi ramo per includere o escludere sottodirectory e singoli file; gli elementi esclusi di default (dotfiles, link hard/soft, `target`, `node_modules`, `tmp`, `old`, `doc_privati`, `lcov`, archivi compressi, `audit*`, `poc`) partono su **`No`** ma restano riattivabili singolarmente.
4. **Consultazione Report `.log`:** al termine di un backup Tar viene salvato `<snapshot_id>.log` accanto all'archivio `.tar.*`, consultabile direttamente in GUI con **Apri Ultimo Log Tar...** o dalla scheda **Ripristino Snapshot**.
