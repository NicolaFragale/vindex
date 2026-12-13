/**
 * Componente `<vindex-tar-tree>` per la selezione gerarchica lazy di cartelle e file
 * nella modalità **Tar Compresso** (`.tar.gz`, `.tar.bz2`, `.tar.xz`, `.tar.zst`).
 *
 * Replica fedelmente nella Web App Angular + `@nf/tessera` il comportamento di
 * `TarTreeSelection` e della vista `Gtk.TreeListModel` della GUI GTK4:
 * - Caricamento lazy a singolo livello tramite `POST /api/v1/tar/tree-nodes`
 * - Switch `On/Off` (`Sì`/`No`) con propagazione ricorsiva padre/figli e collasso automatico
 *   del padre a `OFF` quando tutti i figli vengono spenti (`POST /api/v1/tar/toggle`)
 * - Pulsanti rapidi `Default`, `Tutti Sì`, `Tutti No` e `Ricarica`
 * - Evidenziazione chiara degli elementi esclusi di default (dotfiles, soft-link, hard-link,
 *   `target`, `node_modules`, `tmp`, `old`, `doc_privati`, `lcov`, archivi compressi, `audit*`, `poc`).
 */
import { CommonModule } from '@angular/common';
import {
  Component,
  EventEmitter,
  Input,
  OnChanges,
  Output,
  SimpleChanges,
  computed,
  inject,
  signal,
} from '@angular/core';
import {
  TsrActionRowComponent,
  TsrBadgeComponent,
  TsrButtonComponent,
  TsrIconComponent,
  TsrSpinnerComponent,
  TsrSwitchRowComponent,
  TsrToggleComponent,
  TsrTooltipDirective,
  showTsrToast,
  tsrUiLog,
} from '@nf/tessera';
import { TarTreeWebNode, VindexTarSelectionConfig } from '../../core/models/vindex.models';
import { VindexApiService } from '../../core/services/vindex-api.service';
import { VindexI18nService, VindexTranslatePipe } from '../../core/services/vindex-i18n.service';

/**
 * Formatta un numero di byte in una stringa binaria leggibile (`B`, `KB`, `MB`, `GB`).
 *
 * @param bytes Dimensione in byte.
 * @returns Stringa formattata.
 */
function formatHumanSize(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 B';
  let val = bytes;
  for (const unit of ['B', 'KB', 'MB', 'GB', 'TB']) {
    if (Math.abs(val) < 1024) {
      return `${val.toFixed(1)} ${unit}`;
    }
    val /= 1024;
  }
  return `${val.toFixed(1)} PB`;
}

/**
 * Componente standalone dell'albero selettivo Tar per la pagina *Backup & Sorgenti*.
 */
