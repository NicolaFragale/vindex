"""Server HTTP REST + WebSocket + Static SPA (`aiohttp`) integrato nel demone Vindex.

Espone nello stesso processo `vindex-daemon` (in parallelo al servizio D-Bus):
- API REST JSON sotto `/api/v1/*` per stato demone, cataloghi i18n condivisi, profili,
  navigazione filesystem, albero selettivo lazy Tar, avvio/annullamento backup,
  cronologia snapshot, lettura report `<snapshot_id>.log`, ripristino e log SQLite.
- Autenticazione Argon2id (`/api/v1/auth/*`) per l'accesso sicuro in rete locale (LAN).
- Endpoint WebSocket `/ws/v1/events` con frame iniziale `initial_state` e push in tempo
  reale di progresso, cambi stato, completamento backup e righe Live Log.
- Distribuzione statica della Single-Page Application Angular + `@nf/tessera` compilata
  in `web/dist/vindex-web/browser` (con fallback `index.html`).
"""

from __future__ import annotations
import asyncio
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Set
from aiohttp import WSMsgType, web
from core.logger import log_event
from core.models import Profile
from daemon.coordinator import BackupCoordinator
from daemon.web_auth import (
    SESSION_COOKIE_NAME,
    WebDaemonConfig,
    WebSessionManager,
    hash_password_argon2id,
    save_web_daemon_config,
)
from i18n import I18nManager, get_i18n

#: Chiave tipizzata aiohttp per memorizzare l'utente autenticato nella request.
VINDEX_USER_KEY: web.RequestKey[str] = web.RequestKey("vindex_user", str)

#: Percorso predefinito della build statica Angular + `@nf/tessera` dentro il repository.
DEFAULT_STATIC_DIST_Candidates = (
    Path(__file__).resolve().parent.parent.parent / "web" / "dist" / "vindex-web" / "browser",
    Path(__file__).resolve().parent.parent.parent / "web" / "dist" / "browser",
    Path(__file__).resolve().parent.parent / "web_static",
)


def resolve_default_static_dir() -> Optional[Path]:
    """Individua la directory contenente gli asset statici compilati della Web GUI Angular.

    # Parametri
    Nessun parametro richiesto.

    # Valore di ritorno
    Percorso `Path` della directory contenente `index.html` se presente, altrimenti `None`.
    """
    for candidate in DEFAULT_STATIC_DIST_Candidates:
        if (candidate / "index.html").is_file():
            return candidate.resolve()
    return None


def _extract_request_token(request: web.Request) -> Optional[str]:
    """Estrae il token di sessione da `Authorization: Bearer`, cookie HttpOnly o query `?token=`.

    # Parametri
    - `request`: Richiesta HTTP o handshake WebSocket `aiohttp`.

    # Valore di ritorno
    Stringa del token se presente, altrimenti `None`.
    """
    auth_hdr = request.headers.get("Authorization", "").strip()
    if auth_hdr.lower().startswith("bearer "):
        tok = auth_hdr[7:].strip()
        if tok:
            return tok

    cookie_tok = request.cookies.get(SESSION_COOKIE_NAME, "").strip()
    if cookie_tok:
        return cookie_tok

    query_tok = request.query.get("token", "").strip()
    if query_tok:
        return query_tok
    return None


