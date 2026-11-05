# Guida all'Installazione e Configurazione di Vindex

Questo documento descrive i prerequisiti di sistema, i passaggi di installazione e la procedura per attivare il servizio in background `systemd --user`.

---

## 📋 Requisiti di Sistema

### 1. Sistema Operativo e Pacchetti di Base
- Linux (distribuzione con systemd e sessione D-Bus, es. Fedora, Ubuntu, Debian, Arch Linux).
- **Python 3.10+** (incluso modulo `venv`).
- **rsync** (presente di default o installabile tramite gestore pacchetti).
- **borgbackup** (opzionale ma consigliato per il motore di deduplicazione a blocchi).

### 2. Pacchetti Desktop per GTK4 e D-Bus
Su distribuzioni basate su RPM (Fedora, RHEL):
```bash
sudo dnf install -y python3-gobject gtk4 libadwaita rsync borgbackup python3-dasbus
```

Su distribuzioni basate su DEB (Ubuntu, Debian):
```bash
sudo apt update
sudo apt install -y python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 rsync borgbackup python3-dasbus
```

Su Arch Linux:
```bash
sudo pacman -S python-gobject gtk4 libadwaita rsync borg python-dasbus
```

---

## 🛠️ Installazione del Progetto

### 1. Clonazione del repository
```bash
git clone https://github.com/tuo-username/vindex.git
cd vindex
```

### 2. Configurazione dell'ambiente Python
Per mantenere l'integrazione nativa con i binding di sistema PyGObject (`gi`), si consiglia di installare in modalità editable con accesso ai pacchetti di sistema se si usa un virtualenv:
```bash
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
pip install -e .
```
Oppure installazione locale utente:
```bash
pip install --user -e .
```

---

## ⚙️ Configurazione del Servizio `systemd --user`

Vindex adotta un'architettura client-demone. Per consentire al servizio di rimanere attivo in background e gestire backup pianificati e on-demand indipendentemente dall'apertura della GUI:

### 1. Creazione della directory per le unit utente
```bash
mkdir -p ~/.config/systemd/user/
```

### 2. Copia o symlink della unit file
```bash
cp src/daemon/vindex.service ~/.config/systemd/user/
```

Se hai installato Vindex in un percorso personalizzato o virtualenv, modifica la riga `ExecStart` nel file `~/.config/systemd/user/vindex.service` inserendo il percorso assoluto all'eseguibile `vindex-daemon` (es. `/home/username/.local/bin/vindex-daemon` o `/home/username/Progetti/tools/vindex/.venv/bin/vindex-daemon`).

### 3. Ricaricamento e avvio del servizio
```bash
systemctl --user daemon-reload
systemctl --user enable --now vindex.service
```

### 4. Verifica dello stato
```bash
systemctl --user status vindex.service
```

---

## 🚀 Utilizzo

### Tramite Interfaccia a Riga di Comando (CLI)
```bash
# Mostra lo stato del demone e del backup corrente
vindex status

# Avvia un backup con il profilo di default
vindex backup start

# Elenca gli snapshot memorizzati nel database SQLite
vindex snapshots list

# Annulla un backup in corso
vindex backup cancel
```

### Tramite Interfaccia Grafica (GUI)
```bash
vindex-gui
```
L'interfaccia si connetterà automaticamente al demone attivo tramite D-Bus. Se il demone non è attivo, l'interfaccia offrirà la possibilità di avviarlo on-demand.