@Component({
  selector: 'vindex-tar-tree',
  standalone: true,
  imports: [
    CommonModule,
    TsrActionRowComponent,
    TsrSwitchRowComponent,
    TsrToggleComponent,
    TsrBadgeComponent,
    TsrButtonComponent,
    TsrIconComponent,
    TsrSpinnerComponent,
    TsrTooltipDirective,
    VindexTranslatePipe,
  ],
  template: `
    <!-- Riga selezione Directory Radice -->
    <tsr-action-row
      icon="folder"
      iconTone="primary"
      [title]="'tar_tree.root_row_title' | vindexT"
      [subtitle]="rootPath || ('tar_tree.root_none_sub' | vindexT)"
      [monoSubtitle]="!!rootPath"
    >
      <tsr-button
        size="sm"
        variant="primary"
        icon="folder"
        [disabled]="disabled"
        (clicked)="requestRootBrowse.emit()"
      >
        {{ 'tar_tree.btn_select_root' | vindexT }}
      </tsr-button>
    </tsr-action-row>

    <!-- Switch Inclusione Predefinita Dotfiles (.) -->
    <tsr-switch-row
      icon="eye"
      [title]="'tar_tree.hidden_title' | vindexT"
      [subtitle]="'tar_tree.hidden_sub' | vindexT"
      [active]="includeHidden"
      [disabled]="disabled"
      (activeChange)="onToggleIncludeHidden($event)"
    ></tsr-switch-row>

    <!-- Riga Riepilogo + Pulsanti Rapidi (Default, Tutti Sì, Tutti No, Ricarica) -->
    <tsr-action-row
      icon="layers"
      iconTone="primary"
      [title]="'tar_tree.summary_row_title' | vindexT"
      [subtitle]="summaryText()"
    >
      <div class="vtt__quick-btns">
        <tsr-button
          size="sm"
          variant="secondary"
          [tsrTooltip]="'tar_tree.btn_default_tip' | vindexT"
          [disabled]="disabled || !rootPath"
          (clicked)="applyPreset('reset_defaults')"
        >
          {{ 'tar_tree.btn_default' | vindexT }}
        </tsr-button>

        <tsr-button
          size="sm"
          variant="secondary"
          [tsrTooltip]="'tar_tree.btn_all_yes_tip' | vindexT"
          [disabled]="disabled || !rootPath"
          (clicked)="applyPreset('select_all')"
        >
          {{ 'tar_tree.btn_all_yes' | vindexT }}
        </tsr-button>

        <tsr-button
          size="sm"
          variant="secondary"
          [tsrTooltip]="'tar_tree.btn_all_no_tip' | vindexT"
          [disabled]="disabled || !rootPath"
          (clicked)="applyPreset('deselect_all')"
        >
          {{ 'tar_tree.btn_all_no' | vindexT }}
        </tsr-button>

        <tsr-button
          size="sm"
          variant="icon"
          icon="refresh"
          [ariaLabel]="'tar_tree.btn_reload_tip' | vindexT"
          [tsrTooltip]="'tar_tree.btn_reload_tip' | vindexT"
          [disabled]="disabled || !rootPath"
          (clicked)="reloadTree()"
        ></tsr-button>
      </div>
    </tsr-action-row>

    <!-- Viewport Albero Gerarchico Lazy -->
    <div *ngIf="rootPath" class="vtt__viewport">
      <div *ngIf="loadingRoot()" class="vtt__loading">
        <tsr-spinner [size]="18"></tsr-spinner>
      </div>

      <ng-container *ngIf="!loadingRoot()">
        <!-- Nodo Radice (depth 0) -->
        <div class="vtt__row vtt__row--root" [class.vtt__row--inactive]="!rootActive()">
          <button
            type="button"
            class="vtt__expander"
            (click)="toggleRootExpanded()"
            [attr.aria-expanded]="rootExpanded()"
          >
            <tsr-icon [name]="rootExpanded() ? 'chevron-down' : 'chevron-right'" [size]="15"></tsr-icon>
          </button>

          <tsr-icon name="folder" [size]="17" class="vtt__icon vtt__icon--dir"></tsr-icon>

          <div class="vtt__labels">
            <span class="vtt__name">
              {{ 'tar_tree.root_suffix' | vindexT: { name: rootName() } }}
            </span>
            <span class="vtt__kind">{{ 'tar_tree.kind_root' | vindexT }}</span>
          </div>

          <div class="vtt__controls" [tsrTooltip]="'tar_tree.switch_tip' | vindexT">
            <tsr-badge [tone]="rootActive() ? 'success' : 'neutral'">
              {{ (rootActive() ? 'tar_tree.badge_yes' : 'tar_tree.badge_no') | vindexT }}
            </tsr-badge>
            <tsr-toggle
              [checked]="rootActive()"
              [disabled]="disabled"
              (checkedChange)="onToggleNode('', $event)"
            ></tsr-toggle>
          </div>
        </div>

        <!-- Nodi Figli Visibili (appiattiti in ordine gerarchico DFS) -->
        <ng-container *ngIf="rootExpanded()">
          <div
            *ngFor="let node of visibleNodes(); trackBy: trackNode"
            class="vtt__row"
            [class.vtt__row--inactive]="!node.active"
            [class.vtt__row--def-excl]="node.isDefaultExcluded && !node.active"
            [style.paddingLeft.px]="12 + node.depth * 20"
          >
            <button
              *ngIf="node.isDir"
              type="button"
              class="vtt__expander"
              [attr.aria-expanded]="!!node.expanded"
              (click)="toggleFolderExpand(node)"
            >
              <tsr-spinner *ngIf="node.loadingChildren" [size]="14"></tsr-spinner>
              <tsr-icon
                *ngIf="!node.loadingChildren"
                [name]="node.expanded ? 'chevron-down' : 'chevron-right'"
                [size]="15"
              ></tsr-icon>
            </button>
            <span *ngIf="!node.isDir" class="vtt__expander-spacer"></span>

            <tsr-icon
              [name]="node.isDir ? 'folder' : node.isSymlink ? 'link' : 'file-text'"
              [size]="16"
              class="vtt__icon"
              [class.vtt__icon--dir]="node.isDir"
            ></tsr-icon>

            <div class="vtt__labels">
              <span class="vtt__name">{{ node.name }}</span>
              <span class="vtt__kind">{{ describeNodeKind(node) }}</span>
            </div>

            <div class="vtt__controls" [tsrTooltip]="'tar_tree.switch_tip' | vindexT">
              <tsr-badge [tone]="node.active ? 'success' : 'neutral'">
                {{ (node.active ? 'tar_tree.badge_yes' : 'tar_tree.badge_no') | vindexT }}
              </tsr-badge>
              <tsr-toggle
                [checked]="node.active"
                [disabled]="disabled"
                (checkedChange)="onToggleNode(node.relPath, $event)"
              ></tsr-toggle>
            </div>
          </div>
        </ng-container>
      </ng-container>
    </div>
  `,
  styles: [
    `
      :host {
        display: flex;
        flex-direction: column;
      }
      :host > *:not(:last-child) {
        border-bottom: 1px solid var(--tsr-border-subtle);
      }
      .vtt__quick-btns {
        display: inline-flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 6px;
      }
      .vtt__viewport {
        max-height: 410px;
        overflow-y: auto;
        background: var(--tsr-bg-app);
      }
      .vtt__loading {
        padding: 20px;
        display: flex;
        justify-content: center;
      }
      .vtt__row {
        display: flex;
        align-items: center;
        gap: 8px;
        min-height: 40px;
        padding: 5px 14px 5px 12px;
        border-bottom: 1px solid var(--tsr-border-subtle);
        background: var(--tsr-bg-surface);
        transition: background 0.12s ease;
      }
      .vtt__row:hover {
        background: var(--tsr-bg-hover);
      }
      .vtt__row--root {
        background: var(--tsr-bg-surface-alt);
        font-weight: 700;
      }
      .vtt__row--inactive .vtt__name {
        color: var(--tsr-text-muted);
      }
      .vtt__row--def-excl {
        background: var(--tsr-bg-surface-alt);
      }
      .vtt__expander {
        width: 24px;
        height: 24px;
        border: none;
        border-radius: 5px;
        background: transparent;
        color: var(--tsr-text-secondary);
        display: inline-flex;
        align-items: center;
        justify-content: center;
        cursor: pointer;
        flex-shrink: 0;
        padding: 0;
      }
      .vtt__expander:hover {
        background: var(--tsr-bg-hover);
        color: var(--tsr-primary);
      }
      .vtt__expander-spacer {
        width: 24px;
        flex-shrink: 0;
      }
      .vtt__icon {
        color: var(--tsr-text-secondary);
        flex-shrink: 0;
      }
      .vtt__icon--dir {
        color: var(--tsr-primary);
      }
      .vtt__labels {
        flex: 1;
        min-width: 0;
        display: flex;
        align-items: baseline;
        flex-wrap: wrap;
        gap: 8px;
      }
      .vtt__name {
        font-family: var(--tsr-font-mono);
        font-size: 12.5px;
        font-weight: 600;
        color: var(--tsr-text-primary);
        word-break: break-all;
      }
      .vtt__kind {
        font-size: 11px;
        color: var(--tsr-text-muted);
      }
      .vtt__controls {
        display: inline-flex;
        align-items: center;
        gap: 8px;
        flex-shrink: 0;
      }
    `,
  ],
})
export class TarTreeComponent implements OnChanges {
  private readonly api = inject(VindexApiService);
  private readonly i18n = inject(VindexI18nService);