class EmbeddedWebServer:
    """Server `aiohttp` multi-funzione (REST + WebSocket + SPA) eseguibile in background nel demone."""

    def __init__(
        self,
        coordinator: BackupCoordinator,
        config: Optional[WebDaemonConfig] = None,
        i18n: Optional[I18nManager] = None,
        static_dir: Optional[Path] = None,
    ) -> None:
        """Inizializza il server Web associandolo al `BackupCoordinator` condiviso.

        # Parametri
        - `coordinator`: Istanza `BackupCoordinator` del demone.
        - `config`: Configurazione `WebDaemonConfig` (host, porta, autenticazione Argon2id).
        - `i18n`: Gestore `I18nManager` condiviso con i cataloghi `src/i18n/*.json`.
        - `static_dir`: Percorso opzionale della build statica Angular; se omesso usa `resolve_default_static_dir()`.
        """
        self.coordinator: BackupCoordinator = coordinator
        self.config: WebDaemonConfig = config or WebDaemonConfig()
        self.sessions: WebSessionManager = WebSessionManager(self.config)
        self.i18n: I18nManager = i18n or get_i18n()
        self.static_dir: Optional[Path] = static_dir or resolve_default_static_dir()

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._runner: Optional[web.AppRunner] = None
        self._site: Optional[web.TCPSite] = None
        self._ws_clients: Set[web.WebSocketResponse] = set()
        self._ready_event = threading.Event()
        self._startup_error: Optional[BaseException] = None
        self.bound_port: int = self.config.port

    def create_aiohttp_app(self) -> web.Application:
        """Costruisce e configura l'istanza `aiohttp.web.Application` con middleware e route.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Applicazione `web.Application` pronta per essere avviata o testata.
        """
        app = web.Application(middlewares=[self._cors_and_security_middleware, self._auth_middleware])

        # Autenticazione e stato sessione (LAN / Argon2id)
        app.router.add_get("/api/v1/auth/status", self._handle_auth_status)
        app.router.add_post("/api/v1/auth/login", self._handle_auth_login)
        app.router.add_post("/api/v1/auth/logout", self._handle_auth_logout)
        app.router.add_post("/api/v1/auth/configure", self._handle_auth_configure)

        # Stato demone, capacità motori e arresto
        app.router.add_get("/api/v1/status", self._handle_get_status)
        app.router.add_post("/api/v1/daemon/stop", self._handle_stop_daemon)

        # Localizzazione condivisa (src/i18n/*.json)
        app.router.add_get("/api/v1/i18n", self._handle_list_languages)
        app.router.add_get("/api/v1/i18n/{lang}", self._handle_get_language_catalog)
        app.router.add_post("/api/v1/i18n/{lang}", self._handle_set_language)

        # Gestione profili
        app.router.add_get("/api/v1/profiles", self._handle_list_profiles)
        app.router.add_get("/api/v1/profiles/{id}", self._handle_get_profile)
        app.router.add_put("/api/v1/profiles/{id}", self._handle_put_profile)
        app.router.add_delete("/api/v1/profiles/{id}", self._handle_delete_profile)

        # Esplorazione filesystem e directory standard XDG
        app.router.add_get("/api/v1/fs/xdg-dirs", self._handle_fs_xdg_dirs)
        app.router.add_get("/api/v1/fs/browse", self._handle_fs_browse)
        app.router.add_post("/api/v1/fs/mkdir", self._handle_fs_mkdir)
        app.router.add_post("/api/v1/fs/analyze-destination", self._handle_fs_analyze_destination)

        # Albero selettivo lazy per motore Tar
        app.router.add_post("/api/v1/tar/tree-nodes", self._handle_tar_tree_nodes)
        app.router.add_post("/api/v1/tar/toggle", self._handle_tar_toggle)

        # Esecuzione e annullamento backup
        app.router.add_post("/api/v1/backup/start", self._handle_backup_start)
        app.router.add_post("/api/v1/backup/cancel", self._handle_backup_cancel)

        # Snapshot, report .log e ripristino
        app.router.add_get("/api/v1/snapshots", self._handle_list_snapshots)
        app.router.add_post("/api/v1/snapshots/sync", self._handle_sync_snapshots)
        app.router.add_get("/api/v1/snapshots/{id}/log", self._handle_get_snapshot_log)
        app.router.add_post("/api/v1/snapshots/{id}/restore", self._handle_restore_snapshot)

        # Storico log SQLite
        app.router.add_get("/api/v1/logs", self._handle_list_logs)

        # Stream WebSocket push in tempo reale
        app.router.add_get("/ws/v1/events", self._handle_websocket)

        # Preflight CORS generico per /api/*
        app.router.add_route("OPTIONS", "/api/{tail:.*}", self._handle_options_preflight)

        # Distribuzione statica SPA Angular + fallback index.html
        app.router.add_get("/", self._handle_spa_entry)
        app.router.add_get("/{tail:.*}", self._handle_static_or_spa_fallback)

        app.on_shutdown.append(self._on_app_shutdown)
        return app

    async def _on_app_shutdown(self, app: web.Application) -> None:
        """Chiude ordinatamente tutte le connessioni WebSocket attive allo spegnimento del server.

        # Parametri
        - `app`: Istanza `web.Application` in arresto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        _ = app
        for ws in list(self._ws_clients):
            try:
                await ws.close(code=1001, message=b"Daemon shutting down")
            except Exception:
                pass
        self._ws_clients.clear()

    def _is_origin_allowed(self, request: web.Request, origin: str) -> bool:
        """Verifica se l'header `Origin` della richiesta proviene da same-origin o da dev server consentito.

        # Parametri
        - `request`: Richiesta HTTP corrente.
        - `origin`: Valore dell'header `Origin`.

        # Valore di ritorno
        `True` se l'origine è autorizzata, `False` in caso di potenziale richiesta cross-site malevola.
        """
        if not origin:
            return True
        clean_origin = origin.rstrip("/")
        host_hdr = request.headers.get("Host", "")
        same_http = f"http://{host_hdr}"
        same_https = f"https://{host_hdr}"
        if clean_origin in (same_http, same_https):
            return True
        allowed = {o.rstrip("/") for o in self.config.allowed_origins}
        return clean_origin in allowed

    @web.middleware
    async def _cors_and_security_middleware(
        self, request: web.Request, handler: Callable
    ) -> web.StreamResponse:
        """Applica validazione Origin/CSRF sui metodi mutanti e aggiunge header CORS e di sicurezza HTTP.

        # Parametri
        - `request`: Richiesta HTTP in ingresso.
        - `handler`: Handler successivo nella catena middleware.

        # Valore di ritorno
        Risposta HTTP arricchita con gli header di sicurezza.
        """
        origin = request.headers.get("Origin", "")

        if request.method in ("POST", "PUT", "DELETE", "PATCH") and origin:
            if not self._is_origin_allowed(request, origin):
                log_event(
                    "WARNING",
                    "EmbeddedWebServer._cors_and_security_middleware",
                    f"Bloccata richiesta cross-origin non autorizzata da '{origin}' su {request.path}.",
                )
                return web.json_response(
                    {"error": "Origine richiesta non autorizzata (protezione CSRF)."},
                    status=403,
                )

        response = await handler(request)

        if origin and self._is_origin_allowed(request, origin):
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Credentials"] = "true"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Vindex-Client"
            response.headers["Vary"] = "Origin"

        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        return response

    @web.middleware
    async def _auth_middleware(
        self, request: web.Request, handler: Callable
    ) -> web.StreamResponse:
        """Verifica il token di sessione Argon2id sulle API e sul WebSocket quando l'autenticazione è attiva.

        Lascia sempre accessibili gli asset statici della SPA (per permettere il rendering di
        `<tsr-auth-layout>`), `/api/v1/auth/status`, `/api/v1/auth/login` e i cataloghi `/api/v1/i18n*`.

        # Parametri
        - `request`: Richiesta HTTP in ingresso.
        - `handler`: Handler della route richiesta.

        # Valore di ritorno
        Risposta dell'handler oppure `401 Unauthorized` JSON se non autenticato.
        """
        if request.method == "OPTIONS" or not self.sessions.is_auth_required():
            return await handler(request)

        path = request.path
        is_protected = path.startswith("/api/v1/") or path.startswith("/ws/v1/")
        if not is_protected:
            return await handler(request)

        public_prefixes = (
            "/api/v1/auth/status",
            "/api/v1/auth/login",
            "/api/v1/i18n",
        )
        if any(path == p or path.startswith(f"{p}/") for p in public_prefixes):
            return await handler(request)

        token = _extract_request_token(request)
        session = self.sessions.validate_token(token)
        if not session:
            return web.json_response(
                {
                    "error": "Autenticazione richiesta per accedere al demone Vindex.",
                    "auth_required": True,
                    "password_configured": self.sessions.has_configured_password(),
                },
                status=401,
            )

        request[VINDEX_USER_KEY] = session["username"]
        return await handler(request)

    async def _handle_options_preflight(self, request: web.Request) -> web.Response:
        """Risponde alle richieste preflight CORS `OPTIONS`.

        # Parametri
        - `request`: Richiesta `OPTIONS`.

        # Valore di ritorno
        Risposta `204 No Content`.
        """
        _ = request
        return web.Response(status=204)

    # -------------------------------------------------------------------------
    # Endpoint Autenticazione Argon2id (/api/v1/auth/*)
    # -------------------------------------------------------------------------

    async def _handle_auth_status(self, request: web.Request) -> web.Response:
        """Restituisce lo stato di autenticazione corrente del client Web.

        # Parametri
        - `request`: Richiesta `GET /api/v1/auth/status`.

        # Valore di ritorno
        JSON `{ auth_required, authenticated, username, password_configured, host, port }`.
        """
        auth_req = self.sessions.is_auth_required()
        token = _extract_request_token(request)
        sess = self.sessions.validate_token(token) if auth_req else {"username": self.config.username}
        return web.json_response(
            {
                "auth_required": auth_req,
                "authenticated": (sess is not None) if auth_req else True,
                "username": sess["username"] if sess else (self.config.username if not auth_req else ""),
                "password_configured": self.sessions.has_configured_password(),
                "host": self.config.host,
                "port": self.bound_port,
            }
        )

    async def _handle_auth_login(self, request: web.Request) -> web.Response:
        """Verifica credenziali Argon2id ed emette Session Token + Cookie `HttpOnly; SameSite=Strict`.

        # Parametri
        - `request`: Richiesta `POST /api/v1/auth/login` con JSON `{ username, password }`.

        # Valore di ritorno
        JSON `{ success: true, token, username }` o `401`/`503` in caso di errore.
        """
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Payload JSON non valido."}, status=400)

        if not self.sessions.has_configured_password():
            return web.json_response(
                {
                    "error": (
                        "Nessuna password Argon2id configurata per l'accesso LAN. "
                        "Impostala con: vindex web set-password"
                    )
                },
                status=503,
            )

        username = str(body.get("username") or body.get("identifier") or "").strip()
        password = str(body.get("password") or "")
        token = self.sessions.authenticate(username, password)
        if not token:
            return web.json_response(
                {"success": False, "error": "Credenziali non valide."},
                status=401,
            )

        resp = web.json_response(
            {
                "success": True,
                "token": token,
                "username": self.config.username,
            }
        )
        resp.set_cookie(
            SESSION_COOKIE_NAME,
            token,
            max_age=self.sessions.session_ttl_seconds,
            httponly=True,
            samesite="Strict",
            path="/",
        )
        return resp

    async def _handle_auth_logout(self, request: web.Request) -> web.Response:
        """Revoca il token di sessione attivo e cancella il cookie `vindex_session`.

        # Parametri
        - `request`: Richiesta `POST /api/v1/auth/logout`.

        # Valore di ritorno
        JSON `{ success: true }`.
        """
        token = _extract_request_token(request)
        self.sessions.revoke_token(token)
        resp = web.json_response({"success": True})
        resp.del_cookie(SESSION_COOKIE_NAME, path="/")
        return resp

    async def _handle_auth_configure(self, request: web.Request) -> web.Response:
        """Consente di aggiornare username, password Argon2id e flag `require_auth` in `daemon.json`.

        # Parametri
        - `request`: Richiesta `POST /api/v1/auth/configure` con `{ username, password, require_auth }`.

        # Valore di ritorno
        JSON `{ success: true, require_auth, password_configured }`.
        """
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Payload JSON non valido."}, status=400)

        new_user = str(body.get("username", self.config.username)).strip()
        new_pwd = str(body.get("password", ""))
        req_auth = bool(body.get("require_auth", self.config.require_auth))

        if new_user:
            self.config.username = new_user
        if new_pwd:
            if len(new_pwd) < 8:
                return web.json_response(
                    {"error": "La password deve contenere almeno 8 caratteri."},
                    status=400,
                )
            self.config.password_hash = hash_password_argon2id(new_pwd)

        if req_auth and not self.config.password_hash:
            return web.json_response(
                {"error": "Configura una password prima di abilitare l'autenticazione obbligatoria."},
                status=400,
            )

        self.config.require_auth = req_auth
        save_web_daemon_config(self.config)
        return web.json_response(
            {
                "success": True,
                "username": self.config.username,
                "require_auth": self.config.effective_auth_required,
                "password_configured": self.sessions.has_configured_password(),
            }
        )

    # -------------------------------------------------------------------------
    # Endpoint Stato, i18n, Profili, Filesystem, Albero Tar, Backup e Snapshot
    # -------------------------------------------------------------------------

    async def _handle_get_status(self, request: web.Request) -> web.Response:
        """Restituisce stato operativo, versione, progresso corrente e motori disponibili.

        # Parametri
        - `request`: Richiesta `GET /api/v1/status`.

        # Valore di ritorno
        Risposta JSON con il dizionario di stato del `BackupCoordinator`.
        """
        _ = request
        data = self.coordinator.get_status_dict()
        data["web"] = {
            "host": self.config.host,
            "port": self.bound_port,
            "auth_required": self.sessions.is_auth_required(),
        }
        return web.json_response(data)

    async def _handle_stop_daemon(self, request: web.Request) -> web.Response:
        """Richiede l'arresto pulito del demone Vindex tramite API Web.

        # Parametri
        - `request`: Richiesta `POST /api/v1/daemon/stop`.

        # Valore di ritorno
        Risposta JSON `{ success, message }`.
        """
        _ = request
        ok, msg = self.coordinator.request_stop_daemon(source_channel="Web REST")
        return web.json_response({"success": ok, "message": msg})

    async def _handle_list_languages(self, request: web.Request) -> web.Response:
        """Elenca le lingue disponibili nei cataloghi condivisi `src/i18n/*.json`.

        # Parametri
        - `request`: Richiesta `GET /api/v1/i18n`.

        # Valore di ritorno
        JSON `{ current: "it", languages: [ { code, name, flag }, ... ] }`.
        """
        _ = request
        langs = [
            {"code": code, "name": name, "flag": flag}
            for code, name, flag in self.i18n.get_available_languages()
        ]
        return web.json_response(
            {
                "current": self.i18n.get_language(),
                "languages": langs,
            }
        )

    async def _handle_get_language_catalog(self, request: web.Request) -> web.Response:
        """Restituisce il catalogo JSON integrale per il codice lingua richiesto.

        # Parametri
        - `request`: Richiesta `GET /api/v1/i18n/{lang}`.

        # Valore di ritorno
        Oggetto JSON delle traduzioni condivise con GTK4.
        """
        lang = request.match_info.get("lang", "it").lower()
        available_codes = {c for c, _, _ in self.i18n.get_available_languages()}
        if lang not in available_codes:
            return web.json_response({"error": f"Lingua '{lang}' non disponibile."}, status=404)
        catalog = self.i18n.get_raw_catalog(lang)
        return web.json_response(catalog)

    async def _handle_set_language(self, request: web.Request) -> web.Response:
        """Imposta e persiste la lingua preferita in `ui_settings.json` restituendo il catalogo attivo.

        # Parametri
        - `request`: Richiesta `POST /api/v1/i18n/{lang}`.

        # Valore di ritorno
        JSON `{ success: true, language, catalog }`.
        """
        lang = request.match_info.get("lang", "it").lower()
        if not self.i18n.set_language(lang, persist=True):
            return web.json_response({"error": f"Lingua '{lang}' non supportata."}, status=404)
        return web.json_response(
            {
                "success": True,
                "language": lang,
                "catalog": self.i18n.get_raw_catalog(lang),
            }
        )

    async def _handle_list_profiles(self, request: web.Request) -> web.Response:
        """Restituisce l'elenco di tutti i profili salvati in SQLite.

        # Parametri
        - `request`: Richiesta `GET /api/v1/profiles`.

        # Valore di ritorno
        Array JSON di oggetti `Profile`.
        """
        _ = request
        profiles = [p.to_dict() for p in self.coordinator.list_profiles()]
        return web.json_response(profiles)

    async def _handle_get_profile(self, request: web.Request) -> web.Response:
        """Restituisce il dettaglio di un singolo profilo tramite ID.

        # Parametri
        - `request`: Richiesta `GET /api/v1/profiles/{id}`.

        # Valore di ritorno
        Oggetto JSON `Profile` oppure `404`.
        """
        prof_id = request.match_info.get("id", "")
        prof = self.coordinator.get_profile(prof_id)
        if not prof:
            return web.json_response({"error": f"Profilo '{prof_id}' non trovato."}, status=404)
        return web.json_response(prof.to_dict())

    async def _handle_put_profile(self, request: web.Request) -> web.Response:
        """Crea o aggiorna un profilo di backup (incluse le regole dell'albero selettivo Tar).

        # Parametri
        - `request`: Richiesta `PUT /api/v1/profiles/{id}` con body JSON `Profile`.

        # Valore di ritorno
        JSON `{ success: true, message, profile }`.
        """
        prof_id = request.match_info.get("id", "").strip()
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Il corpo della richiesta deve essere un oggetto JSON.")
            body["id"] = prof_id or str(body.get("id", "default"))
            profile = Profile.from_dict(body)
        except Exception as ex:
            return web.json_response({"error": f"Profilo non valido: {ex}"}, status=400)

        ok, msg = self.coordinator.save_profile(profile, source_channel="Web REST")
        if not ok:
            return web.json_response({"success": False, "error": msg}, status=500)
        return web.json_response({"success": True, "message": msg, "profile": profile.to_dict()})

    async def _handle_delete_profile(self, request: web.Request) -> web.Response:
        """Elimina un profilo di backup dal database SQLite.

        # Parametri
        - `request`: Richiesta `DELETE /api/v1/profiles/{id}`.

        # Valore di ritorno
        JSON `{ success: true, message }` oppure `404`/`409`.
        """
        prof_id = request.match_info.get("id", "").strip()
        if prof_id == "default":
            return web.json_response(
                {"success": False, "error": "Il profilo predefinito 'default' non può essere eliminato."},
                status=400,
            )
        ok, msg = self.coordinator.delete_profile(prof_id)
        if not ok:
            status_code = 409 if "in corso" in msg else 404
            return web.json_response({"success": False, "error": msg}, status=status_code)
        return web.json_response({"success": True, "message": msg})

    async def _handle_fs_xdg_dirs(self, request: web.Request) -> web.Response:
        """Restituisce le directory standard XDG dell'utente corrente.

        # Parametri
        - `request`: Richiesta `GET /api/v1/fs/xdg-dirs`.

        # Valore di ritorno
        Mappa JSON `etichetta -> percorso_assoluto`.
        """
        _ = request
        return web.json_response(self.coordinator.get_xdg_directories())

    async def _handle_fs_browse(self, request: web.Request) -> web.Response:
        """Esplora le sottocartelle di un percorso sul server per il selettore cartelle Web.

        # Parametri
        - `request`: Richiesta `GET /api/v1/fs/browse?path=...&show_hidden=false`.

        # Valore di ritorno
        JSON `{ current_path, parent_path, home_path, directories }`.
        """
        raw_path = request.query.get("path", "")
        show_hidden = request.query.get("show_hidden", "false").lower() in ("1", "true", "yes")
        try:
            listing = await asyncio.to_thread(
                self.coordinator.browse_filesystem, raw_path, show_hidden
            )
            return web.json_response(listing)
        except PermissionError as ex:
            return web.json_response({"error": f"Permesso negato: {ex}"}, status=403)
        except ValueError as ex:
            return web.json_response({"error": str(ex)}, status=400)
        except OSError as ex:
            return web.json_response({"error": f"Errore lettura directory: {ex}"}, status=500)

    async def _handle_fs_mkdir(self, request: web.Request) -> web.Response:
        """Crea una nuova sottodirectory dal selettore cartelle della Web GUI.

        # Parametri
        - `request`: Richiesta `POST /api/v1/fs/mkdir` con `{ parent_path, name }`.

        # Valore di ritorno
        JSON `{ success: true, created_path }`.
        """
        try:
            body = await request.json()
            parent_path = str(body.get("parent_path", ""))
            name = str(body.get("name", ""))
            res = await asyncio.to_thread(self.coordinator.create_directory, parent_path, name)
            return web.json_response({"success": True, **res})
        except PermissionError as ex:
            return web.json_response({"error": f"Permesso negato: {ex}"}, status=403)
        except ValueError as ex:
            return web.json_response({"error": str(ex)}, status=400)
        except Exception as ex:
            return web.json_response({"error": str(ex)}, status=500)

    async def _handle_fs_analyze_destination(self, request: web.Request) -> web.Response:
        """Analizza il filesystem di destinazione per rilevare compatibilità e avvisi operativi.

        # Parametri
        - `request`: Richiesta `POST /api/v1/fs/analyze-destination` con
          `{ destination_path, engine, source_paths?, check_oversized? }`.

        # Valore di ritorno
        JSON serializzato di `DestinationAnalysis` (`fstype`, `is_posix`, `warnings`, `oversized_files`, ecc.).
        """
        try:
            body = await request.json()
            dest_path = str(body.get("destination_path", "")).strip()
            engine = str(body.get("engine", "rsync")).strip()
            sources = body.get("source_paths") if isinstance(body.get("source_paths"), list) else None
            check_oversized = bool(body.get("check_oversized", False))
            res = await asyncio.to_thread(
                self.coordinator.analyze_destination,
                dest_path,
                engine,
                sources,
                check_oversized,
            )
            return web.json_response(res)
        except Exception as ex:
            return web.json_response({"error": f"Errore analisi destinazione: {ex}"}, status=500)

    async def _handle_tar_tree_nodes(self, request: web.Request) -> web.Response:
        """Carica in modo lazy un singolo livello dell'albero selettivo Tar.

        # Parametri
        - `request`: Richiesta `POST /api/v1/tar/tree-nodes`.

        # Valore di ritorno
        JSON con `nodes`, `root_active`, `rules`, `summary_key` e `summary_params`.
        """
        try:
            body = await request.json()
            root_path = str(body.get("root_path", ""))
            rel_dir = str(body.get("rel_dir", ""))
            include_hidden = bool(body.get("include_hidden", False))
            apply_def = bool(body.get("apply_default_excludes", True))
            rules = body.get("rules") if isinstance(body.get("rules"), dict) else None

            result = await asyncio.to_thread(
                self.coordinator.query_tar_tree_nodes,
                root_path,
                rel_dir,
                include_hidden,
                apply_def,
                rules,
            )
            return web.json_response(result)
        except ValueError as ex:
            return web.json_response({"error": str(ex)}, status=400)
        except Exception as ex:
            return web.json_response({"error": f"Errore esplorazione albero Tar: {ex}"}, status=500)

    async def _handle_tar_toggle(self, request: web.Request) -> web.Response:
        """Applica una modifica all'albero selettivo Tar (`toggle`, `reset_defaults`, `select_all`, `deselect_all`).

        # Parametri
        - `request`: Richiesta `POST /api/v1/tar/toggle`.

        # Valore di ritorno
        JSON con `rules`, `apply_default_excludes`, `active_states`, `summary_key`, `summary_params`.
        """
        try:
            body = await request.json()
            root_path = str(body.get("root_path", ""))
            include_hidden = bool(body.get("include_hidden", False))
            apply_def = bool(body.get("apply_default_excludes", True))
            rules = body.get("rules") if isinstance(body.get("rules"), dict) else None
            action = str(body.get("action", "toggle"))
            target_rel = str(body.get("target_rel_path", ""))
            active = bool(body.get("active", True))
            loaded = body.get("loaded_rel_paths")
            loaded_list = [str(p) for p in loaded] if isinstance(loaded, list) else []

            result = await asyncio.to_thread(
                self.coordinator.mutate_tar_tree_selection,
                root_path,
                include_hidden,
                apply_def,
                rules,
                action,
                target_rel,
                active,
                loaded_list,
            )
            return web.json_response(result)
        except ValueError as ex:
            return web.json_response({"error": str(ex)}, status=400)
        except Exception as ex:
            return web.json_response({"error": f"Errore aggiornamento albero Tar: {ex}"}, status=500)

    async def _handle_backup_start(self, request: web.Request) -> web.Response:
        """Avvia una sessione di backup asincrona per il profilo specificato.

        # Parametri
        - `request`: Richiesta `POST /api/v1/backup/start` con `{ profile_id }`.

        # Valore di ritorno
        JSON `{ success, message }`.
        """
        try:
            body = await request.json()
        except Exception:
            body = {}
        profile_id = str(body.get("profile_id", "default")) if isinstance(body, dict) else "default"
        ok, msg = self.coordinator.start_backup(profile_id)
        return web.json_response({"success": ok, "message": msg}, status=200 if ok else 409)

    async def _handle_backup_cancel(self, request: web.Request) -> web.Response:
        """Invia la richiesta di annullamento del backup in corso.

        # Parametri
        - `request`: Richiesta `POST /api/v1/backup/cancel`.

        # Valore di ritorno
        JSON `{ success, message }`.
        """
        _ = request
        ok, msg = self.coordinator.cancel_backup()
        return web.json_response({"success": ok, "message": msg}, status=200 if ok else 409)

    async def _handle_list_snapshots(self, request: web.Request) -> web.Response:
        """Restituisce la cronologia degli snapshot arricchita con cartelle rilevate e flag `.log`.

        # Parametri
        - `request`: Richiesta `GET /api/v1/snapshots?profile_id=&sync_disk=false`.

        # Valore di ritorno
        Array JSON di `SnapshotWebDto`.
        """
        profile_id = request.query.get("profile_id", "").strip() or None
        sync_disk = request.query.get("sync_disk", "false").lower() in ("1", "true", "yes")

        def _load() -> list[Dict[str, Any]]:
            snaps = self.coordinator.list_snapshots(profile_id=profile_id, sync_disk=sync_disk)
            return [self.coordinator.serialize_snapshot_web_dto(s) for s in snaps]

        dtos = await asyncio.to_thread(_load)
        return web.json_response(dtos)

    async def _handle_sync_snapshots(self, request: web.Request) -> web.Response:
        """Forza la scansione delle cartelle di destinazione su disco per importare nuovi snapshot.

        # Parametri
        - `request`: Richiesta `POST /api/v1/snapshots/sync`.

        # Valore di ritorno
        JSON `{ imported_count, snapshots }`.
        """
        try:
            body = await request.json()
        except Exception:
            body = {}
        profile_id = str(body.get("profile_id", "")).strip() or None if isinstance(body, dict) else None
        imported, dtos = await asyncio.to_thread(self.coordinator.sync_snapshots, profile_id)
        return web.json_response({"imported_count": imported, "snapshots": dtos})

    async def _handle_get_snapshot_log(self, request: web.Request) -> web.Response:
        """Restituisce il contenuto testuale del file `<snapshot_id>.log` generato da `TarEngine`.

        # Parametri
        - `request`: Richiesta `GET /api/v1/snapshots/{id}/log`.

        # Valore di ritorno
        JSON `{ snapshot_id, log_path, filename, content }` oppure `404`.
        """
        snap_id = request.match_info.get("id", "").strip()
        found, payload = await asyncio.to_thread(self.coordinator.get_snapshot_log, snap_id)
        return web.json_response(payload, status=200 if found else 404)

    async def _handle_restore_snapshot(self, request: web.Request) -> web.Response:
        """Esegue il ripristino di uno snapshot (`rsync`, `borg`, `tar`) nella cartella scelta.

        # Parametri
        - `request`: Richiesta `POST /api/v1/snapshots/{id}/restore` con `{ target_dir, file_list }`.

        # Valore di ritorno
        JSON `{ success, message }`.
        """
        snap_id = request.match_info.get("id", "").strip()
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Payload JSON non valido."}, status=400)

        target_dir = str(body.get("target_dir", "")).strip()
        raw_files = body.get("file_list")
        file_list = [str(f) for f in raw_files if str(f).strip()] if isinstance(raw_files, list) else None

        ok, msg = await asyncio.to_thread(
            self.coordinator.restore_snapshot, snap_id, target_dir, file_list
        )
        return web.json_response({"success": ok, "message": msg}, status=200 if ok else 400)

    async def _handle_list_logs(self, request: web.Request) -> web.Response:
        """Recupera gli ultimi log strutturati salvati in SQLite.

        # Parametri
        - `request`: Richiesta `GET /api/v1/logs?limit=200&snapshot_id=`.

        # Valore di ritorno
        Array JSON di record della tabella `logs`.
        """
        snap_id = request.query.get("snapshot_id", "").strip() or None
        raw_limit = request.query.get("limit", "200")
        limit = int(raw_limit) if raw_limit.isdigit() else 200
        records = await asyncio.to_thread(self.coordinator.list_logs, snap_id, limit)
        return web.json_response(records)

    # -------------------------------------------------------------------------
    # WebSocket in Tempo Reale (/ws/v1/events)
    # -------------------------------------------------------------------------

    async def _handle_websocket(self, request: web.Request) -> web.WebSocketResponse:
        """Gestisce una connessione WebSocket browser enviando `initial_state` ed eventi push.

        # Parametri
        - `request`: Richiesta di upgrade `GET /ws/v1/events`.

        # Valore di ritorno
        Istanza `web.WebSocketResponse` gestita fino alla disconnessione del client.
        """
        ws = web.WebSocketResponse(heartbeat=25.0)
        await ws.prepare(request)
        self._ws_clients.add(ws)

        peer = request.remote or "browser"
        log_event(
            "INFO",
            "EmbeddedWebServer._handle_websocket",
            f"Client WebSocket connesso da {peer} (client attivi: {len(self._ws_clients)}).",
        )

        initial_frame = {
            "type": "initial_state",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "data": self.coordinator.get_status_dict(),
        }
        await ws.send_str(json.dumps(initial_frame))

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    if msg.data.strip() == "ping":
                        await ws.send_str(
                            json.dumps(
                                {
                                    "type": "pong",
                                    "timestamp": datetime.now(timezone.utc).isoformat(),
                                }
                            )
                        )
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            self._ws_clients.discard(ws)
            log_event(
                "INFO",
                "EmbeddedWebServer._handle_websocket",
                f"Client WebSocket disconnesso da {peer} (client attivi: {len(self._ws_clients)}).",
            )

        return ws

    async def _broadcast_ws_event_async(self, event_type: str, payload: Dict[str, Any]) -> None:
        """Invia un frame JSON a tutti i client WebSocket attualmente connessi.

        # Parametri
        - `event_type`: Nome dell'evento (`"progress_updated"`, `"status_changed"`, `"backup_completed"`, `"log_emitted"`).
        - `payload`: Dati associati all'evento.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if not self._ws_clients:
            return

        frame = json.dumps(
            {
                "type": event_type,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "data": payload,
            }
        )
        stale: list[web.WebSocketResponse] = []
        for ws in list(self._ws_clients):
            if ws.closed:
                stale.append(ws)
                continue
            try:
                await ws.send_str(frame)
            except Exception:
                stale.append(ws)

        for dead in stale:
            self._ws_clients.discard(dead)

    def _on_coordinator_event(self, event_type: str, payload: Dict[str, Any]) -> None:
        """Callback thread-safe registrata su `BackupCoordinator` per inoltrare eventi al loop `asyncio`.

        # Parametri
        - `event_type`: Tipo di evento emesso dal coordinatore.
        - `payload`: Dizionario dati dell'evento.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(
                lambda: asyncio.ensure_future(
                    self._broadcast_ws_event_async(event_type, payload), loop=loop
                )
            )

    # -------------------------------------------------------------------------
    # Distribuzione Statica SPA Angular + Fallback
    # -------------------------------------------------------------------------

    async def _handle_spa_entry(self, request: web.Request) -> web.StreamResponse:
        """Serve `index.html` della Web GUI Angular compilata o una pagina informativa di stato API.

        # Parametri
        - `request`: Richiesta `GET /`.

        # Valore di ritorno
        File `index.html` della SPA oppure risposta HTML diagnostica se la build statica non è presente.
        """
        _ = request
        if self.static_dir and (self.static_dir / "index.html").is_file():
            return web.FileResponse(self.static_dir / "index.html")

        html = (
            "<!doctype html><html lang='it'><head><meta charset='utf-8'>"
            "<title>Vindex Web Daemon API</title>"
            "<style>body{font-family:system-ui,sans-serif;max-width:680px;margin:48px auto;padding:0 20px;"
            "color:#0f172a;background:#f8fafc}code{background:#e2e8f0;padding:2px 6px;border-radius:4px}</style>"
            "</head><body>"
            "<h1>🛡️ Vindex Daemon HTTP/WebSocket Attivo</h1>"
            "<p>Le API REST (<code>/api/v1/status</code>) e WebSocket (<code>/ws/v1/events</code>) sono operative, "
            "ma la build statica Angular non è ancora presente in <code>web/dist/vindex-web/browser</code>.</p>"
            "<p>Compila la Web GUI con: <code>cd web &amp;&amp; npm run build</code> (oppure riesegui <code>./install.sh</code>).</p>"
            "</body></html>"
        )
        return web.Response(text=html, content_type="text/html")

    async def _handle_static_or_spa_fallback(self, request: web.Request) -> web.StreamResponse:
        """Serve un asset statico da `self.static_dir` o effettua fallback su `index.html` per il routing SPA.

        # Parametri
        - `request`: Richiesta `GET /{tail:.*}`.

        # Valore di ritorno
        Asset statico richiesto, `404` per endpoint `/api/` inesistenti o `index.html`.
        """
        tail = request.match_info.get("tail", "")
        if tail.startswith("api/") or tail.startswith("ws/"):
            return web.json_response({"error": f"Endpoint '/{tail}' non trovato."}, status=404)

        if self.static_dir and self.static_dir.is_dir():
            try:
                candidate = (self.static_dir / tail).resolve()
                if str(candidate).startswith(str(self.static_dir)) and candidate.is_file():
                    return web.FileResponse(candidate)
            except OSError:
                pass

            index_file = self.static_dir / "index.html"
            if index_file.is_file():
                return web.FileResponse(index_file)

        return await self._handle_spa_entry(request)

    # -------------------------------------------------------------------------
    # Ciclo di Vita Thread Daemon Dedicato
    # -------------------------------------------------------------------------

    def start_in_background(self, wait_ready_timeout: float = 5.0) -> None:
        """Avvia il server `aiohttp` in un thread daemon dedicato con il proprio event loop `asyncio`.

        Convive senza conflitti con il `GLib.MainLoop` di `dasbus` all'interno di `vindex-daemon`.

        # Parametri
        - `wait_ready_timeout`: Secondi massimi di attesa per la conferma di apertura del socket TCP.

        # Valore di ritorno
        Nessun valore di ritorno.

        # Errori
        Rilancia eventuali eccezioni di binding TCP (es. `OSError` per porta già occupata).
        """
        if self._thread and self._thread.is_alive():
            return

        self._ready_event.clear()
        self._startup_error = None
        self.coordinator.subscribe(self._on_coordinator_event)

        self._thread = threading.Thread(
            target=self._thread_main,
            name="vindex-web-server",
            daemon=True,
        )
        self._thread.start()
        self._ready_event.wait(timeout=wait_ready_timeout)
        if self._startup_error is not None:
            self.coordinator.unsubscribe(self._on_coordinator_event)
            raise self._startup_error

    def _thread_main(self) -> None:
        """Punto d'ingresso del thread dedicato che gestisce l'event loop `asyncio` del server Web.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop

        async def _boot() -> None:
            app = self.create_aiohttp_app()
            self._runner = web.AppRunner(app, access_log=None)
            await self._runner.setup()
            self._site = web.TCPSite(self._runner, host=self.config.host, port=self.config.port)
            await self._site.start()

            # Recupera la porta effettiva (utile quando port=0 nei test unitari)
            server = getattr(self._site, "_server", None)
            sockets = getattr(server, "sockets", None) if server else None
            if sockets:
                self.bound_port = int(sockets[0].getsockname()[1])
            else:
                self.bound_port = self.config.port

        try:
            loop.run_until_complete(_boot())
            static_status = str(self.static_dir) if self.static_dir else "non compilata (solo API)"
            log_event(
                "INFO",
                "EmbeddedWebServer._thread_main",
                f"Server Web Vindex attivo su http://{self.config.host}:{self.bound_port} "
                f"(WS: ws://{self.config.host}:{self.bound_port}/ws/v1/events | "
                f"Auth LAN: {self.sessions.is_auth_required()} | SPA: {static_status}).",
            )
            self._ready_event.set()
            loop.run_forever()
        except BaseException as ex:
            self._startup_error = ex
            log_event(
                "ERROR",
                "EmbeddedWebServer._thread_main",
                f"Impossibile avviare il server Web Vindex su {self.config.host}:{self.config.port}: {ex}",
            )
            self._ready_event.set()
        finally:
            if self._runner is not None:
                try:
                    loop.run_until_complete(self._runner.cleanup())
                except Exception:
                    pass
            loop.close()
            self._loop = None

    def stop(self) -> None:
        """Arresta in modo pulito l'event loop `asyncio`, chiudendo socket TCP e client WebSocket.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        self.coordinator.unsubscribe(self._on_coordinator_event)
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        log_event("INFO", "EmbeddedWebServer.stop", "Server Web Vindex arrestato correttamente.")
