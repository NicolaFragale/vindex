# Guida all'Installazione e Configurazione di Vindex (v0.3.0)

Questo documento descrive i requisiti di sistema, la procedura di installazione automatica (CLI, GUI desktop GTK4, Web GUI Angular + `@nf/tessera` e servizio `systemd --user`), la configurazione di **URI e porte** e l'abilitazione dell'accesso protetto **Argon2id** in rete locale (LAN).

---

## 📋 Requisiti di Sistema

### 1. Pacchetti di Sistema (Python, HTTP/WebSocket, GTK4, D-Bus e Motori di Backup)

Per supportare il demone unificato (D-Bus + server Web `aiohttp` + Argon2id `cryptography`), la GUI GTK4 e tutti i motori di backup (`rsync`, `borg`, `tar.gz`, `tar.bz2`, `tar.xz`, `tar.zst`), installa i seguenti pacchetti:

Su distribuzioni basate su RPM (Fedora, RHEL):
```bash
sudo dnf install -y python3-gobject gtk4 libadwaita rsync borgbackup tar gzip bzip2 xz zstd python3-dasbus python3-aiohttp python3-cryptography nodejs npm
```

Su distribuzioni basate su DEB (Ubuntu, Debian):
```bash
sudo apt update
sudo apt install -y python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 rsync borgbackup tar gzip bzip2 xz-utils zstd python3-dasbus python3-aiohttp python3-cryptography nodejs npm
```

Su Arch Linux:
```bash
sudo pacman -S python-gobject gtk4 libadwaita rsync borg tar gzip bzip2 xz zstd python-dasbus python-aiohttp python-cryptography nodejs npm
```

> **Nota su `@nf/tessera`:** Per ricompilare dai sorgenti TypeScript il frontend in `web/`, assicurati che la libreria NovaForgers `@nf/tessera` sia presente nella directory sorella `../tessera` (`/home/nicola/Progetti/NovaForgers/tessera`). Se il bundle `web/dist/vindex-web/browser` è già compilato, Node.js non è richiesto a runtime dal demone.

---

## ⚡ Installazione Rapida (Tutto Automatico)

Esegui dalla radice del repository:

```bash
./install.sh
```

Lo script effettua automaticamente:
1. Installazione editable del pacchetto Python (`vindex`, `vindex-gui`, `vindex-daemon` in `~/.local/bin`).
2. Compilazione di produzione della Web GUI Angular + `@nf/tessera` in `web/dist/vindex-web/browser`.
3. Installazione dell'icona vettoriale (`~/.local/share/icons/hicolor/scalable/apps/org.vindex.GUI.svg`) e del launcher `~/.local/share/applications/org.vindex.GUI.desktop`.
4. Registrazione e riavvio automatico del demone utente `vindex.service` (`systemd --user`), che attiva sia il servizio D-Bus sia la Web GUI su **`http://127.0.0.1:8765/`**.

> **Nota sul PATH:** Assicurati che `~/.local/bin` sia nel tuo `PATH`:
> ```bash
> export PATH="$HOME/.local/bin:$PATH"
> ```

---

## 🌐 URI, Porte e Configurazione della Web GUI

### 1. Riferimento Completo URI e Porte

In produzione **non esiste un secondo servizio da avviare**: è lo stesso processo `vindex-daemon` (`vindex.service`) a servire la Web GUI compilata, le API REST e lo stream WebSocket sulla porta predefinita **`8765`**.

| Risorsa | Host Default | Porta Default | URI Completo | Descrizione |
| :--- | :---: | :---: | :--- | :--- |
| **Web GUI (SPA Browser)** | `127.0.0.1` | **`8765`** | **`http://127.0.0.1:8765/`** | Interfaccia Web completa Angular + `@nf/tessera` |
| **Stato Demone & Motori** | `127.0.0.1` | **`8765`** | `http://127.0.0.1:8765/api/v1/status` | Stato operativo, avanzamento e binari installati |
| **Cataloghi Lingue (i18n)** | `127.0.0.1` | **`8765`** | `http://127.0.0.1:8765/api/v1/i18n/{lang}` | Cataloghi JSON condivisi (`it`, `en`) |
| **API REST Profili & Tar** | `127.0.0.1` | **`8765`** | `http://127.0.0.1:8765/api/v1/profiles` | CRUD profili, `/api/v1/fs/browse`, `/api/v1/tar/*` |
| **API REST Snapshot & Log** | `127.0.0.1` | **`8765`** | `http://127.0.0.1:8765/api/v1/snapshots` | Storico snapshot, report `.log` e ripristino |
| **Stream Eventi Live** | `127.0.0.1` | **`8765`** | **`ws://127.0.0.1:8765/ws/v1/events`** | Canale WebSocket push in tempo reale |
| **Dev Server Angular** *(opz.)* | `127.0.0.1` | **`4200`** | **`http://127.0.0.1:4200/`** | Solo per sviluppo frontend live (`ng serve`) |

