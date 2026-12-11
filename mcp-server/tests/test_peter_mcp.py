"""Tests del servidor MCP con n8n simulado (httpx.MockTransport). Sin red."""

import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError
from starlette.testclient import TestClient

from peter_mcp.config import Settings
from peter_mcp.download_tokens import DownloadTokenService, TokenError
from peter_mcp.n8n_client import AUTH_HEADER, N8nClient
from peter_mcp.schemas import (
    Requirement,
    check_batch,
    next_ids_by_tag,
    requirement_to_row,
    row_to_requirement_dict,
)
from peter_mcp.server import build_server

SECRET = "s" * 32
PREFIX = "/webhook/peter"


def make_settings(**overrides) -> Settings:
    base = dict(
        public_base_url="https://example.ngrok-free.dev",
        mcp_path="/mcp",
        host="127.0.0.1",
        port=8000,
        n8n_base_url="http://n8n:5678",
        n8n_webhook_secret=SECRET,
        n8n_webhook_prefix=PREFIX,
        download_signing_key=b"k" * 32,
        download_ttl_seconds=600,
        http_timeout_seconds=5.0,
        http_retries=1,
        max_batch_size=50,
        rate_limit_per_minute=1000,
        log_level="WARNING",
    )
    base.update(overrides)
    return Settings(**base)


def valid_req(**overrides) -> dict:
    req = {
        "requirement_id": "AI-SEC-BAC-001",
        "description": "The system shall enforce role-based access control on every API endpoint.",
        "normative_references": ['Source: 60-27002_2022.pdf | Identifier: 8.3 | Excerpt: "Access to information"'],
        "priority": "High",
        "rationale": "Prevents unauthorized access to PHI.",
        "verification_methods": ["DAST", "code review"],
        "dependencies_exclusions": "None",
        "category": "Broken Access Control",
        "practical_example": "A nurse cannot read records of another ward.",
        "validation_criteria": ["Unauthorized role receives HTTP 403"],
    }
    req.update(overrides)
    return req


class FakeN8n:
    """Simula los webhooks de n8n y, de forma minima, los triggers de Supabase."""

    def __init__(self):
        self.catalogs = {
            "AI-SEC-CAT": {"nombre": "AI-SEC-CAT", "descripcion": "base", "formato": "legado", "estado": "terminado",
                           "solo_lectura": True, "revision": 1},
        }
        self.rows = {"AI-SEC-CAT": {"AI-SEC-CF-001": {"requerimiento_id": "AI-SEC-CF-001", "descripcion": "legacy"}}}
        self.history = []
        self.calls = []

    def _summary(self):
        return [{**c, "total_requisitos": len(self.rows.get(n, {}))} for n, c in sorted(self.catalogs.items())]

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers.get(AUTH_HEADER) == SECRET
        path = request.url.path.removeprefix(PREFIX)
        body = json.loads(request.content)
        self.calls.append((path, body))

        if path == "/catalogos/listar":
            return httpx.Response(200, json={"catalogos": self._summary()})
        if path == "/catalogos/crear":
            if any(n.lower() == body["nombre"].lower() for n in self.catalogs):
                return httpx.Response(502, json={"error": "duplicate key"})
            cat = {"nombre": body["nombre"], "descripcion": body["descripcion"], "formato": "ai-sec-v1",
                   "estado": "abierto", "solo_lectura": False, "revision": 1, "motivo_estado": None}
            self.catalogs[body["nombre"]] = cat
            return httpx.Response(200, json={"catalogos": [cat]})

        if path == "/catalogos/estado":
            cat = self.catalogs[body["catalogo"]]
            cat["estado"], cat["solo_lectura"] = body["estado"], body["estado"] == "terminado"
            cat["revision"] += 1 if body["estado"] == "abierto" else 0
            cat["motivo_estado"] = body["motivo"]
            return httpx.Response(200, json={"catalogos": [cat]})

        catalog = body["catalogo"]
        table = self.rows.setdefault(catalog, {})
        if path == "/requisitos/subir":
            if self.catalogs[catalog]["solo_lectura"]:
                return httpx.Response(502, json={"error": "solo lectura"})
            for row in body["requisitos"]:
                rid = row["requerimiento_id"]
                version = table[rid]["version"] + 1 if rid in table else 1
                table[rid] = {**row, "version": version}
                self.history.append({"catalogo": catalog, "requerimiento_id": rid, "version": version,
                                     "operacion": "UPDATE" if version > 1 else "INSERT", "datos": table[rid]})
            return httpx.Response(200, json={"resultado": "ok", "registros_procesados": len(body["requisitos"])})
        if path == "/requisitos/historial":
            versions = [h for h in self.history if h["catalogo"] == catalog and h["requerimiento_id"] == body["requerimiento_id"]]
            return httpx.Response(200, json={"versiones": sorted(versions, key=lambda h: -h["version"])})
        if path == "/requisitos/consultar":
            rows = sorted(table.values(), key=lambda r: r["requerimiento_id"])
            if body.get("categoria"):
                rows = [r for r in rows if r.get("categoria") == body["categoria"]]
            if body["modo"] == "ids":
                rows = [{"requerimiento_id": r["requerimiento_id"]} for r in rows]
            start = body["desplazamiento"]
            return httpx.Response(200, json={"requisitos": rows[start : start + body["limite"]]})
        return httpx.Response(404, json={"error": "ruta desconocida"})