  /** Percorso assoluto della directory radice selezionata. */
  @Input() rootPath = '';
  /** Inclusione di default dei file nascosti (`.`). */
  @Input() includeHidden = false;
  /** Configurazione salvata della selezione ad albero nel profilo attivo. */
  @Input() selectionConfig?: VindexTarSelectionConfig;
  /** Disabilita tutti i controlli durante un backup in esecuzione. */
  @Input() disabled = false;

  /** Emesso quando l'utente clicca "Seleziona Directory..." sulla radice. */
  @Output() requestRootBrowse = new EventEmitter<void>();
  /** Emesso al cambio dello switch "Includi Dotfiles". */
  @Output() includeHiddenChange = new EventEmitter<boolean>();
  /** Emesso ad ogni modifica delle regole dell'albero per il salvataggio automatico del profilo. */
  @Output() selectionChange = new EventEmitter<VindexTarSelectionConfig>();

  /** Nome base della directory radice. */
  readonly rootName = signal<string>('');
  /** Stato dello switch della directory radice (`""`). */
  readonly rootActive = signal<boolean>(true);
  /** Stato di espansione UI della radice. */
  readonly rootExpanded = signal<boolean>(true);
  /** Flag di caricamento iniziale della radice. */
  readonly loadingRoot = signal<boolean>(false);

