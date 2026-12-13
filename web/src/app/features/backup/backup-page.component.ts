/**
 * Pagina principale `<vindex-backup-page>` (*Backup & Sorgenti*) della Web GUI Vindex.
 *
 * Replica 1:1 i 7 gruppi preferenze della GUI GTK4 (`src/gui/app.py`) usando `@nf/tessera`:
 * - Gruppo 0: Gestione Profilo (selezione, nuovo profilo, import/export JSON, eliminazione)
 * - Gruppo 1: Motore di Backup (`rsync`, `borg`, `tar`) + metodo di compressione Tar (`gz`, `bz2`, `xz`, `zst`)
 * - Gruppo 2 (rsync/borg): Directory Standard XDG della Home + Switch Dotfiles
 * - Gruppo 3 (rsync/borg): Cartelle Personalizzate (`<tsr-path-list>` + esplora cartelle)
 * - Gruppo 2 (tar): Albero Selettivo Lazy `<vindex-tar-tree>`
 * - Gruppo 4: Destinazione del Backup
 * - Gruppo 5: Esecuzione e Stato Avanzamento (`<tsr-job-runner>` + pulsante ultimo report `.log` Tar)
 * - Gruppo 6: Registro Operazioni in Tempo Reale (`<tsr-log-console>`)
 */
import { CommonModule } from '@angular/common';
import {
  Component,
  EventEmitter,
  OnInit,
  Output,
  ViewChild,
  computed,
  effect,
  inject,
  signal,
} from '@angular/core';
import { FormsModule } from '@angular/forms';
import {
  TsrActionRowComponent,
  TsrButtonComponent,
  TsrComboRowComponent,
  TsrDialogComponent,
  TsrFieldComponent,
  TsrJobRunnerComponent,
  TsrLogConsoleComponent,
  TsrPathListComponent,
  TsrPreferencesGroupComponent,
  TsrPreferencesPageComponent,
  TsrSelectOption,
  TsrSwitchRowComponent,
  TsrTooltipDirective,
  clearNfUiLogHistory,
  showTsrToast,
  tsrUiLog,
} from '@nf/tessera';
import {
  VindexEngineType,
  VindexProfile,
  VindexTarCompression,
  VindexTarSelectionConfig,
} from '../../core/models/vindex.models';
import { VindexApiService } from '../../core/services/vindex-api.service';
import { VindexI18nService, VindexTranslatePipe } from '../../core/services/vindex-i18n.service';
import { VindexWsService } from '../../core/services/vindex-ws.service';
import { FolderPickerDialogComponent } from '../shared/folder-picker-dialog.component';
import { LogViewerDialogComponent } from '../shared/log-viewer-dialog.component';
import { TarTreeComponent } from './tar-tree.component';

/** Destinazione attiva del selettore di cartelle server-side. */
type FolderPickerTarget = 'destination' | 'custom_source' | 'tar_root';

/**
 * Componente standalone della scheda *Backup & Sorgenti*.
 */
