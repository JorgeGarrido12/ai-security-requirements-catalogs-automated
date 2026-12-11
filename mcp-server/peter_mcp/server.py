"""Servidor MCP del complemento "Peter | Requirements Catalog Generator".

Gestiona catalogos de requisitos AI-SEC guardados en Supabase a traves de los webhooks
internos de n8n, mas una ruta HTTP de descarga con token firmado.
Transporte: HTTP en streaming (stateless, respuestas JSON).

Nota: este modulo NO usa `from __future__ import annotations` porque FastMCP necesita
las anotaciones evaluadas para construir los esquemas de entrada.
"""

import json
import logging
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Annotated, Any, Literal, Optional

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .config import Settings, load_settings
from .download_tokens import DownloadTokenService, TokenError
from .n8n_client import BackendError, N8nClient
from .schemas import (
    CATALOG_NAME_REGEX,
    STANDARD_FORMAT,
    Category,
    Requirement,
    check_batch,
    next_ids_by_tag,
    requirement_to_row,
    row_to_requirement_dict,
)

log = logging.getLogger("peter_mcp")

SERVER_INSTRUCTIONS = (
    "Storage for Peter AI-SEC security requirements catalogs. Each catalog has a name; pass it in "
    "'catalogo'. Call listar_catalogos to see existing catalogs and crear_catalogo to start a new one. "
    "Before numbering or deduplicating requirements, call consultar_catalogo. Catalogs in state "
    "'terminado' and legacy catalogs are read-only; a finished (non-legacy) catalog can be reopened "
    "with cambiar_estado_catalogo, giving the reason and the kind of requirements to add. Never ask the user for keys or passwords: authentication is handled by the server."
)

CatalogArg = Annotated[
    str,
    Field(
        pattern=CATALOG_NAME_REGEX,
        description="Catalog name: 3-63 characters, letters, digits, '-' or '_', starting with a letter or digit.",
    ),
]


class RateLimiter:
    """Ventana deslizante global de llamadas por minuto (el servidor no identifica usuarios)."""

    def __init__(self, per_minute: int) -> None:
        self._limit = per_minute
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def check(self) -> None:
        now = time.monotonic()
        with self._lock:
            while self._calls and now - self._calls[0] > 60:
                self._calls.popleft()
            if len(self._calls) >= self._limit:
                raise ToolError("Limite de peticiones superado. Espere un minuto y reintente.")
            self._calls.append(now)


def _catalog_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "nombre": row.get("nombre"),
        "descripcion": row.get("descripcion", ""),
        "formato": row.get("formato"),
        "estado": row.get("estado"),
        "solo_lectura": bool(row.get("solo_lectura")),
        "revision": row.get("revision"),
        "motivo_estado": row.get("motivo_estado"),
        "total_requisitos": row.get("total_requisitos", 0),
        "creado_en": row.get("creado_en"),
    }


