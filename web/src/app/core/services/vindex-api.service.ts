/**
 * Client HTTP REST centralizzato verso il server `aiohttp` integrato in `vindex-daemon`.
 *
 * Gestisce automaticamente l'invio del token `Bearer` / cookie `HttpOnly` per le sessioni
 * autenticate Argon2id in rete locale (LAN) e traccia in modo capillare ogni operazione
 * tramite `tsrUiLog`.
 */
import { HttpClient, HttpHeaders, HttpParams } from '@angular/common/http';
import { Injectable, inject, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';
import { tsrUiLog } from '@nf/tessera';
import {
  TarTreeNodesResponse,
  TarTreeToggleResponse,
  VindexAuthStatus,
  VindexDaemonStatus,
  VindexDbLogRecord,
  VindexFsBrowseResponse,
  VindexI18nListResponse,
  VindexProfile,
  VindexSnapshotDto,
  VindexSnapshotLogResponse,
} from '../models/vindex.models';

/** Chiave `sessionStorage` usata per conservare il token Bearer durante la sessione browser. */
const SESSION_TOKEN_STORAGE_KEY = 'vindex_web_bearer_token';

/**
 * Servizio singleton per tutte le chiamate REST JSON verso `/api/v1/*`.
 */
@Injectable({ providedIn: 'root' })
export class VindexApiService {
  private readonly http = inject(HttpClient);

  /** Segnale reattivo con lo stato di autenticazione corrente. */
  readonly authStatus = signal<VindexAuthStatus>({
    auth_required: false,
    authenticated: true,
    username: '',
    password_configured: false,
    host: '127.0.0.1',
    port: 8765,
  });

  /** Token Bearer corrente in memoria (sincronizzato con `sessionStorage`). */
  private bearerToken: string = sessionStorage.getItem(SESSION_TOKEN_STORAGE_KEY) || '';

  /**
   * Restituisce il token Bearer attivo (utile anche per l'handshake WebSocket in cross-port dev).
   *
   * @returns Stringa del token o stringa vuota.
   */
  getToken(): string {
    return this.bearerToken;
  }

  /**
   * Costruisce le opzioni HTTP con credenziali cookie e header `Authorization` se presente.
   *
   * @returns Oggetto opzioni per `HttpClient`.
   */
  private buildRequestOptions(params?: HttpParams): {
    headers: HttpHeaders;
    params?: HttpParams;
    withCredentials: boolean;
  } {
    let headers = new HttpHeaders({ 'X-Vindex-Client': 'vindex-web-angular' });
    if (this.bearerToken) {
      headers = headers.set('Authorization', `Bearer ${this.bearerToken}`);
    }
    return {
      headers,
      params,
      withCredentials: true,
    };
  }

  /**
   * Interroga `GET /api/v1/auth/status` per verificare se è richiesto il login Argon2id.
   *
   * @returns Oggetto `VindexAuthStatus` aggiornato.
   */
  async checkAuthStatus(): Promise<VindexAuthStatus> {
    tsrUiLog('INFO', 'VindexApiService.checkAuthStatus', 'Verifica stato autenticazione Web del demone');
    const st = await firstValueFrom(
      this.http.get<VindexAuthStatus>('/api/v1/auth/status', this.buildRequestOptions()),
    );
    this.authStatus.set(st);
    return st;
  }

  /**
   * Esegue l'autenticazione Argon2id tramite `POST /api/v1/auth/login`.
   *
   * @param username Nome utente amministratore.
   * @param password Password in chiaro (mai registrata nei log).
   * @returns Esito del login con `username` autenticato.
   */
  async login(username: string, password: string): Promise<{ success: boolean; username: string }> {
    tsrUiLog('INFO', 'VindexApiService.login', `Tentativo autenticazione Argon2id per utente '${username}'`);
    const res = await firstValueFrom(
      this.http.post<{ success: boolean; token: string; username: string }>(
        '/api/v1/auth/login',
        { username, password },
        this.buildRequestOptions(),
      ),
    );
    if (res.success && res.token) {
      this.bearerToken = res.token;
      sessionStorage.setItem(SESSION_TOKEN_STORAGE_KEY, res.token);
      await this.checkAuthStatus();
    }
    return { success: res.success, username: res.username };
  }

  /**
   * Chiude la sessione autenticata invocando `POST /api/v1/auth/logout`.
   *
   * @returns Promessa risolta al completamento della revoca del token.
   */
  async logout(): Promise<void> {
    tsrUiLog('INFO', 'VindexApiService.logout', 'Richiesta chiusura sessione autenticata Web');
    try {
      await firstValueFrom(
        this.http.post('/api/v1/auth/logout', {}, this.buildRequestOptions()),
      );
    } finally {
      this.bearerToken = '';
      sessionStorage.removeItem(SESSION_TOKEN_STORAGE_KEY);
      await this.checkAuthStatus();
    }
  }

  /**
   * Legge lo stato completo del demone e le capacità dei motori (`GET /api/v1/status`).
   *
   * @returns Fotografia corrente `VindexDaemonStatus`.
   */
  async getDaemonStatus(): Promise<VindexDaemonStatus> {
    return firstValueFrom(
      this.http.get<VindexDaemonStatus>('/api/v1/status', this.buildRequestOptions()),
    );
  }

  /**
   * Richiede l'arresto pulito del processo demone (`POST /api/v1/daemon/stop`).
   *
   * @returns Oggetto `{ success, message }`.
   */
  async stopDaemon(): Promise<{ success: boolean; message: string }> {
    tsrUiLog('WARN', 'VindexApiService.stopDaemon', 'Invio comando di arresto al demone Vindex');
    return firstValueFrom(
      this.http.post<{ success: boolean; message: string }>(
        '/api/v1/daemon/stop',
        {},
        this.buildRequestOptions(),
      ),
    );
  }

  /**
   * Elenca le lingue disponibili nei cataloghi condivisi (`GET /api/v1/i18n`).
   *
   * @returns Oggetto con lingua corrente ed elenco lingue.
   */
  async getAvailableLanguages(): Promise<VindexI18nListResponse> {
    return firstValueFrom(
      this.http.get<VindexI18nListResponse>('/api/v1/i18n', this.buildRequestOptions()),
    );
  }

  /**
   * Scarica il catalogo JSON condiviso di una lingua (`GET /api/v1/i18n/{lang}`).
   *
   * @param lang Codice lingua (`'it'`, `'en'`, ...).
   * @returns Dizionario annidato delle traduzioni.
   */
  async getLanguageCatalog(lang: string): Promise<Record<string, any>> {
    return firstValueFrom(
      this.http.get<Record<string, any>>(
        `/api/v1/i18n/${encodeURIComponent(lang)}`,
        this.buildRequestOptions(),
      ),
    );
  }

  /**
   * Imposta e persiste la lingua attiva sul demone (`POST /api/v1/i18n/{lang}`).
   *
   * @param lang Codice lingua selezionato.
   * @returns Risposta con catalogo aggiornato.
   */
  async setActiveLanguage(lang: string): Promise<{
    success: boolean;
    language: string;
    catalog: Record<string, any>;
  }> {
    tsrUiLog('INFO', 'VindexApiService.setActiveLanguage', `Cambio lingua persistente verso '${lang}'`);
    return firstValueFrom(
      this.http.post<{ success: boolean; language: string; catalog: Record<string, any> }>(
        `/api/v1/i18n/${encodeURIComponent(lang)}`,
        {},
        this.buildRequestOptions(),
      ),
    );
  }

  /**
   * Recupera tutti i profili salvati in SQLite (`GET /api/v1/profiles`).
   *
   * @returns Array di `VindexProfile`.
   */
  async listProfiles(): Promise<VindexProfile[]> {
    return firstValueFrom(
      this.http.get<VindexProfile[]>('/api/v1/profiles', this.buildRequestOptions()),
    );
  }

  /**
   * Salva o aggiorna un profilo di backup (`PUT /api/v1/profiles/{id}`).
   *
   * @param profile Istanza `VindexProfile` da persistere.
   * @returns Esito e profilo normalizzato dal server.
   */
  async saveProfile(profile: VindexProfile): Promise<{
    success: boolean;
    message: string;
    profile: VindexProfile;
  }> {
    tsrUiLog(
      'INFO',
      'VindexApiService.saveProfile',
      `Salvataggio profilo '${profile.id}' (motore=${profile.engine})`,
    );
    return firstValueFrom(
      this.http.put<{ success: boolean; message: string; profile: VindexProfile }>(
        `/api/v1/profiles/${encodeURIComponent(profile.id)}`,
        profile,
        this.buildRequestOptions(),
      ),
    );
  }

  /**
   * Elimina un profilo salvato (`DELETE /api/v1/profiles/{id}`).
   *
   * @param profileId ID del profilo da cancellare.
   * @returns Esito dell'eliminazione.
   */
  async deleteProfile(profileId: string): Promise<{ success: boolean; message: string }> {
    tsrUiLog('WARN', 'VindexApiService.deleteProfile', `Eliminazione profilo '${profileId}'`);
    return firstValueFrom(
      this.http.delete<{ success: boolean; message: string }>(
        `/api/v1/profiles/${encodeURIComponent(profileId)}`,
        this.buildRequestOptions(),
      ),
    );
  }

  /**
   * Analizza il filesystem di destinazione (`POST /api/v1/fs/analyze-destination`).
   *
   * @param destinationPath Percorso della directory di destinazione.
   * @param engine Motore di backup selezionato.
   * @param sourcePaths Percorsi sorgente opzionali per controllo limite FAT32 (4 GiB).
   * @returns Analisi di compatibilità filesystem ed eventuali avvisi operativi.
   */
  async analyzeDestination(
    destinationPath: string,
    engine: string,
    sourcePaths?: string[],
  ): Promise<{
    destination_path: string;
    fstype: string;
    is_posix: boolean;
    supports_hardlinks: boolean;
    supports_symlinks: boolean;
    has_journaling: boolean;
    max_file_size_bytes: number | null;
    warnings: string[];
    oversized_files: Array<{ path: string; size_bytes: number }>;
  }> {
    tsrUiLog(
      'INFO',
      'VindexApiService.analyzeDestination',
      `Analisi filesystem destinazione '${destinationPath}' (motore=${engine})`,
    );
    return firstValueFrom(
      this.http.post<{
        destination_path: string;
        fstype: string;
        is_posix: boolean;
        supports_hardlinks: boolean;
        supports_symlinks: boolean;
        has_journaling: boolean;
        max_file_size_bytes: number | null;
        warnings: string[];
        oversized_files: Array<{ path: string; size_bytes: number }>;
      }>(
        '/api/v1/fs/analyze-destination',
        { destination_path: destinationPath, engine, source_paths: sourcePaths ?? [] },
        this.buildRequestOptions(),
      ),
    );
  }

  /**
   * Ottiene la mappa delle directory standard XDG dell'utente (`GET /api/v1/fs/xdg-dirs`).
   *
   * @returns Mappa `etichetta -> percorso_assoluto`.
   */
  async getXdgDirectories(): Promise<Record<string, string>> {
    return firstValueFrom(
      this.http.get<Record<string, string>>('/api/v1/fs/xdg-dirs', this.buildRequestOptions()),
    );
  }

  /**
   * Esplora le sottodirectory sul server per il selettore di cartelle (`GET /api/v1/fs/browse`).
   *
   * @param path Percorso da esplorare (vuoto per Home).
   * @param showHidden Se `true`, mostra anche le cartelle che iniziano con `'.'`.
   * @returns Oggetto `VindexFsBrowseResponse`.
   */
  async browseDirectories(path = '', showHidden = false): Promise<VindexFsBrowseResponse> {
    const params = new HttpParams()
      .set('path', path)
      .set('show_hidden', showHidden ? 'true' : 'false');
    return firstValueFrom(
      this.http.get<VindexFsBrowseResponse>('/api/v1/fs/browse', this.buildRequestOptions(params)),
    );
  }

  /**
   * Crea una nuova sottocartella sul filesystem del server (`POST /api/v1/fs/mkdir`).
   *
   * @param parentPath Directory padre.
   * @param name Nome della nuova cartella.
   * @returns Percorso completo della directory creata.
   */
  async createDirectory(parentPath: string, name: string): Promise<{ success: boolean; created_path: string }> {
    tsrUiLog('INFO', 'VindexApiService.createDirectory', `Creazione cartella '${name}' in '${parentPath}'`);
    return firstValueFrom(
      this.http.post<{ success: boolean; created_path: string }>(
        '/api/v1/fs/mkdir',
        { parent_path: parentPath, name },
        this.buildRequestOptions(),
      ),
    );
  }

  /**
   * Carica in modo lazy un singolo livello dell'albero selettivo Tar (`POST /api/v1/tar/tree-nodes`).
   *
   * @param payload Parametri radice, sotto-directory e regole correnti.
   * @returns Risposta `TarTreeNodesResponse` con i nodi figli e il riepilogo.
   */
  async fetchTarTreeNodes(payload: {
    root_path: string;
    rel_dir: string;
    include_hidden: boolean;
    apply_default_excludes: boolean;
    rules: Record<string, boolean>;
  }): Promise<TarTreeNodesResponse> {
    return firstValueFrom(
      this.http.post<TarTreeNodesResponse>(
        '/api/v1/tar/tree-nodes',
        payload,
        this.buildRequestOptions(),
      ),
    );
  }

  /**
   * Applica sul server una modifica all'albero selettivo Tar (`POST /api/v1/tar/toggle`).
   *
   * @param payload Dati della mutazione (`toggle`, `reset_defaults`, `select_all`, `deselect_all`).
   * @returns Risposta `TarTreeToggleResponse` con stati aggiornati per tutti i nodi visibili.
   */
  async mutateTarTree(payload: {
    root_path: string;
    include_hidden: boolean;
    apply_default_excludes: boolean;
    rules: Record<string, boolean>;
    action: 'toggle' | 'reset_defaults' | 'select_all' | 'deselect_all';
    target_rel_path?: string;
    active?: boolean;
    loaded_rel_paths: string[];
  }): Promise<TarTreeToggleResponse> {
    return firstValueFrom(
      this.http.post<TarTreeToggleResponse>(
        '/api/v1/tar/toggle',
        payload,
        this.buildRequestOptions(),
      ),
    );
  }

  /**
   * Avvia una sessione di backup per il profilo indicato (`POST /api/v1/backup/start`).
   *
   * @param profileId ID del profilo da eseguire.
   * @returns Esito dell'avvio e messaggio descrittivo.
   */
  async startBackup(profileId: string): Promise<{ success: boolean; message: string }> {
    tsrUiLog('INFO', 'VindexApiService.startBackup', `Richiesta avvio backup per profilo '${profileId}'`);
    return firstValueFrom(
      this.http.post<{ success: boolean; message: string }>(
        '/api/v1/backup/start',
        { profile_id: profileId },
        this.buildRequestOptions(),
      ),
    );
  }

  /**
   * Richiede l'interruzione del backup in corso (`POST /api/v1/backup/cancel`).
   *
   * @returns Esito della richiesta di annullamento.
   */
  async cancelBackup(): Promise<{ success: boolean; message: string }> {
    tsrUiLog('WARN', 'VindexApiService.cancelBackup', 'Richiesta annullamento backup attivo');
    return firstValueFrom(
      this.http.post<{ success: boolean; message: string }>(
        '/api/v1/backup/cancel',
        {},
        this.buildRequestOptions(),
      ),
    );
  }

  /**
   * Recupera la cronologia degli snapshot (`GET /api/v1/snapshots`).
   *
   * @param profileId Filtro opzionale per profilo.
   * @param syncDisk Se `true`, scansiona anche il disco prima di rispondere.
   * @returns Lista di `VindexSnapshotDto`.
   */
  async listSnapshots(profileId = '', syncDisk = false): Promise<VindexSnapshotDto[]> {
    let params = new HttpParams().set('sync_disk', syncDisk ? 'true' : 'false');
    if (profileId) {
      params = params.set('profile_id', profileId);
    }
    return firstValueFrom(
      this.http.get<VindexSnapshotDto[]>('/api/v1/snapshots', this.buildRequestOptions(params)),
    );
  }

  /**
   * Forza l'auto-scoperta su disco degli snapshot `rsync`, `borg` e `tar` (`POST /api/v1/snapshots/sync`).
   *
   * @returns Conteggio nuovi snapshot importati ed elenco completo aggiornato.
   */
  async syncSnapshotsFromDisk(): Promise<{
    imported_count: number;
    snapshots: VindexSnapshotDto[];
  }> {
    tsrUiLog('INFO', 'VindexApiService.syncSnapshotsFromDisk', 'Avvio sincronizzazione snapshot da disco');
    return firstValueFrom(
      this.http.post<{ imported_count: number; snapshots: VindexSnapshotDto[] }>(
        '/api/v1/snapshots/sync',
        {},
        this.buildRequestOptions(),
      ),
    );
  }

  /**
   * Legge il report testuale `<snapshot_id>.log` di uno snapshot Tar (`GET /api/v1/snapshots/{id}/log`).
   *
   * @param snapshotId Identificativo dello snapshot.
   * @returns Contenuto e percorso del report `.log`.
   */
  async getSnapshotLog(snapshotId: string): Promise<VindexSnapshotLogResponse> {
    tsrUiLog('INFO', 'VindexApiService.getSnapshotLog', `Lettura report .log per snapshot '${snapshotId}'`);
    return firstValueFrom(
      this.http.get<VindexSnapshotLogResponse>(
        `/api/v1/snapshots/${encodeURIComponent(snapshotId)}/log`,
        this.buildRequestOptions(),
      ),
    );
  }

  /**
   * Esegue il ripristino di uno snapshot in una cartella di destinazione (`POST /api/v1/snapshots/{id}/restore`).
   *
   * @param snapshotId ID dello snapshot da ripristinare.
   * @param targetDir Directory di destinazione sul filesystem.
   * @param fileList Lista opzionale di file specifici da estrarre.
   * @returns Esito e messaggio dell'operazione di ripristino.
   */
  async restoreSnapshot(
    snapshotId: string,
    targetDir: string,
    fileList: string[] = [],
  ): Promise<{ success: boolean; message: string }> {
    tsrUiLog(
      'INFO',
      'VindexApiService.restoreSnapshot',
      `Richiesta ripristino snapshot '${snapshotId}' verso '${targetDir}'`,
    );
    return firstValueFrom(
      this.http.post<{ success: boolean; message: string }>(
        `/api/v1/snapshots/${encodeURIComponent(snapshotId)}/restore`,
        { target_dir: targetDir, file_list: fileList },
        this.buildRequestOptions(),
      ),
    );
  }

  /**
   * Recupera gli ultimi eventi di log salvati in SQLite (`GET /api/v1/logs`).
   *
   * @param limit Numero massimo di righe da caricare.
   * @returns Array di `VindexDbLogRecord`.
   */
  async listLogs(limit = 100): Promise<VindexDbLogRecord[]> {
    const params = new HttpParams().set('limit', String(limit));
    return firstValueFrom(
      this.http.get<VindexDbLogRecord[]>('/api/v1/logs', this.buildRequestOptions(params)),
    );
  }
}