@Component({
  selector: 'vindex-backup-page',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    TsrPreferencesPageComponent,
    TsrPreferencesGroupComponent,
    TsrActionRowComponent,
    TsrComboRowComponent,
    TsrSwitchRowComponent,
    TsrPathListComponent,
    TsrJobRunnerComponent,
    TsrLogConsoleComponent,
    TsrButtonComponent,
    TsrDialogComponent,
    TsrFieldComponent,
    TsrTooltipDirective,
    VindexTranslatePipe,
    FolderPickerDialogComponent,
    LogViewerDialogComponent,
    TarTreeComponent,
  ],
  template: `
    <tsr-preferences-page>
      <!-- 0. Gestione Profilo -->
      <tsr-preferences-group
        [title]="'profile.group_title' | vindexT"
        [description]="'profile.group_desc' | vindexT"
      >
        <tsr-combo-row
          icon="user"
          [title]="'profile.active_row' | vindexT"
          [options]="profileSelectOptions()"
          [value]="activeProfile().id"
          [disabled]="isBackupRunning()"
          (valueChange)="onSelectProfileId($event)"
        ></tsr-combo-row>

        <tsr-action-row
          icon="file-text"
          [title]="activeProfile().name"
          [subtitle]="'ID: ' + activeProfile().id"
          [monoSubtitle]="true"
        >
          <div class="vbp__row-actions">
            <tsr-button
              size="sm"
              variant="secondary"
              icon="plus"
              [disabled]="isBackupRunning()"
              (clicked)="openNewProfileDialog()"
            >
              {{ 'web.profile_new_btn' | vindexT }}
            </tsr-button>

            <tsr-button
              size="sm"
              variant="secondary"
              icon="upload"
              [tsrTooltip]="'profile.btn_load_tip' | vindexT"
              [disabled]="isBackupRunning()"
              (clicked)="fileInput.click()"
            >
              {{ 'profile.btn_load' | vindexT }}
            </tsr-button>
            <input
              #fileInput
              type="file"
              accept=".json,application/json"
              class="vbp__hidden-file"
              (change)="onImportProfileFile($event)"
            />

            <tsr-button
              size="sm"
              variant="secondary"
              icon="download"
              [tsrTooltip]="'profile.btn_export_tip' | vindexT"
              (clicked)="exportActiveProfileJson()"
            >
              {{ 'profile.btn_export' | vindexT }}
            </tsr-button>

            <tsr-button
              *ngIf="activeProfile().id !== 'default'"
              size="sm"
              variant="danger"
              icon="trash"
              [disabled]="isBackupRunning()"
              (clicked)="deleteCurrentProfile()"
            >
              {{ 'web.profile_delete_btn' | vindexT }}
            </tsr-button>
          </div>
        </tsr-action-row>
      </tsr-preferences-group>

      <!-- 1. Motore di Backup -->
      <tsr-preferences-group
        [title]="'engine.group_title' | vindexT"
        [description]="'engine.group_desc' | vindexT"
      >
        <tsr-combo-row
          icon="cpu"
          [title]="'engine.tech_row' | vindexT"
          [options]="engineOptions()"
          [value]="activeProfile().engine"
          [disabled]="isBackupRunning()"
          (valueChange)="onEngineChanged($event)"
        ></tsr-combo-row>

        <tsr-combo-row
          *ngIf="activeProfile().engine === 'tar'"
          icon="layers"
          [title]="'engine.tar_comp_row' | vindexT"
          [subtitle]="'engine.tar_comp_sub' | vindexT"
          [options]="tarCompressionOptions()"
          [value]="tarCompression()"
          [disabled]="isBackupRunning()"
          (valueChange)="onTarCompressionChanged($event)"
        ></tsr-combo-row>
      </tsr-preferences-group>

      <!-- 2 & 3 (Modalità rsync / BorgBackup): Directory Standard XDG + Cartelle Personalizzate -->
      <ng-container *ngIf="activeProfile().engine !== 'tar'">
        <tsr-preferences-group
          [title]="'sources.std_title' | vindexT"
          [description]="'sources.std_desc' | vindexT"
        >
          <tsr-switch-row
            *ngFor="let entry of xdgEntries()"
            icon="folder"
            [title]="('sources.xdg_' + entry.key) | vindexT"
            [subtitle]="entry.path"
            [active]="isStandardDirIncluded(entry.path)"
            [disabled]="isBackupRunning()"
            (activeChange)="onToggleStandardDir(entry.path, $event)"
          ></tsr-switch-row>

          <tsr-switch-row
            icon="eye"
            [title]="'sources.hidden_title' | vindexT"
            [subtitle]="'sources.hidden_sub' | vindexT"
            [active]="activeProfile().include_hidden"
            [disabled]="isBackupRunning()"
            (activeChange)="onToggleHiddenFiles($event)"
          ></tsr-switch-row>
        </tsr-preferences-group>

        <tsr-preferences-group
          [title]="'sources.custom_title' | vindexT"
          [description]="'sources.custom_desc' | vindexT"
        >
          <tsr-button
            groupHeaderSuffix
            size="sm"
            variant="secondary"
            icon="folder"
            [disabled]="isBackupRunning()"
            (clicked)="openFolderPicker('custom_source')"
          >
            {{ 'sources.custom_add_btn' | vindexT }}
          </tsr-button>

          <tsr-path-list
            [paths]="customPaths()"
            [placeholder]="'sources.custom_add_row' | vindexT"
            [addLabel]="'sources.custom_add_btn' | vindexT"
            [disabled]="isBackupRunning()"
            (pathsChange)="onCustomPathsChanged($event)"
          ></tsr-path-list>
        </tsr-preferences-group>
      </ng-container>

      <!-- 2 (Modalità Tar Compresso): Directory Radice e Albero Selettivo Lazy -->
      <tsr-preferences-group
        *ngIf="activeProfile().engine === 'tar'"
        [title]="'tar_tree.group_title' | vindexT"
        [description]="'tar_tree.group_desc' | vindexT"
      >
        <vindex-tar-tree
          #tarTreeComp
          [rootPath]="tarRootPath()"
          [includeHidden]="activeProfile().include_hidden"
          [selectionConfig]="activeProfile().options.tar_selection"
          [disabled]="isBackupRunning()"
          (requestRootBrowse)="openFolderPicker('tar_root')"
          (includeHiddenChange)="onToggleHiddenFiles($event)"
          (selectionChange)="onTarSelectionChanged($event)"
        ></vindex-tar-tree>
      </tsr-preferences-group>

      <!-- 4. Destinazione del Backup -->
      <tsr-preferences-group
        [title]="'destination.group_title' | vindexT"
        [description]="'destination.group_desc' | vindexT"
      >
        <tsr-action-row
          icon="hard-drive"
          iconTone="primary"
          [title]="'destination.row_title' | vindexT"
          [subtitle]="activeProfile().destination_path || '--'"
          [monoSubtitle]="true"
        >
          <tsr-button
            size="sm"
            variant="primary"
            icon="folder"
            [disabled]="isBackupRunning()"
            (clicked)="openFolderPicker('destination')"
          >
            {{ 'destination.btn_browse' | vindexT }}
          </tsr-button>
        </tsr-action-row>
      </tsr-preferences-group>

      <!-- 5. Esecuzione e Stato Avanzamento -->
      <tsr-preferences-group [title]="'progress.group_title' | vindexT">
        <tsr-button
          *ngIf="lastTarSnapshotId()"
          groupHeaderSuffix
          size="sm"
          variant="secondary"
          icon="file-text"
          (clicked)="openLastTarLog()"
        >
          {{ 'progress.btn_view_tar_log' | vindexT }}
        </tsr-button>

        <tsr-job-runner
          [statusText]="runnerStatusText()"
          [progressLabel]="runnerBarLabel()"
          [progress]="ws.progress().percentage"
          [running]="isBackupRunning()"
          [currentItem]="ws.progress().current_file"
          [speed]="ws.progress().speed"
          [eta]="ws.progress().eta"
          [startLabel]="'progress.btn_start' | vindexT"
          [cancelLabel]="'progress.btn_cancel' | vindexT"
          [disabled]="!ws.connected()"
          (started)="onStartBackup()"
          (cancelled)="onCancelBackup()"
        ></tsr-job-runner>
      </tsr-preferences-group>

      <!-- 6. Registro Operazioni in Tempo Reale (Live Log) -->
      <tsr-preferences-group
        [title]="'log.group_title' | vindexT"
        [description]="'log.group_desc' | vindexT"
      >
        <tsr-log-console
          [title]="'log.group_title' | vindexT"
          [lines]="ws.combinedConsoleLines()"
          [maxHeight]="220"
          (cleared)="onClearConsole()"
        ></tsr-log-console>
      </tsr-preferences-group>
    </tsr-preferences-page>

    <!-- Modale Creazione Nuovo Profilo -->
    <tsr-dialog
      size="sm"
      [open]="newProfileDialogOpen()"
      [title]="'web.profile_new_title' | vindexT"
      (openChange)="newProfileDialogOpen.set($event)"
    >
      <div class="vbp__new-prof-form">
        <tsr-field
          [label]="'web.profile_id_label' | vindexT"
          placeholder="es. lavoro-tar"
          [value]="newProfileId()"
          (valueChange)="newProfileId.set($event)"
        ></tsr-field>
        <tsr-field
          [label]="'web.profile_name_label' | vindexT"
          placeholder="es. Backup Progetti Tar"
          [value]="newProfileName()"
          (valueChange)="newProfileName.set($event)"
        ></tsr-field>
      </div>
      <div dialogFooter>
        <tsr-button variant="secondary" (clicked)="newProfileDialogOpen.set(false)">
          {{ 'web.cancel' | vindexT }}
        </tsr-button>
        <tsr-button
          variant="primary"
          icon="check"
          [disabled]="!newProfileId().trim() || !newProfileName().trim()"
          (clicked)="confirmCreateProfile()"
        >
          {{ 'alerts.ok' | vindexT }}
        </tsr-button>
      </div>
    </tsr-dialog>

    <!-- Modale Selettore Cartelle Server-Side -->
    <vindex-folder-picker-dialog
      [open]="folderPickerOpen()"
      [title]="folderPickerTitle()"
      [initialPath]="folderPickerInitialPath()"
      (openChange)="folderPickerOpen.set($event)"
      (folderSelected)="onFolderPicked($event)"
    ></vindex-folder-picker-dialog>

    <!-- Modale Visualizzatore Report .log Tar -->
    <vindex-log-viewer-dialog
      [open]="logViewerOpen()"
      [filename]="logViewerFilename()"
      [logPath]="logViewerPath()"
      [content]="logViewerContent()"
      (openChange)="logViewerOpen.set($event)"
    ></vindex-log-viewer-dialog>
  `,
  styles: [
    `
      .vbp__row-actions {
        display: inline-flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
      }
      .vbp__hidden-file {
        display: none;
      }
      .vbp__new-prof-form {
        display: flex;
        flex-direction: column;
        gap: 12px;
      }
    `,
  ],
})
export class BackupPageComponent implements OnInit {
  private readonly api = inject(VindexApiService);
  private readonly i18n = inject(VindexI18nService);
  readonly ws = inject(VindexWsService);