def build_server(settings: Settings, client: Optional[N8nClient] = None) -> FastMCP:
    client = client or N8nClient(settings)
    tokens = DownloadTokenService(settings.download_signing_key, settings.download_ttl_seconds)
    limiter = RateLimiter(settings.rate_limit_per_minute)

    mcp = FastMCP(
        name="peter-catalog-storage",
        instructions=SERVER_INSTRUCTIONS,
        host=settings.host,
        port=settings.port,
        streamable_http_path=settings.mcp_path,
        stateless_http=True,
        json_response=True,
        log_level=settings.log_level,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[settings.public_host, "localhost:*", "127.0.0.1:*", "mcp:*"],
            allowed_origins=["https://chatgpt.com", "https://chat.openai.com"],
        ),
    )

    async def _backend(coro):
        try:
            return await coro
        except BackendError as exc:
            log.error("Error de backend: %s (status=%s)", exc, exc.status)
            raise ToolError(f"Error del almacenamiento: {exc}") from exc

    async def _find_catalog(name: str) -> Optional[dict[str, Any]]:
        """Busca un catalogo sin distinguir mayusculas (los nombres son unicos en ese sentido)."""
        catalogs = await _backend(client.list_catalogs())
        wanted = name.lower()
        return next((c for c in catalogs if str(c.get("nombre", "")).lower() == wanted), None)

    async def _require_catalog(name: str) -> dict[str, Any]:
        catalog = await _find_catalog(name)
        if catalog is None:
            raise ToolError(
                f"El catalogo '{name}' no existe. Use listar_catalogos para ver los existentes "
                "o crear_catalogo para crearlo."
            )
        return catalog

    # --- Catalogos -------------------------------------------------------------------------------

    @mcp.tool(
        title="List catalogs",
        description=(
            "Use this to see which requirement catalogs exist, their format, whether they are read-only "
            "and how many requirements each one has."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    async def listar_catalogos() -> dict[str, Any]:
        limiter.check()
        catalogs = await _backend(client.list_catalogs())
        return {"catalogos": [_catalog_view(c) for c in catalogs]}

    @mcp.tool(
        title="Create catalog",
        description=(
            "Use this when the user wants to start a new requirements catalog, for example for a new "
            "application or topic. The catalog is created empty, in the standard AI-SEC v1 format."
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
    )
    async def crear_catalogo(
        nombre: CatalogArg,
        descripcion: Annotated[
            str, Field(min_length=1, max_length=500, description="Short description of the system or topic covered.")
        ],
    ) -> dict[str, Any]:
        limiter.check()
        existing = await _find_catalog(nombre)
        if existing is not None:
            raise ToolError(f"Ya existe un catalogo llamado '{existing['nombre']}'.")
        created = await _backend(client.create_catalog(nombre, descripcion.strip()))
        log.info("Catalogo creado: %s", created.get("nombre"))
        return {"resultado": "creado", "catalogo": _catalog_view({**created, "total_requisitos": 0})}

    @mcp.tool(
        title="Finish or reopen catalog",
        description=(
            "Use this when the user declares a catalog finished (estado 'terminado': it becomes read-only) "
            "or needs to add requirements to a finished catalog (estado 'abierto'). Reopening requires "
            "'motivo': why new requirements are needed and which kind (e.g. a new application release "
            "adding a feature). Reopening increases the catalog revision. Legacy catalogs cannot change."
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
    )
    async def cambiar_estado_catalogo(
        catalogo: CatalogArg,
        estado: Annotated[
            Literal["terminado", "abierto"],
            Field(description="'terminado' to close the catalog, 'abierto' to reopen it."),
        ],
        motivo: Annotated[
            Optional[str],
            Field(
                max_length=1000,
                description="Required to reopen (min 20 characters): reason and kind of requirements to add.",
            ),
        ] = None,
    ) -> dict[str, Any]:
        limiter.check()
        catalog = await _require_catalog(catalogo)
        name = catalog["nombre"]
        if catalog.get("formato") != STANDARD_FORMAT:
            raise ToolError(f"El catalogo '{name}' es legado: es de solo lectura de forma permanente.")
        if catalog.get("estado") == estado:
            raise ToolError(f"El catalogo '{name}' ya esta {estado}.")
        reason = (motivo or "").strip() or None
        if estado == "abierto" and (reason is None or len(reason) < 20):
            raise ToolError(
                "Para reabrir un catalogo indique en 'motivo' por que hacen falta requisitos nuevos y de que "
                "tipo (minimo 20 caracteres)."
            )
        updated = await _backend(client.change_state(name, estado, reason))
        log.info("Catalogo %s -> %s (revision %s)", name, estado, updated.get("revision"))
        return {"resultado": "ok", "catalogo": _catalog_view(updated)}

    # --- Requisitos ------------------------------------------------------------------------------

    @mcp.tool(
        title="Query catalog",
        description=(
            "Use this before generating or numbering requirements for a stored catalog, to read its "
            "requirements, deduplicate against them and obtain the next free requirement ID per tag. "
            "Returns a page of requirements; use 'desplazamiento' to page while 'hay_mas' is true."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    async def consultar_catalogo(
        catalogo: CatalogArg,
        modo: Annotated[
            Literal["resumen", "completo"],
            Field(description="'resumen': id, description, category and references. 'completo': all fields."),
        ] = "resumen",
        categoria: Annotated[Optional[Category], Field(description="Optional OWASP category filter.")] = None,
        limite: Annotated[int, Field(ge=1, le=200, description="Page size.")] = 100,
        desplazamiento: Annotated[int, Field(ge=0, description="Number of rows to skip.")] = 0,
    ) -> dict[str, Any]:
        limiter.check()
        catalog = await _require_catalog(catalogo)
        name = catalog["nombre"]
        rows = await _backend(client.query(name, modo, limite, desplazamiento, categoria))
        result: dict[str, Any] = {
            "catalogo": name,
            "formato": catalog.get("formato"),
            "estado": catalog.get("estado"),
            "solo_lectura": bool(catalog.get("solo_lectura")),
            "revision": catalog.get("revision"),
            "motivo_estado": catalog.get("motivo_estado"),
            "total_en_catalogo": catalog.get("total_requisitos", 0),
            "devueltos": len(rows),
            "desplazamiento": desplazamiento,
            "hay_mas": len(rows) == limite,
            "requisitos": [row_to_requirement_dict(r) for r in rows],
        }
        if catalog.get("formato") == STANDARD_FORMAT:
            id_rows = await _backend(client.query_all(name, "ids"))
            result["siguiente_id_por_etiqueta"] = next_ids_by_tag([r.get("requerimiento_id", "") for r in id_rows])
            if catalog.get("solo_lectura"):
                result["aviso"] = (
                    "Catalogo terminado (solo lectura). Para anadir requisitos, reabralo con "
                    "cambiar_estado_catalogo indicando el motivo y el tipo de requisitos."
                )
            elif catalog.get("motivo_estado"):
                result["aviso"] = (
                    f"Catalogo reabierto (revision {catalog.get('revision')}). Genere solo requisitos "
                    f"dentro de este alcance: {catalog.get('motivo_estado')}"
                )
        else:
            result["siguiente_id_por_etiqueta"] = None
            result["aviso"] = (
                "Catalogo legado anterior al estandar AI-SEC v1: es de solo lectura y sus IDs y categorias "
                "no siguen el formato actual. Para requisitos nuevos, cree un catalogo nuevo."
            )
        return result

    @mcp.tool(
        title="Requirement history",
        description="Use this when the user asks how a stored requirement has changed over time.",
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    async def historial_requisito(
        catalogo: CatalogArg,
        requirement_id: Annotated[str, Field(min_length=1, max_length=64, description="Requirement ID.")],
    ) -> dict[str, Any]:
        limiter.check()
        catalog = await _require_catalog(catalogo)
        versions = await _backend(client.history(catalog["nombre"], requirement_id))
        return {
            "catalogo": catalog["nombre"],
            "requirement_id": requirement_id,
            "versiones": [
                {
                    "version": v.get("version"),
                    "operacion": v.get("operacion"),
                    "registrado_en": v.get("registrado_en"),
                    "requisito": row_to_requirement_dict(v.get("datos") or {}),
                }
                for v in versions
            ],
        }

    @mcp.tool(
        title="Get catalog download link",
        description=(
            "Use this when the user asks to download or export a stored catalog. Returns a single-use "
            "link that expires; give the link to the user as is."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=False),
    )
    async def obtener_enlace_descarga(catalogo: CatalogArg) -> dict[str, Any]:
        limiter.check()
        catalog = await _require_catalog(catalogo)
        token, expires_at = tokens.issue(catalog["nombre"])
        return {
            "catalogo": catalog["nombre"],
            "download_url": f"{settings.public_base_url}/descargas/{token}",
            "caduca": datetime.fromtimestamp(expires_at, tz=timezone.utc).isoformat(),
            "uso_unico": True,
        }

    @mcp.tool(
        title="Upload requirements",
        description=(
            "Use this only when the user asks to upload, add, insert or update requirements in a catalog. "
            "Each requirement must have exactly the 10 keys of the Peter JSON format. Existing IDs are "
            "overwritten with the new content and the previous version is kept in the history."
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False),
    )
    async def subir_requisitos(
        catalogo: CatalogArg,
        requisitos: Annotated[
            list[Requirement],
            Field(min_length=1, max_length=settings.max_batch_size, description="Requirements to upsert."),
        ],
    ) -> dict[str, Any]:
        limiter.check()
        catalog = await _require_catalog(catalogo)
        name = catalog["nombre"]
        if catalog.get("formato") != STANDARD_FORMAT:
            raise ToolError(
                f"El catalogo '{name}' es legado y de solo lectura. Cree un catalogo nuevo con crear_catalogo."
            )
        if catalog.get("solo_lectura"):
            raise ToolError(
                f"El catalogo '{name}' esta terminado (solo lectura). Para anadir requisitos, reabralo con "
                "cambiar_estado_catalogo indicando el motivo y el tipo de requisitos a generar."
            )

        id_rows = await _backend(client.query_all(name, "ids"))
        existing = {r.get("requerimiento_id", "") for r in id_rows}
        errors = check_batch(requisitos, existing)
        if errors:
            raise ToolError("Lote rechazado, nada se ha subido: " + "; ".join(errors))

        rows = [requirement_to_row(r) for r in requisitos]
        processed = await _backend(client.upsert(name, rows))
        new_ids = [r.requirement_id for r in requisitos if r.requirement_id not in existing]
        updated_ids = [r.requirement_id for r in requisitos if r.requirement_id in existing]
        log.info("Subida a %s: %d nuevos, %d actualizados", name, len(new_ids), len(updated_ids))
        return {
            "resultado": "ok",
            "catalogo": name,
            "registros_procesados": processed,
            "nuevos": new_ids,
            "actualizados": updated_ids,
        }

    # --- Rutas HTTP auxiliares -------------------------------------------------------------------

    @mcp.custom_route("/descargas/{token}", methods=["GET"], include_in_schema=False)
    async def descargar(request: Request) -> Response:
        try:
            claim = tokens.verify(request.path_params["token"])
        except TokenError as exc:
            return JSONResponse({"success": False, "message": str(exc)}, status_code=410)
        try:
            catalog = await _find_catalog(claim.project)
            if catalog is None:
                return JSONResponse({"success": False, "message": "El catalogo ya no existe"}, status_code=404)
            rows = await client.query_all(catalog["nombre"], "completo")
        except (BackendError, ToolError) as exc:
            log.error("Error en descarga: %s", exc)
            return JSONResponse({"success": False, "message": "Error del almacenamiento"}, status_code=502)
        document = {
            "catalogo": catalog["nombre"],
            "descripcion": catalog.get("descripcion", ""),
            "formato": catalog.get("formato"),
            "estado": catalog.get("estado"),
            "revision": catalog.get("revision"),
            "exportado_en": datetime.now(timezone.utc).isoformat(),
            "total": len(rows),
            "requisitos": [row_to_requirement_dict(r) for r in rows],
        }
        body = json.dumps(document, ensure_ascii=False, indent=2)
        return Response(
            body,
            media_type="application/json; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{catalog["nombre"]}.json"',
                "Cache-Control": "no-store",
            },
        )

    @mcp.custom_route("/healthz", methods=["GET"], include_in_schema=False)
    async def healthz(_: Request) -> Response:
        return JSONResponse({"status": "ok"})

    return mcp


def main() -> None:
    settings = load_settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    log.info("Endpoint MCP: %s%s", settings.public_base_url, settings.mcp_path)
    build_server(settings).run(transport="streamable-http")


if __name__ == "__main__":
    main()
