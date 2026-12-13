/**
 * Componente radice `<vindex-root>` dell'applicazione Web Vindex (Angular + `@nf/tessera`).
 *
 * Fornisce:
 * - Guscio desktop Libadwaita `<tsr-adw-shell>` con `<tsr-daemon-bar>`, `<tsr-view-switcher>`,
 *   selettore tema runtime (`light`, `corporate`, `dark`, `ocean-night`) e selettore lingua a caldo (`🇮🇹 IT` / `🇬🇧 EN`).
 * - Schermata di autenticazione protetta Argon2id (`<tsr-auth-layout>`) attivata automaticamente
 *   quando il demone è configurato per l'accesso in rete locale (LAN).
 * - Banner di riconnessione WebSocket `<tsr-banner>` e stack notifiche `<tsr-toast-host>`.
 */
import { CommonModule } from '@angular/common';
import {
  Component,
  OnDestroy,
  OnInit,
  ViewChild,
  computed,
  inject,
  signal,
} from '@angular/core';
import { FormsModule } from '@angular/forms';
import {
  TsrAdwShellComponent,
  TsrAuthLayoutComponent,
  TsrBannerComponent,
  TsrButtonComponent,
  TsrDaemonBarComponent,
  TsrFieldComponent,
  TsrPasswordFieldComponent,
  TsrToastHostComponent,
  TsrTooltipDirective,
  TsrViewSwitcherComponent,
  TsrViewSwitcherItem,
  showTsrToast,
  tsrUiLog,
} from '@nf/tessera';
import { VindexThemeId } from './core/models/vindex.models';
import { VindexApiService } from './core/services/vindex-api.service';
import { VindexI18nService, VindexTranslatePipe } from './core/services/vindex-i18n.service';
import { VindexWsService } from './core/services/vindex-ws.service';
import { BackupPageComponent } from './features/backup/backup-page.component';
import { RestorePageComponent } from './features/restore/restore-page.component';

/** Chiave `localStorage` per persistere il tema `@nf/tessera` selezionato. */
const THEME_STORAGE_KEY = 'vindex_web_theme';

/**
 * Componente principale dell'applicazione Web Vindex.
 */
