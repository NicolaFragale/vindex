# Approfondimento sui Motori di Backup - Vindex

Vindex implementa un'architettura **Dual-Engine** che combina la semplicità e l'ispezionabilità immediata di `rsync` con le prestazioni avanzate e la sicurezza crittografica di `BorgBackup`. Questo documento spiega in dettaglio il funzionamento interno dei due motori, i comandi utilizzati, la gestione delle cancellazioni e le strategie di ripristino.

---

## 1. Motore A: `RsyncEngine` (Snapshot ad Hard-Link)

### 1.1 Il Meccanismo degli Hard-Link Incrementali
Un approccio classico e collaudato (reso celebre da utility storiche come *rsnapshot* e dal backend iniziale di macOS Time Machine) per ottenere snapshot completi senza duplicare inutilmente spazio su disco è l'uso dell'opzione `--link-dest` di `rsync`.

#### Funzionamento:
1. Al primo backup (`Snapshot 1`), `rsync` copia tutti i file nella directory di destinazione:
   ```
   /destinazione/snap-20261101-100000/
   ```
2. Al backup successivo (`Snapshot 2`), il demone individua lo snapshot precedente più recente e passa a rsync il parametro `--link-dest`:
   ```bash
   rsync -aHAX --delete --info=progress2 \
     --link-dest=/destinazione/snap-20261101-100000 \
     /sorgente/ /destinazione/snap-20261102-100000/
   ```
3. **Cosa fa il filesystem:**
   - Per ciascun file nella sorgente che **non è stato modificato** rispetto allo snapshot precedente, rsync **non copia i dati**, ma crea un **hard-link** (un puntatore allo stesso *inode* sul disco). Spazio occupato: **0 byte aggiuntivi**.
   - Per i file nuovi o modificati, rsync scrive i nuovi dati.
   - Per i file che sono stati cancellati nella sorgente, non viene creato alcun link nello `Snapshot 2`. Nello `Snapshot 1`, tuttavia, il file continua ad esistere regolarmente perché il suo inode ha un link counter pari ad almeno 1.

### 1.2 Parsing dell'output in tempo reale
Rsync supporta il flag `--info=progress2`, che stampa una singola riga aggiornata con carriage return (`\r`) del tipo:
```text
  1,452,192,201  42%   38.45MB/s    0:01:12 (xfr#314, to-chk=412/1205)
```
Il parser di Vindex intercetta questo stream attraverso un pipe non bloccante, estrae:
- Byte totali trasferiti
- Percentuale di progresso
- Velocità di trasferimento
- File rimanenti da controllare
ed emette il segnale D-Bus `ProgressUpdated`.

### 1.3 Procedura di Ripristino (Restore)
Poiché ogni cartella di snapshot è un albero completo e coerente:
- **Ripristino totale:** un semplice `rsync -aHAX /destinazione/snap-ID/ /cartella_destinazione/`.
- **Ripristino parziale:** navigazione diretta del path o copia con `rsync` dei soli percorsi selezionati dall'utente.

---

## 2. Motore B: `BorgEngine` (Content-Defined Chunking)

### 2.1 Architettura e Chunking a Blocchi Variabili
BorgBackup non ragiona a livello di file interi, ma memorizza i dati in un **Content-Addressable Storage (CAS)**:
1. **Suddivisione in blocchi (Chunking):**
   Ogni file in ingresso viene fatto scorrere attraverso una finestra mobile di hashing (Buzhash/FastCDC). Quando il valore hash soddisfa determinate proprietà matematiche, viene tagliato un chunk (in media da 2 MB).
2. **Deduplicazione:**
   Per ogni blocco viene calcolato un identificativo univoco (HMAC/SHA256). Se il blocco esiste già nel repository, non viene riscritto; viene aggiornato solo il manifest dell'archivio.
3. **Compressione e Crittografia:**
   I nuovi blocchi vengono compressi (es. `zstd,3`) e opzionalmente cifrati con cifrario autenticato (AES-256 o ChaCha20-Poly1305) prima di essere scritti su disco.

### 2.2 Ciclo di Vita del Backup con Borg
1. **Inizializzazione Repository (se non esistente):**
   ```bash
   borg init --encryption=none /destinazione/borg_repo
   # oppure con chiave/passphrase: --encryption=repokey-blake2
   ```
2. **Creazione Snapshot (Archivio):**
   ```bash
   borg create --json --progress \
     --exclude-from=/path/to/excludes.txt \
     /destinazione/borg_repo::snap-20261104-230000 \
     /home/utente/Documenti /home/utente/Immagini
   ```
3. **Stream JSON di Progresso:**
   Borg emette aggiornamenti strutturati in formato JSON sul canale di errore/progresso contenenti:
   ```json
   {
     "type": "archive_progress",
     "operation": 2,
     "msgid": "archive_progress",
     "current": 4820194,
     "total": 12048590,
     "path": "/home/utente/Documenti/report.pdf"
   }
   ```
   Vindex deserializza questi eventi in tempo reale, traducendoli nei segnali D-Bus uniformi `ProgressUpdated`.

### 2.3 Procedura di Ripristino con Borg
- **Estrazione nativa (`borg extract`):**
  ```bash
  cd /cartella_di_ripristino
  borg extract /destinazione/borg_repo::snap-20261104-230000 [percorsi_opzionali]
  ```
- **Montaggio FUSE (`borg mount`):**
  Borg consente di montare l'intero repository o un singolo archivio come filesystem virtuale in sola lettura in uno spazio utente, permettendo all'utente di ispezionare visivamente i file con il gestore file del desktop prima di ripristinarli.

---

## 3. Gestione dei File Nascosti e Pattern di Esclusione

In entrambi i motori:
- **File nascosti (Dotfiles):**
  Vindex include per impostazione predefinita i file e le cartelle nascoste presenti nelle directory selezionate (es. `.bashrc`, `.profile`, `.config`).
- **Esclusioni di sicurezza:**
  Per evitare backup di cache gigantesche, directory di cestino e file effimeri di sistema, Vindex applica automaticamente le seguenti esclusioni (estendibili dall'utente tramite interfaccia):
  - `~/.cache/`
  - `~/.local/share/Trash/`
  - `~/.var/app/*/cache/` (cache sandbox Flatpak)
  - `**/.thumbnails/`
  - File di socket Unix, pipe FIFO e file blocco dispositivo.

