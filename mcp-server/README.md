# Peter Catalog Storage (servidor MCP)

Guia completa del proyecto: [README principal](../README.md).

Servidor MCP del complemento de ChatGPT "Peter | Requirements Catalog Generator".
Sustituye a las acciones OpenAPI del GPT original.

```
ChatGPT --HTTPS--> ngrok (dominio fijo) --> peter-mcp :8000 --red Docker--> n8n :5678 --> Supabase
```

- Solo el servidor MCP es publico. n8n y su editor quedan en `127.0.0.1`.
- Los secretos (clave de Supabase, secreto MCP->n8n) nunca llegan a ChatGPT.
- Los catalogos son filas de una tabla `catalogos`, no tablas: el nombre del catalogo es un
  filtro validado (`^[A-Za-z0-9][A-Za-z0-9_-]{2,62}$`) y nunca se usa como nombre de tabla.
- Todos los catalogos nuevos siguen el formato estandar `ai-sec-v1`; la base de datos lo
  impone mediante un trigger, aunque se escriba sin pasar por el servidor MCP.
- Los catalogos anteriores al estandar se migran como `legado` y quedan de solo lectura
  para siempre.
- Un catalogo nuevo esta `abierto`; al terminarlo pasa a `terminado` (solo lectura). Se puede
  reabrir indicando el motivo (p. ej. una version nueva de la aplicacion): la revision del
  catalogo aumenta, cada requisito guarda en `revision_catalogo` en que revision se creo o
  cambio, y cada cierre o reapertura queda en `catalogos_eventos` con su motivo.
- Cada alta o cambio de un requisito queda registrado en `requisitos_historial`.
- La descarga usa enlaces firmados (HMAC), de un solo uso y con caducidad.

## Herramientas

| Herramienta | readOnlyHint | Uso |
|---|---|---|
| `listar_catalogos` | true | Catalogos, formato, solo lectura y numero de requisitos |
| `crear_catalogo` | false | Crea un catalogo vacio en formato `ai-sec-v1` |
| `cambiar_estado_catalogo` | false | Termina un catalogo o lo reabre con motivo |
| `consultar_catalogo` | true | Requisitos existentes y `siguiente_id_por_etiqueta` |
| `historial_requisito` | true | Versiones anteriores de un requisito |
| `obtener_enlace_descarga` | true | Enlace JSON de un solo uso |
| `subir_requisitos` | false (destructiveHint: upsert) | Inserta o actualiza hasta 50 requisitos |

`subir_requisitos` valida el formato de 10 campos de la skill (patron de ID, etiqueta
coherente con la categoria, valores permitidos, sin claves extra) y que las dependencias
existan en el catalogo o antes en el lote. Si algo falla no se sube nada. Un requisito
reenviado sin cambios no incrementa su version.

Correspondencia de campos con Supabase: `requirement_id`->`requerimiento_id`,
`description`->`descripcion`, `normative_references`->`referencia_normativa`,
`priority`->`prioridad`, `rationale`->`justificacion`,
`verification_methods`->`metodo_validacion`,
`dependencies_exclusions`->`dependencias_exclusiones`, `category`->`categoria`,
`practical_example`->`ejemplo_practico`, `validation_criteria`->`criterios_validacion`.
Las listas se guardan como texto JSON.

## Tests

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
```

## Puesta en marcha (Windows)

1. Instalar Docker Desktop (backend WSL 2) y reiniciar.
2. Supabase (SQL Editor): ejecutar `../supabase/002_catalogos_dinamicos.sql` (si vienes de la
   version anterior, antes `../supabase/001_peter_mcp.sql`). Se puede repetir sin efectos.
3. Copiar `../.env.example` a `../.env` y rellenar los valores.
4. Generar el workflow de n8n con la URL de tu proyecto de Supabase:
   `python scripts/generar_workflow.py` (crea `Workflows/Peter-MCP-Supabase.local.json`,
   ignorado por git).
5. `docker compose up -d --build` desde la carpeta del repositorio.
6. Abrir http://localhost:5678 y crear la cuenta de propietario de n8n.
7. Crear credenciales en n8n:
   - Header Auth: Name `X-Peter-Key`, Value = `N8N_WEBHOOK_SECRET`.
   - Supabase API: Host `https://<proyecto>.supabase.co`, clave secreta
     (`sb_secret_...` o `service_role` legacy).
8. Importar `Workflows/Peter-MCP-Supabase.local.json`, asignar la credencial Header Auth en
   los 6 webhooks y la de Supabase en los 6 nodos HTTP, guardar y publicar (activar).
9. Comprobar: `https://<NGROK_DOMAIN>/healthz` debe devolver `{"status":"ok"}`.
10. ChatGPT > Complementos > + > Add custom MCP server: URL
    `https://<NGROK_DOMAIN><MCP_PATH>`, autenticacion "No authentication".
11. Pegar `../chatgpt-plugin/SKILL.md` como instrucciones del complemento.
