"""Cliente HTTP asincrono de los webhooks internos de n8n.

La cabecera de autenticacion se anade aqui; nunca sale hacia ChatGPT.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

import httpx

from .config import Settings

log = logging.getLogger("peter_mcp.n8n")

AUTH_HEADER = "X-Peter-Key"
_RETRYABLE_STATUS = {502, 503, 504}

# Rutas relativas al prefijo de webhooks (N8N_WEBHOOK_PREFIX).
PATH_CATALOGS_LIST = "/catalogos/listar"
PATH_CATALOGS_CREATE = "/catalogos/crear"
PATH_CATALOGS_STATE = "/catalogos/estado"
PATH_QUERY = "/requisitos/consultar"
PATH_UPLOAD = "/requisitos/subir"
PATH_HISTORY = "/requisitos/historial"


class BackendError(RuntimeError):
    """Error al llamar a n8n o error devuelto por n8n/Supabase."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class N8nClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._settings = settings
        self._prefix = settings.n8n_webhook_prefix
        self._client = httpx.AsyncClient(
            base_url=settings.n8n_base_url,
            timeout=httpx.Timeout(settings.http_timeout_seconds),
            headers={AUTH_HEADER: settings.n8n_webhook_secret, "Content-Type": "application/json"},
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _post(self, path: str, payload: dict[str, Any], retry: bool = True) -> dict[str, Any]:
        """POST con reintentos ante fallos transitorios. Solo se reintentan operaciones idempotentes."""
        attempts = self._settings.http_retries + 1 if retry else 1
        last_error = ""
        for attempt in range(1, attempts + 1):
            try:
                response = await self._client.post(self._prefix + path, json=payload)
            except httpx.TransportError as exc:
                last_error = type(exc).__name__
                log.warning("Fallo de red con n8n (%s), intento %d/%d", last_error, attempt, attempts)
            else:
                if response.status_code in _RETRYABLE_STATUS and attempt < attempts:
                    last_error = f"HTTP {response.status_code}"
                    log.warning("n8n respondio %d, intento %d/%d", response.status_code, attempt, attempts)
                else:
                    return self._parse(response)
            if attempt < attempts:
                await asyncio.sleep(min(2 ** (attempt - 1), 4))
        raise BackendError(f"n8n no disponible tras {attempts} intentos ({last_error})")

    @staticmethod
    def _parse(response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code >= 400:
            message = body.get("error") if isinstance(body, dict) else None
            raise BackendError(message or f"n8n respondio HTTP {response.status_code}", response.status_code)
        if not isinstance(body, dict):
            raise BackendError("Respuesta de n8n con formato inesperado")
        return body

    @staticmethod
    def _list(body: dict[str, Any], key: str) -> list[dict[str, Any]]:
        value = body.get(key)
        if not isinstance(value, list):
            raise BackendError(f"La respuesta de n8n no contiene la lista '{key}'")
        return value

    # --- Catalogos -------------------------------------------------------------------------------

    async def list_catalogs(self) -> list[dict[str, Any]]:
        return self._list(await self._post(PATH_CATALOGS_LIST, {}), "catalogos")

    async def create_catalog(self, name: str, description: str) -> dict[str, Any]:
        # No idempotente: sin reintentos para no duplicar ni enmascarar el error de "ya existe".
        body = await self._post(PATH_CATALOGS_CREATE, {"nombre": name, "descripcion": description}, retry=False)
        rows = self._list(body, "catalogos")
        if not rows:
            raise BackendError("Supabase no devolvio el catalogo creado")
        return rows[0]

    async def change_state(self, name: str, state: str, reason: Optional[str]) -> dict[str, Any]:
        # No idempotente (registra un evento y puede aumentar la revision): sin reintentos.
        body = await self._post(
            PATH_CATALOGS_STATE, {"catalogo": name, "estado": state, "motivo": reason}, retry=False
        )
        rows = self._list(body, "catalogos")
        if not rows:
            raise BackendError("Supabase no devolvio el catalogo actualizado")
        return rows[0]

    # --- Requisitos ------------------------------------------------------------------------------

    async def query(
        self,
        catalog: str,
        mode: str,
        limit: int,
        offset: int,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"catalogo": catalog, "modo": mode, "limite": limit, "desplazamiento": offset}
        if category:
            payload["categoria"] = category
        return self._list(await self._post(PATH_QUERY, payload), "requisitos")

    async def query_all(
        self, catalog: str, mode: str, page_size: int = 1000, max_rows: int = 20000
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        offset = 0
        while offset < max_rows:
            page = await self.query(catalog, mode, page_size, offset)
            rows.extend(page)
            if len(page) < page_size:
                return rows
            offset += page_size
        raise BackendError(f"El catalogo supera el maximo de {max_rows} filas")

    async def upsert(self, catalog: str, rows: list[dict[str, str]]) -> int:
        # Upsert idempotente: se puede reintentar.
        body = await self._post(PATH_UPLOAD, {"catalogo": catalog, "requisitos": rows})
        processed = body.get("registros_procesados")
        if not isinstance(processed, int):
            raise BackendError("La respuesta de subida no contiene 'registros_procesados'")
        return processed

    async def history(self, catalog: str, requirement_id: str) -> list[dict[str, Any]]:
        body = await self._post(PATH_HISTORY, {"catalogo": catalog, "requerimiento_id": requirement_id})
        return self._list(body, "versiones")
