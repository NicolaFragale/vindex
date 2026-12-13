/**
 * Client WebSocket reattivo (`/ws/v1/events`) basato su Angular Signals con auto-riconnessione.
 *
 * Mantiene sincronizzati in tempo reale tra CLI, GUI GTK4 e Browser Web:
 * - Stato del demone (`IDLE`, `RUNNING`, `CANCELLING`, `ERROR`)
 * - Avanzamento percentuale, file corrente, velocità ed ETA
 * - Esito finale di completamento backup e disponibilità del report `<snapshot_id>.log`
 * - Streaming Live Log del demone verso `<tsr-log-console>`
 */
import { Injectable, computed, inject, signal } from '@angular/core';
import { showTsrToast, tsrUiLog, tsrUiLogHistory } from '@nf/tessera';
import {
  VindexBackupProgress,
  VindexBackupState,
  VindexDaemonStatus,
  VindexEnginesCapabilities,
  VindexWsEventFrame,
} from '../models/vindex.models';
import { VindexApiService } from './vindex-api.service';
import { VindexI18nService } from './vindex-i18n.service';

/** Numero massimo di righe del demone conservate nella console Live Log Web. */
const MAX_DAEMON_LOG_LINES = 250;

/**
 * Servizio singleton per lo streaming WebSocket bidirezionale con `vindex-daemon`.
 */
@Injectable({ providedIn: 'root' })
export class VindexWsService {
  private readonly api = inject(VindexApiService);
  private readonly i18n = inject(VindexI18nService);

  private socket: WebSocket | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private reconnectAttempt = 0;
  private manualStop = false;

  /** `true` quando il canale WebSocket verso `vindex-daemon` è aperto e operativo. */
  readonly connected = signal<boolean>(false);

  /** Versione del demone riportata dall'handshake iniziale. */
  readonly daemonVersion = signal<string>('0.3.0');

  /** Stato corrente del demone (`IDLE`, `RUNNING`, `CANCELLING`, `ERROR`). */
  readonly daemonState = signal<VindexBackupState>('IDLE');

  /** ID del profilo attualmente in esecuzione sul demone. */
  readonly activeProfileId = signal<string>('');

  /** Avanzamento live dell'operazione in corso. */
  readonly progress = signal<VindexBackupProgress>({
    percentage: 0,
    current_file: '',
    speed: '',
    eta: '',
    bytes_transferred: 0,
    files_transferred: 0,
  });

  /** Disponibilità dei binari `rsync`, `borg`, `tar` e compressori sul server. */
  readonly engines = signal<VindexEnginesCapabilities>({
    rsync: true,
    borg: true,
    tar: {
      available: true,
      compressors: { gz: true, bz2: true, xz: true, zst: true },
    },
  });

  /** Ultimo evento `backup_completed` ricevuto (utile per sbloccare il pulsante Log Tar e aggiornare gli snapshot). */
  readonly lastCompletedBackup = signal<{
    snapshot_id: string;
    engine: string;
    status: string;
    success: boolean;
    summary: string;
    log_available: boolean;
  } | null>(null);

  /** Buffer delle righe di log strutturate emesse dal demone Python. */
  readonly daemonLogs = signal<string[]>([]);

  /**
   * Unione ordinata delle righe Live Log del demone e delle azioni tracciate da `tsrUiLogHistory`
   * pronta per essere passata direttamente a `<tsr-log-console>`.
   */
  readonly combinedConsoleLines = computed<string[]>(() => {
    const backend = this.daemonLogs();
    const ui = tsrUiLogHistory().map((e) => e.formatted).slice(0, 40).reverse();
    return [...backend, ...ui].slice(-MAX_DAEMON_LOG_LINES);
  });

  /**
   * Avvia la connessione WebSocket verso `/ws/v1/events` e pre-popola lo storico log SQLite.
   */
  connect(): void {
    this.manualStop = false;
    if (this.socket && (this.socket.readyState === WebSocket.OPEN || this.socket.readyState === WebSocket.CONNECTING)) {
      return;
    }
    this.clearReconnectTimer();

    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const token = this.api.getToken();
    const query = token ? `?token=${encodeURIComponent(token)}` : '';
    const wsUrl = `${proto}//${window.location.host}/ws/v1/events${query}`;

    tsrUiLog('INFO', 'VindexWsService.connect', `Connessione WebSocket verso ${proto}//${window.location.host}/ws/v1/events`);

    try {
      const ws = new WebSocket(wsUrl);
      this.socket = ws;

      ws.onopen = () => {
        this.connected.set(true);
        this.reconnectAttempt = 0;
        tsrUiLog('INFO', 'VindexWsService.onopen', 'Canale WebSocket con vindex-daemon stabilito');
        void this.preloadRecentDbLogs();
      };

      ws.onmessage = (ev: MessageEvent) => {
        this.handleIncomingFrame(String(ev.data || ''));
      };

      ws.onerror = () => {
        tsrUiLog('WARN', 'VindexWsService.onerror', 'Errore rilevato sul canale WebSocket');
      };

      ws.onclose = () => {
        this.connected.set(false);
        this.socket = null;
        if (!this.manualStop) {
          this.scheduleReconnect();
        }
      };
    } catch (err) {
      this.connected.set(false);
      tsrUiLog('ERROR', 'VindexWsService.connect', `Impossibile aprire WebSocket: ${String(err)}`);
      this.scheduleReconnect();
    }
  }