  /** Stato interno di `apply_default_excludes`. */
  private applyDefaultExcludes = true;
  /** Regole utente correnti `rel_path -> boolean`. */
  private rules: Record<string, boolean> = { '': true };

  /** Mappa `parentRelDir -> lista figli diretti` caricati in modo lazy. */
  private readonly childrenByDir = signal<Record<string, TarTreeWebNode[]>>({});

  /** Chiave i18n corrente del riepilogo selezione. */
  private readonly summaryKey = signal<string>('tar_tree.summary_no_valid_root');
  /** Parametri numerici correnti del riepilogo selezione. */
  private readonly summaryParams = signal<Record<string, number>>({});

  /**
   * Calcola in modo reattivo il testo del riepilogo selezione albero nella lingua attiva.
   */
  readonly summaryText = computed<string>(() => {
    this.i18n.revision();
    const key = this.summaryKey();
    const p = this.summaryParams();
    if (key === 'tar_tree.summary_with_overrides') {
      const parts: string[] = [];
      if (p['inclusions'] > 0) {
        parts.push(this.i18n.translate('tar_tree.summary_forced_inclusions', { count: p['inclusions'] }));
      }
      if (p['exclusions'] > 0) {
        parts.push(this.i18n.translate('tar_tree.summary_manual_exclusions', { count: p['exclusions'] }));
      }
      return this.i18n.translate(key, { details: parts.join(', ') });
    }
    return this.i18n.translate(key, p);
  });

  /**
   * Appiattisce in ordine gerarchico (DFS) tutti i rami attualmente espansi nell'interfaccia.
   */
  readonly visibleNodes = computed<TarTreeWebNode[]>(() => {
    const map = this.childrenByDir();
    const out: TarTreeWebNode[] = [];
    const walk = (relDir: string): void => {
      const kids = map[relDir] || [];
      for (const n of kids) {
        out.push(n);
        if (n.isDir && n.expanded) {
          walk(n.relPath);
        }
      }
    };
    walk('');
    return out;
  });

  /**
   * Sincronizza lo stato interno e ricarica il primo livello quando cambiano `rootPath` o `selectionConfig`.
   *
   * @param changes Mappa delle proprietà modificate.
   */
  ngOnChanges(changes: SimpleChanges): void {
    if (changes['selectionConfig'] && this.selectionConfig) {
      this.applyDefaultExcludes = this.selectionConfig.apply_default_excludes ?? true;
      this.rules = { ...(this.selectionConfig.rules || { '': true }) };
    }

    if (changes['rootPath']) {
      if (!this.rootPath) {
        this.childrenByDir.set({});
        this.summaryKey.set('tar_tree.summary_no_valid_root');
        this.summaryParams.set({});
        return;
      }
      if (
        !this.selectionConfig ||
        this.selectionConfig.root_path !== this.rootPath
      ) {
        this.applyDefaultExcludes = true;
        this.rules = { '': true };
      }
      void this.reloadTree();
    }
  }

  /**
   * Funzione `trackBy` per ottimizzare il rendering DOM delle righe dell'albero.
   *
   * @param _idx Indice riga.
   * @param item Nodo dell'albero.
   * @returns Percorso relativo univoco del nodo.
   */
  trackNode(_idx: number, item: TarTreeWebNode): string {
    return item.relPath;
  }

  /**
   * Costruisce l'etichetta descrittiva secondaria di un nodo (cartella, dimensione, link, escluso di default).
   *
   * @param node Nodo dell'albero Tar.
   * @returns Etichetta localizzata.
   */
  describeNodeKind(node: TarTreeWebNode): string {
    let base: string;
    if (node.isSymlink) {
      base = this.i18n.translate('tar_tree.kind_softlink');
    } else if (node.isDir) {
      base = this.i18n.translate('tar_tree.kind_folder');
    } else if (node.isHardlink) {
      base = this.i18n.translate('tar_tree.kind_hardlink', {
        size: formatHumanSize(node.sizeBytes),
        count: node.nlinkCount,
      });
    } else {
      base = formatHumanSize(node.sizeBytes);
    }

    if (node.isDefaultExcluded) {
      return this.i18n.translate('tar_tree.default_excluded_tag', { label: base });
    }
    return base;
  }

