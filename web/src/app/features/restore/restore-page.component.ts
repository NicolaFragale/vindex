/**
 * Pagina `<vindex-restore-page>` (*Ripristino Snapshot*) della Web GUI Vindex.
 *
 * Replica 1:1 la seconda vista di `src/gui/app.py` con i componenti `@nf/tessera`:
 * - Gruppo 1: Ricerca istantanea (ID, motore, data, cartelle), ordinamento e sincronizzazione da disco
 * - Gruppo 2: Ispettore dettagli dello snapshot selezionato con azioni *Visualizza Log...* e *Ripristina...*
 * - Gruppo 3: Elenco di tutti gli snapshot (`rsync`, `borg`, `tar`) con badge stato e azioni rapide per riga.
 */
import { CommonModule } from '@angular/common';
import { Component, OnInit, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import {
  TsrActionRowComponent,
  TsrBadgeComponent,
  TsrButtonComponent,
  TsrComboRowComponent,
  TsrEmptyStateComponent,
  TsrIconComponent,
  TsrPreferencesGroupComponent,
  TsrPreferencesPageComponent,
  TsrSelectOption,
  TsrTooltipDirective,
  showTsrToast,
  tsrUiLog,
} from '@nf/tessera';
import { VindexSnapshotDto } from '../../core/models/vindex.models';
import { VindexApiService } from '../../core/services/vindex-api.service';
import { VindexI18nService, VindexTranslatePipe } from '../../core/services/vindex-i18n.service';
import { FolderPickerDialogComponent } from '../shared/folder-picker-dialog.component';
import { LogViewerDialogComponent } from '../shared/log-viewer-dialog.component';

/** Criteri di ordinamento supportati per la cronologia snapshot. */
type SnapshotSortMode = 'date_desc' | 'date_asc' | 'id_asc' | 'id_desc' | 'dir_asc';

/**
 * Formatta una dimensione in byte in formato binario leggibile (`B`, `KB`, `MB`, `GB`).
 *
 * @param bytes Numero di byte.
 * @returns Stringa formattata.
 */
function formatSnapshotBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 B';
  let v = bytes;
  for (const u of ['B', 'KB', 'MB', 'GB', 'TB']) {
    if (Math.abs(v) < 1024) return `${v.toFixed(1)} ${u}`;
    v /= 1024;
  }
  return `${v.toFixed(1)} PB`;
}

/**
 * Componente standalone della scheda *Ripristino Snapshot*.
 */
