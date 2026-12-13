/**
 * Finestra modale `<vindex-folder-picker-dialog>` per l'esplorazione e la selezione
 * di directory sul server tramite `/api/v1/fs/browse` e `/api/v1/fs/mkdir`.
 */
import { CommonModule } from '@angular/common';
import { Component, EventEmitter, Input, OnChanges, Output, SimpleChanges, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import {
  TsrBannerComponent,
  TsrButtonComponent,
  TsrDialogComponent,
  TsrIconComponent,
  TsrToggleComponent,
  showTsrToast,
  tsrUiLog,
} from '@nf/tessera';
import { VindexFsDirEntry } from '../../core/models/vindex.models';
import { VindexApiService } from '../../core/services/vindex-api.service';
import { VindexTranslatePipe } from '../../core/services/vindex-i18n.service';

/**
 * Componente modale di navigazione cartelle server-side basato su `<tsr-dialog>`.
 */
@Component({
  selector: 'vindex-folder-picker-dialog',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    TsrDialogComponent,
    TsrButtonComponent,
    TsrIconComponent,
    TsrToggleComponent,
    TsrBannerComponent,
    VindexTranslatePipe,
  ],
  template: `
    <tsr-dialog
      size="lg"
      [open]="open"
      [title]="title"
      [subtitle]="currentPath()"
      (openChange)="onDialogOpenChange($event)"
    >
      <div class="vfp">
        <div class="vfp__toolbar">
          <tsr-button
            size="sm"
            variant="secondary"
            icon="arrow-left"
            [disabled]="loading() || !parentPath()"
            (clicked)="goParent()"
          >
            {{ 'web.folder_picker_up' | vindexT }}
          </tsr-button>

          <tsr-button
            size="sm"
            variant="secondary"
            icon="home"
            [disabled]="loading()"
            (clicked)="goHome()"
          >
            {{ 'web.folder_picker_home' | vindexT }}
          </tsr-button>

          <label class="vfp__hidden-toggle">
            <tsr-toggle
              [checked]="showHidden()"
              (checkedChange)="onToggleHidden($event)"
            ></tsr-toggle>
            <span>{{ 'web.folder_picker_show_hidden' | vindexT }}</span>
          </label>
        </div>

        <div class="vfp__path-bar">
          <input
            type="text"
            class="vfp__path-input"
            [ngModel]="manualPath()"
            (ngModelChange)="manualPath.set($event)"
            (keydown.enter)="navigateTo(manualPath())"
          />
          <tsr-button
            size="sm"
            variant="secondary"
            icon="refresh"
            [disabled]="loading()"
            (clicked)="navigateTo(manualPath())"
          ></tsr-button>
        </div>

        <tsr-banner
          *ngIf="errorMsg()"
          tone="danger"
          [title]="errorMsg()"
          [dismissible]="true"
          (dismissedChange)="errorMsg.set('')"
        ></tsr-banner>

        <div class="vfp__list">
          <button
            *ngFor="let dir of directories()"
            type="button"
            class="vfp__item"
            (click)="navigateTo(dir.path)"
          >
            <tsr-icon name="folder" [size]="17" class="vfp__folder-icon"></tsr-icon>
            <span class="vfp__name">{{ dir.name }}</span>
            <tsr-icon name="chevron-right" [size]="15" class="vfp__chev"></tsr-icon>
          </button>

          <div *ngIf="!loading() && directories().length === 0" class="vfp__empty">
            —
          </div>
        </div>

        <div class="vfp__mkdir">
          <input
            type="text"
            class="vfp__mkdir-input"
            [placeholder]="'web.folder_picker_new_dir' | vindexT"
            [ngModel]="newFolderName()"
            (ngModelChange)="newFolderName.set($event)"
            (keydown.enter)="createNewFolder()"
          />
          <tsr-button
            size="sm"
            variant="outline"
            icon="plus"
            [disabled]="loading() || !newFolderName().trim()"
            (clicked)="createNewFolder()"
          >
            {{ 'web.folder_picker_new_dir' | vindexT }}
          </tsr-button>
        </div>
      </div>

      <div dialogFooter>
        <tsr-button variant="secondary" (clicked)="onDialogOpenChange(false)">
          {{ 'web.cancel' | vindexT }}
        </tsr-button>
        <tsr-button
          variant="primary"
          icon="check"
          [disabled]="!currentPath()"
          (clicked)="confirmSelection()"
        >
          {{ 'web.folder_picker_select' | vindexT }}
        </tsr-button>
      </div>
    </tsr-dialog>
  `,
  styles: [
    `
      .vfp {
        display: flex;
        flex-direction: column;
        gap: 10px;
      }
      .vfp__toolbar {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 10px;
      }
      .vfp__hidden-toggle {
        margin-left: auto;
        display: inline-flex;
        align-items: center;
        gap: 8px;
        font-size: 12px;
        color: var(--tsr-text-secondary);
        cursor: pointer;
      }
      .vfp__path-bar,
      .vfp__mkdir {
        display: flex;
        align-items: center;
        gap: 8px;
      }
      .vfp__path-input,
      .vfp__mkdir-input {
        flex: 1;
        height: var(--tsr-control-height-sm);
        padding: 0 10px;
        border: 1px solid var(--tsr-border);
        border-radius: var(--tsr-radius-sm);
        background: var(--tsr-bg-surface);
        color: var(--tsr-text-primary);
        font-family: var(--tsr-font-mono);
        font-size: 12px;
      }
      .vfp__list {
        max-height: 270px;
        min-height: 160px;
        overflow-y: auto;
        border: 1px solid var(--tsr-border);
        border-radius: var(--tsr-radius-md);
        background: var(--tsr-bg-surface);
        display: flex;
        flex-direction: column;
      }
      .vfp__item {
        display: flex;
        align-items: center;
        gap: 10px;
        padding: 9px 12px;
        border: none;
        border-bottom: 1px solid var(--tsr-border-subtle);
        background: transparent;
        color: var(--tsr-text-primary);
        font-family: var(--tsr-font-sans);
        font-size: 13px;
        text-align: left;
        cursor: pointer;
      }
      .vfp__item:hover {
        background: var(--tsr-bg-hover);
      }
      .vfp__folder-icon {
        color: var(--tsr-primary);
      }
      .vfp__name {
        flex: 1;
        font-weight: 600;
      }
      .vfp__chev {
        color: var(--tsr-text-muted);
      }
      .vfp__empty {
        padding: 28px;
        text-align: center;
        color: var(--tsr-text-muted);
      }
    `,
  ],
})
export class FolderPickerDialogComponent implements OnChanges {
  private readonly api = inject(VindexApiService);