  /**
   * Ricarica dal disco il primo livello della directory radice preservando le regole attive.
   */
  async reloadTree(): Promise<void> {
    if (!this.rootPath) return;
    this.loadingRoot.set(true);
    try {
      const res = await this.api.fetchTarTreeNodes({
        root_path: this.rootPath,
        rel_dir: '',
        include_hidden: this.includeHidden,
        apply_default_excludes: this.applyDefaultExcludes,
        rules: this.rules,
      });
      this.rootName.set(res.root_name);
      this.rootActive.set(res.root_active);
      this.rootExpanded.set(true);
      this.applyDefaultExcludes = res.apply_default_excludes;
      this.rules = res.rules;
      this.summaryKey.set(res.summary_key);
      this.summaryParams.set(res.summary_params);
      this.childrenByDir.set({ '': res.nodes });
      tsrUiLog(
        'INFO',
        'TarTreeComponent.reloadTree',
        `Caricato livello radice Tar '${res.root_path}' (${res.nodes.length} voci)`,
      );
    } catch (err: any) {
      const msg = err?.error?.error || String(err?.message || err);
      showTsrToast(this.i18n.translate('alerts.generic_err_title'), 'danger', msg);
    } finally {
      this.loadingRoot.set(false);
    }
  }

  /**
   * Espande o comprime il nodo radice principale.
   */
  toggleRootExpanded(): void {
    this.rootExpanded.update((v) => !v);
  }

  /**
   * Espande o comprime una sottocartella caricando i suoi figli dal server al primo accesso (lazy).
   *
   * @param folder Nodo directory cliccato.
   */
  async toggleFolderExpand(folder: TarTreeWebNode): Promise<void> {
    if (!folder.isDir) return;
    if (folder.expanded) {
      this.patchNode(folder.relPath, { expanded: false });
      return;
    }

    if (folder.childrenLoaded) {
      this.patchNode(folder.relPath, { expanded: true });
      return;
    }

    this.patchNode(folder.relPath, { loadingChildren: true });
    try {
      const res = await this.api.fetchTarTreeNodes({
        root_path: this.rootPath,
        rel_dir: folder.relPath,
        include_hidden: this.includeHidden,
        apply_default_excludes: this.applyDefaultExcludes,
        rules: this.rules,
      });
      this.childrenByDir.update((prev) => ({
        ...prev,
        [folder.relPath]: res.nodes,
      }));
      this.patchNode(folder.relPath, {
        loadingChildren: false,
        childrenLoaded: true,
        expanded: true,
      });
      tsrUiLog(
        'INFO',
        'TarTreeComponent.toggleFolderExpand',
        `Espanso ramo lazy '${folder.relPath}' (${res.nodes.length} figli)`,
      );
    } catch (err: any) {
      this.patchNode(folder.relPath, { loadingChildren: false });
      const msg = err?.error?.error || String(err?.message || err);
      showTsrToast(this.i18n.translate('alerts.generic_err_title'), 'danger', msg);
    }
  }

  /**
   * Commuta lo switch `On/Off` (`Sì`/`No`) di un qualsiasi nodo delegando il ricalcolo
   * ricorsivo a `TarTreeSelection` sul demone Python.
   *
   * @param relPath Percorso relativo del nodo (`""` per la radice).
   * @param active Nuovo stato booleano.
   */
  async onToggleNode(relPath: string, active: boolean): Promise<void> {
    if (!this.rootPath) return;
    try {
      const res = await this.api.mutateTarTree({
        root_path: this.rootPath,
        include_hidden: this.includeHidden,
        apply_default_excludes: this.applyDefaultExcludes,
        rules: this.rules,
        action: 'toggle',
        target_rel_path: relPath,
        active,
        loaded_rel_paths: this.collectAllLoadedRelPaths(),
      });
      this.applyToggleResponse(res);
      tsrUiLog(
        'INFO',
        'TarTreeComponent.onToggleNode',
        `Switch Tar '${relPath || '/'}' -> ${active ? 'ON (Sì)' : 'OFF (No)'}`,
      );
    } catch (err: any) {
      const msg = err?.error?.error || String(err?.message || err);
      showTsrToast(this.i18n.translate('alerts.generic_err_title'), 'danger', msg);
    }
  }

