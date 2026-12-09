# Specifiche API D-Bus - Vindex (v0.2.0)

Questo documento definisce l'interfaccia D-Bus esposta dal demone di Vindex (`org.vindex.BackupService`) sul **Session Bus** utente.

---

## 📌 Coordinate D-Bus

- **Bus:** Session Bus (`DBUS_SESSION_BUS_ADDRESS`)
- **Service Name (Well-known name):** `org.vindex.BackupService`
- **Object Path:** `/org/vindex/BackupService`
- **Interface Name:** `org.vindex.BackupService`

---

## 🛠️ Metodi (Methods)

### 1. `StartBackup`
Valida il profilo richiesto (inclusa la disponibilità del binario del motore `rsync`, `borg` o `tar` + compressore `gzip`/`bzip2`/`xz`/`zstd`) e avvia una sessione di backup in un worker thread dedicato.

- **Firma:** `StartBackup(s: profile_id) -> (b: success, s: message)`
- **Parametri:**
  - `profile_id` (string): Identificativo univoco del profilo (es. `"default"`).
- **Ritorno:**
  - `success` (boolean): `true` se il backup è stato avviato con successo, `false` se un backup è già attivo o la validazione fallisce.
  - `message` (string): Descrizione dell'esito o motivo dell'errore.

---

### 2. `CancelBackup`
Richiede l'annullamento immediato e pulito del backup attualmente in esecuzione, rimuovendo eventuali archivi/cartelle parziali `.incomplete-*`.

- **Firma:** `CancelBackup() -> (b: success, s: message)`
- **Parametri:** nessuno.
- **Ritorno:**
  - `success` (boolean): `true` se la richiesta di cancellazione è stata inviata al motore attivo.
  - `message` (string): Messaggio di stato.

---

### 3. `GetStatus`
Restituisce lo stato operativo istantaneo del demone e le metriche di avanzamento correnti.

- **Firma:** `GetStatus() -> (s: state, d: progress_pct, s: current_file, s: speed, s: eta, s: active_profile_id)`
- **Parametri:** nessuno.
- **Ritorno:**
  - `state` (string): Uno tra `"IDLE"`, `"RUNNING"`, `"CANCELLING"`, `"ERROR"`.
  - `progress_pct` (double): Percentuale di completamento da `0.0` a `100.0`.
  - `current_file` (string): Nome o percorso relativo del file attualmente in elaborazione.
  - `speed` (string): Velocità corrente formattata (es. `"45.2 MB/s"`).
  - `eta` (string): Tempo residuo stimato (es. `"00:12"`).
  - `active_profile_id` (string): ID del profilo in esecuzione (`""` se in stato `IDLE`).

---

### 4. `ListProfiles`
Restituisce la lista di tutti i profili configurati nel database SQLite.

- **Firma:** `ListProfiles() -> s`
- **Ritorno:** Stringa JSON contenente un array di oggetti profilo (`engine` può valere `"rsync"`, `"borg"` oppure `"tar"`):
  ```json
  [
    {
      "id": "progetto-tar",
      "name": "Archivio Selettivo Progetto",
      "engine": "tar",
      "source_paths": ["/home/utente/Progetti/mio_app"],
      "exclude_patterns": [],
      "destination_path": "/home/utente/Backup_Vindex",
      "include_hidden": false,
      "options": {
        "tar_compression": "bz2",
        "tar_root_path": "/home/utente/Progetti/mio_app",
        "tar_selection": {
          "root_path": "/home/utente/Progetti/mio_app",
          "include_hidden": false,
          "apply_default_excludes": true,
          "rules": {
            "": true,
            "docs/bozze": false
          }
        }
      }
    }
  ]
  ```

---

### 5. `SaveProfile`
Crea o aggiorna un profilo di backup nel database SQLite.

- **Firma:** `SaveProfile(s: profile_json) -> (b: success, s: message)`
- **Parametri:**
  - `profile_json` (string): Rappresentazione JSON del profilo.
- **Ritorno:**
  - `success` (boolean): `true` se salvato con successo.
  - `message` (string): Messaggio di conferma o errore di validazione.

---

### 6. `ListSnapshots`
Restituisce lo storico degli snapshot disponibili (sincronizzando automaticamente eventuali nuovi snapshot/archivi rilevati su disco).

- **Firma:** `ListSnapshots(s: profile_id) -> s`
- **Parametri:**
  - `profile_id` (string): ID del profilo da filtrare (o stringa vuota `""` per tutti i profili).
- **Ritorno:** Stringa JSON contenente la lista degli snapshot:
  ```json
  [
    {
      "id": "snap-20261209-120000",
      "profile_id": "progetto-tar",
      "engine": "tar",
      "timestamp": "2026-12-09T11:00:00+00:00",
      "status": "SUCCESS",
      "total_files": 128,
      "total_bytes": 4820190,
      "duration_seconds": 2,
      "snapshot_ref": "/home/utente/Backup_Vindex/snapshots/snap-20261209-120000.tar.bz2",
      "error_message": null
    }
  ]
  ```

---

### 7. `RestoreSnapshot`
Avvia il ripristino di uno snapshot (`rsync`, `borg` o `tar`) verso una directory di destinazione.

- **Firma:** `RestoreSnapshot(s: snapshot_id, s: target_dir, as: file_list) -> (b: success, s: message)`
- **Parametri:**
  - `snapshot_id` (string): ID dello snapshot da ripristinare.
  - `target_dir` (string): Cartella locale in cui estrarre i dati.
  - `file_list` (array of strings): Lista di percorsi relativi da ripristinare (se vuota `[]`, ripristina l'intero snapshot/archivio).
- **Ritorno:**
  - `success` (boolean): `true` se il ripristino è andato a buon fine.
  - `message` (string): Esito dettagliato.

---

### 8. `StopDaemon`
Richiede l'arresto controllato del ciclo di eventi del demone D-Bus.

- **Firma:** `StopDaemon() -> (b: success, s: message)`
- **Parametri:** nessuno.
- **Ritorno:**
  - `success` (boolean): `true`.
  - `message` (string): Messaggio di conferma avvio arresto.

---

## 📡 Segnali (Signals)

### 1. `ProgressUpdated`
Emesso durante l'esecuzione del backup per aggiornare barre di progresso e metriche live.
- **Argomenti:**
  - `progress_pct` (double): Avanzamento percentuale (`0.0` - `100.0`).
  - `current_file` (string): Percorso del file corrente in elaborazione.
  - `speed` (string): Velocità attuale (es. `"32.5 MB/s"`).
  - `eta` (string): Tempo residuo stimato (es. `"00:14"`).

### 2. `StatusChanged`
Emesso ad ogni transizione di stato del demone (`IDLE`, `RUNNING`, `CANCELLING`, `ERROR`).
- **Argomenti:**
  - `state` (string): Nuovo stato operativo.
  - `message` (string): Messaggio descrittivo associato alla transizione.

### 3. `BackupCompleted`
Emesso al termine del backup (con successo, annullamento o fallimento).
- **Argomenti:**
  - `snapshot_id` (string): ID dello snapshot generato.
  - `success` (boolean): `true` se completato con stato `SUCCESS`.
  - `summary` (string): Riepilogo testuale con stato, file elaborati, durata e — per il motore `tar` — il percorso del file `<snapshot_id>.log` generato.
