"""Genera el workflow de n8n "Peter MCP - Supabase" con la URL del proyecto de Supabase.

Uso (desde la carpeta del repositorio):
    python scripts/generar_workflow.py                 # lee SUPABASE_URL de .env
    python scripts/generar_workflow.py --plantilla     # plantilla publicable, sin URL real

Salida:
    Workflows/Peter-MCP-Supabase.local.json  (con tu URL; ignorado por git)
    Workflows/Peter-MCP-Supabase.json        (con --plantilla; el que se publica)

El workflow expone seis webhooks internos (solo los llama el servidor MCP, con la cabecera
X-Peter-Key). Toda la entrada se valida antes de construir la URL de Supabase y ningun
nombre de tabla procede de la entrada: el catalogo es siempre un filtro.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLACEHOLDER = "https://TU-PROYECTO.supabase.co"
SUPABASE_URL_RE = re.compile(r"^https://[a-z0-9]{20}\.supabase\.co$")

HEADER_CRED = {"httpHeaderAuth": {"id": "REEMPLAZAR", "name": "Peter MCP - Header Auth"}}
SUPA_CRED = {"supabaseApi": {"id": "REEMPLAZAR", "name": "Supabase CatalogoRequisitos"}}

# --- Codigo JavaScript de los nodos ------------------------------------------------------------

COMMON_JS = """// Configuracion no secreta generada por scripts/generar_workflow.py
const SUPABASE_REST = '__SUPABASE_REST__';
const NOMBRE_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{2,62}$/;
const COLUMNAS = ['requerimiento_id','descripcion','referencia_normativa','prioridad','justificacion',
  'metodo_validacion','dependencias_exclusiones','categoria','ejemplo_practico','criterios_validacion'];
const fail = (error) => [{ json: { valid: false, error } }];
const body = $input.first().json.body || {};
"""

CATALOG_JS = """
if (typeof body.catalogo !== 'string' || !NOMBRE_RE.test(body.catalogo)) return fail('Nombre de catalogo invalido');
const catalogo = encodeURIComponent(body.catalogo);
"""

LIST_CATALOGS_JS = COMMON_JS + """
return [{ json: {
  valid: true,
  url: `${SUPABASE_REST}/catalogos_resumen?select=nombre,descripcion,formato,estado,solo_lectura,revision,motivo_estado,creado_en,total_requisitos&order=nombre.asc`,
} }];
"""

CREATE_CATALOG_JS = COMMON_JS + """
if (typeof body.nombre !== 'string' || !NOMBRE_RE.test(body.nombre)) return fail('Nombre de catalogo invalido');
const descripcion = typeof body.descripcion === 'string' ? body.descripcion.trim() : '';
if (descripcion.length < 1 || descripcion.length > 500) return fail('descripcion debe tener entre 1 y 500 caracteres');
// formato y solo_lectura no se aceptan desde fuera: se aplican los valores por defecto (ai-sec-v1, editable).
return [{ json: {
  valid: true,
  url: `${SUPABASE_REST}/catalogos`,
  payload: { nombre: body.nombre, descripcion },
} }];
"""

STATE_JS = COMMON_JS + CATALOG_JS + """
// Terminar o reabrir: lo resuelve la funcion peter_cambiar_estado de la base de datos, que valida
// el motivo, aumenta la revision y registra el evento en catalogos_eventos.
if (!['abierto', 'terminado'].includes(body.estado)) return fail('estado debe ser abierto o terminado');
const motivo = typeof body.motivo === 'string' ? body.motivo.trim() : '';
if (motivo.length > 1000) return fail('motivo no puede superar 1000 caracteres');
if (body.estado === 'abierto' && motivo.length < 20) return fail('Para reabrir hay que indicar el motivo (minimo 20 caracteres)');
return [{ json: {
  valid: true,
  url: `${SUPABASE_REST}/rpc/peter_cambiar_estado`,
  payload: { p_catalogo: body.catalogo, p_estado: body.estado, p_motivo: motivo || null },
} }];
"""

UPLOAD_JS = COMMON_JS + CATALOG_JS + """
const ID_RE = /^AI-SEC-(BAC|CRY|INJ|ISD|SMC|VOC|IAF|SDI|SLM|SSR)-\\d{3}$/;
const MAX = 50;
const filas = body.requisitos;
if (!Array.isArray(filas) || filas.length === 0 || filas.length > MAX) {
  return fail(`requisitos debe ser una lista de 1 a ${MAX} elementos`);
}
for (const [i, f] of filas.entries()) {
  if (typeof f !== 'object' || f === null || Array.isArray(f)) return fail(`Elemento ${i}: no es un objeto`);
  const extra = Object.keys(f).filter((k) => !COLUMNAS.includes(k));
  if (extra.length) return fail(`Elemento ${i}: columnas no permitidas: ${extra.join(', ')}`);
  if (!ID_RE.test(f.requerimiento_id || '')) return fail(`Elemento ${i}: requerimiento_id invalido`);
  for (const [k, v] of Object.entries(f)) {
    if (typeof v !== 'string') return fail(`Elemento ${i}: ${k} debe ser texto`);
  }
}
return [{ json: {
  valid: true,
  total: filas.length,
  payload: filas.map((f) => ({ ...f, catalogo: body.catalogo })),
  url: `${SUPABASE_REST}/requisitos_catalogo?on_conflict=catalogo,requerimiento_id`,
} }];
"""

QUERY_JS = COMMON_JS + CATALOG_JS + """
const SELECT = {
  ids: 'requerimiento_id',
  resumen: 'requerimiento_id,descripcion,categoria,referencia_normativa',
  completo: COLUMNAS.join(',') + ',version,revision_catalogo,fecha_creacion,fecha_actualizacion',
};
const CATEGORIAS = ['Broken Access Control','Cryptographic Failures','Injection','Insecure Design',
  'Security Misconfiguration','Vulnerable and Outdated Components','Identification and Authentication Failures',
  'Software and Data Integrity Failures','Security Logging and Monitoring Failures','Server-Side Request Forgery (SSRF)'];
