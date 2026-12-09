#!/usr/bin/python3

import glob, os, sys
from pathlib import Path
sys.path.insert(0, 'src')
from core.db import Database
from core.models import Profile, EngineType

paths_to_scan = [
    '/home/nicola/dwhelper/download',
    '/run/media/nicola/home_backup/nicola/dwhelper'
]

avatar_dirs = []
for base in paths_to_scan:
    if os.path.exists(base):
        matches = [p for p in glob.glob(f'{base}/*/avatar') if os.path.isdir(p)]
        avatar_dirs.extend(matches)
        print(f'Trovate {len(matches)} cartelle avatar in {base}')
    else:
        print(f'Avviso: Percorso {base} al momento non accessibile.')

if not avatar_dirs:
    print('Nessuna cartella avatar trovata. Assicurati che il disco sia montato!')
    sys.exit(1)

# Definisci dove salvare il backup
backup_dest = os.path.expanduser('~/Backup_Avatar')

prof = Profile(
    id='avatar_archiver',
    name='Avatar Archiver',
    engine=EngineType.RSYNC,
    source_paths=sorted(list(set(avatar_dirs))),
    destination_path=backup_dest,
    include_hidden=True
)

db = Database()
db.save_profile(prof)
print(f'✅ Creato profilo \"avatar_archiver\" con {len(prof.source_paths)} cartelle avatar!')
print(f'Destinazione impostata: {backup_dest}')