def make_server(fake: FakeN8n, **overrides):
    settings = make_settings(**overrides)
    client = N8nClient(settings, transport=httpx.MockTransport(fake.handler))
    return build_server(settings, client), settings


def call(server, name, args):
    return asyncio.run(server.call_tool(name, args))


def structured(result):
    """FastMCP.call_tool devuelve (contenido, estructurado) cuando hay salida estructurada."""
    if isinstance(result, tuple):
        return result[1]
    return json.loads(result[0].text)


def server_with_catalog(name="pruebas"):
    fake = FakeN8n()
    server, settings = make_server(fake)
    call(server, "crear_catalogo", {"nombre": name, "descripcion": "Catalogo de pruebas"})
    return server, settings, fake


# --- Esquemas -----------------------------------------------------------------


def test_requirement_valid_roundtrip():
    req = Requirement(**valid_req())
    row = requirement_to_row(req)
    assert row["requerimiento_id"] == "AI-SEC-BAC-001"
    assert json.loads(row["criterios_validacion"]) == ["Unauthorized role receives HTTP 403"]
    back = row_to_requirement_dict(row)
    assert Requirement(**back) == req


@pytest.mark.parametrize(
    "override",
    [
        {"requirement_id": "AI-SEC-XXX-001"},
        {"requirement_id": "AI-SEC-CRY-001"},  # etiqueta no corresponde a la categoria
        {"category": "A01 Broken Access Control"},
        {"verification_methods": ["unit tests"]},
        {"priority": "Critical"},
        {"dependencies_exclusions": ["AI-SEC-BAC-001"]},  # dependencia de si mismo
        {"extra_key": "x"},
    ],
)
def test_requirement_rejects_invalid(override):
    with pytest.raises(ValidationError):
        Requirement(**valid_req(**override))


def test_legacy_plain_text_row_is_readable():
    row = {"requerimiento_id": "AI-SEC-INJ-002", "referencia_normativa": "ISO 27002 8.28", "dependencias_exclusiones": "None"}
    out = row_to_requirement_dict(row)
    assert out["normative_references"] == ["ISO 27002 8.28"]
    assert out["dependencies_exclusions"] == "None"


def test_next_ids_by_tag_ignores_malformed():
    ids = ["AI-SEC-BAC-001", "AI-SEC-BAC-007", "AI-SEC-CRY-002", "AI-SEC-CF-015", "REQ-1", ""]
    nxt = next_ids_by_tag(ids)
    assert nxt["BAC"] == "AI-SEC-BAC-008"
    assert nxt["CRY"] == "AI-SEC-CRY-003"
    assert nxt["SSR"] == "AI-SEC-SSR-001"