@Component({
  selector: 'vindex-root',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    TsrAdwShellComponent,
    TsrAuthLayoutComponent,
    TsrDaemonBarComponent,
    TsrViewSwitcherComponent,
    TsrBannerComponent,
    TsrButtonComponent,
    TsrFieldComponent,
    TsrPasswordFieldComponent,
    TsrToastHostComponent,
    TsrTooltipDirective,
    VindexTranslatePipe,
    BackupPageComponent,
    RestorePageComponent,
  ],
  template: `
    <!-- Modalità Login Protetto Argon2id (Accesso LAN / Remoto) -->
    <div *ngIf="needsLogin()" class="vroot__auth-wrap">
      <tsr-auth-layout
        brandIcon="shield-check"
        [brandTitle]="'Vindex v' + ws.daemonVersion()"
        [brandSubtitle]="'web.auth_subtitle' | vindexT"
      >
        <div class="vroot__auth-form">
          <div class="vroot__auth-top-controls">
            <select
              class="vroot__compact-select"
              [ngModel]="theme()"
              (ngModelChange)="applyTheme($event)"
            >
              <option *ngFor="let th of themeOptions()" [value]="th.id">{{ th.label }}</option>
            </select>
            <select
              class="vroot__compact-select"
              [ngModel]="i18n.currentLang()"
              (ngModelChange)="onChangeLanguage($event)"
            >
              <option *ngFor="let lg of i18n.availableLanguages()" [value]="lg.code">
                {{ lg.flag }} {{ lg.code.toUpperCase() }}
              </option>
            </select>
          </div>

          <h3 class="vroot__auth-heading">{{ 'web.auth_title' | vindexT }}</h3>

          <tsr-banner
            *ngIf="!api.authStatus().password_configured"
            tone="warning"
            [title]="'web.auth_no_pwd_warning' | vindexT"
            [dismissible]="false"
          ></tsr-banner>

          <tsr-banner
            *ngIf="loginError()"
            tone="danger"
            [title]="loginError()"
            [dismissible]="true"
            (dismissedChange)="loginError.set('')"
          ></tsr-banner>

          <tsr-field
            icon="user"
            [label]="'web.auth_username' | vindexT"
            [value]="loginUsername()"
            [disabled]="loginLoading()"
            (valueChange)="loginUsername.set($event)"
          ></tsr-field>

          <tsr-password-field
            [label]="'web.auth_password' | vindexT"
            [value]="loginPassword()"
            [disabled]="loginLoading()"
            (valueChange)="loginPassword.set($event)"
          ></tsr-password-field>

          <tsr-button
            variant="primary"
            icon="lock"
            [loading]="loginLoading()"
            [disabled]="!loginUsername().trim() || !loginPassword()"
            (clicked)="submitLogin()"
          >
            {{ 'web.auth_login_btn' | vindexT }}
          </tsr-button>
        </div>
      </tsr-auth-layout>
    </div>

    <!-- Applicazione Principale (<tsr-adw-shell>) -->
    <div *ngIf="!needsLogin()" class="vroot__shell-wrap">
      <tsr-adw-shell>
        <!-- HeaderBar Start: Stato Demone -->
        <div adwStart>
          <tsr-daemon-bar
            serviceName="Demone"
            [running]="ws.connected()"
            [startLabel]="'web.ws_reconnect_btn' | vindexT"
            [stopLabel]="'daemon.btn_stop' | vindexT"
            (runningChange)="onDaemonBarAction($event)"
          ></tsr-daemon-bar>
        </div>

        <!-- HeaderBar Center: View Switcher (Backup & Sorgenti | Ripristino Snapshot) -->
        <div adwTitle>
          <tsr-view-switcher
            [items]="viewTabs()"
            [activeId]="activeTab()"
            (activeIdChange)="onSwitchTab($event)"
          ></tsr-view-switcher>
        </div>

        <!-- HeaderBar End: Tema @nf/tessera + Lingua i18n + Logout LAN -->
        <div adwEnd class="vroot__end-controls">
          <select
            class="vroot__compact-select"
            [tsrTooltip]="'web.theme_tooltip' | vindexT"
            [attr.aria-label]="'web.theme_tooltip' | vindexT"
            [ngModel]="theme()"
            (ngModelChange)="applyTheme($event)"
          >
            <option *ngFor="let th of themeOptions()" [value]="th.id">{{ th.label }}</option>
          </select>

          <select
            class="vroot__compact-select"
            [tsrTooltip]="'app.lang_tooltip' | vindexT"
            [attr.aria-label]="'app.lang_tooltip' | vindexT"
            [ngModel]="i18n.currentLang()"
            (ngModelChange)="onChangeLanguage($event)"
          >
            <option *ngFor="let lg of i18n.availableLanguages()" [value]="lg.code">
              {{ lg.flag }} {{ lg.name }}
            </option>
          </select>

          <tsr-button
            *ngIf="api.authStatus().auth_required"
            size="sm"
            variant="ghost"
            icon="lock"
            (clicked)="onLogout()"
          >
            {{ 'web.auth_logout_btn' | vindexT }}
          </tsr-button>
        </div>

        <!-- Banner Disconnessione WebSocket -->
        <div adwBanner *ngIf="bootstrapped() && !ws.connected()" class="vroot__banner-pad">
          <tsr-banner
            tone="warning"
            [title]="'web.ws_disconnected' | vindexT"
            [actionLabel]="'web.ws_reconnect_btn' | vindexT"
            [dismissible]="false"
            (actionClicked)="ws.connect()"
          ></tsr-banner>
        </div>

        <!-- Corpo Centrale: Schede Backup & Ripristino -->
        <vindex-backup-page
          [hidden]="activeTab() !== 'backup'"
          (backupFinished)="onBackupCompletedRefresh()"
        ></vindex-backup-page>

        <vindex-restore-page
          #restorePage
          [hidden]="activeTab() !== 'restore'"
        ></vindex-restore-page>
      </tsr-adw-shell>
    </div>

    <!-- Host Globale Notifiche Toast -->
    <tsr-toast-host></tsr-toast-host>
  `,
  styles: [
    `
      .vroot__shell-wrap {
        min-height: 100vh;
        display: flex;
        flex-direction: column;
      }
      .vroot__shell-wrap ::ng-deep .tsr-adw {
        min-height: 100vh;
        border: none;
        border-radius: 0;
      }
      .vroot__end-controls {
        display: inline-flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
      }
      .vroot__compact-select {
        height: var(--tsr-control-height-sm);
        padding: 0 10px;
        border-radius: var(--tsr-radius-sm);
        border: 1px solid var(--tsr-border);
        background: var(--tsr-bg-surface-alt);
        color: var(--tsr-text-primary);
        font-family: var(--tsr-font-sans);
        font-size: 12px;
        font-weight: 600;
        cursor: pointer;
      }
      .vroot__banner-pad {
        padding: 8px 16px 0;
      }
      .vroot__auth-wrap {
        min-height: 100vh;
        display: flex;
        align-items: center;
        justify-content: center;
        padding: 20px;
      }
      .vroot__auth-wrap ::ng-deep .tsr-al {
        width: 100%;
        max-width: 640px;
      }
      .vroot__auth-form {
        display: flex;
        flex-direction: column;
        gap: 14px;
      }
      .vroot__auth-top-controls {
        display: flex;
        justify-content: flex-end;
        gap: 8px;
      }
      .vroot__auth-heading {
        margin: 0;
        font-size: 16px;
        font-weight: 800;
        color: var(--tsr-text-primary);
      }
    `,
  ],
})
export class VindexAppComponent implements OnInit, OnDestroy {
  readonly api = inject(VindexApiService);
  readonly i18n = inject(VindexI18nService);
  readonly ws = inject(VindexWsService);