  @ViewChild('tarTreeComp') tarTreeComp?: TarTreeComponent;

  /** Emesso al completamento di un backup per consentire alla vista Ripristino di aggiornarsi. */
  @Output() backupFinished = new EventEmitter<void>();

  /** Lista dei profili disponibili in SQLite. */
  readonly profiles = signal<VindexProfile[]>([]);

  /** Profilo correntemente attivo nell'interfaccia. */
  readonly activeProfile = signal<VindexProfile>({
    id: 'default',
    name: 'Backup Standard Home',
    engine: 'rsync',
    source_paths: [],
    exclude_patterns: [],
    destination_path: '',
    include_hidden: false,
    options: { defaults_v3_applied: true, tar_compression: 'gz' },
  });

  /** Mappa delle directory standard XDG (`etichetta -> percorso`). */
  readonly xdgDirsMap = signal<Record<string, string>>({});

  /** Ultimo snapshot Tar dotato di report `.log` consultabile. */
  readonly lastTarSnapshotId = signal<string>('');

  // Stato modale Nuovo Profilo
  readonly newProfileDialogOpen = signal<boolean>(false);
  readonly newProfileId = signal<string>('');
  readonly newProfileName = signal<string>('');

  // Stato modale Folder Picker
  readonly folderPickerOpen = signal<boolean>(false);
  readonly folderPickerTarget = signal<FolderPickerTarget>('destination');
  readonly folderPickerTitle = signal<string>('');
  readonly folderPickerInitialPath = signal<string>('');

