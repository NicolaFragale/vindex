#!/usr/bin/env bash
set -e

# ==============================================================================
# Script di installazione automatica per Vindex (CLI, GTK4, Web GUI, systemd)
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
DESKTOP_DIR="${HOME}/.local/share/applications"
ICON_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"
SYSTEMD_USER_DIR="${HOME}/.config/systemd/user"
WEB_DIR="${SCRIPT_DIR}/web"

echo "=== Installazione di Vindex (CLI + GTK4 + Web GUI Angular/@nf/tessera) ==="

# 1. Cartelle target
mkdir -p "${BIN_DIR}"
mkdir -p "${DESKTOP_DIR}"
mkdir -p "${ICON_DIR}"
mkdir -p "${SYSTEMD_USER_DIR}"

# 2. Installazione pacchetto Python in modalità utente editable
echo "-> Installazione dei pacchetti/comandi Python (~/.local/bin)..."
python3 -m pip install --user --no-build-isolation --no-deps -e "${SCRIPT_DIR}" 2>/dev/null \
    || python3 -m pip install --user -e "${SCRIPT_DIR}"

# 3. Compilazione Web GUI Angular + @nf/tessera (se presente toolchain Node/Angular)
if [ -d "${WEB_DIR}" ] && command -v node >/dev/null 2>&1; then
    echo "-> Preparazione e build della Web GUI Angular + @nf/tessera..."
    if [ ! -e "${WEB_DIR}/node_modules" ]; then
        if [ -d "${SCRIPT_DIR}/../tessera/apps/widget-factory/node_modules" ]; then
            ln -sfn "../../tessera/apps/widget-factory/node_modules" "${WEB_DIR}/node_modules"
        elif command -v npm >/dev/null 2>&1; then
            (cd "${WEB_DIR}" && npm install)
        fi
    fi
    if [ -x "${WEB_DIR}/node_modules/.bin/ng" ]; then
        (cd "${WEB_DIR}" && CI=1 ./node_modules/.bin/ng build --watch=false </dev/null)
    elif command -v ng >/dev/null 2>&1; then
        (cd "${WEB_DIR}" && CI=1 ng build --watch=false </dev/null)
    fi
fi

# 4. Icona dell'applicazione
echo "-> Installazione dell'icona dell'applicazione..."
cp "${SCRIPT_DIR}/data/icons/org.vindex.GUI.svg" "${ICON_DIR}/org.vindex.GUI.svg"

# 5. File .desktop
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

# 6. Servizio systemd --user
echo "-> Configurazione del servizio di sistema utente (systemd --user)..."
cp "${SCRIPT_DIR}/src/daemon/vindex.service" "${SYSTEMD_USER_DIR}/vindex.service"

if command -v systemctl >/dev/null 2>&1; then
    echo "-> Ricaricamento e riavvio al login/boot..."
    systemctl --user daemon-reload
    systemctl --user enable vindex.service
    systemctl --user restart vindex.service
    echo "Stato del servizio:"
    systemctl --user status vindex.service --no-pager || true
fi

echo ""
echo "=== Installazione completata con successo! ==="
echo "1. GUI Desktop GTK4 disponibile nel menu applicazioni (Vindex) o eseguibile con: vindex-gui"
echo "2. Web GUI Browser servita dal demone su: http://127.0.0.1:8765/"
echo "   (API REST: http://127.0.0.1:8765/api/v1/status | WebSocket: ws://127.0.0.1:8765/ws/v1/events)"
echo "3. Servizio demone attivo: systemctl --user status vindex.service"
echo "4. Assicurati che ~/.local/bin sia nel tuo PATH (es. in ~/.bashrc o ~/.zshrc)"
