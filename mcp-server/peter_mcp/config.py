"""Configuracion del servidor MCP leida de variables de entorno.

Ningun secreto tiene valor por defecto: si falta, el arranque falla de forma explicita.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


class ConfigError(RuntimeError):
    """Configuracion ausente o invalida."""


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"Falta la variable de entorno obligatoria {name}")
    return value


def _int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} debe ser un entero, recibido: {raw!r}") from exc
    if not minimum <= value <= maximum:
        raise ConfigError(f"{name} debe estar entre {minimum} y {maximum}")
    return value


def _float(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} debe ser un numero, recibido: {raw!r}") from exc
    if not minimum <= value <= maximum:
        raise ConfigError(f"{name} debe estar entre {minimum} y {maximum}")
    return value


@dataclass(frozen=True)
class Settings:
    public_base_url: str
    mcp_path: str
    host: str
    port: int
    n8n_base_url: str
    n8n_webhook_secret: str
    n8n_webhook_prefix: str
    download_signing_key: bytes
    download_ttl_seconds: int
    http_timeout_seconds: float
    http_retries: int
    max_batch_size: int
    rate_limit_per_minute: int
    log_level: str

    @property
    def public_host(self) -> str:
        return self.public_base_url.split("://", 1)[-1].split("/", 1)[0]


def load_settings() -> Settings:
    public_base_url = _require("PUBLIC_BASE_URL").rstrip("/")
    if not public_base_url.startswith("https://"):
        raise ConfigError("PUBLIC_BASE_URL debe empezar por https://")

    mcp_path = os.environ.get("MCP_PATH", "/mcp").strip() or "/mcp"
    if not mcp_path.startswith("/"):
        mcp_path = "/" + mcp_path

    signing_key = _require("DOWNLOAD_SIGNING_KEY")
    if len(signing_key) < 32:
        raise ConfigError("DOWNLOAD_SIGNING_KEY debe tener al menos 32 caracteres")

    webhook_secret = _require("N8N_WEBHOOK_SECRET")
    if len(webhook_secret) < 24:
        raise ConfigError("N8N_WEBHOOK_SECRET debe tener al menos 24 caracteres")

    return Settings(
        public_base_url=public_base_url,
        mcp_path=mcp_path,
        host=os.environ.get("MCP_HOST", "0.0.0.0"),
        port=_int("MCP_PORT", 8000, 1, 65535),
        n8n_base_url=os.environ.get("N8N_BASE_URL", "http://n8n:5678").rstrip("/"),
        n8n_webhook_secret=webhook_secret,
        n8n_webhook_prefix=os.environ.get("N8N_WEBHOOK_PREFIX", "/webhook/peter").rstrip("/"),
        download_signing_key=signing_key.encode("utf-8"),
        download_ttl_seconds=_int("DOWNLOAD_TTL_SECONDS", 600, 60, 86400),
        http_timeout_seconds=_float("HTTP_TIMEOUT_SECONDS", 20.0, 1.0, 120.0),
        http_retries=_int("HTTP_RETRIES", 2, 0, 5),
        max_batch_size=_int("MAX_BATCH_SIZE", 50, 1, 500),
        rate_limit_per_minute=_int("RATE_LIMIT_PER_MINUTE", 60, 1, 10000),
        log_level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    )
