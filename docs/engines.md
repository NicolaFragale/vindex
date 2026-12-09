# Approfondimento sui Motori di Backup - Vindex (v0.2.0)

Vindex implementa un'architettura **Multi-Engine** con tre motori complementari:
1. **`RsyncEngine`** per snapshot ad hard-link immediatamente navigabili da file manager.
2. **`BorgEngine`** per deduplicazione a blocchi variabili (FastCDC) e crittografia.
3. **`TarEngine`** per archivi compressi standard (`.tar.gz`, `.tar.bz2`, `.tar.xz`, `.tar.zst`) con selezione ricorsiva ad albero e generazione di report `.log`.

---

## 1. Motore A: `RsyncEngine` (Snapshot ad Hard-Link)

### 1.1 Meccanismo degli Hard-Link Incrementali (`--link-dest`)
1. Al primo backup (`snap-YYYYMMDD-HHMMSS`), `rsync` copia i file in una directory temporanea `.incomplete-snap-*` e al completamento la rinomina atomicamente in:
   ```text
   <destinazione>/snapshots/snap-20261209-100000/
   ```
2. Ai backup successivi, `RsyncEngine` individua l'ultimo snapshot valido e invoca `rsync` con `--link-dest`:
   ```bash
   rsync -aHAX --no-owner --no-group --delete --numeric-ids --info=progress2 \
     --exclude-from=<exclude_file> \
     --link-dest=<destinazione>/snapshots/snap-20261209-100000 \
     <sorgenti...> <destinazione>/snapshots/.incomplete-snap-20261209-120000
   ```
3. I file invariati condividono lo stesso *inode* dello snapshot precedente (**0 byte aggiuntivi**), mentre i file eliminati nella sorgente non compaiono nel nuovo snapshot pur restando intatti negli snapshot storici.

### 1.2 Ripristino
- Copia diretta tramite `rsync -aHAX` dell'intero snapshot o del sottoinsieme `file_list` verso la cartella di destinazione scelta.

---

## 2. Motore B: `BorgEngine` (Content-Defined Chunking)

### 2.1 Deduplicazione CAS e Avanzamento JSON
1. **Suddivisione in chunk (FastCDC/Buzhash):** ogni file viene suddiviso dinamicamente in blocchi indirizzati tramite hash crittografico; i blocchi già noti al repository non vengono riscritti.
2. **Creazione Archivio:**
   ```bash
   borg create --json --progress \
     --exclude-from=<exclude_file> \
     <destinazione>/borg_repo::snap-20261209-120000 <sorgenti...>
   ```
3. **Monitoraggio e Ripristino:** lo stream JSON `archive_progress` su `stderr` aggiorna la barra di avanzamento via D-Bus; il ripristino avviene tramite `borg extract`.

---

## 3. Motore C: `TarEngine` (Archivio Compresso Selettivo ad Albero)

### 3.1 Formati di Compressione Supportati
Il metodo di compressione è configurabile nel profilo (`profile.options["tar_compression"]`) e tramite il dropdown dedicato nella GUI:

| Codice | Estensione | Flag GNU `tar` | Binario Richiesto | Caratteristiche |
| :--- | :--- | :--- | :--- | :--- |
| `gz` | `.tar.gz` | `-z` | `gzip` | Rapido, massima compatibilità universale |
| `bz2` | `.tar.bz2` | `-j` | `bzip2` | Alta compressione classica a blocchi Burrows-Wheeler |
| `xz` | `.tar.xz` | `-J` | `xz` | Massimo rapporto di compressione (LZMA2) |
| `zst` | `.tar.zst` | `--zstd` | `zstd` | Velocità molto elevata ed eccellente compressione |

### 3.2 Selezione Gerarchica ad Albero e Manifesto Deterministico
1. L'utente seleziona una **directory radice** e personalizza l'albero tramite switch `On/Off` (`Sì`/`No`):
   - Attivando/disattivando un ramo padre, tutti i figli ereditano ricorsivamente lo stato.
   - Disattivando singoli figli o sotto-rami, i padri restano `ON` finché almeno un discendente è `ON`, e passano automaticamente a `OFF` se tutti i figli vengono disattivati.
