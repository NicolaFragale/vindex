#!/usr/bin/env python3
"""Conta il numero di immagini contenute in ciascuna cartella 'avatar'

definita in source_paths del profilo JSON con opzioni avanzate di ordinamento.
"""

from __future__ import annotations
import argparse
import json
import os
import sys
from pathlib import Path

IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".bmp",
    ".tiff",
    ".tif",
    ".avif",
    ".svg",
}


def count_images_in_dir(directory: Path, recursive: bool = False) -> int:
    """Conta i file immagine presenti nella cartella."""
    if not directory.is_dir():
        return 0

    count = 0
    iterator = directory.rglob("*") if recursive else directory.iterdir()
    for item in iterator:
        try:
            if item.is_file() and item.suffix.lower() in IMAGE_EXTENSIONS:
                count += 1
        except (PermissionError, OSError):
            continue
    return count


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Conta il numero di immagini in ogni cartella avatar con ordinamento personalizzabile."
    )
    parser.add_argument(
        "json_file",
        nargs="?",
        default=str(Path.home() / "archiver.json"),
        help="Percorso del file JSON del profilo (default: ~/archiver.json)",
    )

    # Criterio di ordinamento
    sort_group = parser.add_argument_group("Criterio di ordinamento")
    sort_group.add_argument(
        "--by-name",
        "-n",
        dest="sort_by",
        action="store_const",
        const="name",
        default="name",
        help="Ordina alfabeticamente per nome della cartella attore (Aaliyah, Acabella, ...) [Default]",
    )
    sort_group.add_argument(
        "--by-count",
        "-c",
        dest="sort_by",
        action="store_const",
        const="count",
        help="Ordina per numero di immagini contenute",
    )

    # Direzione dell'ordinamento
    order_group = parser.add_argument_group("Direzione ordinamento")
    order_group.add_argument(
        "--asc",
        dest="reverse",
        action="store_false",
        default=None,
        help="Ordinamento crescente (A->Z per nome, 0->9 per immagini)",
    )
    order_group.add_argument(
        "--desc",
        dest="reverse",
        action="store_true",
        default=None,
        help="Ordinamento decrescente (Z->A per nome, max->min per immagini)",
    )

    # Filtri
    filter_group = parser.add_argument_group("Filtri e opzioni")
    filter_group.add_argument(
        "--recursive",
        "-r",
        action="store_true",
        help="Cerca immagini ricorsivamente anche nelle eventuali sottocartelle di avatar/",
    )
    filter_group.add_argument(
        "--show-empty",
        action="store_true",
        help="Mostra anche le cartelle con 0 immagini o non accessibili",
    )
    filter_group.add_argument(
        "--only-empty",
        action="store_true",
        help="Mostra soltanto le cartelle avatar vuote (0 immagini)",
    )
    filter_group.add_argument(
        "--top",
        type=int,
        default=None,
        help="Mostra solo le prime N cartelle dopo l'ordinamento (es. --top 10)",
    )

    args = parser.parse_args()

    # Default intuitivo per direzione:
    # Se ordina per count -> decrescente (dai più ricchi ai più vuoti) salvo che l'utente non metta --asc
    # Se ordina per name -> crescente (A-Z) salvo che l'utente non metta --desc
    if args.reverse is None:
        if args.sort_by == "count":
            args.reverse = True  # max -> min di default per immagini
        else:
            args.reverse = False  # A -> Z di default per nomi

    json_path = Path(args.json_file).expanduser().resolve()
    if not json_path.exists():
        print(f"❌ File non trovato: {json_path}", file=sys.stderr)
        return 1

    try:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as ex:
        print(f"❌ Errore nella lettura del JSON: {ex}", file=sys.stderr)
        return 1

    source_paths = data.get("source_paths", [])
    if not source_paths:
        print("⚠️ Nessun percorso presente in 'source_paths'.")
        return 0

    records = []
    total_images = 0
    total_dirs_with_images = 0
    empty_dirs = 0
    missing_dirs = 0

    for path_str in source_paths:
        p = Path(path_str)
        parent_name = p.parent.name or p.name
        if not p.exists():
            missing_dirs += 1
            records.append({
                "count": -1,
                "name": parent_name,
                "path": path_str,
                "status": "MISSING",
            })
            continue

        count = count_images_in_dir(p, recursive=args.recursive)
        if count > 0:
            total_images += count
            total_dirs_with_images += 1
            records.append({
                "count": count,
                "name": parent_name,
                "path": path_str,
                "status": "OK",
            })
        else:
            empty_dirs += 1
            records.append({
                "count": 0,
                "name": parent_name,
                "path": path_str,
                "status": "EMPTY",
            })

    # Ordinamento
    if args.sort_by == "count":
        # Ordina per numero di immagini, a parità di conteggio per nome alfabetico
        records.sort(
            key=lambda r: (r["count"], r["name"].lower()),
            reverse=args.reverse,
        )
    else:
        # Ordina alfabeticamente per nome (case-insensitive)
        records.sort(
            key=lambda r: r["name"].lower(),
            reverse=args.reverse,
        )

    # Applicazione filtri visualizzazione
    filtered_records = []
    for r in records:
        if args.only_empty:
            if r["count"] <= 0:
                filtered_records.append(r)
        elif r["count"] > 0 or args.show_empty:
            filtered_records.append(r)

    if args.top is not None and args.top > 0:
        filtered_records = filtered_records[: args.top]

    # Stampa intestazione con info ordinamento
    sort_desc = "Numero Immagini" if args.sort_by == "count" else "Nome Cartella (Alfabetico)"
    order_desc = "Decrescente (Z->A / Max->Min)" if args.reverse else "Crescente (A->Z / Min->Max)"

    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print(f" 🖼️  Conteggio Immagini Avatar - File: {json_path.name}")
    print(f"    Ordinamento: {sort_desc} [{order_desc}]")
    print(f"    Elementi mostrati: {len(filtered_records)} / {len(source_paths)}")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print(f"{'IMMAGINI':<10} {'ATTORE / CARTELLA':<35} {'PERCORSO COMPLETO'}")
    print("──────────────────────────────────────────────────────────────────────────────────")

    for r in filtered_records:
        if r["status"] == "MISSING":
            cnt_str = "[NON TIPO]"
        else:
            cnt_str = str(r["count"])
        print(f"{cnt_str:<10} {r['name']:<35} {r['path']}")

    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print(f"📊 RIEPILOGO:")
    print(f"  • Immagini totali trovate:           {total_images}")
    print(f"  • Cartelle avatar con immagini:      {total_dirs_with_images} / {len(source_paths)}")
    if empty_dirs > 0:
        print(f"  • Cartelle avatar vuote (0 img):     {empty_dirs}")
    if missing_dirs > 0:
        print(f"  • Cartelle non raggiungibili:        {missing_dirs}")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")

    return 0


if __name__ == "__main__":
    sys.exit(main())
