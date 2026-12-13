"""Gestione autenticazione Argon2id e configurazione di rete per il server Web di Vindex.

Implementa:
- Hashing e verifica crittografica delle password tramite **Argon2id** (`cryptography`,
  con fallback automatico a `PBKDF2-HMAC-SHA256` se `cryptography` non è presente).
- Caricamento e salvataggio sicuro (`chmod 600`) della configurazione `~/.config/vindex/daemon.json`.
- Gestione in memoria dei token di sessione autenticati (`Bearer` / Cookie `HttpOnly; SameSite=Strict`)
  obbligatori quando il server Web viene esposto in rete locale/LAN (host diverso da loopback).
"""

from __future__ import annotations
import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional, Set
from core.config import get_xdg_config_home
from core.logger import log_event

#: Host HTTP predefinito per la Web GUI (solo accesso locale loopback).
DEFAULT_WEB_HOST: str = "127.0.0.1"

#: Porta TCP predefinita per il server HTTP REST + WebSocket + SPA statica di Vindex.
DEFAULT_WEB_PORT: int = 8765

#: Porta standard del server di sviluppo Angular (`ng serve`).
DEFAULT_ANGULAR_DEV_PORT: int = 4200

#: Nome del cookie HttpOnly usato per autenticare richieste REST e handshake WebSocket.
SESSION_COOKIE_NAME: str = "vindex_session"

#: Durata predefinita di una sessione Web autenticata (12 ore in secondi).
DEFAULT_SESSION_TTL_SECONDS: int = 12 * 3600

#: Indirizzi considerati strettamente locali (loopback).
LOOPBACK_HOSTS: Set[str] = {"127.0.0.1", "localhost", "::1"}


def is_loopback_host(host: str) -> bool:
    """Verifica se l'indirizzo di binding specificato corrisponde all'interfaccia di loopback locale.

    # Parametri
    - `host`: Hostname o indirizzo IP di ascolto (es. `"127.0.0.1"`, `"0.0.0.0"`).

    # Valore di ritorno
    `True` se l'indirizzo è locale (`127.0.0.1`, `localhost`, `::1`), `False` se esposto in LAN/rete.
    """
    clean = (host or "").strip().lower()
    return clean in LOOPBACK_HOSTS or clean.startswith("127.")


def hash_password_argon2id(
    password: str,
    iterations: int = 3,
    lanes: int = 4,
    memory_cost_kib: int = 65536,
) -> str:
    """Calcola l'hash crittografico Argon2id (formato PHC standard `$argon2id$...`) di una password.

    Utilizza la primitiva nativa `Argon2id` di `cryptography` (OpenSSL); qualora non
    disponibile nell'ambiente, ripiega su `PBKDF2-HMAC-SHA256` con 600.000 iterazioni.

    # Parametri
    - `password`: Password in chiaro da proteggere.
    - `iterations`: Numero di passaggi Argon2id (`t`).
    - `lanes`: Grado di parallelismo (`p`).
    - `memory_cost_kib`: Memoria richiesta in KiB (`m`, default 64 MiB).

    # Valore di ritorno
    Stringa PHC auto-contenuta comprensiva di parametri, salt casuale a 128 bit e digest.

    # Errori
    Solleva `ValueError` se `password` è vuota.
    """
    if not password:
        raise ValueError("La password non può essere vuota.")

    salt = secrets.token_bytes(16)
    pwd_bytes = password.encode("utf-8")

    try:
        from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

        kdf = Argon2id(
            salt=salt,
            length=32,
            iterations=iterations,
            lanes=lanes,
            memory_cost=memory_cost_kib,
        )
        digest = kdf.derive(pwd_bytes)
        b64_salt = base64.b64encode(salt).decode("ascii").rstrip("=")
        b64_hash = base64.b64encode(digest).decode("ascii").rstrip("=")
        return f"$argon2id$v=19$m={memory_cost_kib},t={iterations},p={lanes}${b64_salt}${b64_hash}"
    except ImportError:
        pbkdf_iters = 600_000
        digest = hashlib.pbkdf2_hmac("sha256", pwd_bytes, salt, pbkdf_iters, dklen=32)
        b64_salt = base64.b64encode(salt).decode("ascii").rstrip("=")
        b64_hash = base64.b64encode(digest).decode("ascii").rstrip("=")
        return f"$pbkdf2-sha256$i={pbkdf_iters}${b64_salt}${b64_hash}"


