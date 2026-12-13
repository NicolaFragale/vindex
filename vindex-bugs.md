# Vindex — Bug e Migliorie da Implementare

**Data osservazione:** 2026-12-13  
**Scenario riprodotto:** Backup della directory `/home/nicola/.lmstudio` (modelli AI locali, decine di GB) tramite motore `rsync` verso chiavetta/partizione Ventoy (`/run/media/nicola/Ventoy/modelli ai/lmstudio`, filesystem `exFAT`/`FAT`).

---

## 1. Deadlock di `rsync` per pipe `stdout`/`stderr` satura
- **Sintomo:** Il backup si è bloccato dopo `1,4 GB` copiati; i 3 processi `rsync` sono rimasti per oltre 1 ora in stato `S` (*sleeping*) con `0:01` di CPU e nessun log emesso. Dopo `kill`, il demone ha scaricato di colpo una raffica di errori.
- **Causa probabile:** `rsync` viene lanciato con `--info=progress2` e `-aHAX`; su `exFAT`/`FAT`, `stderr` si riempie di errori di permessi/symlink/xattr e satura il buffer della pipe (64 KB) se il demone non drena concorrentemente sia `stdout` sia `stderr`.
- **Fix richiesto:**
  - Leggere `stdout` e `stderr` in modo concorrente/non bloccante (thread dedicati o `asyncio.create_subprocess_exec` con `readline` su entrambi gli stream, oppure `stderr=subprocess.STDOUT` gestito in streaming).
  - Non usare mai `proc.wait()` con `PIPE` senza drenaggio continuo.

## 2. Rilevamento automatico del filesystem di destinazione e adattamento flag `rsync`
- **Sintomo:** `rsync` viene lanciato con `-aHAX --no-owner --no-group --delete --numeric-ids` anche verso partizioni `exFAT`/`vfat`/`ntfs`, generando errori come:
  - `symlink ".../libvulkan.so.1" -> "libvulkan.so.1.3.204" failed: Operation not permitted (1)`
  - Fallimento di hard-link (`-H`), ACL (`-A`), xattr (`-X`) e permessi POSIX.
- **Fix richiesto:**
  - Quando l'utente seleziona la destinazione nella GUI e/o prima di avviare il job nel demone, rilevare il tipo di filesystem (es. `findmnt -n -o FSTYPE -T <dest>` o `/proc/mounts`).
  - **Adattamento automatico dei flag:**
    - Su `ext4`/`btrfs`/`xfs`/`zfs`: mantenere `-aHAX --link-dest=...` (snapshot ad hard-link).
    - Su `exfat`/`vfat`/`ntfs`: disabilitare automaticamente `-H`, `-A`, `-X`, `-p`, `-o`, `-g` e gestire i symlink con `--copy-links` (`-L`) o `--no-links` (con avviso esplicito all'utente nella GUI).
    - Su `vfat` (FAT32): avvisare preventivamente se nella sorgente esistono file `> 4 GB` (limite fisico del filesystem).

## 3. Barra di avanzamento della GUI sempre ferma a 0%
- **Sintomo:** Durante tutto il backup la barra di avanzamento in `VindexWindow` è rimasta a `0%` senza mai aggiornarsi.
- **Causa probabile:** `rsync --info=progress2` aggiorna la riga usando `\r` (*carriage return*) anziché `\n`; un `readline()` standard non riceve nulla finché non arriva `\n` o EOF.
- **Fix richiesto:**
  - Leggere lo stream suddividendo sia su `\r` sia su `\n`.
  - Parsare percentuale, byte trasferiti, velocità e ETA da `--info=progress2` e pubblicarli regolarmente su D-Bus / stato del demone affinché `_poll_daemon_status` aggiorni la barra di avanzamento e il log live nella GUI.

## 4. Gestione strutturata di errori, eccezioni e trasferimenti parziali
- **Sintomo:** Errori di `rsync` (es. symlink non supportati, file saltati, exit code `23` *partial transfer*) non vengono intercettati né mostrati in modo chiaro nella GUI.
- **Fix richiesto:**
  - Distinguere esplicitamente gli exit code `rsync` (`0` successo, `23`/`24` completato con avvisi/file saltati, altri codici = errore bloccante).
  - Gestire in modo pulito: disco pieno (`ENOSPC`), disconnessione USB/mount perso, permessi negati, symlink non supportati, file > 4 GB su FAT32.
  - Mostrare nella GUI un riepilogo finale chiaro (es. *"Completato con N avvisi — vedi dettagli"* invece di silenzio o stato generico).

## 5. Motore BorgBackup su `exFAT`/`FAT32` e file già compressi (es. modelli AI)
- **Vantaggio rispetto a `rsync` su `exFAT`/`FAT32`:** Borg incapsula tutti i metadati POSIX (symlink, permessi, ACL, xattr, hard-link) all'interno dei propri segmenti binari (~500 MB), quindi non soffre di errori `Operation not permitted` sui symlink né del limite 4 GB di `FAT32`.
- **Migliorie richieste in Vindex per Borg:**
  - **Avviso filesystem senza journaling (`vfat`/`exfat`)**: quando l'utente sceglie una destinazione `exFAT`/`FAT32` per un repository Borg, mostrare un avviso chiaro nella GUI sull'assenza di journaling e sulla necessità di rimuovere/smontare in sicurezza il disco a fine backup (e proporre `ext4` per backup critici Linux).
  - **Opzione compressione configurabile (`--compression none` / `auto,lz4` / `zstd`)**: per cartelle contenenti file già compressi o binari incomprimibili (es. modelli AI `.gguf`/`.safetensors`, video, archivi), consentire di selezionare `--compression none` (o `auto,lz4` di default) per evitare sprechi di CPU e rallentamenti.
  - **Progress bar live anche per Borg**: usare `--progress --log-json` con lettura non bloccante per aggiornare la barra di avanzamento della GUI in tempo reale.