@Component({
  selector: 'vindex-restore-page',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    TsrPreferencesPageComponent,
    TsrPreferencesGroupComponent,
    TsrActionRowComponent,
    TsrComboRowComponent,
    TsrBadgeComponent,
    TsrButtonComponent,
    TsrIconComponent,
    TsrEmptyStateComponent,
    TsrTooltipDirective,
    VindexTranslatePipe,
    FolderPickerDialogComponent,
    LogViewerDialogComponent,
  ],
  template: `
    <tsr-preferences-page [title]="'restore.page_title' | vindexT">
      <!-- 1. Ricerca e Ordinamento Snapshot -->
      <tsr-preferences-group
        [title]="'restore.filter_group_title' | vindexT"
        [description]="'restore.filter_group_desc' | vindexT"
      >
        <tsr-button
          groupHeaderSuffix
          size="sm"
          variant="secondary"
          icon="refresh"
          [loading]="syncing()"
          (clicked)="syncFromDisk()"
        >
          {{ 'restore.btn_refresh_disk' | vindexT }}
        </tsr-button>

        <div class="vrp__search-row">
          <tsr-icon name="search" [size]="16" class="vrp__search-icon"></tsr-icon>
          <span class="vrp__search-label">{{ 'restore.search_row' | vindexT }}</span>
          <input
            type="search"
            class="vrp__search-input"
            [placeholder]="'restore.search_placeholder' | vindexT"
            [ngModel]="searchQuery()"
            (ngModelChange)="searchQuery.set($event)"
          />
        </div>

        <tsr-combo-row
          icon="sliders"
          [title]="'restore.sort_row' | vindexT"
          [options]="sortOptions()"
          [value]="sortMode()"
          (valueChange)="onSortChanged($event)"
        ></tsr-combo-row>
      </tsr-preferences-group>

      <!-- 2. Dettagli Snapshot Selezionato -->
      <tsr-preferences-group
        [title]="'restore.detail_group_title' | vindexT"
        [description]="'restore.detail_group_desc' | vindexT"
      >
        <tsr-action-row
          *ngIf="!selectedSnapshot()"
          icon="info"
          [title]="'restore.detail_none_title' | vindexT"
          [subtitle]="'restore.detail_none_sub' | vindexT"
        ></tsr-action-row>

        <tsr-action-row
          *ngIf="selectedSnapshot() as sel"
          icon="layers"
          iconTone="primary"
          [accent]="true"
          [title]="'restore.detail_selected_title' | vindexT: { id: sel.id, engine: sel.engine.toUpperCase() }"
          [subtitle]="buildDetailSubtitle(sel)"
        >
          <div class="vrp__actions">
            <tsr-button
              *ngIf="sel.log_available"
              size="sm"
              variant="secondary"
              icon="file-text"
              (clicked)="openSnapshotLog(sel)"
            >
              {{ 'restore.btn_view_log' | vindexT }}
            </tsr-button>

            <tsr-button
              size="sm"
              variant="primary"
              icon="download"
              [disabled]="sel.status !== 'SUCCESS' || restoring()"
              [loading]="restoring()"
              (clicked)="promptRestoreTarget(sel)"
            >
              {{ 'restore.btn_restore_selected' | vindexT }}
            </tsr-button>
          </div>
        </tsr-action-row>
      </tsr-preferences-group>

      <!-- 3. Tutti gli Snapshot Disponibili -->
      <tsr-preferences-group
        [title]="'restore.list_group_title' | vindexT"
        [description]="'restore.list_group_desc' | vindexT"
      >
        <div *ngIf="filteredSnapshots().length === 0" class="vrp__empty-wrap">
          <tsr-empty-state
            icon="hard-drive"
            [title]="'restore.empty_title' | vindexT"
            [description]="'restore.empty_sub' | vindexT"
            [actionLabel]="'restore.btn_refresh_disk' | vindexT"
            actionIcon="refresh"
            (actionClicked)="syncFromDisk()"
          ></tsr-empty-state>
        </div>

        <tsr-action-row
          *ngFor="let snap of filteredSnapshots()"
          [icon]="snap.engine === 'tar' ? 'folder' : snap.engine === 'borg' ? 'layers' : 'hard-drive'"
          [iconTone]="snap.status === 'SUCCESS' ? 'success' : snap.status === 'CANCELLED' ? 'warning' : 'danger'"
          [activatable]="true"
          [accent]="selectedSnapshot()?.id === snap.id"
          [title]="snap.id + '  [' + snap.engine.toUpperCase() + ']'"
          [subtitle]="buildRowSubtitle(snap)"
          (activated)="selectSnapshot(snap)"
        >
          <div class="vrp__actions">
            <tsr-badge
              [tone]="snap.status === 'SUCCESS' ? 'success' : snap.status === 'CANCELLED' ? 'warning' : 'danger'"
            >
              {{ snap.status }}
            </tsr-badge>

            <tsr-button
              *ngIf="snap.log_available"
              size="sm"
              variant="secondary"
              icon="file-text"
              [tsrTooltip]="'restore.btn_row_log_tip' | vindexT: { name: snap.id + '.log' }"
              (clicked)="openSnapshotLog(snap)"
            >
              {{ 'restore.btn_row_log' | vindexT }}
            </tsr-button>

            <tsr-button
              size="sm"
              variant="primary"
              icon="download"
              [disabled]="snap.status !== 'SUCCESS' || restoring()"
              (clicked)="promptRestoreTarget(snap)"
            >
              {{ 'restore.btn_row_restore' | vindexT }}
            </tsr-button>
          </div>
        </tsr-action-row>
      </tsr-preferences-group>
    </tsr-preferences-page>

    <!-- Selettore Directory Destinazione Ripristino -->
    <vindex-folder-picker-dialog
      [open]="restorePickerOpen()"
      [title]="restorePickerTitle()"
      (openChange)="restorePickerOpen.set($event)"
      (folderSelected)="executeRestore($event)"
    ></vindex-folder-picker-dialog>

    <!-- Visualizzatore Report <snapshot_id>.log -->
    <vindex-log-viewer-dialog
      [open]="logDialogOpen()"
      [filename]="logDialogFilename()"
      [logPath]="logDialogPath()"
      [content]="logDialogContent()"
      (openChange)="logDialogOpen.set($event)"
    ></vindex-log-viewer-dialog>
  `,
  styles: [
    `
      .vrp__search-row {
        display: flex;
        align-items: center;
        gap: 10px;
        min-height: 52px;
        padding: 10px 16px;
        background: var(--tsr-bg-surface);
      }
      .vrp__search-icon {
        color: var(--tsr-primary);
      }
      .vrp__search-label {
        font-size: 13.5px;
        font-weight: 650;
        color: var(--tsr-text-primary);
      }
      .vrp__search-input {
        flex: 1;
        height: var(--tsr-control-height-md);
        padding: 0 12px;
        border: 1px solid var(--tsr-border);
        border-radius: var(--tsr-radius-sm);
        background: var(--tsr-bg-surface-alt);
        color: var(--tsr-text-primary);
        font-family: var(--tsr-font-sans);
        font-size: 13px;
        outline: none;
      }
      .vrp__search-input:focus {
        border-color: var(--tsr-primary);
        box-shadow: var(--tsr-focus-ring);
      }
      .vrp__actions {
        display: inline-flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
      }
      .vrp__empty-wrap {
        padding: 16px;
      }
    `,
  ],
})
export class RestorePageComponent implements OnInit {
  private readonly api = inject(VindexApiService);
  private readonly i18n = inject(VindexI18nService);