def _decode_unpadded_b64(raw: str) -> bytes:
    """Decodifica una stringa Base64 priva di padding `'='` finale (standard PHC).

    # Parametri
    - `raw`: Stringa Base64 senza padding.

    # Valore di ritorno
    Sequenza di byte decodificata.
    """
    rem = len(raw) % 4
    padded = raw + ("=" * (4 - rem) if rem else "")
    return base64.b64decode(padded.encode("ascii"))


def verify_password_hash(password: str, encoded_hash: str) -> bool:
    """Verifica in tempo costante una password rispetto a un hash Argon2id (o PBKDF2 di fallback).

    # Parametri
    - `password`: Password in chiaro fornita al login.
    - `encoded_hash`: Stringa hash PHC memorizzata in `daemon.json`.

    # Valore di ritorno
    `True` se la password corrisponde all'hash, `False` altrimenti.
    """
    if not password or not encoded_hash:
        return False

    pwd_bytes = password.encode("utf-8")
    try:
        if encoded_hash.startswith("$argon2id$"):
            from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

            parts = encoded_hash.split("$")
            # ["", "argon2id", "v=19", "m=...,t=...,p=...", "<salt>", "<hash>"]
            if len(parts) != 6:
                return False
            params_map: Dict[str, int] = {}
            for kv in parts[3].split(","):
                k, v = kv.split("=", 1)
                params_map[k.strip()] = int(v.strip())

            salt = _decode_unpadded_b64(parts[4])
            expected = _decode_unpadded_b64(parts[5])
            kdf = Argon2id(
                salt=salt,
                length=len(expected),
                iterations=params_map["t"],
                lanes=params_map["p"],
                memory_cost=params_map["m"],
            )
            kdf.verify(pwd_bytes, expected)
            return True

        if encoded_hash.startswith("$pbkdf2-sha256$"):
            parts = encoded_hash.split("$")
            if len(parts) != 5:
                return False
            iters = int(parts[2].split("=", 1)[1])
            salt = _decode_unpadded_b64(parts[3])
            expected = _decode_unpadded_b64(parts[4])
            candidate = hashlib.pbkdf2_hmac("sha256", pwd_bytes, salt, iters, dklen=len(expected))
            return hmac.compare_digest(candidate, expected)
    except Exception:
        return False

    return False


