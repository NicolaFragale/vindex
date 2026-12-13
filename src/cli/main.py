"""Interfaccia a Riga di Comando (CLI) per lo strumento di backup Vindex."""

from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

# Assicura che src sia nel sys.path
_src_dir = str(Path(__file__).resolve().parent.parent)
if _src_dir not in sys.path:
    sys.path.insert(0, _src_dir)

import time
from typing import Optional
from dasbus.connection import SessionMessageBus
from dasbus.error import DBusError
from core.config import APP_VERSION
from core.db import Database
from core.logger import log_event
from daemon.service import DBUS_OBJECT_PATH, DBUS_SERVICE_NAME


def get_dbus_proxy():
    """Ottiene un proxy client D-Bus connesso a `org.vindex.BackupService` sul Session Bus.

    # Parametri
    Nessun parametro richiesto.

    # Valore di ritorno
    Oggetto proxy D-Bus se il Session Bus è raggiungibile, altrimenti `None`.
    """
    try:
        bus = SessionMessageBus()
        return bus.get_proxy(DBUS_SERVICE_NAME, DBUS_OBJECT_PATH)
    except BaseException:
        return None


def cmd_status(args: argparse.Namespace) -> int:
    """Mostra lo stato operativo corrente del demone Vindex e l'ultimo snapshot disponibile.

    # Parametri
    - `args`: Argomenti CLI analizzati da `argparse`.

    # Valore di ritorno
    `0` se il demone è raggiungibile e risponde, `1` in caso di demone spento.
    """
    _ = args
    try:
        proxy = get_dbus_proxy()
        if proxy is None:
            raise RuntimeError("Impossibile connettersi al Session Bus D-Bus.")

        state, pct, curr_file, speed, eta, active_profile = proxy.GetStatus()
        print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
        print(f" 🛡️  Vindex v{APP_VERSION} Backup Service - Stato Corrente")
        print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
        print(f"Stato:             {state}")
        if state == "RUNNING":
            print(f"Profilo Attivo:    {active_profile}")
            print(f"Avanzamento:       {pct:.1f}%")
            if speed:
                print(f"Velocità:          {speed}")
            if eta:
                print(f"Tempo Residuo:     {eta}")
            if curr_file:
                print(f"File Corrente:     {curr_file}")
        elif state == "IDLE":
            print("Nessun backup attualmente in esecuzione.")
            db = Database()
            snaps = db.list_snapshots()
            if snaps:
                latest = snaps[0]
                print(
                    f"Ultimo Snapshot:   {latest.id} [{latest.engine.value.upper()}] "
                    f"({latest.timestamp[:19]}) - Esito: {latest.status.value}"
                )
        return 0
    except (DBusError, Exception, BaseException):
        print("🔴 Il demone Vindex non è attivo (Session Bus D-Bus non raggiungibile).")
        print("   Puoi avviarlo con: systemctl --user start vindex.service")
        print("   Oppure in primo piano con: vindex daemon run")
        try:
            db = Database()
            snaps = db.list_snapshots()
            if snaps:
                latest = snaps[0]
                print(
                    f"   (Dati locali SQLite) Ultimo snapshot registrato: "
                    f"{latest.id} [{latest.engine.value.upper()} - {latest.status.value}]"
                )
        except Exception:
            pass
        return 1


