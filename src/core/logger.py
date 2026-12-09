"""Modulo centralizzato per il logging capillare e strutturato di Vindex.

Garantisce che ogni evento emesso dai componenti core, dai motori di backup,
dal demone D-Bus, dalla CLI e dall'interfaccia grafica GTK4 rispetti il formato:
`YYYY-MM-DD HH:MM:SS LEVEL [Contesto] messaggio`
"""

from __future__ import annotations
import logging
import sys
from datetime import datetime
from typing import Optional

#: Nome del logger radice dell'applicazione Vindex.
LOGGER_NAME: str = "vindex"

#: Formato data e ora standardizzato per tutte le righe di log.
LOG_DATETIME_FORMAT: str = "%Y-%m-%d %H:%M:%S"


def format_structured_log(level: str, context: str, message: str, dt: Optional[datetime] = None) -> str:
    """Formatta una singola riga di log secondo lo standard tassativo di progetto.

    # Parametri
    - `level`: Livello di severità del log (es. `"INFO"`, `"WARNING"`, `"ERROR"`, `"DEBUG"`).
    - `context`: Contesto esatto dell'emissione (`"Classe.metodo"` o `"file.funzione"`).
    - `message`: Descrizione testuale in italiano dell'evento tracciato.
    - `dt`: Istante temporale opzionale; se omesso viene utilizzato `datetime.now()`.

    # Valore di ritorno
    Restituisce la stringa formattata `YYYY-MM-DD HH:MM:SS LEVEL [Contesto] messaggio`.
    """
    timestamp = (dt or datetime.now()).strftime(LOG_DATETIME_FORMAT)
    clean_level = (level or "INFO").upper()
    clean_ctx = context.strip() if context else "logger.format_structured_log"
    return f"{timestamp} {clean_level} [{clean_ctx}] {message}"


class StructuredContextFormatter(logging.Formatter):
    """Formattatore `logging.Formatter` che applica il formato strutturato con contesto."""

    def format(self, record: logging.LogRecord) -> str:
        """Converte un `LogRecord` nella stringa strutturata con data, ora, livello e contesto.

        # Parametri
        - `record`: Istanza `logging.LogRecord` prodotta dal sottosistema `logging`.

        # Valore di ritorno
        Stringa formattata conforme allo standard `data ora LEVEL [Contesto] messaggio`.
        """
        ctx = getattr(record, "vindex_ctx", None)
        if not ctx:
            module_name = record.module or "vindex"
            func_name = record.funcName or "main"
            ctx = f"{module_name}.{func_name}"
        dt = datetime.fromtimestamp(record.created)
        msg = record.getMessage()
        formatted = format_structured_log(record.levelname, ctx, msg, dt=dt)
        if record.exc_info:
            exc_text = self.formatException(record.exc_info)
            return f"{formatted}\n{exc_text}"
        return formatted


def get_vindex_logger() -> logging.Logger:
    """Restituisce e configura (se necessario) il logger principale di Vindex.

    # Parametri
    Nessun parametro richiesto.

    # Valore di ritorno
    Istanza `logging.Logger` configurata con `StructuredContextFormatter` su `stderr`.
    """
    logger = logging.getLogger(LOGGER_NAME)
    if not getattr(logger, "_vindex_configured", False):
        logger.setLevel(logging.DEBUG)
        handler = logging.StreamHandler(sys.stderr)
        handler.setLevel(logging.INFO)
        handler.setFormatter(StructuredContextFormatter())
        logger.handlers.clear()
        logger.addHandler(handler)
        logger.propagate = False
        setattr(logger, "_vindex_configured", True)
    return logger


def log_event(level: str, context: str, message: str) -> str:
    """Registra un evento sul logger strutturato di Vindex e restituisce la riga formattata.

    # Parametri
    - `level`: Livello di log (`"DEBUG"`, `"INFO"`, `"WARNING"`, `"ERROR"`, `"CRITICAL"`).
    - `context`: Contesto esatto (`"Classe.metodo"` o `"file_sorgente.funzione"`).
    - `message`: Messaggio descrittivo in italiano dell'evento.

    # Valore di ritorno
    La stringa completa di log generata, pronta anche per file `.log` o console GUI.
    """
    logger = get_vindex_logger()
    lvl_upper = (level or "INFO").upper()
    numeric_level = getattr(logging, lvl_upper, logging.INFO)
    now = datetime.now()
    line = format_structured_log(lvl_upper, context, message, dt=now)
    logger.log(numeric_level, message, extra={"vindex_ctx": context})
    return line
