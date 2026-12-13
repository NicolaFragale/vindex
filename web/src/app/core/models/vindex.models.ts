/**
 * Modelli dati e Data Transfer Objects (DTO) TypeScript per la Web GUI di Vindex.
 *
 * Rispecchiano 1:1 le strutture dati definite nel core Python (`src/core/models.py`,
 * `src/daemon/coordinator.py` e `src/daemon/web_server.py`).
 */

/** Motori di backup supportati da Vindex. */
export type VindexEngineType = 'rsync' | 'borg' | 'tar';

/** Formati di compressione supportati dal motore Tar. */
export type VindexTarCompression = 'gz' | 'bz2' | 'xz' | 'zst';

/** Modalità di compressione supportate dal motore BorgBackup. */
export type VindexBorgCompression = 'auto,lz4' | 'none' | 'zstd' | 'auto,zstd';

/** Stati operativi del demone `vindex-daemon`. */
export type VindexBackupState = 'IDLE' | 'RUNNING' | 'CANCELLING' | 'ERROR';

/** Esiti finali registrati per ciascuno snapshot storico. */
export type VindexSnapshotStatus = 'SUCCESS' | 'PARTIAL' | 'FAILED' | 'CANCELLED';

/** Temi runtime supportati dal Design System `@nf/tessera`. */
export type VindexThemeId = 'light' | 'corporate' | 'dark' | 'ocean-night';

/**
 * Configurazione serializzata della selezione gerarchica ad albero per il motore Tar.
 */
export interface VindexTarSelectionConfig {
  /** Percorso assoluto della directory radice da archiviare. */
  root_path: string;
  /** Se `true`, include per impostazione predefinita file e cartelle nascosti (`.`). */
  include_hidden: boolean;
  /** Se `true`, applica le esclusioni predefinite v3 (dotfiles, link hard/soft, `target`, `node_modules`, ecc.). */
  apply_default_excludes: boolean;
  /** Mappa compatta delle regole utente `rel_path -> boolean`. */
  rules: Record<string, boolean>;
}

/**
 * Opzioni estese memorizzate nel campo `options` di un profilo Vindex.
 */
export interface VindexProfileOptions {
  /** Flag di migrazione alle esclusioni predefinite v3. */
  defaults_v3_applied?: boolean;
  /** Metodo di compressione Tar (`gz`, `bz2`, `xz`, `zst`). */
  tar_compression?: VindexTarCompression;
  /** Metodo di compressione BorgBackup (`auto,lz4`, `none`, `zstd`, `auto,zstd`). */
  borg_compression?: VindexBorgCompression;
  /** Gestione symlink su filesystem non-POSIX per rsync (`skip` o `copy`). */
  rsync_non_posix_symlinks?: 'skip' | 'copy';
  /** Percorso della directory radice selezionata per la modalità Tar. */
  tar_root_path?: string;
  /** Regole complete dell'albero selettivo Tar. */
  tar_selection?: VindexTarSelectionConfig;
  /** Copia dei percorsi sorgente `rsync`/`borg` preservata quando si passa temporaneamente a `tar`. */
  non_tar_source_paths?: string[];
  /** Ulteriori chiavi opzionali compatibili con JSON. */
  [key: string]: unknown;
}

/**
 * Configurazione persistente di un profilo di backup Vindex.
 */
export interface VindexProfile {
  /** Identificativo univoco del profilo (es. `'default'`). */
  id: string;
  /** Nome leggibile del profilo. */
  name: string;
  /** Motore di backup attivo. */
  engine: VindexEngineType;
  /** Lista dei percorsi sorgente inclusi nel backup. */
  source_paths: string[];
  /** Pattern glob di esclusione. */
  exclude_patterns: string[];
  /** Percorso della cartella di destinazione degli snapshot. */
  destination_path: string;
  /** Inclusione di file e cartelle nascosti (`.`). */
  include_hidden: boolean;
  /** Dizionario opzioni specifiche del motore (es. albero Tar e compressione). */
  options: VindexProfileOptions;
}

/**
 * Metriche di avanzamento in tempo reale di una sessione di backup attiva.
 */
export interface VindexBackupProgress {
  /** Percentuale di completamento (`0.0` - `100.0`). */
  percentage: number;
  /** File attualmente in elaborazione. */
  current_file: string;
  /** Velocità stimata di trasferimento/compressione (es. `'48.2 MB/s'`). */
  speed: string;
  /** Tempo residuo stimato (es. `'00:08'`). */
  eta: string;
  /** Byte totali trasferiti/elaborati finora. */
  bytes_transferred: number;
  /** Conteggio file elaborati finora. */
  files_transferred: number;
}

/**
 * Disponibilità dei binari di sistema rilevata dal demone sul server Linux.
 */