const modo = body.modo || 'resumen';
if (!(modo in SELECT)) return fail('modo debe ser ids, resumen o completo');
const limite = Number.isInteger(body.limite) ? body.limite : 100;
const desplazamiento = Number.isInteger(body.desplazamiento) ? body.desplazamiento : 0;
if (limite < 1 || limite > 1000) return fail('limite debe estar entre 1 y 1000');
if (desplazamiento < 0 || desplazamiento > 1000000) return fail('desplazamiento fuera de rango');
let filtro = '';
if (body.categoria !== undefined && body.categoria !== null) {
  if (!CATEGORIAS.includes(body.categoria)) return fail('categoria no valida');
  filtro = `&categoria=eq.${encodeURIComponent(body.categoria)}`;
}
return [{ json: {
  valid: true,
  url: `${SUPABASE_REST}/requisitos_catalogo?catalogo=eq.${catalogo}&select=${SELECT[modo]}`
    + `&order=requerimiento_id.asc&limit=${limite}&offset=${desplazamiento}${filtro}`,
} }];
"""

HISTORY_JS = COMMON_JS + CATALOG_JS + """
const rid = body.requerimiento_id;
if (typeof rid !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(rid)) return fail('requerimiento_id invalido');
return [{ json: {
  valid: true,
  url: `${SUPABASE_REST}/requisitos_historial?catalogo=eq.${catalogo}&requerimiento_id=eq.${encodeURIComponent(rid)}`
    + '&select=version,operacion,datos,registrado_en&order=version.desc&limit=100',
} }];
"""


def pack_js(key: str, field: str) -> str:
    return (
        "// Agrupa las filas devueltas por Supabase (una por item) en una sola respuesta.\n"
        f"const filas = $input.all().map((i) => i.json).filter((r) => r && r['{field}'] !== undefined);\n"
        f"return [{{ json: {{ {key}: filas }} }}];\n"
    )


ERR_502 = (
    "={{ JSON.stringify({ error: 'Supabase rechazo la operacion: ' + "
    "(($json.error && ($json.error.message || $json.error.description)) || 'sin detalle') }) }}"
)
ERR_400 = "={{ JSON.stringify({ error: $json.error }) }}"


# --- Construccion de nodos ---------------------------------------------------------------------


def _id() -> str:
    return str(uuid.uuid4())


def webhook(name, path, pos):
    return {
        "parameters": {
            "httpMethod": "POST",
            "path": path,
            "authentication": "headerAuth",
            "responseMode": "responseNode",
            "options": {},
        },
        "id": _id(), "name": name, "type": "n8n-nodes-base.webhook", "typeVersion": 2.1,
        "position": pos, "webhookId": _id(), "credentials": HEADER_CRED,
    }


def code(name, js, pos):
    return {"parameters": {"jsCode": js}, "id": _id(), "name": name, "type": "n8n-nodes-base.code",
            "typeVersion": 2, "position": pos}


def if_valid(name, pos):
    return {
        "parameters": {
            "conditions": {
                "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
                "conditions": [{
                    "id": _id(),
                    "leftValue": "={{ $json.valid }}",
                    "rightValue": "",
                    "operator": {"type": "boolean", "operation": "true", "singleValue": True},
                }],
                "combinator": "and",
            },
            "options": {},
        },
        "id": _id(), "name": name, "type": "n8n-nodes-base.if", "typeVersion": 2.2, "position": pos,
    }


def http(name, method, pos, prefer=None):
    params = {
        "method": method,
        "url": "={{ $json.url }}",
        "authentication": "predefinedCredentialType",
        "nodeCredentialType": "supabaseApi",
        "sendHeaders": True,
        "headerParameters": {"parameters": [{"name": "Content-Type", "value": "application/json"}]},
        "options": {"timeout": 15000},
    }
    if prefer:
        params["headerParameters"]["parameters"].append({"name": "Prefer", "value": prefer})
    if method == "POST":
        params.update({"sendBody": True, "contentType": "raw", "rawContentType": "application/json",
                       "body": "={{ JSON.stringify($json.payload) }}"})
    return {
        "parameters": params, "id": _id(), "name": name, "type": "n8n-nodes-base.httpRequest",
        "typeVersion": 4.2, "position": pos, "credentials": SUPA_CRED,
        "onError": "continueErrorOutput", "alwaysOutputData": True,
    }


def respond(name, code_, pos, body_expr=None):
    params = {"options": {"responseCode": code_}}
    if body_expr is None:
        params["respondWith"] = "firstIncomingItem"
    else:
        params["respondWith"] = "json"
        params["responseBody"] = body_expr
    return {"parameters": params, "id": _id(), "name": name, "type": "n8n-nodes-base.respondToWebhook",
            "typeVersion": 1.4, "position": pos}


def note(name, text, pos):
    return {"parameters": {"content": text, "height": 100, "width": 460}, "id": _id(), "name": name,
            "type": "n8n-nodes-base.stickyNote", "typeVersion": 1, "position": pos}


def branch(nodes, connections, label, path, validate_js, method, y, pack=None, prefer=None, ok_body=None):
    """Webhook -> Validar -> IF -> Supabase -> (Empaquetar) -> Respuesta; con ramas 400 y 502."""
    n = {k: f"{k} {label}" for k in ("Webhook", "Validar", "Valido", "Supabase", "Empaquetar", "OK", "400", "502")}
    nodes += [
        note(f"Nota {label}", f"## {label}\nPOST {path} (solo desde el servidor MCP, cabecera X-Peter-Key)", [0, y - 140]),
        webhook(n["Webhook"], path, [0, y]),
        code(n["Validar"], validate_js, [220, y]),
        if_valid(n["Valido"], [440, y]),
        http(n["Supabase"], method, [660, y - 100], prefer=prefer),
        respond(n["400"], 400, [660, y + 120], ERR_400),
        respond(n["502"], 502, [900, y + 20], ERR_502),
    ]
    connections[n["Webhook"]] = {"main": [[{"node": n["Validar"], "type": "main", "index": 0}]]}
    connections[n["Validar"]] = {"main": [[{"node": n["Valido"], "type": "main", "index": 0}]]}
    connections[n["Valido"]] = {"main": [[{"node": n["Supabase"], "type": "main", "index": 0}],
                                          [{"node": n["400"], "type": "main", "index": 0}]]}
    if pack:
        nodes += [code(n["Empaquetar"], pack_js(*pack), [900, y - 160]), respond(n["OK"], 200, [1120, y - 160])]
        ok_target = n["Empaquetar"]
        connections[n["Empaquetar"]] = {"main": [[{"node": n["OK"], "type": "main", "index": 0}]]}
    else:
        nodes.append(respond(n["OK"], 200, [900, y - 160], ok_body))
        ok_target = n["OK"]
    connections[n["Supabase"]] = {"main": [[{"node": ok_target, "type": "main", "index": 0}],
                                            [{"node": n["502"], "type": "main", "index": 0}]]}


def build(supabase_url: str) -> dict:
    rest = supabase_url.rstrip("/") + "/rest/v1"
    js = {k: v.replace("__SUPABASE_REST__", rest) for k, v in {
        "list": LIST_CATALOGS_JS, "create": CREATE_CATALOG_JS, "state": STATE_JS, "upload": UPLOAD_JS,
        "query": QUERY_JS, "history": HISTORY_JS,
    }.items()}
    nodes: list[dict] = []
    connections: dict = {}
    branch(nodes, connections, "Listar Catalogos", "peter/catalogos/listar", js["list"], "GET", 0,
           pack=("catalogos", "nombre"))
    branch(nodes, connections, "Crear Catalogo", "peter/catalogos/crear", js["create"], "POST", 600,
           pack=("catalogos", "nombre"), prefer="return=representation")
    branch(nodes, connections, "Estado Catalogo", "peter/catalogos/estado", js["state"], "POST", 3000,
           pack=("catalogos", "nombre"))
    branch(nodes, connections, "Subir", "peter/requisitos/subir", js["upload"], "POST", 1200,
           prefer="resolution=merge-duplicates,return=minimal",
           ok_body="={{ JSON.stringify({ resultado: 'ok', registros_procesados: "
                   "$('Validar Subir').first().json.total }) }}")
    branch(nodes, connections, "Consultar", "peter/requisitos/consultar", js["query"], "GET", 1800,
           pack=("requisitos", "requerimiento_id"))
    branch(nodes, connections, "Historial", "peter/requisitos/historial", js["history"], "GET", 2400,
           pack=("versiones", "version"))

    names = {node["name"] for node in nodes}
    for src, conn in connections.items():
        assert src in names, src
        for out in conn["main"]:
            for c in out:
                assert c["node"] in names, c["node"]

    return {
        "name": "Peter MCP - Supabase v2 (catalogos)",
        "nodes": nodes,
        "connections": connections,
        "pinData": {},
        "active": False,
        "settings": {"executionOrder": "v1", "saveDataSuccessExecution": "none"},
        "meta": {"templateCredsSetupCompleted": False},
        "tags": [],
    }


def read_env_value(name: str) -> str | None:
    env_file = REPO / ".env"
    if not env_file.exists():
        return None
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].strip()
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--plantilla", action="store_true", help="genera la plantilla publicable sin URL real")
    parser.add_argument("--supabase-url", help="URL del proyecto (por defecto SUPABASE_URL de .env)")
    args = parser.parse_args()

    if args.plantilla:
        url, out = PLACEHOLDER, REPO / "Workflows" / "Peter-MCP-Supabase.json"
    else:
        url = (args.supabase_url or read_env_value("SUPABASE_URL") or "").rstrip("/")
        if not SUPABASE_URL_RE.fullmatch(url):
            print("SUPABASE_URL ausente o invalida. Formato: https://<ref de 20 letras>.supabase.co", file=sys.stderr)
            return 1
        out = REPO / "Workflows" / "Peter-MCP-Supabase.local.json"

    out.write_text(json.dumps(build(url), ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"Workflow generado: {out.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