  /**
   * Chiude volontariamente il WebSocket disattivando la riconnessione automatica.
   */
  disconnect(): void {
    this.manualStop = true;
    this.clearReconnectTimer();
    if (this.socket) {
      this.socket.close();
      this.socket = null;
    }
    this.connected.set(false);
    tsrUiLog('INFO', 'VindexWsService.disconnect', 'WebSocket chiuso su richiesta client');
  }

  /**
   * Svuota il buffer delle righe del demone nella console Live Log.
   */
  clearDaemonLogs(): void {
    this.daemonLogs.set([]);
  }

  /**
   * Aggiunge manualmente una riga formattata al buffer della console.
   *
   * @param line Riga di log già formattata.
   */
  appendDaemonLine(line: string): void {
    if (!line) return;
    this.daemonLogs.update((prev) => [...prev, line].slice(-MAX_DAEMON_LOG_LINES));
  }

  /**
   * Carica gli ultimi eventi registrati in SQLite all'apertura della connessione.
   */
  private async preloadRecentDbLogs(): Promise<void> {
    try {
      const records = await this.api.listLogs(40);
      if (records.length > 0 && this.daemonLogs().length === 0) {
        const lines = [...records].reverse().map((r) => r.message);
        this.daemonLogs.set(lines);
      }
    } catch {
      // Ignora silenziosamente se il caricamento iniziale fallisce
    }
  }

  /**
   * Interpreta un frame JSON ricevuto dal server WebSocket aggiornando i relativi Signals.
   *
   * @param raw Stringa JSON ricevuta.
   */
  private handleIncomingFrame(raw: string): void {
    let frame: VindexWsEventFrame;
    try {
      frame = JSON.parse(raw) as VindexWsEventFrame;
    } catch {
      return;
    }

    const d = frame.data || {};
    switch (frame.type) {
      case 'initial_state': {
        const st = d as unknown as VindexDaemonStatus;
        if (st.version) this.daemonVersion.set(st.version);
        if (st.state) this.daemonState.set(st.state);
        this.activeProfileId.set(st.active_profile_id || '');
        if (st.progress) this.progress.set(st.progress);
        if (st.engines) this.engines.set(st.engines);
        break;
      }

      case 'status_changed': {
        const nextState = (d['state'] as VindexBackupState) || 'IDLE';
        this.daemonState.set(nextState);
        if (typeof d['active_profile_id'] === 'string') {
          this.activeProfileId.set(d['active_profile_id']);
        }
        if (nextState === 'IDLE') {
          this.progress.update((p) => ({ ...p, speed: '', eta: '' }));
        }
        break;
      }

      case 'progress_updated': {
        if (d['state']) {
          this.daemonState.set(d['state'] as VindexBackupState);
        }
        this.progress.set({
          percentage: Number(d['percentage'] ?? 0),
          current_file: String(d['current_file'] ?? ''),
          speed: String(d['speed'] ?? ''),
          eta: String(d['eta'] ?? ''),
          bytes_transferred: Number(d['bytes_transferred'] ?? 0),
          files_transferred: Number(d['files_transferred'] ?? 0),
        });
        break;
      }

      case 'backup_completed': {
        const success = Boolean(d['success']);
        const snapId = String(d['snapshot_id'] || '');
        const summary = String(d['summary'] || '');
        const status = String(d['status'] || (success ? 'SUCCESS' : 'FAILED'));
        this.lastCompletedBackup.set({
          snapshot_id: snapId,
          engine: String(d['engine'] || ''),
          status,
          success,
          summary,
          log_available: Boolean(d['log_available']),
        });
        this.progress.update((p) => ({
          ...p,
          percentage: success ? 100 : p.percentage,
        }));

        if (success) {
          showTsrToast(
            this.i18n.translate('progress.status_success'),
            'success',
            `${snapId} — ${summary}`,
          );
        } else if (status === 'CANCELLED') {
          showTsrToast(this.i18n.translate('progress.status_cancelled'), 'warning', snapId);
        } else {
          showTsrToast(this.i18n.translate('progress.status_failed'), 'danger', summary);
        }
        break;
      }

      case 'log_emitted': {
        const line = String(d['formatted_line'] || '');
        this.appendDaemonLine(line);
        break;
      }

      default:
        break;
    }
  }

  /**
   * Pianifica un nuovo tentativo di connessione WebSocket con backoff esponenziale (1s .. 10s).
   */
  private scheduleReconnect(): void {
    this.clearReconnectTimer();
    const delayMs = Math.min(10000, 1000 * Math.pow(1.6, this.reconnectAttempt++));
    this.reconnectTimer = setTimeout(() => {
      this.connect();
    }, delayMs);
  }

  /**
   * Cancella un eventuale timer di riconnessione pendente.
   */
  private clearReconnectTimer(): void {
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }
}