  /** Elenco completo degli snapshot caricati dal demone. */
  readonly snapshots = signal<VindexSnapshotDto[]>([]);
  /** Snapshot correntemente selezionato per l'ispezione dettagliata. */
  readonly selectedSnapshot = signal<VindexSnapshotDto | null>(null);
  /** Testo di ricerca libero. */
  readonly searchQuery = signal<string>('');
  /** Modalità di ordinamento attiva. */
  readonly sortMode = signal<SnapshotSortMode>('date_desc');
  /** Flag di sincronizzazione da disco in corso. */
  readonly syncing = signal<boolean>(false);
  /** Flag di operazione di ripristino in corso. */
  readonly restoring = signal<boolean>(false);

  // Stato modale Folder Picker per destinazione restore
  readonly restorePickerOpen = signal<boolean>(false);
  readonly restoreTargetSnapshot = signal<VindexSnapshotDto | null>(null);
  readonly restorePickerTitle = signal<string>('');

  // Stato modale Log Viewer
  readonly logDialogOpen = signal<boolean>(false);
  readonly logDialogFilename = signal<string>('');
  readonly logDialogPath = signal<string>('');
  readonly logDialogContent = signal<string>('');

  /** Opzioni localizzate per il selettore di ordinamento. */
  readonly sortOptions = computed<TsrSelectOption[]>(() => {
    this.i18n.revision();
    return [
      { value: 'date_desc', label: this.i18n.translate('restore.sort_date_desc') },
      { value: 'date_asc', label: this.i18n.translate('restore.sort_date_asc') },
      { value: 'id_asc', label: this.i18n.translate('restore.sort_id_asc') },
      { value: 'id_desc', label: this.i18n.translate('restore.sort_id_desc') },
      { value: 'dir_asc', label: this.i18n.translate('restore.sort_dir_asc') },
    ];
  });

