/**
 * Servizio e Pipe di localizzazione (i18n) reattivi basati su Angular Signals.
 *
 * Condivide direttamente i cataloghi JSON `src/i18n/it.json` ed `en.json` con la GUI
 * desktop GTK4 tramite l'endpoint `/api/v1/i18n/{lang}` di `vindex-daemon`.
 */
import { Injectable, Pipe, PipeTransform, inject, signal } from '@angular/core';
import { tsrUiLog } from '@nf/tessera';
import { VindexLanguageMeta } from '../models/vindex.models';
import { VindexApiService } from './vindex-api.service';

/**
 * Servizio singleton per il caricamento e la risoluzione delle traduzioni multilingua.
 */
@Injectable({ providedIn: 'root' })
export class VindexI18nService {
  private readonly api = inject(VindexApiService);

  /** Codice della lingua attualmente attiva (default `'it'`). */
  readonly currentLang = signal<string>('it');

  /** Elenco delle lingue disponibili esposte dal demone. */
  readonly availableLanguages = signal<VindexLanguageMeta[]>([
    { code: 'it', name: 'Italiano', flag: '🇮🇹' },
    { code: 'en', name: 'English', flag: '🇬🇧' },
  ]);

  /** Catalogo JSON attivo caricato in memoria. */
  readonly catalog = signal<Record<string, any>>({});

  /** Contatore incrementato a ogni cambio lingua per invalidare le viste pure/impure. */
  readonly revision = signal<number>(0);

  /**
   * Inizializza la localizzazione interrogando `/api/v1/i18n` e scaricando il catalogo corrente.
   *
   * @returns Promessa risolta al caricamento completato del catalogo.
   */
  async init(): Promise<void> {
    try {
      const info = await this.api.getAvailableLanguages();
      if (info.languages?.length) {
        this.availableLanguages.set(info.languages);
      }
      const targetLang = localStorage.getItem('vindex_web_lang') || info.current || 'it';
      const cat = await this.api.getLanguageCatalog(targetLang);
      this.currentLang.set(targetLang);
      this.catalog.set(cat);
      this.revision.update((n) => n + 1);
      document.documentElement.lang = targetLang;
      tsrUiLog(
        'INFO',
        'VindexI18nService.init',
        `Catalogo i18n '${targetLang}' caricato (${info.languages.length} lingue disponibili)`,
      );
    } catch (err) {
      tsrUiLog(
        'WARN',
        'VindexI18nService.init',
        `Impossibile caricare il catalogo i18n iniziale dal demone: ${String(err)}`,
      );
    }
  }

  /**
   * Commuta a caldo la lingua dell'interfaccia, salvando la preferenza sia in `localStorage`
   * sia in `~/.config/vindex/ui_settings.json` tramite il demone.
   *
   * @param langCode Codice lingua selezionato (es. `'it'`, `'en'`).
   * @returns Promessa risolta all'applicazione del nuovo catalogo.
   */
  async switchLanguage(langCode: string): Promise<void> {
    const clean = (langCode || 'it').trim().toLowerCase();
    try {
      const res = await this.api.setActiveLanguage(clean);
      this.currentLang.set(res.language);
      this.catalog.set(res.catalog);
      localStorage.setItem('vindex_web_lang', res.language);
      document.documentElement.lang = res.language;
      this.revision.update((n) => n + 1);
      tsrUiLog('INFO', 'VindexI18nService.switchLanguage', `Lingua UI impostata a '${res.language}'`);
    } catch {
      const cat = await this.api.getLanguageCatalog(clean);
      this.currentLang.set(clean);
      this.catalog.set(cat);
      localStorage.setItem('vindex_web_lang', clean);
      document.documentElement.lang = clean;
      this.revision.update((n) => n + 1);
    }
  }

  /**
   * Risolve una chiave puntata (es. `'tar_tree.group_title'`) nel catalogo attivo
   * sostituendo eventuali segnaposto `{chiave}` con lo stesso formato di Python `str.format`.
   *
   * @param key Chiave puntata nel catalogo JSON condiviso.
   * @param params Mappa opzionale di parametri per l'interpolazione.
   * @returns Testo tradotto nella lingua attiva (o la chiave stessa se non trovata).
   */
  translate(key: string, params?: Record<string, string | number>): string {
    const root = this.catalog();
    let node: any = root;
    for (const part of key.split('.')) {
      if (node && typeof node === 'object' && part in node) {
        node = node[part];
      } else {
        return key;
      }
    }
    if (typeof node !== 'string') {
      return key;
    }
    if (!params) {
      return node;
    }
    return node.replace(/\{(\w+)\}/g, (full, k: string) =>
      Object.prototype.hasOwnProperty.call(params, k) ? String(params[k]) : full,
    );
  }
}

/**
 * Pipe Angular standalone `vindexT` per tradurre chiavi puntate nei template HTML
 * reagendo istantaneamente al cambio lingua a caldo.
 */
@Pipe({
  name: 'vindexT',
  standalone: true,
  pure: false,
})
export class VindexTranslatePipe implements PipeTransform {
  private readonly i18n = inject(VindexI18nService);

  /**
   * Trasforma una chiave di traduzione nel testo localizzato corrente.
   *
   * @param key Chiave puntata del catalogo JSON.
   * @param params Parametri opzionali per l'interpolazione `{...}`.
   * @returns Stringa localizzata.
   */
  transform(key: string, params?: Record<string, string | number>): string {
    this.i18n.revision();
    return this.i18n.translate(key, params);
  }
}