  // Stato modale Log Viewer
  readonly logViewerOpen = signal<boolean>(false);
  readonly logViewerFilename = signal<string>('');
  readonly logViewerPath = signal<string>('');
  readonly logViewerContent = signal<string>('');

  /** Indica se il demone sta eseguendo o annullando un backup. */
  readonly isBackupRunning = computed<boolean>(() => {
    const st = this.ws.daemonState();
    return st === 'RUNNING' || st === 'CANCELLING';
  });

  /** Elenco ordinato delle coppie `{ key, path }` per le directory standard XDG. */
  readonly xdgEntries = computed<Array<{ key: string; path: string }>>(() =>
    Object.entries(this.xdgDirsMap()).map(([key, path]) => ({ key, path })),
  );

  /** Percorsi personalizzati (non XDG) del profilo corrente. */
  readonly customPaths = computed<string[]>(() => {
    const prof = this.activeProfile();
    const stdSet = new Set(Object.values(this.xdgDirsMap()));
    const base =
      prof.engine === 'tar'
        ? (prof.options.non_tar_source_paths ?? prof.source_paths)
        : prof.source_paths;
    return base.filter((p) => !stdSet.has(p));
  });

  /** Percorso della directory radice configurata per il motore Tar. */
  readonly tarRootPath = computed<string>(() => {
    const prof = this.activeProfile();
    return (
      prof.options.tar_root_path ||
      prof.options.tar_selection?.root_path ||
      (prof.engine === 'tar' && prof.source_paths.length > 0 ? prof.source_paths[0] : '')
    );
  });

  /** Metodo di compressione Tar attivo (`gz`, `bz2`, `xz`, `zst`). */
  readonly tarCompression = computed<VindexTarCompression>(() => {
    const raw = this.activeProfile().options.tar_compression;
    if (raw === 'bz2' || raw === 'xz' || raw === 'zst') return raw;
    return 'gz';
  });