  /** Lista snapshot filtrata e ordinata reattivamente. */
  readonly filteredSnapshots = computed<VindexSnapshotDto[]>(() => {
    const q = this.searchQuery().trim().toLowerCase();
    const mode = this.sortMode();

    let list = this.snapshots().filter((s) => {
      if (!q) return true;
      const haystack = [
        s.id,
        s.engine,
        s.timestamp,
        s.status,
        s.snapshot_ref,
        ...(s.contained_dirs || []),
      ]
        .join(' ')
        .toLowerCase();
      return haystack.includes(q);
    });

    list = [...list].sort((a, b) => {
      switch (mode) {
        case 'date_asc':
          return a.timestamp.localeCompare(b.timestamp);
        case 'id_asc':
          return a.id.localeCompare(b.id);
        case 'id_desc':
          return b.id.localeCompare(a.id);
        case 'dir_asc': {
          const da = (a.contained_dirs?.[0] || '').toLowerCase();
          const db = (b.contained_dirs?.[0] || '').toLowerCase();
          return da.localeCompare(db) || b.timestamp.localeCompare(a.timestamp);
        }
        case 'date_desc':
        default:
          return b.timestamp.localeCompare(a.timestamp);
      }
    });

    return list;
  });

  /**
   * Carica la cronologia snapshot all'inizializzazione del componente.
   */
  ngOnInit(): void {
    void this.reloadSnapshots(false);
  }

  /**
   * Ricarica l'elenco degli snapshot dal database SQLite (e opzionalmente dal disco).
   *
   * @param syncDisk Se `true`, scansiona anche il disco prima di leggere SQLite.
   */
  async reloadSnapshots(syncDisk = false): Promise<void> {
    try {
      const list = await this.api.listSnapshots('', syncDisk);
      this.snapshots.set(list);
      const currSel = this.selectedSnapshot();
      if (currSel) {
        const updated = list.find((s) => s.id === currSel.id) || null;
        this.selectedSnapshot.set(updated);
      } else if (list.length > 0) {
        this.selectedSnapshot.set(list[0]);
      }
    } catch (err) {
      tsrUiLog('WARN', 'RestorePageComponent.reloadSnapshots', `Errore caricamento snapshot: ${String(err)}`);
    }
  }

  /**
   * Forza la scoperta su disco di nuovi snapshot `rsync`, `borg` e `tar`.
   */
  async syncFromDisk(): Promise<void> {
    this.syncing.set(true);
    try {
      const res = await this.api.syncSnapshotsFromDisk();
      this.snapshots.set(res.snapshots);
      if (!this.selectedSnapshot() && res.snapshots.length > 0) {
        this.selectedSnapshot.set(res.snapshots[0]);
      }
      showTsrToast(`${res.snapshots.length} snapshot`, 'success');
    } catch (err: any) {
      const msg = err?.error?.error || String(err?.message || err);
      showTsrToast(this.i18n.translate('alerts.generic_err_title'), 'danger', msg);
    } finally {
      this.syncing.set(false);
    }
  }

  /**
   * Aggiorna il criterio di ordinamento della lista snapshot.
   *
   * @param raw Valore scelto dal `<tsr-combo-row>`.
   */
  onSortChanged(raw: string): void {
    this.sortMode.set(raw as SnapshotSortMode);
  }

  /**
   * Seleziona uno snapshot per mostrarlo nel pannello dettagli superiore.
   *
   * @param snap Snapshot cliccato.
   */
  selectSnapshot(snap: VindexSnapshotDto): void {
    this.selectedSnapshot.set(snap);
    tsrUiLog('INFO', 'RestorePageComponent.selectSnapshot', `Selezionato snapshot '${snap.id}'`);
  }