Puoi verificare in qualsiasi momento la configurazione attiva con:
```bash
vindex web info
```

### 2. Personalizzazione Porta o Esposizione in Rete Locale (LAN) con Argon2id

La configurazione di rete del server Web è salvata in **`~/.config/vindex/daemon.json`** (con permessi `0600`).

- **Modalità Locale (Predefinita — `127.0.0.1:8765`):** accessibile esclusivamente dal browser sulla stessa macchina, senza richiesta di password.
- **Modalità Rete Locale / LAN (`0.0.0.0:8765` o IP specifico):** non appena l'host è diverso da loopback (`127.0.0.1` / `localhost` / `::1`), Vindex **attiva automaticamente l'autenticazione obbligatoria Argon2id**.

Per abilitare l'accesso LAN (o cambiare la porta predefinita, es. `9090`):
```bash
# Configura username, hash Argon2id della password, host e porta in ~/.config/vindex/daemon.json
vindex web set-password --username nicola --host 0.0.0.0 --port 8765

# Riavvia il demone per applicare il nuovo binding
systemctl --user restart vindex.service
```
Se sul sistema è attivo un firewall (`firewalld` o `ufw`), apri la porta TCP scelta solo sulla tua rete locale:
```bash
# Esempio Fedora (firewalld)
sudo firewall-cmd --add-port=8765/tcp --permanent && sudo firewall-cmd --reload

# Esempio Ubuntu/Debian (ufw)
sudo ufw allow 8765/tcp
```

### 3. Override Temporaneo da Riga di Comando o Variabili d'Ambiente

Quando avvii il demone manualmente in foreground, puoi sovrascrivere host e porta o disabilitare il server Web:
```bash
# Avvio manuale su porta custom 9000
vindex daemon run --web-host 127.0.0.1 --web-port 9000

# Oppure direttamente tramite il binario del demone
vindex-daemon --web-host 127.0.0.1 --web-port 8765

# Disabilitazione completa del server HTTP/WebSocket (solo D-Bus)
vindex-daemon --no-web
```
Sono supportate anche le variabili d'ambiente `VINDEX_WEB_HOST`, `VINDEX_WEB_PORT` e `VINDEX_NO_WEB=1`.

### 4. Modalità Sviluppo Live Frontend Angular (`http://127.0.0.1:4200`)

Se stai modificando i componenti TypeScript/SCSS in `web/src/`:
1. Assicurati che `vindex-daemon` sia attivo su `127.0.0.1:8765` (`systemctl --user start vindex.service`).
2. Avvia il dev server Angular con proxy automatico (`web/proxy.conf.json`) verso `:8765`:
   ```bash
   cd web
   npm start
   ```
3. Apri **`http://127.0.0.1:4200/`** nel browser. Al termine delle modifiche, rigenera il bundle statico servito dal demone con `npm run build`.

---

## ⚙️ Percorsi XDG e Gestione Servizio `systemd --user`

Vindex rispetta lo standard XDG nella Home dell'utente:
- **Configurazione Web/Auth (`daemon.json`) e preferenze lingua (`ui_settings.json`):** `~/.config/vindex/`
- **Database storico e metadati SQLite (WAL):** `~/.local/share/vindex/history.db`
- **Unit utente systemd:** `~/.config/systemd/user/vindex.service`
- **Desktop Entry & Icona SVG:** `~/.local/share/applications/org.vindex.GUI.desktop` e `~/.local/share/icons/hicolor/scalable/apps/org.vindex.GUI.svg`
- **Eseguibili utente:** `~/.local/bin/{vindex,vindex-gui,vindex-daemon}`

### Avvio Automatico al Boot (Server / Headless)
Il servizio `vindex.service` parte automaticamente al login utente. Per avviarlo già al boot della macchina anche senza sessione grafica aperta (molto utile per usare Vindex da browser via Web GUI):
```bash
loginctl enable-linger $USER
```

### Comandi Utili di Gestione e Log
```bash
# Verifica versione e configurazione Web
vindex --version
vindex status
vindex web info

# Gestione servizio systemd --user
systemctl --user start vindex.service
systemctl --user stop vindex.service
systemctl --user restart vindex.service
systemctl --user status vindex.service

# Monitoraggio log strutturati in tempo reale (YYYY-MM-DD HH:MM:SS LEVEL [Contesto] messaggio)
journalctl --user -u vindex.service -f
journalctl --user -t org.vindex.GUI.desktop -f
```
