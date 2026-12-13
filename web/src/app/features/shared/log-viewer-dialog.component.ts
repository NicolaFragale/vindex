/**
 * Finestra modale `<vindex-log-viewer-dialog>` per la lettura e il download
 * del report strutturato `<snapshot_id>.log` generato da `TarEngine`.
 */
import { CommonModule } from '@angular/common';
import { Component, EventEmitter, Input, Output, inject } from '@angular/core';
import { TsrButtonComponent, TsrDialogComponent, tsrUiLog } from '@nf/tessera';
import { VindexI18nService, VindexTranslatePipe } from '../../core/services/vindex-i18n.service';

/**
 * Visualizzatore modale monospace per i file `.log` degli snapshot Tar.
 */
@Component({
  selector: 'vindex-log-viewer-dialog',
  standalone: true,
  imports: [CommonModule, TsrDialogComponent, TsrButtonComponent, VindexTranslatePipe],
  template: `
    <tsr-dialog
      size="lg"
      [open]="open"
      [title]="dialogTitle"
      [subtitle]="dialogSubtitle"
      (openChange)="onOpenChange($event)"
    >
      <pre class="vlv__pre">{{ content }}</pre>

      <div dialogFooter>
        <tsr-button
          *ngIf="content"
          variant="secondary"
          icon="download"
          (clicked)="downloadLog()"
        >
          .log
        </tsr-button>
        <tsr-button variant="primary" (clicked)="onOpenChange(false)">
          {{ 'web.close' | vindexT }}
        </tsr-button>
      </div>
    </tsr-dialog>
  `,
  styles: [
    `
      .vlv__pre {
        margin: 0;
        padding: 12px;
        max-height: 56vh;
        overflow: auto;
        border: 1px solid var(--tsr-border);
        border-radius: var(--tsr-radius-md);
        background: var(--tsr-bg-app);
        color: var(--tsr-text-primary);
        font-family: var(--tsr-font-mono);
        font-size: 11.5px;
        line-height: 1.5;
        white-space: pre-wrap;
        word-break: break-word;
      }
    `,
  ],
})
export class LogViewerDialogComponent {
  private readonly i18n = inject(VindexI18nService);

  /** Visibilità della modale. */
  @Input() open = false;
  /** Nome base del file di log (es. `'snap-20261210-104500.log'`). */
  @Input() filename = '';
  /** Percorso completo sul server del file `.log`. */
  @Input() logPath = '';
  /** Contenuto testuale del report. */
  @Input() content = '';

  /** Emesso alla chiusura della modale. */
  @Output() openChange = new EventEmitter<boolean>();

  /**
   * Calcola il titolo localizzato della modale.
   *
   * @returns Stringa titolo tradotta.
   */
  get dialogTitle(): string {
    return this.i18n.translate('log.dialog_title', { filename: this.filename || 'snapshot.log' });
  }

  /**
   * Calcola il sottotitolo con il percorso completo del file `.log`.
   *
   * @returns Stringa sottotitolo tradotta.
   */
  get dialogSubtitle(): string {
    return this.logPath ? this.i18n.translate('log.dialog_path_label', { path: this.logPath }) : '';
  }

  /**
   * Esporta localmente nel browser il contenuto del report `.log`.
   */
  downloadLog(): void {
    const blob = new Blob([this.content], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = this.filename || 'vindex-report.log';
    a.click();
    URL.revokeObjectURL(url);
    tsrUiLog('INFO', 'LogViewerDialogComponent.downloadLog', `Scaricato report '${a.download}'`);
  }

  /**
   * Chiude la modale notificando il componente padre.
   *
   * @param next Stato booleano.
   */
  onOpenChange(next: boolean): void {
    this.open = next;
    this.openChange.emit(next);
  }
}