@dataclass
class WebDaemonConfig:
    """Parametri di configurazione del server Web integrato nel demone Vindex.

    # Parametri
    - `enabled`: Se `True`, avvia il server HTTP/WebSocket insieme al demone.
    - `host`: Indirizzo IP di ascolto (default `"127.0.0.1"`).
    - `port`: Porta TCP di ascolto (default `8765`).
    - `require_auth`: Forza l'autenticazione anche su loopback se `True` (sempre obbligatoria se `host` non è loopback).
    - `username`: Nome utente amministratore per l'accesso Web autenticato.
    - `password_hash`: Hash Argon2id della password per l'accesso LAN/autenticato.
    - `allowed_origins`: Origini CORS extra autorizzate (oltre a `same-origin` e `localhost:4200`).
    """

    enabled: bool = True
    host: str = DEFAULT_WEB_HOST
    port: int = DEFAULT_WEB_PORT
    require_auth: bool = False
    username: str = os.environ.get("USER", "admin") or "admin"
    password_hash: str = ""
    allowed_origins: list[str] = field(
        default_factory=lambda: [
            f"http://localhost:{DEFAULT_ANGULAR_DEV_PORT}",
            f"http://127.0.0.1:{DEFAULT_ANGULAR_DEV_PORT}",
        ]
    )

    @property
    def effective_auth_required(self) -> bool:
        """Indica se l'autenticazione è effettivamente richiesta per la configurazione corrente.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        `True` se il binding è esposto in rete (`0.0.0.0` / IP LAN) oppure se `require_auth` è attivo.
        """
        return bool(self.require_auth) or not is_loopback_host(self.host)

    def to_dict(self) -> Dict[str, Any]:
        """Serializza la configurazione in un dizionario JSON-compatibile.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        Dizionario pronto per il salvataggio in `daemon.json`.
        """
        return {
            "enabled": self.enabled,
            "host": self.host,
            "port": self.port,
            "require_auth": self.require_auth,
            "username": self.username,
            "password_hash": self.password_hash,
            "allowed_origins": list(self.allowed_origins),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> WebDaemonConfig:
        """Costruisce un'istanza `WebDaemonConfig` a partire da un dizionario JSON.

        # Parametri
        - `data`: Dizionario letto da `daemon.json`.

        # Valore di ritorno
        Istanza `WebDaemonConfig` validata.
        """
        default_user = os.environ.get("USER", "admin") or "admin"
        origins = data.get("allowed_origins")
        if not isinstance(origins, list):
            origins = [
                f"http://localhost:{DEFAULT_ANGULAR_DEV_PORT}",
                f"http://127.0.0.1:{DEFAULT_ANGULAR_DEV_PORT}",
            ]
        return cls(
            enabled=bool(data.get("enabled", True)),
            host=str(data.get("host", DEFAULT_WEB_HOST)).strip() or DEFAULT_WEB_HOST,
            port=int(data.get("port", DEFAULT_WEB_PORT)),
            require_auth=bool(data.get("require_auth", False)),
            username=str(data.get("username", default_user)).strip() or default_user,
            password_hash=str(data.get("password_hash", "")).strip(),
            allowed_origins=[str(o) for o in origins],
        )


def get_daemon_config_path() -> Path:
    """Restituisce il percorso del file di configurazione `~/.config/vindex/daemon.json`.

    # Parametri
    Nessun parametro richiesto.

    # Valore di ritorno
    Percorso `Path` al file `daemon.json` (con fallback locale se XDG non è scrivibile).
    """
    cfg_dir = get_xdg_config_home()
    try:
        cfg_dir.mkdir(parents=True, exist_ok=True)
        return cfg_dir / "daemon.json"
    except OSError:
        fallback = Path("./.vindex_data").resolve()
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback / "daemon.json"


def load_web_daemon_config(config_path: Optional[Path] = None) -> WebDaemonConfig:
    """Carica la configurazione Web del demone da `daemon.json` applicando eventuali variabili d'ambiente.

    Supporta override tramite variabili d'ambiente `VINDEX_WEB_HOST`, `VINDEX_WEB_PORT` e `VINDEX_NO_WEB`.

    # Parametri
    - `config_path`: Percorso opzionale del file JSON (default `get_daemon_config_path()`).

    # Valore di ritorno
    Istanza `WebDaemonConfig` pronta all'uso.
    """
    path = config_path or get_daemon_config_path()
    cfg = WebDaemonConfig()
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            web_section = raw.get("web", raw) if isinstance(raw, dict) else {}
            if isinstance(web_section, dict):
                cfg = WebDaemonConfig.from_dict(web_section)
        except Exception as ex:
            log_event(
                "WARNING",
                "web_auth.load_web_daemon_config",
                f"Impossibile leggere '{path}', uso configurazione Web predefinita: {ex}",
            )

    env_host = os.environ.get("VINDEX_WEB_HOST", "").strip()
    if env_host:
        cfg.host = env_host
    env_port = os.environ.get("VINDEX_WEB_PORT", "").strip()
    if env_port.isdigit():
        cfg.port = int(env_port)
    if os.environ.get("VINDEX_NO_WEB", "").strip().lower() in ("1", "true", "yes"):
        cfg.enabled = False

    return cfg


def save_web_daemon_config(cfg: WebDaemonConfig, config_path: Optional[Path] = None) -> Path:
    """Salva la configurazione `WebDaemonConfig` in `daemon.json` con permessi restrittivi `0600`.

    # Parametri
    - `cfg`: Configurazione Web da persistere.
    - `config_path`: Percorso opzionale del file di destinazione.

    # Valore di ritorno
    Percorso `Path` del file salvato.
    """
    path = config_path or get_daemon_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"web": cfg.to_dict()}
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    log_event(
        "INFO",
        "web_auth.save_web_daemon_config",
        f"Configurazione Web salvata in '{path}' (host={cfg.host}, port={cfg.port}, auth={cfg.effective_auth_required}).",
    )
    return path