  /** Stato di apertura della modale. */
  @Input() open = false;
  /** Titolo localizzato della finestra modale. */
  @Input() title = '';
  /** Percorso iniziale suggerito all'apertura. */
  @Input() initialPath = '';

  /** Emesso alla chiusura o apertura della modale. */
  @Output() openChange = new EventEmitter<boolean>();
  /** Emesso quando l'utente conferma la directory selezionata. */
  @Output() folderSelected = new EventEmitter<string>();

  /** Percorso corrente aperto nell'esploratore. */
  readonly currentPath = signal<string>('');
  /** Percorso della cartella superiore (`null` se `/`). */
  readonly parentPath = signal<string | null>(null);
  /** Percorso della Home utente sul server. */
  readonly homePath = signal<string>('');
  /** Percorso editabile nella barra superiore. */
  readonly manualPath = signal<string>('');
  /** Sottodirectory elencate nella cartella corrente. */
  readonly directories = signal<VindexFsDirEntry[]>([]);
  /** Visibilità delle cartelle nascoste (`.`). */
  readonly showHidden = signal<boolean>(false);
  /** Nome in digitazione per la creazione di una nuova cartella. */
  readonly newFolderName = signal<string>('');
  /** Flag di caricamento in corso. */
  readonly loading = signal<boolean>(false);
  /** Eventuale messaggio di errore di navigazione. */
  readonly errorMsg = signal<string>('');