  /** Opzioni per il selettore profilo attivo (`<tsr-combo-row>`). */
  readonly profileSelectOptions = computed<TsrSelectOption[]>(() =>
    this.profiles().map((p) => ({
      value: p.id,
      label: `${p.name} (${p.id})`,
    })),
  );

  /** Opzioni localizzate per il selettore motore (`rsync`, `borg`, `tar`). */
  readonly engineOptions = computed<TsrSelectOption[]>(() => {
    this.i18n.revision();
    const caps = this.ws.engines();
    const missing = this.i18n.translate('engine.not_installed_tag');
    return [
      {
        value: 'rsync',
        label: this.i18n.translate('engine.opt_rsync') + (caps.rsync ? '' : missing),
      },
      {
        value: 'borg',
        label: this.i18n.translate('engine.opt_borg') + (caps.borg ? '' : missing),
      },
      {
        value: 'tar',
        label: this.i18n.translate('engine.opt_tar') + (caps.tar.available ? '' : missing),
      },
    ];
  });

  /** Opzioni localizzate per il selettore metodo di compressione Tar. */
  readonly tarCompressionOptions = computed<TsrSelectOption[]>(() => {
    this.i18n.revision();
    const comps = this.ws.engines().tar.compressors;
    const missingComp = this.i18n.translate('engine.compressor_missing_tag');
    const codes: VindexTarCompression[] = ['gz', 'bz2', 'xz', 'zst'];
    return codes.map((code) => ({
      value: code,
      label: this.i18n.translate(`engine.comp_${code}`) + (comps[code] ? '' : missingComp),
    }));
  });

  /** Testo di stato localizzato per `<tsr-job-runner>`. */
  readonly runnerStatusText = computed<string>(() => {
    this.i18n.revision();
    const st = this.ws.daemonState();
    const pct = this.ws.progress().percentage.toFixed(1);
    if (st === 'RUNNING') {
      return this.i18n.translate('progress.status_running', { pct });
    }
    if (st === 'CANCELLING') {
      return this.i18n.translate('progress.status_cancelled');
    }
    const last = this.ws.lastCompletedBackup();
    if (last) {
      if (last.success) return this.i18n.translate('progress.status_success');
      if (last.status === 'CANCELLED') return this.i18n.translate('progress.status_cancelled');
      return this.i18n.translate('progress.status_failed');
    }
    return this.i18n.translate('progress.status_idle');
  });

  /** Etichetta sopra la barra di progresso in `<tsr-job-runner>`. */
  readonly runnerBarLabel = computed<string>(() => {
    this.i18n.revision();
    if (this.isBackupRunning()) {
      return `${this.ws.progress().percentage.toFixed(1)}%`;
    }
    const last = this.ws.lastCompletedBackup();
    if (last) {
      return last.success
        ? this.i18n.translate('progress.bar_completed')
        : this.i18n.translate('progress.bar_error');
    }
    return this.i18n.translate('progress.bar_ready');
  });

  constructor() {
    effect(() => {
      const completed = this.ws.lastCompletedBackup();
      if (completed) {
        if (completed.log_available) {
          this.lastTarSnapshotId.set(completed.snapshot_id);
        }
        this.backupFinished.emit();
      }
    });
  }

  /**
   * Carica all'avvio le directory XDG e la lista dei profili dal demone.
   */
  ngOnInit(): void {
    void this.loadInitialData();
  }

  /**
   * Recupera directory XDG, profili e ultimo snapshot Tar dotato di report `.log`.
   */
  async loadInitialData(): Promise<void> {
    try {
      const [xdg, profs, snaps] = await Promise.all([
        this.api.getXdgDirectories(),
        this.api.listProfiles(),
        this.api.listSnapshots('', false),
      ]);
      this.xdgDirsMap.set(xdg);
      if (profs.length > 0) {
        this.profiles.set(profs);
        const def = profs.find((p) => p.id === 'default') || profs[0];
        this.activeProfile.set(def);
      }
      const latestTarWithLog = snaps.find((s) => s.log_available);
      if (latestTarWithLog) {
        this.lastTarSnapshotId.set(latestTarWithLog.id);
      }
    } catch (err) {
      tsrUiLog('WARN', 'BackupPageComponent.loadInitialData', `Errore caricamento dati iniziali: ${String(err)}`);
    }
  }