class WebSessionManager:
    """Gestore thread-safe delle sessioni autenticate per l'accesso Web/LAN a Vindex."""

    def __init__(
        self,
        config: WebDaemonConfig,
        session_ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS,
    ) -> None:
        """Inizializza il gestore sessioni associato alla configurazione Web corrente.

        # Parametri
        - `config`: Configurazione `WebDaemonConfig` attiva.
        - `session_ttl_seconds`: Durata di validità in secondi di ciascun token emesso.
        """
        self.config: WebDaemonConfig = config
        self.session_ttl_seconds: int = session_ttl_seconds
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def is_auth_required(self) -> bool:
        """Indica se le richieste HTTP/WebSocket devono presentare una sessione autenticata valida.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        `True` se l'autenticazione è attiva, `False` se in modalità loopback locale libera.
        """
        return self.config.effective_auth_required

    def has_configured_password(self) -> bool:
        """Verifica se è stato configurato un hash Argon2id valido per l'accesso autenticato.

        # Parametri
        Nessun parametro richiesto.

        # Valore di ritorno
        `True` se `password_hash` è valorizzato, `False` altrimenti.
        """
        return bool(self.config.password_hash)

    def authenticate(self, username: str, password: str) -> Optional[str]:
        """Verifica username e password Argon2id ed emette un nuovo token crittografico a 256 bit.

        # Parametri
        - `username`: Identificativo utente inviato dal form di login.
        - `password`: Password in chiaro inviata dal form di login.

        # Valore di ritorno
        Token di sessione URL-safe se le credenziali sono valide, altrimenti `None`.
        """
        if not self.has_configured_password():
            log_event(
                "WARNING",
                "WebSessionManager.authenticate",
                "Tentativo di login Web rifiutato: nessuna password Argon2id configurata in daemon.json.",
            )
            return None

        clean_user = (username or "").strip()
        expected_user = self.config.username.strip()
        user_ok = hmac.compare_digest(clean_user.encode("utf-8"), expected_user.encode("utf-8"))
        pwd_ok = verify_password_hash(password, self.config.password_hash)

        if not (user_ok and pwd_ok):
            log_event(
                "WARNING",
                "WebSessionManager.authenticate",
                f"Autenticazione Web fallita per l'utente '{clean_user or '<vuoto>'}'.",
            )
            return None

        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            self._purge_expired_locked(now)
            self._sessions[token] = {
                "username": expected_user,
                "created_at": now,
                "expires_at": now + self.session_ttl_seconds,
            }

        log_event(
            "INFO",
            "WebSessionManager.authenticate",
            f"Sessione Web autenticata creata con successo per l'utente '{expected_user}'.",
        )
        return token

    def validate_token(self, token: Optional[str]) -> Optional[Dict[str, Any]]:
        """Controlla se un token di sessione è valido e non scaduto.

        # Parametri
        - `token`: Token estratto da header `Authorization: Bearer` o cookie `vindex_session`.

        # Valore di ritorno
        Dizionario metadati della sessione (`username`, `expires_at`) se valida, altrimenti `None`.
        """
        if not token:
            return None
        now = time.time()
        with self._lock:
            self._purge_expired_locked(now)
            info = self._sessions.get(token)
            return dict(info) if info else None

    def revoke_token(self, token: Optional[str]) -> None:
        """Invalida immediatamente un token di sessione (logout).

        # Parametri
        - `token`: Token di sessione da revocare.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        if not token:
            return
        with self._lock:
            removed = self._sessions.pop(token, None)
        if removed:
            log_event(
                "INFO",
                "WebSessionManager.revoke_token",
                f"Sessione Web chiusa e revocata per l'utente '{removed.get('username', 'utente')}'.",
            )

    def _purge_expired_locked(self, now: float) -> None:
        """Rimuove dalla memoria tutte le sessioni scadute (richiede `self._lock` acquisito).

        # Parametri
        - `now`: Timestamp UNIX corrente.

        # Valore di ritorno
        Nessun valore di ritorno.
        """
        expired = [tok for tok, meta in self._sessions.items() if meta["expires_at"] <= now]
        for tok in expired:
            del self._sessions[tok]