2. Prima di lanciare `tar`, `TarTreeSelection.build_walk_plan()` esplora la radice con `os.walk(..., topdown=True, followlinks=False)` **potando in-place** tutte le sottodirectory con switch `OFF` (evitando qualsiasi scansione inutile di cartelle pesanti come `node_modules` o `target`).
3. I percorsi inclusi vengono scritti separati da byte `NUL` (`\0`) in un manifesto temporaneo e passati a GNU `tar`:
   ```bash
   tar --create <flag_compressione> --verbose \
     --file <destinazione>/snapshots/.incomplete-snap-ID.tar.<ext> \
     -C <parent_della_radice> \
     --no-recursion --null --verbatim-files-from -T <manifest_path>
   ```
   L'uso combinato di `--no-recursion --null --verbatim-files-from` garantisce:
   - inclusione esatta delle sole voci approvate dall'albero (preservando permessi e `mtime` delle directory intermedie),
   - immunità totale a caratteri speciali, spazi, asterischi o parentesi nei nomi dei file,
   - calcolo accurato in tempo reale di percentuale (`0%` → `100%`), velocità (`MB/s`) ed `ETA`.

### 3.3 Report `.log` Finale Accanto all'Archivio
Al termine di ogni backup Tar, `TarEngine` genera in `<destinazione>/snapshots/<snapshot_id>.log` un rapporto completo contenente:
- Intestazione riepilogativa (profilo, formato `tar.<ext>`, esito, radice sorgente, percorso archivio, durata, conteggio file/cartelle, dimensione originale vs dimensione compressa e rapporto di compressione).
- Registro cronologico strutturato (`YYYY-MM-DD HH:MM:SS LEVEL [TarEngine.backup] ...`).
- Elenco puntuale di tutti i **rami e file esclusi** (`[OFF]`, distinguendo esclusioni manuali, `[escluso di default]`, `[soft-link escluso di default]` e `[hard-link escluso di default]`).
- Elenco puntuale di tutti gli **elementi inclusi** (`[ON]`).

### 3.4 Procedura di Ripristino con Tar
- Estrazione automatica multi-formato tramite GNU `tar`:
  ```bash
  tar --extract --file <destinazione>/snapshots/snap-ID.tar.<ext> -C <cartella_di_ripristino> [percorsi_opzionali]
  ```

---

## 4. Esclusioni Predefinite, Link e Dotfiles

A partire da **Vindex v0.2.0**, la politica predefinita privilegia backup puliti, privi di artefatti ricompilabili, dipendenze scaricabili, link ambigui o dati riservati/temporanei (`include_hidden = False`):

1. **File e cartelle nascosti (`.`):** esclusi di default (es. `.git`, `.config`, `.env`, `.cache`, `.venv`). Possono essere abilitati globalmente tramite lo switch *Dotfiles* oppure singolarmente nell'albero Tar.
2. **Link simbolici e fisici (`soft-link` e `hard-link`):** nell'albero Tar ogni collegamento simbolico (`S_ISLNK`) e ogni file regolare con più riferimenti inode (`st_nlink > 1`) parte automaticamente impostato su **`No` (`OFF`)**.
3. **Build, dipendenze e cache:** `target`, `node_modules`, `bower_components`, `venv`, `.venv`, `__pycache__`, `__pypackages__`, `build`, `dist`, `out`, `CMakeFiles`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.tox`, `.nox`, `.parcel-cache`, `.next`, `.nuxt`, `.svelte-kit`, `.gradle`, `.terraform`, `.thumbnails`.
4. **Temporanei e copie obsolete:** cartelle `tmp`, `temp`, `old`, `bak`, `Trash`, `lost+found` e file `*.tmp`, `*.temp`, `*.bak`, `*.old`, `*.swp`, `*.swo`, `*~`, `*.pyc`, `*.pyo`.
5. **Documenti privati:** `doc_privati`, `docs_privati`, `doc-privati`, `documenti_privati`, `private_doc`, `private_docs`, `privato`, `privati`, `private`, `*doc*privat*`, `*privat*doc*`.
6. **Copertura test `lcov`:** `lcov`, `lcov-report`, `lcov_report`, `htmlcov`, `lcov*`, `*.lcov`, `*lcov*.info`.
7. **Audit e Proof-of-Concept:** `audit*` e `poc`, `pocs`, `poc_*`, `poc-*`, `poc.*`.
8. **Archivi già compressi:** `*.zip`, `*.7z`, `*.7zip`, `*.rar`, `*.tar`, `*.tar.gz`, `*.tgz`, `*.tar.bz2`, `*.tbz`, `*.tbz2`, `*.tar.xz`, `*.txz`, `*.tar.zst`, `*.tzst`, `*.gz`, `*.bz2`, `*.xz`, `*.zst`, `*.lz4`, `*.lzma`, `*.cab`, `*.arj`, `*.z`.