  /**
   * Formatta il sottotitolo multi-riga per il pannello *2. Dettagli Snapshot Selezionato*.
   *
   * @param s Snapshot selezionato.
   * @returns Testo localizzato multi-riga.
   */
  buildDetailSubtitle(s: VindexSnapshotDto): string {
    const dateStr = s.timestamp.slice(0, 19).replace('T', ' ');
    const dirsLine =
      s.contained_dirs && s.contained_dirs.length > 0
        ? this.i18n.translate('restore.detail_dirs_line', { dirs: s.contained_dirs.join(', ') })
        : '';
    const logLine = s.log_available
      ? this.i18n.translate('restore.detail_log_line', { path: s.log_path })
      : '';

    return this.i18n.translate('restore.detail_selected_sub', {
      date: dateStr,
      files: s.total_files,
      size: formatSnapshotBytes(s.total_bytes),
      ref: s.snapshot_ref || '--',
      dirs_line: dirsLine,
      log_line: logLine,
    });
  }

  /**
   * Formatta il sottotitolo compatto per ciascuna riga della lista snapshot.
   *
   * @param s Snapshot della riga.
   * @returns Testo localizzato.
   */
  buildRowSubtitle(s: VindexSnapshotDto): string {
    const dateStr = s.timestamp.slice(0, 19).replace('T', ' ');
    const sizePart = s.total_bytes > 0 ? ` | ${formatSnapshotBytes(s.total_bytes)}` : '';
    const dirsPart =
      s.contained_dirs && s.contained_dirs.length > 0
        ? this.i18n.translate('restore.row_dirs_part', { dirs: s.contained_dirs.join(', ') })
        : '';

    return this.i18n.translate('restore.row_sub_fmt', {
      date: dateStr,
      files: s.total_files,
      size_part: sizePart,
      status: s.status,
      dirs_part: dirsPart,
    });
  }

  /**
   * Carica e apre il report `<snapshot_id>.log` nella modale monospace.
   *
   * @param snap Snapshot di cui leggere il report `.log`.
   */
  async openSnapshotLog(snap: VindexSnapshotDto): Promise<void> {
    this.selectSnapshot(snap);
    try {
      const res = await this.api.getSnapshotLog(snap.id);
      this.logDialogFilename.set(res.filename);
      this.logDialogPath.set(res.log_path);
      this.logDialogContent.set(res.content);
      this.logDialogOpen.set(true);
    } catch (err: any) {
      const msg = err?.error?.error || this.i18n.translate('alerts.log_unavailable_body');
      showTsrToast(this.i18n.translate('alerts.log_unavailable_title'), 'warning', msg);
    }
  }

  /**
   * Apre il selettore di cartelle per scegliere la directory di destinazione del ripristino.
   *
   * @param snap Snapshot da ripristinare.
   */
  promptRestoreTarget(snap: VindexSnapshotDto): void {
    this.selectSnapshot(snap);
    this.restoreTargetSnapshot.set(snap);
    this.restorePickerTitle.set(
      this.i18n.translate('restore.dialog_select_target', { id: snap.id }),
    );
    this.restorePickerOpen.set(true);
  }

  /**
   * Invia al demone la richiesta di ripristino verso `targetDir`.
   *
   * @param targetDir Percorso assoluto di destinazione selezionato dall'utente.
   */
  async executeRestore(targetDir: string): Promise<void> {
    const snap = this.restoreTargetSnapshot();
    if (!snap || !targetDir) return;

    this.restoring.set(true);
    try {
      const res = await this.api.restoreSnapshot(snap.id, targetDir, []);
      if (res.success) {
        showTsrToast(
          this.i18n.translate('alerts.restore_ok_title'),
          'success',
          this.i18n.translate('alerts.restore_ok_body', { path: targetDir }),
        );
      } else {
        showTsrToast(this.i18n.translate('alerts.restore_err_title'), 'danger', res.message);
      }
    } catch (err: any) {
      const msg = err?.error?.message || err?.error?.error || this.i18n.translate('alerts.restore_err_body');
      showTsrToast(this.i18n.translate('alerts.restore_err_title'), 'danger', msg);
    } finally {
      this.restoring.set(false);
    }
  }
}
