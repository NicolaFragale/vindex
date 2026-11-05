"""Command Line Interface for Vindex backup tool."""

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
from dasbus.connection import SessionMessageBus
from dasbus.error import DBusError
from core.config import get_db_path
from core.db import Database
from daemon.service import DBUS_OBJECT_PATH, DBUS_SERVICE_NAME


def get_dbus_proxy():
    try:
        bus = SessionMessageBus()
        return bus.get_proxy(DBUS_SERVICE_NAME, DBUS_OBJECT_PATH)
    except Exception:
        return None
    except BaseException:
        return None


def cmd_status(args):
    try:
        proxy = get_dbus_proxy()
        if proxy is None:
            raise RuntimeError("Impossibile connettersi al Session Bus D-Bus.")

        state, pct, curr_file, speed, eta, active_profile = proxy.GetStatus()
        print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
        print(" 🛡️  Vindex Backup Service - Stato Corrente")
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
            # Show latest snapshot from DB
            db = Database()
            snaps = db.list_snapshots()
            if snaps:
                latest = snaps[0]
                print(f"Ultimo Snapshot:   {latest.id} ({latest.timestamp}) - Esito: {latest.status.value}")
        return 0
    except (DBusError, Exception, BaseException) as ex:
        print("🔴 Il demone Vindex non è attivo (Session Bus D-Bus non raggiungibile).")
        print("   Puoi avviarlo con: systemctl --user start vindex.service")
        print("   Oppure in primo piano con: vindex daemon run")
        # Direct DB fallback report
        try:
            db = Database()
            snaps = db.list_snapshots()
            if snaps:
                latest = snaps[0]
                print(f"   (Dati locali SQLite) Ultimo snapshot registrato: {latest.id} [{latest.status.value}]")
        except Exception:
            pass
        return 1


def cmd_backup_start(args):
    proxy = get_dbus_proxy()
    if proxy is None:
        print("🔴 Impossibile contattare il Session Bus D-Bus.")
        return 1

    try:
        success, message = proxy.StartBackup(args.profile or "default")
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
                        f"\r[{prog_bar}] {pct:5.1f}% | {speed or '--'} | ETA: {eta or '--'} | {curr_file[-30:] if curr_file else ''}   "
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


def cmd_backup_cancel(args):
    proxy = get_dbus_proxy()
    if proxy is None:
        print("🔴 Impossibile contattare il Session Bus.")
        return 1

    try:
        success, message = proxy.CancelBackup()
        if success:
            print(f"🛑 {message}")
            return 0
        else:
            print(f"⚠️  {message}")
            return 1
    except DBusError as ex:
        print(f"🔴 Errore D-Bus: {ex}")
        return 1


def cmd_snapshots_list(args):
    proxy = get_dbus_proxy()
    snapshots_data = None

    if proxy:
        try:
            raw_json = proxy.ListSnapshots(args.profile or "")
            snapshots_data = json.loads(raw_json)
        except Exception:
            pass

    if snapshots_data is None:
        # Fallback direct DB read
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


def cmd_profiles_list(args):
    db = Database()
    profiles = db.list_profiles()
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print(f"{'ID':<12} {'NOME':<24} {'MOTORE':<8} {'DESTINAZIONE'}")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    for p in profiles:
        print(f"{p.id:<12} {p.name:<24} {p.engine.value:<8} {p.destination_path}")
    return 0


def cmd_restore(args):
    proxy = get_dbus_proxy()
    if proxy is None:
        print("🔴 Impossibile contattare il Session Bus.")
        return 1

    files = [f.strip() for f in args.files.split(",")] if args.files else []
    try:
        success, message = proxy.RestoreSnapshot(args.snapshot, args.target, files)
        if success:
            print(f"✅ {message}")
            return 0
        else:
            print(f"❌ {message}")
            return 1
    except DBusError as ex:
        print(f"🔴 Errore D-Bus: {ex}")
        return 1


def cmd_logs_list(args):
    db = Database()
    logs = db.list_logs(limit=args.limit)
    if not logs:
        print("Nessun log registrato nel database.")
        return 0

    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print(f"{'TIMESTAMP':<20} {'LIVELLO':<8} {'SNAPSHOT ID':<20} {'MESSAGGIO'}")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    for lg in reversed(logs):
        s_id = lg.get("snapshot_id") or "--"
        ts = lg.get("timestamp", "")[:19].replace("T", " ")
        lvl = lg.get("level", "INFO")
        msg = lg.get("message", "")
        print(f"{ts:<20} {lvl:<8} {s_id:<20} {msg}")
    return 0


def cmd_daemon_run(args):
    from daemon.service import run_daemon
    run_daemon()
    return 0


def main():
    parser = argparse.ArgumentParser(
        prog="vindex",
        description="Vindex: Garante, protettore, colui che riscatta e rimette in sesto ciò che è stato danneggiato.",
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
    p_drun = daemon_sub.add_parser("run", help="Esegui il demone D-Bus in primo piano")
    p_drun.set_defaults(func=cmd_daemon_run)

    args = parser.parse_args()
    if hasattr(args, "func"):
        sys.exit(args.func(args))
    else:
        parser.print_help()
        sys.exit(0)


if __name__ == "__main__":
    main()
