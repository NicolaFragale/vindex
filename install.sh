#!/usr/bin/env bash
set -e

# ==============================================================================
# Script di installazione automatica per Vindex (GUI, Servizio systemd, .desktop)
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
DESKTOP_DIR="${HOME}/.local/share/applications"
ICON_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"
SYSTEMD_USER_DIR="${HOME}/.config/systemd/user"

echo "=== Installazione di Vindex ==="

# 1. Cartelle target
mkdir -p "${BIN_DIR}"
mkdir -p "${DESKTOP_DIR}"
mkdir -p "${ICON_DIR}"
mkdir -p "${SYSTEMD_USER_DIR}"

# 2. Installazione pacchetto Python in modalità utente editable
echo "-> Installazione dei pacchetti/comandi Python (~/.local/bin)..."
python3 -m pip install --user -e "${SCRIPT_DIR}"

# 3. Icona dell'applicazione
echo "-> Installazione dell'icona dell'applicazione..."
cp "${SCRIPT_DIR}/data/icons/org.vindex.GUI.svg" "${ICON_DIR}/org.vindex.GUI.svg"

# 4. File .desktop
echo "-> Installazione del file desktop..."
cp "${SCRIPT_DIR}/data/org.vindex.GUI.desktop" "${DESKTOP_DIR}/org.vindex.GUI.desktop"
chmod +x "${DESKTOP_DIR}/org.vindex.GUI.desktop"

# Aggiornamento database desktop e cache icone se presenti i tool
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${DESKTOP_DIR}" 2>/dev/null || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "${HOME}/.local/share/icons/hicolor" 2>/dev/null || true
fi

# 5. Servizio systemd --user
echo "-> Configurazione del servizio di sistema utente (systemd --user)..."
cp "${SCRIPT_DIR}/src/daemon/vindex.service" "${SYSTEMD_USER_DIR}/vindex.service"

if command -v systemctl >/dev/null 2>&1; then
    echo "-> Ricaricamento e abilitazione al login/boot..."
    systemctl --user daemon-reload
    systemctl --user enable --now vindex.service
    echo "Stato del servizio:"
    systemctl --user status vindex.service --no-pager || true
fi

echo ""
echo "=== Installazione completata con successo! ==="
echo "1. GUI disponibile nel menu applicazioni di sistema (Vindex) o eseguibile con: vindex-gui"
echo "2. Servizio demone configurato e abilitato all'avvio: systemctl --user status vindex.service"
echo "3. Assicurati che ~/.local/bin sia nel tuo PATH (es. in ~/.bashrc o ~/.zshrc)"