  @ViewChild('restorePage') restorePage?: RestorePageComponent;

  /** Scheda principale attiva (`'backup'` o `'restore'`). */
  readonly activeTab = signal<'backup' | 'restore'>('backup');

  /** Tema runtime attivo del Design System `@nf/tessera`. */
  readonly theme = signal<VindexThemeId>('light');

  /** Flag che indica il completamento della verifica iniziale di bootstrap. */
  readonly bootstrapped = signal<boolean>(false);

  // Stato form di login Argon2id
  readonly loginUsername = signal<string>('');
  readonly loginPassword = signal<string>('');
  readonly loginLoading = signal<boolean>(false);
  readonly loginError = signal<string>('');

  /** `true` quando il server richiede autenticazione LAN e l'utente non ha ancora effettuato il login. */
  readonly needsLogin = computed<boolean>(() => {
    const st = this.api.authStatus();
    return st.auth_required && !st.authenticated;
  });

  /** Voci localizzate per `<tsr-view-switcher>`. */
  readonly viewTabs = computed<TsrViewSwitcherItem[]>(() => {
    this.i18n.revision();
    return [
      {
        id: 'backup',
        label: this.i18n.translate('app.tab_backup'),
        icon: 'shield-check',
      },
      {
        id: 'restore',
        label: this.i18n.translate('app.tab_restore'),
        icon: 'history',
      },
    ];
  });

  /** Elenco localizzato dei 4 temi runtime `@nf/tessera`. */
  readonly themeOptions = computed<Array<{ id: VindexThemeId; label: string }>>(() => {
    this.i18n.revision();
    return [
      { id: 'light', label: `☀️ ${this.i18n.translate('web.theme_light')}` },
      { id: 'corporate', label: `🏢 ${this.i18n.translate('web.theme_corporate')}` },
      { id: 'dark', label: `🌙 ${this.i18n.translate('web.theme_dark')}` },
      { id: 'ocean-night', label: `🌊 ${this.i18n.translate('web.theme_ocean')}` },
    ];
  });