def test_check_batch_dependencies_and_duplicates():
    a = Requirement(**valid_req())
    b = Requirement(**valid_req(requirement_id="AI-SEC-BAC-002", dependencies_exclusions=["AI-SEC-BAC-001"]))
    c = Requirement(**valid_req(requirement_id="AI-SEC-BAC-003", dependencies_exclusions=["AI-SEC-BAC-099"]))
    assert check_batch([a, b], set()) == []
    assert check_batch([b, a], set())  # la dependencia aparece despues
    assert check_batch([a, a], set())
    assert check_batch([c], {"AI-SEC-BAC-001"})


# --- Tokens -------------------------------------------------------------------


def test_token_single_use_and_tamper():
    svc = DownloadTokenService(b"k" * 32, 600)
    token, _ = svc.issue("pruebas")
    assert svc.verify(token).project == "pruebas"
    with pytest.raises(TokenError):
        svc.verify(token)
    token2, _ = svc.issue("pruebas")
    payload, sig = token2.split(".")
    with pytest.raises(TokenError):
        svc.verify(payload[:-2] + "AA." + sig)


def test_token_expired():
    now = [1000.0]
    svc = DownloadTokenService(b"k" * 32, 60, clock=lambda: now[0])
    token, _ = svc.issue("pruebas")
    now[0] += 61
    with pytest.raises(TokenError):
        svc.verify(token)


# --- Herramientas ---------------------------------------------------------------


def test_tools_and_annotations():
    server, _ = make_server(FakeN8n())
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    assert set(tools) == {
        "listar_catalogos", "crear_catalogo", "consultar_catalogo",
        "historial_requisito", "obtener_enlace_descarga", "subir_requisitos", "cambiar_estado_catalogo",
    }
    for read_only in ("listar_catalogos", "consultar_catalogo", "historial_requisito", "obtener_enlace_descarga"):
        assert tools[read_only].annotations.readOnlyHint is True
    assert tools["subir_requisitos"].annotations.destructiveHint is True
    assert tools["crear_catalogo"].annotations.destructiveHint is False
    assert '"additionalProperties": false' in json.dumps(tools["subir_requisitos"].inputSchema)


def test_create_catalog_and_reject_duplicates_case_insensitive():
    server, _, fake = server_with_catalog("openemr-v7")
    listed = structured(call(server, "listar_catalogos", {}))["catalogos"]
    assert {c["nombre"] for c in listed} == {"AI-SEC-CAT", "openemr-v7"}
    with pytest.raises(Exception):
        call(server, "crear_catalogo", {"nombre": "OpenEMR-V7", "descripcion": "x"})
    with pytest.raises(Exception):
        call(server, "crear_catalogo", {"nombre": "x; drop table", "descripcion": "x"})
    assert sum(1 for p, _ in fake.calls if p == "/catalogos/crear") == 1


def test_upload_query_next_id_and_history():
    server, _, _ = server_with_catalog()
    out = structured(call(server, "subir_requisitos", {"catalogo": "pruebas", "requisitos": [valid_req()]}))
    assert out["nuevos"] == ["AI-SEC-BAC-001"]
    q = structured(call(server, "consultar_catalogo", {"catalogo": "PRUEBAS"}))  # sin distinguir mayusculas
    assert q["catalogo"] == "pruebas"
    assert q["siguiente_id_por_etiqueta"]["BAC"] == "AI-SEC-BAC-002"
    out2 = structured(call(server, "subir_requisitos", {"catalogo": "pruebas", "requisitos": [valid_req(priority="Low")]}))
    assert out2["actualizados"] == ["AI-SEC-BAC-001"]
    hist = structured(call(server, "historial_requisito", {"catalogo": "pruebas", "requirement_id": "AI-SEC-BAC-001"}))
    assert [v["version"] for v in hist["versiones"]] == [2, 1]
    assert hist["versiones"][0]["requisito"]["priority"] == "Low"


def test_legacy_catalog_is_read_only_and_has_no_next_id():
    fake = FakeN8n()
    server, _ = make_server(fake)
    q = structured(call(server, "consultar_catalogo", {"catalogo": "AI-SEC-CAT"}))
    assert q["formato"] == "legado"
    assert q["siguiente_id_por_etiqueta"] is None
    assert "aviso" in q
    with pytest.raises(Exception):
        call(server, "subir_requisitos", {"catalogo": "AI-SEC-CAT", "requisitos": [valid_req()]})
    assert not any(p == "/requisitos/subir" for p, _ in fake.calls)


