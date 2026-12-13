/**
 * Punto d'ingresso principale (Bootstrap) dell'applicazione Web Angular + `@nf/tessera` di Vindex.
 */
import { provideHttpClient } from '@angular/common/http';
import { provideZonelessChangeDetection } from '@angular/core';
import { bootstrapApplication } from '@angular/platform-browser';
import { tsrUiLog } from '@nf/tessera';
import { VindexAppComponent } from './app/app.component';

tsrUiLog('INFO', 'main.bootstrap', 'Avvio bootstrap applicazione Web Vindex (Angular + @nf/tessera)');

bootstrapApplication(VindexAppComponent, {
  providers: [provideZonelessChangeDetection(), provideHttpClient()],
}).catch((err: unknown) => {
  tsrUiLog('ERROR', 'main.bootstrap', `Errore critico durante il bootstrap di Vindex Web: ${String(err)}`);
});