  /**
   * Reagisce all'apertura della modale caricando il contenuto di `initialPath` o della Home.
   *
   * @param changes Mappa delle proprietà modificate.
   */
  ngOnChanges(changes: SimpleChanges): void {
    if (changes['open'] && this.open) {
      this.errorMsg.set('');
      this.newFolderName.set('');
      void this.navigateTo(this.initialPath || '');
    }
  }

  /**
   * Carica dal server le sottocartelle del percorso richiesto.
   *
   * @param targetPath Percorso assoluto o vuoto per la Home.
   */
  async navigateTo(targetPath: string): Promise<void> {
    this.loading.set(true);
    this.errorMsg.set('');
    try {
      const res = await this.api.browseDirectories(targetPath, this.showHidden());
      this.currentPath.set(res.current_path);
      this.manualPath.set(res.current_path);
      this.parentPath.set(res.parent_path);
      this.homePath.set(res.home_path);
      this.directories.set(res.directories);
      tsrUiLog('INFO', 'FolderPickerDialogComponent.navigateTo', `Aperta directory '${res.current_path}'`);
    } catch (err: any) {
      const msg = err?.error?.error || String(err?.message || err);
      if (targetPath) {
        try {
          const fallback = await this.api.browseDirectories('', this.showHidden());
          this.currentPath.set(fallback.current_path);
          this.manualPath.set(fallback.current_path);
          this.parentPath.set(fallback.parent_path);
          this.homePath.set(fallback.home_path);
          this.directories.set(fallback.directories);
          return;
        } catch {
          // Mostra errore originale
        }
      }
      this.errorMsg.set(msg);
      tsrUiLog('WARN', 'FolderPickerDialogComponent.navigateTo', `Errore navigazione '${targetPath}': ${msg}`);
    } finally {
      this.loading.set(false);
    }
  }

  /**
   * Sale alla directory padre se disponibile.
   */
  goParent(): void {
    const p = this.parentPath();
    if (p) {
      void this.navigateTo(p);
    }
  }

  /**
   * Naviga direttamente alla Home dell'utente sul server.
   */
  goHome(): void {
    void this.navigateTo(this.homePath() || '');
  }

  /**
   * Commuta la visualizzazione delle cartelle nascoste (`.`) e ricarica l'elenco.
   *
   * @param show Nuovo valore booleano.
   */
  onToggleHidden(show: boolean): void {
    this.showHidden.set(show);
    void this.navigateTo(this.currentPath());
  }

  /**
   * Crea una nuova sottocartella dentro `currentPath()` e vi entra immediatamente.
   */
  async createNewFolder(): Promise<void> {
    const name = this.newFolderName().trim();
    const base = this.currentPath();
    if (!name || !base) return;

    this.loading.set(true);
    try {
      const created = await this.api.createDirectory(base, name);
      this.newFolderName.set('');
      showTsrToast(created.created_path, 'success');
      await this.navigateTo(created.created_path);
    } catch (err: any) {
      const msg = err?.error?.error || String(err?.message || err);
      this.errorMsg.set(msg);
    } finally {
      this.loading.set(false);
    }
  }

  /**
   * Conferma la selezione della directory corrente chiudendo la modale.
   */
  confirmSelection(): void {
    const chosen = (this.manualPath().trim() || this.currentPath()).trim();
    if (!chosen) return;
    tsrUiLog('INFO', 'FolderPickerDialogComponent.confirmSelection', `Directory selezionata: '${chosen}'`);
    this.folderSelected.emit(chosen);
    this.onDialogOpenChange(false);
  }

  /**
   * Propaga il cambio stato di apertura della finestra modale.
   *
   * @param next Stato booleano.
   */
  onDialogOpenChange(next: boolean): void {
    this.open = next;
    this.openChange.emit(next);
  }
}