  /**
   * Applica uno dei tre preset rapidi (`reset_defaults`, `select_all`, `deselect_all`).
   *
   * @param action Preset richiesto.
   */
  async applyPreset(action: 'reset_defaults' | 'select_all' | 'deselect_all'): Promise<void> {
    if (!this.rootPath) return;
    try {
      const res = await this.api.mutateTarTree({
        root_path: this.rootPath,
        include_hidden: this.includeHidden,
        apply_default_excludes: this.applyDefaultExcludes,
        rules: this.rules,
        action,
        loaded_rel_paths: this.collectAllLoadedRelPaths(),
      });
      this.applyToggleResponse(res);
      tsrUiLog('INFO', 'TarTreeComponent.applyPreset', `Applicato preset albero Tar: '${action}'`);
    } catch (err: any) {
      const msg = err?.error?.error || String(err?.message || err);
      showTsrToast(this.i18n.translate('alerts.generic_err_title'), 'danger', msg);
    }
  }

  /**
   * Gestisce il cambio dello switch di inclusione predefinita dei dotfiles (`.`).
   *
   * @param next Nuovo valore booleano.
   */
  async onToggleIncludeHidden(next: boolean): Promise<void> {
    this.includeHidden = next;
    this.includeHiddenChange.emit(next);
    if (this.rootPath) {
      await this.reloadTree();
      this.emitSelectionConfig();
    }
  }

  /**
   * Verifica se almeno la radice risulta attiva per consentire l'avvio di un backup Tar.
   *
   * @returns `true` se almeno un elemento è attivo nell'albero.
   */
  hasActiveItems(): boolean {
    return Boolean(this.rootPath) && this.rootActive();
  }

  /**
   * Restituisce l'elenco di tutti i `relPath` attualmente caricati nella cache lazy della UI.
   *
   * @returns Lista di percorsi relativi.
   */
  private collectAllLoadedRelPaths(): string[] {
    const paths: string[] = [''];
    const map = this.childrenByDir();
    for (const list of Object.values(map)) {
      for (const n of list) {
        paths.push(n.relPath);
      }
    }
    return paths;
  }

  /**
   * Applica alla cache locale dei nodi gli stati `active_states` restituiti dal server.
   *
   * @param res Risposta di `/api/v1/tar/toggle`.
   */
  private applyToggleResponse(res: {
    root_active: boolean;
    apply_default_excludes: boolean;
    rules: Record<string, boolean>;
    active_states: Record<string, boolean>;
    summary_key: string;
    summary_params: Record<string, number>;
  }): void {
    this.rootActive.set(res.root_active);
    this.applyDefaultExcludes = res.apply_default_excludes;
    this.rules = res.rules;
    this.summaryKey.set(res.summary_key);
    this.summaryParams.set(res.summary_params);

    this.childrenByDir.update((prev) => {
      const nextMap: Record<string, TarTreeWebNode[]> = {};
      for (const [dirKey, list] of Object.entries(prev)) {
        nextMap[dirKey] = list.map((node) =>
          Object.prototype.hasOwnProperty.call(res.active_states, node.relPath)
            ? { ...node, active: res.active_states[node.relPath] }
            : node,
        );
      }
      return nextMap;
    });

    this.emitSelectionConfig();
  }

  /**
   * Emette verso `BackupPageComponent` la configurazione aggiornata dell'albero Tar.
   */
  private emitSelectionConfig(): void {
    this.selectionChange.emit({
      root_path: this.rootPath,
      include_hidden: this.includeHidden,
      apply_default_excludes: this.applyDefaultExcludes,
      rules: { ...this.rules },
    });
  }

  /**
   * Aggiorna in modo immutabile le proprietà UI di un singolo nodo già caricato.
   *
   * @param targetRelPath Percorso relativo del nodo da aggiornare.
   * @param patch Campi parziali da sovrascrivere.
   */
  private patchNode(targetRelPath: string, patch: Partial<TarTreeWebNode>): void {
    this.childrenByDir.update((prev) => {
      const nextMap: Record<string, TarTreeWebNode[]> = {};
      for (const [dirKey, list] of Object.entries(prev)) {
        nextMap[dirKey] = list.map((n) =>
          n.relPath === targetRelPath ? { ...n, ...patch } : n,
        );
      }
      return nextMap;
    });
  }
}