export interface VindexEnginesCapabilities {
  /** `true` se `rsync` è installato nel `PATH`. */
  rsync: boolean;
  /** `true` se `borg` è installato nel `PATH`. */
  borg: boolean;
  /** Disponibilità di `tar` e dei singoli binari compressori. */
  tar: {
    available: boolean;
    compressors: Record<VindexTarCompression, boolean>;
  };
}

/**
 * Risposta dell'endpoint `GET /api/v1/status` (e payload di `initial_state` WebSocket).
 */
export interface VindexDaemonStatus {
  /** Versione corrente di Vindex (es. `'0.3.0'`). */
  version: string;
  /** Stato operativo corrente del demone. */
  state: VindexBackupState;
  /** ID del profilo attualmente in esecuzione (`''` se `IDLE`). */
  active_profile_id: string;
  /** Avanzamento corrente. */
  progress: VindexBackupProgress;
  /** Disponibilità motori e compressori. */
  engines: VindexEnginesCapabilities;
  /** Metadati di rete del server Web integrato. */
  web?: {
    host: string;
    port: number;
    auth_required: boolean;
  };
}

/**
 * Stato di autenticazione Web restituito da `GET /api/v1/auth/status`.
 */
export interface VindexAuthStatus {
  /** `true` se il server richiede login Argon2id (es. esposto in LAN). */
  auth_required: boolean;
  /** `true` se la sessione corrente è autenticata (o se in loopback libero). */
  authenticated: boolean;
  /** Username associato alla sessione attiva. */
  username: string;
  /** `true` se un hash Argon2id è presente in `daemon.json`. */
  password_configured: boolean;
  /** Host di ascolto del server Web. */
  host: string;
  /** Porta TCP del server Web. */
  port: number;
}

/**
 * Metadati di una lingua disponibile nei cataloghi condivisi `src/i18n/*.json`.
 */
export interface VindexLanguageMeta {
  /** Codice ISO a due lettere (es. `'it'`, `'en'`). */
  code: string;
  /** Nome nativo della lingua (es. `'Italiano'`). */
  name: string;
  /** Emoji bandiera rappresentativa. */
  flag: string;
}

/**
 * Risposta dell'endpoint `GET /api/v1/i18n`.
 */
export interface VindexI18nListResponse {
  /** Lingua attualmente attiva sul profilo utente. */
  current: string;
  /** Elenco delle lingue trovate in `src/i18n/`. */
  languages: VindexLanguageMeta[];
}

/**
 * Voce directory restituita dall'esploratore cartelle server-side `/api/v1/fs/browse`.
 */
export interface VindexFsDirEntry {
  /** Nome base della cartella. */
  name: string;
  /** Percorso assoluto risolto. */
  path: string;
  /** `true` se il nome inizia con `'.'`. */
  is_hidden: boolean;
}

/**
 * Risposta di navigazione filesystem `GET /api/v1/fs/browse`.
 */
export interface VindexFsBrowseResponse {
  /** Percorso assoluto della directory attualmente aperta. */
  current_path: string;
  /** Percorso della directory padre (`null` se alla radice `/`). */
  parent_path: string | null;
  /** Percorso della Home utente sul server. */
  home_path: string;
  /** Sottodirectory figlie ordinate. */
  directories: VindexFsDirEntry[];
}

/**
 * Nodo file, cartella o link nell'albero selettivo lazy Tar (`<vindex-tar-tree>`).
 */
export interface TarTreeWebNode {
  /** Percorso relativo POSIX rispetto alla radice (`""` per la radice). */
  relPath: string;
  /** Nome base del file o della sottocartella. */
  name: string;
  /** `true` se directory reale espandibile (non symlink). */
  isDir: boolean;
  /** `true` se collegamento simbolico (`soft-link`). */
  isSymlink: boolean;
  /** `true` se file regolare con più riferimenti inode (`st_nlink > 1`). */
  isHardlink: boolean;
  /** Conteggio hard-link dell'inode. */
  nlinkCount: number;
  /** Dimensione del file in byte (`0` per cartelle e symlink). */
  sizeBytes: number;
  /** `true` se escluso per regola predefinita (dotfiles, link, `target`, `node_modules`, ecc.). */
  isDefaultExcluded: boolean;
  /** Stato corrente dello switch (`true` = Sì/On, `false` = No/Off). */
  active: boolean;
  /** Profondità gerarchica (`1` per i figli diretti della radice). */
  depth: number;
  /** Stato di espansione UI nella vista corrente. */
  expanded?: boolean;
  /** Flag di caricamento lazy in corso per i nodi figli. */
  loadingChildren?: boolean;
  /** Indica se i figli diretti di questa cartella sono già stati caricati almeno una volta. */
  childrenLoaded?: boolean;
}