def test_unknown_catalog_and_bad_dependency_are_rejected_before_upload():
    server, _, fake = server_with_catalog()
    with pytest.raises(Exception):
        call(server, "subir_requisitos", {"catalogo": "no-existe", "requisitos": [valid_req()]})
    with pytest.raises(Exception):
        call(
            server,
            "subir_requisitos",
            {"catalogo": "pruebas", "requisitos": [valid_req(dependencies_exclusions=["AI-SEC-BAC-050"])]},
        )
    assert not any(p == "/requisitos/subir" for p, _ in fake.calls)


def test_download_link_and_route():
    server, settings, _ = server_with_catalog()
    call(server, "subir_requisitos", {"catalogo": "pruebas", "requisitos": [valid_req()]})
    link = structured(call(server, "obtener_enlace_descarga", {"catalogo": "pruebas"}))["download_url"]
    assert link.startswith(settings.public_base_url + "/descargas/")
    path = link[len(settings.public_base_url) :]
    with TestClient(server.streamable_http_app()) as http:
        first = http.get(path)
        assert first.status_code == 200
        doc = first.json()
        assert doc["catalogo"] == "pruebas" and doc["formato"] == "ai-sec-v1" and doc["total"] == 1
        assert doc["requisitos"][0]["requirement_id"] == "AI-SEC-BAC-001"
        assert http.get(path).status_code == 410  # un solo uso


def test_mcp_endpoint_host_protection():
    server, settings = make_server(FakeN8n())
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
    }
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    with TestClient(server.streamable_http_app(), base_url=f"https://{settings.public_host}") as http:
        ok = http.post("/mcp", json=init, headers=headers)
        assert ok.status_code == 200, ok.text
        assert ok.json()["result"]["serverInfo"]["name"] == "peter-catalog-storage"
        bad = http.post("/mcp", json=init, headers={**headers, "Host": "evil.example.com"})
        assert bad.status_code == 421


def test_finish_and_reopen_catalog():
    server, _, fake = server_with_catalog()
    out = structured(call(server, "cambiar_estado_catalogo", {"catalogo": "pruebas", "estado": "terminado"}))
    assert out["catalogo"]["estado"] == "terminado" and out["catalogo"]["solo_lectura"] is True
    # Terminado: no admite subidas y el aviso explica como reabrir.
    with pytest.raises(Exception, match="terminado"):
        call(server, "subir_requisitos", {"catalogo": "pruebas", "requisitos": [valid_req()]})
    assert "reabralo" in structured(call(server, "consultar_catalogo", {"catalogo": "pruebas"}))["aviso"]
    # Reabrir exige motivo suficiente; sin el no se llama al backend.
    calls_before = len(fake.calls)
    with pytest.raises(Exception, match="motivo"):
        call(server, "cambiar_estado_catalogo", {"catalogo": "pruebas", "estado": "abierto", "motivo": "corto"})
    assert not any(p == "/catalogos/estado" for p, _ in fake.calls[calls_before:])
    motivo = "Version 8 de la app anade telemedicina por video: requisitos de cifrado y sesiones"
    out = structured(call(server, "cambiar_estado_catalogo", {"catalogo": "pruebas", "estado": "abierto", "motivo": motivo}))
    assert out["catalogo"]["revision"] == 2 and out["catalogo"]["estado"] == "abierto"
    q = structured(call(server, "consultar_catalogo", {"catalogo": "pruebas"}))
    assert motivo in q["aviso"]
    assert structured(call(server, "subir_requisitos", {"catalogo": "pruebas", "requisitos": [valid_req()]}))["nuevos"]
    with pytest.raises(Exception, match="ya esta"):
        call(server, "cambiar_estado_catalogo", {"catalogo": "pruebas", "estado": "abierto", "motivo": motivo})


def test_legacy_catalog_cannot_be_reopened():
    fake = FakeN8n()
    server, _ = make_server(fake)
    with pytest.raises(Exception, match="legado"):
        call(server, "cambiar_estado_catalogo",
             {"catalogo": "AI-SEC-CAT", "estado": "abierto", "motivo": "x" * 30})
    assert not any(p == "/catalogos/estado" for p, _ in fake.calls)