  /**
   * Seleziona un profilo esistente dal menu a tendina.
   *
   * @param profileId ID del profilo scelto.
   */
  onSelectProfileId(profileId: string): void {
    const found = this.profiles().find((p) => p.id === profileId);
    if (found) {
      this.activeProfile.set(structuredClone(found));
      tsrUiLog('INFO', 'BackupPageComponent.onSelectProfileId', `Profilo attivo impostato a '${profileId}'`);
    }
  }

  /**
   * Apre la modale per creare un nuovo profilo clonando la configurazione corrente.
   */
  openNewProfileDialog(): void {
    this.newProfileId.set('');
    this.newProfileName.set('');
    this.newProfileDialogOpen.set(true);
  }

  /**
   * Crea e salva in SQLite il nuovo profilo definito nella modale.
   */
  async confirmCreateProfile(): Promise<void> {
    const rawId = this.newProfileId()
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, '-');
    const name = this.newProfileName().trim();
    if (!rawId || !name) return;

    const clone: VindexProfile = {
      ...structuredClone(this.activeProfile()),
      id: rawId,
      name,
    };
    this.newProfileDialogOpen.set(false);
    await this.persistProfile(clone);
  }

  /**
   * Elimina il profilo corrente (diverso da `'default'`) e torna a `'default'`.
   */
  async deleteCurrentProfile(): Promise<void> {
    const id = this.activeProfile().id;
    if (id === 'default') return;
    try {
      const res = await this.api.deleteProfile(id);
      showTsrToast(res.message, 'info');
      const remaining = await this.api.listProfiles();
      this.profiles.set(remaining);
      const next = remaining.find((p) => p.id === 'default') || remaining[0];
      if (next) {
        this.activeProfile.set(next);
      }
    } catch (err: any) {
      const msg = err?.error?.error || String(err?.message || err);
      showTsrToast(this.i18n.translate('alerts.generic_err_title'), 'danger', msg);
    }
  }

  /**
   * Importa un profilo completo (incluso albero selettivo Tar) da un file `.json` locale.
   *
   * @param event Evento DOM `change` dell'input file.
   */
  async onImportProfileFile(event: Event): Promise<void> {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;

    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as VindexProfile;
      if (!parsed.id || !parsed.name) {
        throw new Error('Campi obbligatori "id" o "name" mancanti.');
      }
      await this.persistProfile(parsed);
      showTsrToast(parsed.name, 'success');
    } catch (err: any) {
      showTsrToast(
        this.i18n.translate('alerts.err_load_profile_title'),
        'danger',
        this.i18n.translate('alerts.err_load_profile_body', { error: String(err?.message || err) }),
      );
    }
  }

  /**
   * Esporta il profilo attivo in un file `<profile_id>.json` scaricabile dal browser.
   */
  exportActiveProfileJson(): void {
    const prof = this.activeProfile();
    const json = JSON.stringify(prof, null, 2);
    const blob = new Blob([json], { type: 'application/json;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `vindex-profile-${prof.id}.json`;
    a.click();
    URL.revokeObjectURL(url);
    tsrUiLog('INFO', 'BackupPageComponent.exportActiveProfileJson', `Esportato profilo '${prof.id}' in JSON`);
  }

  /**
   * Gestisce il cambio del motore di backup (`rsync`, `borg`, `tar`), preservando i percorsi sorgente.
   *
   * @param nextRaw Nuovo valore motore selezionato.
   */
  async onEngineChanged(nextRaw: string): Promise<void> {
    const nextEngine = nextRaw as VindexEngineType;
    const curr = structuredClone(this.activeProfile());
    if (curr.engine !== 'tar' && nextEngine === 'tar') {
      curr.options.non_tar_source_paths = [...curr.source_paths];
      const root = curr.options.tar_root_path || curr.options.tar_selection?.root_path || '';
      curr.source_paths = root ? [root] : [];
    } else if (curr.engine === 'tar' && nextEngine !== 'tar') {
      curr.source_paths = [...(curr.options.non_tar_source_paths || [])];
    }
    curr.engine = nextEngine;
    await this.persistProfile(curr);
  }

  /**
   * Aggiorna il formato di compressione Tar (`gz`, `bz2`, `xz`, `zst`).
   *
   * @param compRaw Codice compressione selezionato.
   */
  async onTarCompressionChanged(compRaw: string): Promise<void> {
    const curr = structuredClone(this.activeProfile());
    curr.options.tar_compression = compRaw as VindexTarCompression;
    await this.persistProfile(curr);
  }

  /**
   * Verifica se una directory standard XDG risulta inclusa in `source_paths`.
   *
   * @param dirPath Percorso assoluto della cartella XDG.
   * @returns `true` se inclusa.
   */
  isStandardDirIncluded(dirPath: string): boolean {
    return this.activeProfile().source_paths.includes(dirPath);
  }

  /**
   * Attiva o disattiva una directory standard XDG nel profilo corrente.
   *
   * @param dirPath Percorso della directory XDG.
   * @param active Nuovo stato booleano.
   */
  async onToggleStandardDir(dirPath: string, active: boolean): Promise<void> {
    const curr = structuredClone(this.activeProfile());
    const set = new Set(curr.source_paths);
    if (active) {
      set.add(dirPath);
    } else {
      set.delete(dirPath);
    }
    curr.source_paths = Array.from(set);
    await this.persistProfile(curr);
  }

  /**
   * Aggiorna l'inclusione di file e cartelle nascosti (`include_hidden`).
   *
   * @param active Nuovo stato booleano.
   */
  async onToggleHiddenFiles(active: boolean): Promise<void> {
    const curr = structuredClone(this.activeProfile());
    curr.include_hidden = active;
    if (curr.options.tar_selection) {
      curr.options.tar_selection.include_hidden = active;
    }
    await this.persistProfile(curr);
  }

  /**
   * Aggiorna l'elenco delle cartelle personalizzate combinandole con le cartelle XDG attive.
   *
   * @param nextCustom Lista aggiornata dei percorsi personalizzati.
   */
  async onCustomPathsChanged(nextCustom: string[]): Promise<void> {
    const curr = structuredClone(this.activeProfile());
    const stdSet = new Set(Object.values(this.xdgDirsMap()));
    const activeStd = curr.source_paths.filter((p) => stdSet.has(p));
    curr.source_paths = [...activeStd, ...nextCustom];
    await this.persistProfile(curr);
  }

  /**
   * Persiste automaticamente nel profilo ogni modifica alle regole dell'albero selettivo Tar.
   *
   * @param config Configurazione `VindexTarSelectionConfig` emessa da `<vindex-tar-tree>`.
   */
  async onTarSelectionChanged(config: VindexTarSelectionConfig): Promise<void> {
    const curr = structuredClone(this.activeProfile());
    curr.options.tar_root_path = config.root_path;
    curr.options.tar_selection = config;
    curr.source_paths = config.root_path ? [config.root_path] : [];
    await this.persistProfile(curr);
  }

  /**
   * Apre l'esploratore di cartelle server-side per destinazione, cartella custom o radice Tar.
   *
   * @param target Scopo della selezione cartella.
   */
  openFolderPicker(target: FolderPickerTarget): void {
    this.folderPickerTarget.set(target);
    if (target === 'destination') {
      this.folderPickerTitle.set(this.i18n.translate('destination.dialog_title'));
      this.folderPickerInitialPath.set(this.activeProfile().destination_path || '');
    } else if (target === 'tar_root') {
      this.folderPickerTitle.set(this.i18n.translate('tar_tree.dialog_select_root'));
      this.folderPickerInitialPath.set(this.tarRootPath() || '');
    } else {
      this.folderPickerTitle.set(this.i18n.translate('sources.dialog_add_custom'));
      this.folderPickerInitialPath.set('');
    }
    this.folderPickerOpen.set(true);
  }

  /**
   * Applica il percorso selezionato da `<vindex-folder-picker-dialog>` in base al target richiesto.
   *
   * @param pickedPath Percorso assoluto selezionato sul server.
   */
  async onFolderPicked(pickedPath: string): Promise<void> {
    const target = this.folderPickerTarget();
    const curr = structuredClone(this.activeProfile());

    if (target === 'destination') {
      curr.destination_path = pickedPath;
      await this.persistProfile(curr);
    } else if (target === 'tar_root') {
      curr.options.tar_root_path = pickedPath;
      curr.options.tar_selection = {
        root_path: pickedPath,
        include_hidden: curr.include_hidden,
        apply_default_excludes: true,
        rules: { '': true },
      };
      curr.source_paths = [pickedPath];
      await this.persistProfile(curr);
    } else {
      if (!curr.source_paths.includes(pickedPath)) {
        curr.source_paths = [...curr.source_paths, pickedPath];
        await this.persistProfile(curr);
      }
    }
  }

  /**
   * Valida la configurazione corrente e avvia il backup tramite `POST /api/v1/backup/start`.
   */
  async onStartBackup(): Promise<void> {
    const prof = this.activeProfile();
    const caps = this.ws.engines();

    if (prof.engine === 'tar') {
      if (!this.tarRootPath()) {
        showTsrToast(
          this.i18n.translate('alerts.no_tar_root_title'),
          'warning',
          this.i18n.translate('alerts.no_tar_root_body'),
        );
        return;
      }
      if (this.tarTreeComp && !this.tarTreeComp.hasActiveItems()) {
        showTsrToast(
          this.i18n.translate('alerts.no_tar_items_title'),
          'warning',
          this.i18n.translate('alerts.no_tar_items_body'),
        );
        return;
      }
      const comp = this.tarCompression();
      if (!caps.tar.compressors[comp]) {
        showTsrToast(
          this.i18n.translate('alerts.missing_compressor_title'),
          'danger',
          this.i18n.translate('alerts.missing_compressor_body', { code: comp, binary: comp }),
        );
        return;
      }
    } else {
      if (prof.engine === 'borg' && !caps.borg) {
        showTsrToast(
          this.i18n.translate('alerts.borg_missing_title'),
          'danger',
          this.i18n.translate('alerts.borg_missing_body'),
        );
        return;
      }
      if (prof.source_paths.length === 0) {
        showTsrToast(
          this.i18n.translate('alerts.no_folders_title'),
          'warning',
          this.i18n.translate('alerts.no_folders_body'),
        );
        return;
      }
    }

    try {
      await this.api.saveProfile(prof);
      const res = await this.api.startBackup(prof.id);
      if (res.success) {
        showTsrToast(res.message, 'info');
      } else {
        showTsrToast(this.i18n.translate('alerts.cannot_start_title'), 'danger', res.message);
      }
    } catch (err: any) {
      const msg = err?.error?.message || err?.error?.error || String(err?.message || err);
      showTsrToast(this.i18n.translate('alerts.cannot_start_title'), 'danger', msg);
    }
  }

  /**
   * Richiede l'annullamento immediato del backup attivo.
   */
  async onCancelBackup(): Promise<void> {
    try {
      const res = await this.api.cancelBackup();
      showTsrToast(res.message, 'warning');
    } catch (err: any) {
      const msg = err?.error?.message || err?.error?.error || String(err?.message || err);
      showTsrToast(this.i18n.translate('alerts.generic_err_title'), 'danger', msg);
    }
  }

  /**
   * Apre nella modale `<vindex-log-viewer-dialog>` il report `.log` dell'ultimo backup Tar.
   */
  async openLastTarLog(): Promise<void> {
    const snapId = this.lastTarSnapshotId();
    if (!snapId) return;
    try {
      const res = await this.api.getSnapshotLog(snapId);
      this.logViewerFilename.set(res.filename);
      this.logViewerPath.set(res.log_path);
      this.logViewerContent.set(res.content);
      this.logViewerOpen.set(true);
    } catch (err: any) {
      const msg = err?.error?.error || this.i18n.translate('alerts.log_not_found_body');
      showTsrToast(this.i18n.translate('alerts.log_not_found_title'), 'warning', msg);
    }
  }

  /**
   * Pulisce sia i log del demone in memoria sia il buffer UI di `@nf/tessera`.
   */
  onClearConsole(): void {
    this.ws.clearDaemonLogs();
    clearNfUiLogHistory();
  }

  /**
   * Salva il profilo su SQLite tramite `PUT /api/v1/profiles/{id}` e aggiorna i Signals locali.
   *
   * @param profile Profilo aggiornato.
   */
  private async persistProfile(profile: VindexProfile): Promise<void> {
    this.activeProfile.set(profile);
    try {
      const res = await this.api.saveProfile(profile);
      this.activeProfile.set(res.profile);
      this.profiles.update((list) => {
        const idx = list.findIndex((p) => p.id === res.profile.id);
        if (idx >= 0) {
          const copy = [...list];
          copy[idx] = res.profile;
          return copy;
        }
        return [...list, res.profile];
      });
    } catch (err: any) {
      const msg = err?.error?.error || String(err?.message || err);
      showTsrToast(this.i18n.translate('alerts.generic_err_title'), 'danger', msg);
    }
  }
}