/**
 * Risposta del caricamento lazy `POST /api/v1/tar/tree-nodes`.
 */
export interface TarTreeNodesResponse {
  /** Percorso assoluto risolto della directory radice. */
  root_path: string;
  /** Nome finale della directory radice. */
  root_name: string;
  /** Stato attivo (`ON`/`OFF`) della radice. */
  root_active: boolean;
  /** Stato del flag `apply_default_excludes`. */
  apply_default_excludes: boolean;
  /** Regole utente correnti `rel_path -> boolean`. */
  rules: Record<string, boolean>;
  /** Numero di esclusioni manuali utente. */
  exclusions: number;
  /** Numero di inclusioni manuali forzate utente. */
  inclusions: number;
  /** Chiave i18n per il riepilogo testuale dello stato albero. */
  summary_key: string;
  /** Parametri numerici per la formattazione della chiave `summary_key`. */
  summary_params: Record<string, number>;
  /** Lista ordinata dei nodi figli diretti del ramo richiesto. */
  nodes: TarTreeWebNode[];
}

/**
 * Risposta della mutazione `POST /api/v1/tar/toggle`.
 */
export interface TarTreeToggleResponse {
  /** Percorso assoluto risolto della directory radice. */
  root_path: string;
  /** Stato attivo (`ON`/`OFF`) della radice dopo la modifica. */
  root_active: boolean;
  /** Stato aggiornato di `apply_default_excludes`. */
  apply_default_excludes: boolean;
  /** Dizionario regole semplificato dal core Python. */
  rules: Record<string, boolean>;
  /** Mappa aggiornata `relPath -> active` per tutti i nodi caricati nella UI. */
  active_states: Record<string, boolean>;
  /** Conteggio esclusioni manuali. */
  exclusions: number;
  /** Conteggio inclusioni forzate. */
  inclusions: number;
  /** Chiave i18n del riepilogo aggiornato. */
  summary_key: string;
  /** Parametri per il riepilogo aggiornato. */
  summary_params: Record<string, number>;
}

/**
 * DTO completo di uno snapshot storico restituito da `GET /api/v1/snapshots`.
 */
export interface VindexSnapshotDto {
  /** Identificativo univoco dello snapshot (es. `'snap-20261210-104500'`). */
  id: string;
  /** ID del profilo associato. */
  profile_id: string;
  /** Motore utilizzato (`rsync`, `borg`, `tar`). */
  engine: VindexEngineType;
  /** Timestamp ISO-8601 UTC di creazione. */
  timestamp: string;
  /** Stato finale dello snapshot. */
  status: VindexSnapshotStatus;
  /** Numero totale di file inclusi. */
  total_files: number;
  /** Dimensione complessiva in byte. */
  total_bytes: number;
  /** Durata del backup in secondi. */
  duration_seconds: number;
  /** Percorso su disco della cartella snapshot, repo Borg o archivio `.tar.*`. */
  snapshot_ref: string;
  /** Eventuale messaggio d'errore registrato. */
  error_message: string | null;
  /** Cartelle principali rilevate all'interno dello snapshot. */
  contained_dirs: string[];
  /** `true` se esiste un report `<snapshot_id>.log` consultabile su disco. */
  log_available: boolean;
  /** Percorso assoluto del file `.log` se disponibile. */
  log_path: string;
}

/**
 * Risposta dell'endpoint `GET /api/v1/snapshots/{id}/log`.
 */
export interface VindexSnapshotLogResponse {
  /** ID dello snapshot. */
  snapshot_id: string;
  /** Percorso completo sul server del file `.log`. */
  log_path: string;
  /** Nome base del file (es. `'snap-20261210-104500.log'`). */
  filename: string;
  /** Contenuto testuale integrale del report generato da `TarEngine`. */
  content: string;
}

/**
 * Record storico della tabella `logs` SQLite (`GET /api/v1/logs`).
 */
export interface VindexDbLogRecord {
  /** Chiave primaria incrementale. */
  id: number;
  /** ID snapshot opzionale correlato. */
  snapshot_id: string | null;
  /** Timestamp ISO-8601 UTC. */
  timestamp: string;
  /** Livello di severità (`INFO`, `WARNING`, `ERROR`). */
  level: string;
  /** Riga di log strutturata. */
  message: string;
}

/**
 * Evento push ricevuto sul canale WebSocket `/ws/v1/events`.
 */
export interface VindexWsEventFrame {
  /** Tipologia dell'evento emesso dal `BackupCoordinator`. */
  type:
    | 'initial_state'
    | 'status_changed'
    | 'progress_updated'
    | 'backup_completed'
    | 'log_emitted'
    | 'pong';
  /** Timestamp ISO-8601 UTC di emissione. */
  timestamp: string;
  /** Payload specifico dell'evento. */
  data: Record<string, any>;
}