def cmd_backup_start(args: argparse.Namespace) -> int:
    """Invia al demone D-Bus la richiesta di avvio backup per il profilo indicato.

    # Parametri
    - `args`: Namespace con `profile` (ID profilo) e `watch` (monitoraggio in tempo reale).

    # Valore di ritorno
    `0` in caso di avvio riuscito, `1` in caso di errore.
    """
    proxy = get_dbus_proxy()
    if proxy is None:
        print("🔴 Impossibile contattare il Session Bus D-Bus.")
        return 1

    profile_id = args.profile or "default"
    log_event("INFO", "main.cmd_backup_start", f"Richiesta CLI avvio backup per profilo '{profile_id}'.")

    try:
        success, message = proxy.StartBackup(profile_id)
        if not success:
            print(f"❌ Errore: {message}")
            return 1
        print(f"✅ {message}")

        if args.watch:
            print("Monitoraggio avanzamento in tempo reale (Ctrl+C per uscire dal monitoraggio)...")
            try:
                while True:
                    state, pct, curr_file, speed, eta, _ = proxy.GetStatus()
                    if state != "RUNNING":
                        print(f"\nOperazione conclusa con stato: {state}")
                        break
                    prog_bar = "=" * int(pct // 5) + ">" + " " * (20 - int(pct // 5))
                    sys.stdout.write(
                        f"\r[{prog_bar}] {pct:5.1f}% | {speed or '--'} | ETA: {eta or '--'} | "
                        f"{curr_file[-30:] if curr_file else ''}   "
                    )
                    sys.stdout.flush()
                    time.sleep(0.5)
            except KeyboardInterrupt:
                print("\nDisconnesso dal monitoraggio (il backup continua in background nel demone).")
        return 0
    except DBusError as ex:
        print(f"🔴 Errore D-Bus: {ex}")
        print("Verifica che il demone sia attivo (vindex status).")
        return 1


def cmd_backup_cancel(args: argparse.Namespace) -> int:
    """Invia al demone la richiesta di interruzione del backup attualmente attivo.

    # Parametri
    - `args`: Argomenti CLI analizzati da `argparse`.

    # Valore di ritorno
    `0` se l'annullamento è stato accettato, `1` altrimenti.
    """
    _ = args
    proxy = get_dbus_proxy()
    if proxy is None:
        print("🔴 Impossibile contattare il Session Bus.")
        return 1

    try:
        success, message = proxy.CancelBackup()
        if success:
            log_event("WARNING", "main.cmd_backup_cancel", "Annullamento backup richiesto da CLI.")
            print(f"🛑 {message}")
            return 0
        print(f"⚠️  {message}")
        return 1
    except DBusError as ex:
        print(f"🔴 Errore D-Bus: {ex}")
        return 1


def cmd_snapshots_list(args: argparse.Namespace) -> int:
    """Stampa la tabella formattata degli snapshot storici (`rsync`, `borg`, `tar`).

    # Parametri
    - `args`: Namespace con filtro opzionale `profile`.

    # Valore di ritorno
    Codice di uscita `0`.
    """
    proxy = get_dbus_proxy()
    snapshots_data: Optional[list] = None

    if proxy:
        try:
            raw_json = proxy.ListSnapshots(args.profile or "")
            snapshots_data = json.loads(raw_json)
        except Exception:
            pass

    if snapshots_data is None:
        db = Database()
        snaps = db.list_snapshots(args.profile if args.profile else None)
        snapshots_data = [s.to_dict() for s in snaps]

    if not snapshots_data:
        print("Nessuno snapshot registrato.")
        return 0

    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print(f"{'SNAPSHOT ID':<24} {'MOTORE':<8} {'STATO':<10} {'DURATA':<8} {'TIMESTAMP'}")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    for s in snapshots_data:
        dur = f"{s.get('duration_seconds', 0)}s"
        print(
            f"{s['id']:<24} {s['engine']:<8} {s['status']:<10} {dur:<8} {s['timestamp'][:19]}"
        )
    return 0


def cmd_profiles_list(args: argparse.Namespace) -> int:
    """Elenca tutti i profili di backup registrati nel database SQLite locale.

    # Parametri
    - `args`: Argomenti CLI analizzati da `argparse`.

    # Valore di ritorno
    Codice di uscita `0`.
    """
    _ = args
    db = Database()
    profiles = db.list_profiles()
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print(f"{'ID':<20} {'NOME':<24} {'MOTORE':<8} {'DESTINAZIONE'}")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    for p in profiles:
        print(f"{p.id:<20} {p.name:<24} {p.engine.value:<8} {p.destination_path}")
    return 0


def cmd_profiles_delete(args: argparse.Namespace) -> int:
    """Elimina un profilo di backup dal database SQLite tramite il suo ID.

    # Parametri
    - `args`: Namespace contenente `id` del profilo da rimuovere.

    # Valore di ritorno
    `0` se eliminato con successo, `1` se il profilo non esiste.
    """
    db = Database()
    prof = db.get_profile(args.id)
    if not prof:
        print(f"❌ Profilo '{args.id}' non trovato.")
        return 1
    if db.delete_profile(args.id):
        print(f"🗑️  Profilo '{args.id}' eliminato con successo dal database.")
        return 0
    print(f"❌ Impossibile eliminare il profilo '{args.id}'.")
    return 1


def cmd_restore(args: argparse.Namespace) -> int:
    """Esegue il ripristino di uno snapshot (`rsync`, `borg` o `tar`) tramite D-Bus.

    # Parametri
    - `args`: Namespace con `snapshot`, `target` e lista opzionale `files`.

    # Valore di ritorno
    `0` se il ripristino è riuscito, `1` altrimenti.
    """
    proxy = get_dbus_proxy()
    if proxy is None:
        print("🔴 Impossibile contattare il Session Bus.")
        return 1

    files = [f.strip() for f in args.files.split(",") if f.strip()] if args.files else []
    log_event(
        "INFO",
        "main.cmd_restore",
        f"Richiesta CLI ripristino snapshot '{args.snapshot}' verso '{args.target}'.",
    )
    try:
        success, message = proxy.RestoreSnapshot(args.snapshot, args.target, files)
        if success:
            print(f"✅ {message}")
            return 0
        print(f"❌ {message}")
        return 1
    except DBusError as ex:
        print(f"🔴 Errore D-Bus: {ex}")
        return 1


def cmd_logs_list(args: argparse.Namespace) -> int:
    """Mostra gli ultimi eventi operativi registrati nella tabella `logs` di SQLite.

    # Parametri
    - `args`: Namespace con `limit` (numero massimo di righe da stampare).

    # Valore di ritorno
    Codice di uscita `0`.
    """
    db = Database()
    logs = db.list_logs(limit=args.limit)
    if not logs:
        print("Nessun log registrato nel database.")
        return 0

    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print(f"{'TIMESTAMP':<20} {'LIVELLO':<8} {'SNAPSHOT ID':<20} {'MESSAGGIO'}")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    for lg in reversed(logs):
        s_id = str(lg.get("snapshot_id") or "--")
        ts = str(lg.get("timestamp", ""))[:19].replace("T", " ")
        lvl = str(lg.get("level", "INFO"))
        msg = str(lg.get("message", ""))
        print(f"{ts:<20} {lvl:<8} {s_id:<20} {msg}")
    return 0


def cmd_daemon_run(args: argparse.Namespace) -> int:
    """Avvia il demone D-Bus + server Web HTTP/WebSocket di Vindex in primo piano.

    # Parametri
    - `args`: Argomenti CLI analizzati da `argparse` (`web_host`, `web_port`, `no_web`).

    # Valore di ritorno
    Codice di uscita `0`.
    """
    from daemon.service import run_daemon

    run_daemon(
        web_host=getattr(args, "web_host", None),
        web_port=getattr(args, "web_port", None),
        no_web=bool(getattr(args, "no_web", False)),
    )
    return 0


def cmd_web_info(args: argparse.Namespace) -> int:
    """Mostra la configurazione corrente del server Web GUI (URI, porte e stato autenticazione LAN).

    # Parametri
    - `args`: Argomenti CLI analizzati da `argparse`.

    # Valore di ritorno
    Codice di uscita `0`.
    """
    _ = args
    from daemon.web_auth import get_daemon_config_path, load_web_daemon_config

    cfg = load_web_daemon_config()
    cfg_path = get_daemon_config_path()
    base_url = f"http://{cfg.host}:{cfg.port}"
    ws_url = f"ws://{cfg.host}:{cfg.port}/ws/v1/events"
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print(f" 🌐 Vindex v{APP_VERSION} — Configurazione Web GUI (Angular + @nf/tessera)")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print(f"Server Web Abilitato:  {'Sì' if cfg.enabled else 'No'}")
    print(f"URI Web GUI (SPA):     {base_url}/")
    print(f"URI Base REST API:     {base_url}/api/v1")
    print(f"URI Stream WebSocket:  {ws_url}")
    print(f"Autenticazione LAN:    {'ATTIVA (Argon2id)' if cfg.effective_auth_required else 'Disattivata (solo loopback locale)'}")
    print(f"Utente Web:            {cfg.username}")
    print(f"Password Configurata:  {'Sì' if bool(cfg.password_hash) else 'No'}")
    print(f"File Configurazione:   {cfg_path}")
    return 0


def cmd_web_set_password(args: argparse.Namespace) -> int:
    """Configura in `daemon.json` l'hash Argon2id, l'utente e il binding host/porta per la Web GUI.

    # Parametri
    - `args`: Namespace con `username`, `password`, `host`, `port` e `require_auth`.

    # Valore di ritorno
    `0` in caso di salvataggio riuscito, `1` in caso di validazione fallita.
    """
    import getpass
    from daemon.web_auth import (
        hash_password_argon2id,
        load_web_daemon_config,
        save_web_daemon_config,
    )

    cfg = load_web_daemon_config()
    if args.username:
        cfg.username = args.username.strip()
    if args.host:
        cfg.host = args.host.strip()
    if args.port:
        cfg.port = int(args.port)
    if args.require_auth is not None:
        cfg.require_auth = bool(args.require_auth)

    pwd = args.password
    if not pwd:
        pwd = getpass.getpass(f"Nuova password Web per '{cfg.username}' (min. 8 caratteri): ")
        confirm = getpass.getpass("Conferma password: ")
        if pwd != confirm:
            print("❌ Le password non coincidono.")
            return 1

    if len(pwd) < 8:
        print("❌ La password deve contenere almeno 8 caratteri.")
        return 1

    cfg.password_hash = hash_password_argon2id(pwd)
    saved_path = save_web_daemon_config(cfg)
    print(f"✅ Credenziali Argon2id e configurazione Web salvate in '{saved_path}'.")
    print(f"   URI attivo al prossimo riavvio del demone: http://{cfg.host}:{cfg.port}/")
    print("   Riavvia il servizio con: systemctl --user restart vindex.service")
    return 0


def main() -> None:
    """Configura il parser `argparse` ed esegue il sottocomando CLI richiesto dall'utente.

    # Parametri
    Nessun parametro richiesto.

    # Valore di ritorno
    Termina il processo con il codice di ritorno del sottocomando invocato.
    """
    parser = argparse.ArgumentParser(
        prog="vindex",
        description=(
            f"Vindex v{APP_VERSION}: Garante, protettore, colui che riscatta e rimette in sesto "
            "ciò che è stato danneggiato (Backup multi-motore rsync, Borg e Tar)."
        ),
    )
    parser.add_argument(
        "--version",
        "-V",
        action="version",
        version=f"Vindex v{APP_VERSION}",
        help="Mostra il numero di versione corrente ed esce",
    )
    subparsers = parser.add_subparsers(dest="subcommand", help="Comandi disponibili")

    # status
    p_status = subparsers.add_parser("status", help="Mostra lo stato corrente del demone")
    p_status.set_defaults(func=cmd_status)

    # backup
    p_backup = subparsers.add_parser("backup", help="Gestione backup")
    backup_sub = p_backup.add_subparsers(dest="backup_action")

    p_bstart = backup_sub.add_parser("start", help="Avvia una sessione di backup")
    p_bstart.add_argument("--profile", "-p", default="default", help="ID del profilo da eseguire")
    p_bstart.add_argument("--watch", "-w", action="store_true", help="Segui il progresso in tempo reale")
    p_bstart.set_defaults(func=cmd_backup_start)

    p_bcancel = backup_sub.add_parser("cancel", help="Annulla il backup in corso")
    p_bcancel.set_defaults(func=cmd_backup_cancel)

    # snapshots
    p_snaps = subparsers.add_parser("snapshots", help="Gestione snapshot")
    snaps_sub = p_snaps.add_subparsers(dest="snapshots_action")
    p_slist = snaps_sub.add_parser("list", help="Elenca gli snapshot storici")
    p_slist.add_argument("--profile", "-p", default="", help="Filtra per profilo")
    p_slist.set_defaults(func=cmd_snapshots_list)

    # profiles
    p_prof = subparsers.add_parser("profiles", help="Gestione profili")
    prof_sub = p_prof.add_subparsers(dest="profiles_action")
    p_plist = prof_sub.add_parser("list", help="Elenca i profili configurati")
    p_plist.set_defaults(func=cmd_profiles_list)
    p_pdel = prof_sub.add_parser("delete", help="Elimina un profilo")
    p_pdel.add_argument("id", help="ID del profilo da eliminare")
    p_pdel.set_defaults(func=cmd_profiles_delete)

    # logs
    p_logs = subparsers.add_parser("logs", help="Mostra i log operativi memorizzati nel database")
    p_logs.add_argument("--limit", "-n", type=int, default=50, help="Numero di eventi da mostrare")
    p_logs.set_defaults(func=cmd_logs_list)

    # restore
    p_restore = subparsers.add_parser("restore", help="Ripristino da snapshot")
    p_restore.add_argument("--snapshot", "-s", required=True, help="ID dello snapshot")
    p_restore.add_argument("--target", "-t", required=True, help="Directory di destinazione per il ripristino")
    p_restore.add_argument("--files", "-f", default="", help="Lista di file separati da virgola (opzionale)")
    p_restore.set_defaults(func=cmd_restore)

    # daemon
    p_daemon = subparsers.add_parser("daemon", help="Gestione demone in primo piano")
    daemon_sub = p_daemon.add_subparsers(dest="daemon_action")
    p_drun = daemon_sub.add_parser("run", help="Esegui il demone D-Bus + Web GUI in primo piano")
    p_drun.add_argument("--web-host", default=None, help="Host HTTP per Web GUI (default: 127.0.0.1)")
    p_drun.add_argument("--web-port", type=int, default=None, help="Porta TCP per Web GUI (default: 8765)")
    p_drun.add_argument("--no-web", action="store_true", help="Disabilita il server HTTP/WebSocket")
    p_drun.set_defaults(func=cmd_daemon_run)

    # web
    p_web = subparsers.add_parser("web", help="Configurazione Web GUI (URI, porte e autenticazione Argon2id LAN)")
    web_sub = p_web.add_subparsers(dest="web_action")
    p_winfo = web_sub.add_parser("info", help="Mostra URI, porte e stato autenticazione Web GUI")
    p_winfo.set_defaults(func=cmd_web_info)
    p_wpwd = web_sub.add_parser(
        "set-password",
        help="Imposta password Argon2id e binding host/porta per accesso Web/LAN",
    )
    p_wpwd.add_argument("--username", "-u", default="", help="Username per login Web")
    p_wpwd.add_argument("--password", "-P", default="", help="Password (se omessa viene chiesta in modo sicuro)")
    p_wpwd.add_argument("--host", default="", help="Host di binding (es. 127.0.0.1 o 0.0.0.0 per LAN)")
    p_wpwd.add_argument("--port", type=int, default=0, help="Porta TCP del server Web (default: 8765)")
    p_wpwd.add_argument(
        "--require-auth",
        dest="require_auth",
        action="store_true",
        default=None,
        help="Forza autenticazione Argon2id anche su loopback 127.0.0.1",
    )
    p_wpwd.set_defaults(func=cmd_web_set_password)

    args = parser.parse_args()
    if hasattr(args, "func"):
        sys.exit(args.func(args))
    else:
        parser.print_help()
        sys.exit(0)


if __name__ == "__main__":
    main()