  /**
   * Inizializza tema, cataloghi i18n, verifica autenticazione e canale WebSocket.
   */
  async ngOnInit(): Promise<void> {
    const savedTheme = (localStorage.getItem(THEME_STORAGE_KEY) as VindexThemeId) || 'light';
    this.applyTheme(savedTheme);

    await this.i18n.init();
    document.title = this.i18n.translate('app.window_title', {
      version: this.ws.daemonVersion(),
    });

    try {
      const auth = await this.api.checkAuthStatus();
      if (auth.username) {
        this.loginUsername.set(auth.username);
      }
      if (!auth.auth_required || auth.authenticated) {
        this.ws.connect();
      }
    } catch (err) {
      tsrUiLog('WARN', 'VindexAppComponent.ngOnInit', `Demone non ancora raggiungibile via HTTP: ${String(err)}`);
      this.ws.connect();
    } finally {
      this.bootstrapped.set(true);
    }
  }

  /**
   * Chiude la connessione WebSocket alla distruzione del componente radice.
   */
  ngOnDestroy(): void {
    this.ws.disconnect();
  }

  /**
   * Applica a caldo uno dei 4 temi `@nf/tessera` sull'elemento `<html>` (`data-theme`).
   *
   * @param nextTheme Identificativo del tema scelto.
   */
  applyTheme(nextTheme: VindexThemeId): void {
    this.theme.set(nextTheme);
    document.documentElement.setAttribute('data-theme', nextTheme);
    localStorage.setItem(THEME_STORAGE_KEY, nextTheme);
    tsrUiLog('INFO', 'VindexAppComponent.applyTheme', `Tema @nf/tessera impostato a '${nextTheme}'`);
  }

  /**
   * Cambia a caldo la lingua attiva (`it` / `en`) aggiornando anche il titolo della scheda browser.
   *
   * @param langCode Codice lingua selezionato.
   */
  async onChangeLanguage(langCode: string): Promise<void> {
    await this.i18n.switchLanguage(langCode);
    document.title = this.i18n.translate('app.window_title', {
      version: this.ws.daemonVersion(),
    });
  }

  /**
   * Commuta tra la vista *Backup & Sorgenti* e *Ripristino Snapshot*.
   *
   * @param tabId ID della scheda selezionata.
   */
  onSwitchTab(tabId: string): void {
    const next = tabId === 'restore' ? 'restore' : 'backup';
    this.activeTab.set(next);
    if (next === 'restore' && this.restorePage) {
      void this.restorePage.reloadSnapshots(false);
    }
  }

  /**
   * Gestisce i pulsanti della `<tsr-daemon-bar>` (riconnessione o arresto pulito del demone).
   *
   * @param wantRunning `true` per riconnettere, `false` per richiedere l'arresto del demone.
   */
  async onDaemonBarAction(wantRunning: boolean): Promise<void> {
    if (wantRunning) {
      this.ws.connect();
      return;
    }
    try {
      const res = await this.api.stopDaemon();
      showTsrToast(res.message, 'warning');
    } catch (err: any) {
      const msg = err?.error?.error || String(err?.message || err);
      showTsrToast(this.i18n.translate('alerts.generic_err_title'), 'danger', msg);
    }
  }

  /**
   * Aggiorna automaticamente la lista snapshot della scheda Ripristino quando termina un backup.
   */
  onBackupCompletedRefresh(): void {
    if (this.restorePage) {
      void this.restorePage.reloadSnapshots(false);
    }
  }

  /**
   * Esegue il login Argon2id e avvia la connessione WebSocket autenticata.
   */
  async submitLogin(): Promise<void> {
    this.loginLoading.set(true);
    this.loginError.set('');
    try {
      await this.api.login(this.loginUsername().trim(), this.loginPassword());
      this.loginPassword.set('');
      this.ws.connect();
    } catch (err: any) {
      const msg = err?.error?.error || 'Autenticazione fallita.';
      this.loginError.set(msg);
    } finally {
      this.loginLoading.set(false);
    }
  }

  /**
   * Effettua il logout dalla sessione LAN chiudendo il WebSocket attivo.
   */
  async onLogout(): Promise<void> {
    this.ws.disconnect();
    await this.api.logout();
  }
}
