# Specifiche API D-Bus - Vindex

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
Avvia una sessione di backup per il profilo specificato.

- **Firma:** `StartBackup(s: profile_id) -> (b: success, s: message)`
- **Parametri:**
  - `profile_id` (string): Identificativo univoco del profilo (es. `"default"` o UUID).
- **Ritorno:**
  - `success` (boolean): `true` se il backup è stato avviato con successo, `false` se è già in corso un altro backup o si è verificato un errore immediato di avvio.
  - `message` (string): Descrizione dell'esito o motivo dell'errore.

---

### 2. `CancelBackup`
Richiede l'annullamento immediato e pulito del backup attualmente in esecuzione.

- **Firma:** `CancelBackup() -> (b: success, s: message)`
- **Parametri:** nessuno.
- **Ritorno:**
  - `success` (boolean): `true` se la richiesta di cancellazione è stata inviata al processo di backup.
  - `message` (string): Messaggio di stato.

---

### 3. `GetStatus`
Restituisce lo stato operativo corrente del demone.

- **Firma:** `GetStatus() -> (s: state, d: progress_pct, s: current_file, s: speed, s: eta, s: active_profile_id)`
- **Parametri:** nessuno.
- **Ritorno:**
  - `state` (string): Uno tra `"IDLE"`, `"RUNNING"`, `"CANCELLING"`, `"ERROR"`.
  - `progress_pct` (double): Percentuale di completamento da `0.0` a `100.0` (`-1.0` se non determinabile).
  - `current_file` (string): Nome del file o cartella attualmente in fase di elaborazione.
  - `speed` (string): Velocità corrente formattata (es. `"45.2 MB/s"`).
  - `eta` (string): Tempo residuo stimato (es. `"00:03:12"`).
  - `active_profile_id` (string): ID del profilo in esecuzione (`""` se in stato IDLE).

---

### 4. `ListProfiles`
Restituisce la lista di tutti i profili configurati nel database SQLite.

- **Firma:** `ListProfiles() -> s`
- **Ritorno:** Stringa JSON contenente un array di oggetti profilo:
  ```json
  [
    {
      "id": "default",
      "name": "Backup Home Principale",
      "engine": "rsync",
      "source_paths": ["/home/utente/Documenti", "/home/utente/Immagini", "/home/utente/.config"],
      "exclude_patterns": [".cache/*", "*.tmp", "*~"],
      "destination_path": "/run/media/utente/BackupDrive/vindex_backups",
      "include_hidden": true,
      "options": {}
    }
  ]
  ```

---

### 5. `SaveProfile`
Crea o aggiorna un profilo di backup.

- **Firma:** `SaveProfile(s: profile_json) -> (b: success, s: message)`
- **Parametri:**
  - `profile_json` (string): Rappresentazione JSON del profilo da salvare o aggiornare.
- **Ritorno:**
  - `success` (boolean): `true` se salvato con successo.
  - `message` (string): Messaggio di conferma o errore di validazione.

---

### 6. `ListSnapshots`
Restituisce lo storico degli snapshot disponibili per un determinato profilo.

- **Firma:** `ListSnapshots(s: profile_id) -> s`
- **Parametri:**
  - `profile_id` (string): ID del profilo (o vuoto per tutti i profili).
- **Ritorno:** Stringa JSON contenente la lista degli snapshot:
  ```json
  [
    {
      "id": "snap-20261104-230000",
      "profile_id": "default",
      "engine": "rsync",
      "timestamp": "2026-11-04T23:00:00Z",
      "status": "SUCCESS",
      "total_files": 14205,
      "total_bytes": 1542039120,
      "duration_seconds": 84,
      "snapshot_ref": "/run/media/utente/BackupDrive/vindex_backups/snap-20261104-230000"
    }
  ]
  ```

---

### 7. `RestoreSnapshot`
Avvia il ripristino di uno snapshot (o di file specifici) verso una directory di destinazione.

- **Firma:** `RestoreSnapshot(s: snapshot_id, s: target_dir, as: file_list) -> (b: success, s: message)`
- **Parametri:**
  - `snapshot_id` (string): ID dello snapshot da ripristinare.
  - `target_dir` (string): Cartella locale in cui estrarre i dati.
  - `file_list` (array of strings): Lista di percorsi relativi da ripristinare (se vuota, ripristina l'intero snapshot).
- **Ritorno:**
  - `success` (boolean): `true` se il ripristino è andato a buon fine.
  - `message` (string): Esito dettagliato.

---

## 📡 Segnali (Signals)

I client D-Bus (CLI o GUI) possono sottoscrivere questi segnali per aggiornare l'interfaccia in tempo reale senza dover eseguire polling ciclico:

### 1. `ProgressUpdated`
Emesso periodicamente durante l'esecuzione del backup (frequenza tipica: ogni 500ms o all'avanzamento significativo dei byte).
- **Argomenti:**
  - `progress_pct` (double): Avanzamento percentuale (`0.0` - `100.0`).
  - `current_file` (string): Percorso del file corrente in elaborazione.
  - `speed` (string): Velocità attuale (es. `"32.5 MB/s"`).
  - `eta` (string): Tempo stimato alla fine.

### 2. `StatusChanged`
Emesso quando lo stato del demone cambia transizione (es. da `IDLE` a `RUNNING` o a `CANCELLING`).
- **Argomenti:**
  - `new_state` (string): Nuovo stato (`"IDLE"`, `"RUNNING"`, `"CANCELLING"`, `"ERROR"`).
  - `message` (string): Messaggio descrittivo associato alla transizione.

### 3. `BackupCompleted`
Emesso al termine del backup (con esito positivo o fallimento).
- **Argomenti:**
  - `snapshot_id` (string): ID dello snapshot generato.
  - `success` (boolean): `true` se completato senza errori fatali.
  - `summary` (string): Riepilogo testuale (file trasferiti, byte, tempo trascorso).

