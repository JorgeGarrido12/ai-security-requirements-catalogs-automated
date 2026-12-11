# AI-SEC-CAT: generacion y gestion de catalogos de requisitos de seguridad con IA generativa

Implementacion de referencia del sistema descrito en el articulo sobre generacion automatizada de
catalogos de requisitos de seguridad reutilizables (metodologia SIREN, ISO/IEC/IEEE 29148) para
aplicaciones en dominios criticos, como el sanitario.

El sistema combina:

- **Peter**, un complemento de ChatGPT que genera requisitos de seguridad a partir de normativas
  (ISO/IEC 27002, ISO/IEC 25010, GDPR, HIPAA, NIST, OWASP Top 10) en un formato JSON fijo.
- Un **servidor MCP** que da a Peter herramientas para crear catalogos, consultarlos, subir
  requisitos, ver su historial y descargarlos.
- **n8n**, que ejecuta las operaciones sobre la base de datos.
- **Supabase** (PostgreSQL), que almacena los catalogos y aplica el formato estandar.

## Indice

1. [Arquitectura](#1-arquitectura)
2. [Catalogos: formato, estados e historial](#2-catalogos-formato-estados-e-historial)
3. [Herramientas del complemento](#3-herramientas-del-complemento)
4. [Formato de un requisito](#4-formato-de-un-requisito)
5. [Estructura del repositorio](#5-estructura-del-repositorio)
6. [Requisitos previos](#6-requisitos-previos)
7. [Instalacion paso a paso](#7-instalacion-paso-a-paso)
8. [Uso](#8-uso)
9. [Seguridad](#9-seguridad)
10. [Operacion y mantenimiento](#10-operacion-y-mantenimiento)
11. [Solucion de problemas](#11-solucion-de-problemas)
12. [Migracion desde la version anterior](#12-migracion-desde-la-version-anterior)
13. [Licencia](#13-licencia)

---

## 1. Arquitectura

```
                       Internet                      |              Equipo local (Docker)
                                                     |
 +-----------+   MCP (HTTPS)   +----------------+    |    +----------------+  HTTP interno  +-------+
 |  ChatGPT  | --------------> | ngrok          | --------> | Servidor MCP   | -------------> |  n8n  |
 | (Peter)   | <-------------- | dominio fijo   | <-------- | (sin claves de | <------------- |       |
 +-----------+                 +----------------+    |    |  Supabase)     |  X-Peter-Key   +---+---+
                                                     |    +----------------+                    |
                                                     |                       HTTPS + clave      |
                                                     |                       secreta            v
                                                     |                                   +------------+
                                                     |                                   |  Supabase  |
                                                     |                                   +------------+
```

| Componente | Funcion | Que secretos conoce |
|---|---|---|
| **Complemento de ChatGPT** (`chatgpt-plugin/SKILL.md`) | Instrucciones de Peter: como generar requisitos y cuando llamar a cada herramienta. | Ninguno. |
| **ngrok** | Publica el servidor MCP en una URL HTTPS fija y gratuita. Solo expone el servidor MCP. | Su token de cuenta. |
| **Servidor MCP** (`mcp-server/`) | Define las herramientas, valida cada requisito (formato, IDs, categorias, dependencias), limita la frecuencia de llamadas y genera enlaces de descarga firmados. | El secreto compartido con n8n y la clave de firma de descargas. |
| **n8n** (`Workflows/`) | Recibe peticiones solo del servidor MCP, vuelve a validar la entrada y ejecuta la lectura o escritura en Supabase. Su editor solo es accesible desde `localhost`. | La clave secreta de Supabase (guardada cifrada en una credencial). |
| **Supabase** (`supabase/`) | Guarda catalogos, requisitos, historial y eventos. Impone el formato estandar mediante triggers. | - |

La separacion tiene un objetivo: **ninguna clave llega nunca a ChatGPT**. ChatGPT solo conoce la URL
del servidor MCP; el servidor MCP no tiene la clave de la base de datos; y n8n solo acepta peticiones
que traen el secreto compartido.

### Flujo de una subida

1. El usuario pide a Peter "sube estos requisitos al catalogo `openemr-v7`".
2. Peter llama a `subir_requisitos`. ChatGPT pide confirmacion al usuario (es una escritura).
3. El servidor MCP valida el lote completo; si un solo requisito es invalido, no se sube nada.
4. n8n hace un *upsert* en `requisitos_catalogo`.
5. Supabase vuelve a validar el formato, asigna la version y registra el cambio en el historial.

### Flujo de una descarga

1. El usuario pide "descarga el catalogo `openemr-v7`".
2. Peter llama a `obtener_enlace_descarga`, que devuelve un enlace del tipo
   `https://<dominio>/descargas/<token>`, valido una sola vez y durante 10 minutos (configurable).
3. Al abrir el enlace, el servidor MCP comprueba la firma, lee el catalogo completo a traves de la
   ruta de consulta de n8n (por paginas de 1000 requisitos) y devuelve un archivo
   `openemr-v7.json`.

No existe un workflow de descarga separado: la descarga usa la misma ruta de n8n que la consulta,
en modo `completo`.

## 2. Catalogos: formato, estados e historial

Un catalogo es un conjunto de requisitos con nombre (por ejemplo, uno por aplicacion o por tema).
Todos los catalogos se guardan en las mismas tablas; el nombre del catalogo es un filtro, nunca un
nombre de tabla.

| Tabla | Contenido |
|---|---|
| `catalogos` | Nombre, descripcion, formato, estado, revision y motivo del ultimo cambio de estado. |
| `requisitos_catalogo` | Los requisitos de todos los catalogos. Clave: `(catalogo, requerimiento_id)`. |
| `requisitos_historial` | Una fila por cada version de cada requisito (alta, cambio o borrado). |
| `catalogos_eventos` | Cada cierre y reapertura de un catalogo, con su motivo. |
| `catalogos_resumen` (vista) | Catalogos con su numero de requisitos. |

### Formato

- **`ai-sec-v1`**: el formato estandar. Todos los catalogos nuevos lo usan. La base de datos rechaza
  cualquier requisito que no lo cumpla, aunque se escriba sin pasar por el complemento.
- **`legado`**: catalogos anteriores al estandar, migrados desde la version anterior. Son de solo
  lectura de forma permanente.

### Estados y revisiones

```
 crear_catalogo          cambiar_estado_catalogo            cambiar_estado_catalogo
 ------------> ABIERTO  ------------------------> TERMINADO ------------------------> ABIERTO
               revision 1      (estado terminado)  solo lectura  (estado abierto +    revision 2
                                                                  motivo obligatorio)
```

- Un catalogo **abierto** admite altas y cambios.
- Al **terminarlo** pasa a solo lectura.
- Para **reabrirlo** hay que indicar el motivo y el tipo de requisitos a anadir (por ejemplo, "la
  version 8 de la aplicacion anade telemedicina por video"). La revision del catalogo aumenta y Peter
  limita la generacion a ese alcance.
- Cada requisito guarda en `revision_catalogo` en que revision se creo o modifico por ultima vez, de
  modo que se puede saber que requisitos se anadieron en cada revision.
- Reenviar un requisito sin cambios no crea una version nueva.

## 3. Herramientas del complemento

| Herramienta | Tipo | Funcion |
|---|---|---|
| `listar_catalogos` | Lectura | Lista los catalogos, su formato, estado y numero de requisitos. |
| `crear_catalogo` | Escritura | Crea un catalogo vacio en formato `ai-sec-v1`. |
| `cambiar_estado_catalogo` | Escritura | Termina un catalogo o lo reabre con motivo. |
| `consultar_catalogo` | Lectura | Devuelve requisitos (paginados) y el siguiente ID libre de cada categoria. |
| `historial_requisito` | Lectura | Devuelve las versiones anteriores de un requisito. |
| `obtener_enlace_descarga` | Lectura | Devuelve un enlace de descarga JSON de un solo uso. |
| `subir_requisitos` | Escritura | Inserta o actualiza hasta 50 requisitos por llamada. |

Las herramientas de lectura estan marcadas con `readOnlyHint`, por lo que ChatGPT no pide
confirmacion para usarlas. Las de escritura si la piden.

## 4. Formato de un requisito

Cada requisito es un objeto JSON con exactamente estas 10 claves:

```json
{
  "requirement_id": "AI-SEC-BAC-001",
  "description": "The system shall enforce role-based access control on every API endpoint.",
  "normative_references": ["Source: ISO/IEC 27002:2022 | Identifier: 8.3 | Excerpt: \"...\""],
  "priority": "High",
  "rationale": "Prevents unauthorized access to protected health information.",
  "verification_methods": ["DAST", "code review"],
  "dependencies_exclusions": "None",
  "category": "Broken Access Control",
  "practical_example": "A nurse cannot read the records of patients from another ward.",
  "validation_criteria": ["A request with an unauthorized role receives HTTP 403"]
}
```

- `requirement_id`: `AI-SEC-<ETIQUETA>-<NNN>`. La etiqueta debe corresponder a la categoria.
- `category`: una de las 10 categorias de OWASP Top 10 (2021):

| Etiqueta | Categoria |
|---|---|
| BAC | Broken Access Control |
| CRY | Cryptographic Failures |
| INJ | Injection |
| ISD | Insecure Design |
| SMC | Security Misconfiguration |
| VOC | Vulnerable and Outdated Components |
| IAF | Identification and Authentication Failures |
| SDI | Software and Data Integrity Failures |
| SLM | Security Logging and Monitoring Failures |
| SSR | Server-Side Request Forgery (SSRF) |

- `priority`: `High`, `Medium` o `Low`.
- `dependencies_exclusions`: `"None"` o una lista de IDs que deben existir en el catalogo o aparecer
  antes en el mismo lote.

En la base de datos las columnas tienen nombres en espanol (`requerimiento_id`, `descripcion`,
`referencia_normativa`, ...) y las listas se guardan como texto JSON. El archivo descargado usa las
claves en ingles mostradas arriba.

## 5. Estructura del repositorio

```
.
|-- README.md                     Este documento
|-- LICENSE                       Licencia MIT
|-- docker-compose.yml            n8n + servidor MCP + ngrok
|-- .env.example                  Plantilla de configuracion (copiar a .env)
|-- chatgpt-plugin/
|   `-- SKILL.md                  Instrucciones del complemento Peter
|-- mcp-server/                   Servidor MCP (Python, SDK oficial de MCP)
|   |-- peter_mcp/                Codigo: herramientas, validacion, cliente n8n, tokens
|   |-- tests/                    Pruebas automaticas (pytest)
|   |-- Dockerfile
|   `-- README.md                 Detalle del componente
|-- scripts/
|   `-- generar_workflow.py       Genera el workflow de n8n con la URL de tu Supabase
|-- supabase/
|   |-- 002_catalogos_dinamicos.sql   Esquema completo (instalacion nueva o migracion)
|   `-- 001_peter_mcp.sql             Solo para migrar desde la version anterior
`-- Workflows/
    `-- Peter-MCP-Supabase.json   Plantilla del workflow de n8n (sin datos de ningun proyecto)
```

## 6. Requisitos previos

| Servicio | Para que | Coste |
|---|---|---|
| [Docker Desktop](https://www.docker.com/products/docker-desktop/) (Windows, macOS o Linux) | Ejecutar n8n, el servidor MCP y ngrok | Gratuito para uso personal y educativo |
| Cuenta de [Supabase](https://supabase.com/) | Base de datos | Plan gratuito suficiente |
| Cuenta de [ngrok](https://ngrok.com/) | URL HTTPS fija | Plan gratuito (incluye un dominio estatico) |
| ChatGPT con complementos y servidores MCP personalizados | Usar Peter | Segun el plan; en espacios de trabajo de empresa, un administrador puede tener que permitirlos |
| Python 3.10 o superior | Ejecutar `scripts/generar_workflow.py` | Gratuito |

El equipo donde se ejecuta Docker debe estar encendido para que el complemento funcione.

## 7. Instalacion paso a paso

### 7.1 Clonar el repositorio y preparar `.env`

```
git clone https://github.com/JorgeGarrido12/ai-security-requirements-catalogs-automated.git
cd ai-security-requirements-catalogs-automated
cp .env.example .env
```

`.env` contiene secretos y esta excluido de git. Genera cada secreto con:

```
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

| Variable | Valor |
|---|---|
| `N8N_VERSION` | Version estable de n8n (ver notas de version de n8n). |
| `GENERIC_TIMEZONE` | Zona horaria, p. ej. `Europe/Madrid`. |
| `N8N_ENCRYPTION_KEY` | Secreto generado. Cifra las credenciales de n8n; **no cambiarlo despues**. |
| `SUPABASE_URL` | `https://<ref>.supabase.co` (paso 7.2). No es secreta. |
| `NGROK_DOMAIN` | Tu dominio estatico de ngrok, sin `https://` (paso 7.3). |
| `MCP_PATH` | Ruta del endpoint MCP. Usa una ruta no adivinable: `/mcp-<secreto generado>`. |
| `N8N_WEBHOOK_SECRET` | Secreto generado, compartido entre el servidor MCP y n8n. |
| `DOWNLOAD_SIGNING_KEY` | Secreto generado, firma los enlaces de descarga. |
| `DOWNLOAD_TTL_SECONDS` | Validez de un enlace de descarga (por defecto 600). |
| `RATE_LIMIT_PER_MINUTE` | Llamadas maximas por minuto (por defecto 60). |
| `LOG_LEVEL` | `INFO` |
| `NGROK_AUTHTOKEN` | Token de tu cuenta de ngrok (paso 7.3). |

### 7.2 Supabase

1. Crea un proyecto en Supabase.
2. Abre **SQL Editor**, pega el contenido de `supabase/002_catalogos_dinamicos.sql` y ejecutalo.
   Crea las tablas, triggers, la vista y la funcion de cambio de estado, y activa RLS. Se puede
   ejecutar varias veces sin efectos.
3. En **Project Settings > Data API** copia la URL del proyecto (`https://<ref>.supabase.co`) en
   `SUPABASE_URL` de tu `.env`.
4. En **Project Settings > API Keys** localiza la **clave secreta** (`sb_secret_...`). La usaras
   solo en la credencial de n8n (paso 7.6). No la pongas en `.env` ni en ningun archivo.

RLS esta activado sin politicas: la clave publica de Supabase no puede leer ni escribir nada; solo
la clave secreta, que unicamente conoce n8n.

### 7.3 ngrok

1. Crea una cuenta en ngrok.
2. En el panel, **Getting Started > Your Authtoken**: copia el token en `NGROK_AUTHTOKEN`.
3. En **Domains**, reclama tu dominio estatico gratuito (p. ej. `nombre-aleatorio.ngrok-free.dev`)
   y copialo en `NGROK_DOMAIN`.

### 7.4 Generar el workflow de n8n

```
python scripts/generar_workflow.py
```

El script lee `SUPABASE_URL` de `.env` y crea `Workflows/Peter-MCP-Supabase.local.json` con tu URL
ya escrita en los nodos. Ese archivo esta excluido de git. La plantilla publicada
(`Workflows/Peter-MCP-Supabase.json`) lleva `https://TU-PROYECTO.supabase.co` y no se importa
directamente.

### 7.5 Arrancar los contenedores

```
docker compose up -d --build
docker compose ps
```

Deben aparecer `n8n`, `peter-mcp` (estado `healthy`) y `peter-ngrok`. n8n queda en
`http://localhost:5678` y no es accesible desde Internet.

### 7.6 n8n

1. Abre `http://localhost:5678` y crea la cuenta de propietario.
2. **Credenciales** (menu Overview > Credentials > Create):
   - **Header Auth**: campo *Name* = `X-Peter-Key`, campo *Value* = el valor de
     `N8N_WEBHOOK_SECRET`.
   - **Supabase API**: *Host* = tu `SUPABASE_URL`, *Service Role Secret* = la clave secreta
     `sb_secret_...`.
   El nombre que des a cada credencial es indiferente.
3. **Importar el workflow**: Workflows > Import from file > `Workflows/Peter-MCP-Supabase.local.json`.
   Contiene 6 ramas: Listar Catalogos, Crear Catalogo, Estado Catalogo, Consultar, Subir e
   Historial.
4. Asigna la credencial **Header Auth** en los 6 nodos *Webhook* y la credencial **Supabase API** en
   los 6 nodos *Supabase* (HTTP Request).
5. Guarda y **publica** (activa) el workflow. Sin publicar, las rutas responden 404.

### 7.7 Comprobacion

Abre `https://<NGROK_DOMAIN>/healthz`. ngrok gratuito muestra primero una pagina de aviso
("You are about to visit..."): pulsa *Visit Site*. Debe responder `{"status":"ok"}`.

### 7.8 Complemento de ChatGPT

1. En ChatGPT, crea un complemento (o edita el tuyo) y pega el contenido de
   `chatgpt-plugin/SKILL.md` como instrucciones (skill).
2. Anade el servidor MCP: **Complementos > + > Add custom MCP server**.
   - URL: `https://<NGROK_DOMAIN><MCP_PATH>`
   - Autenticacion: *No authentication*
3. Comprueba que aparecen las 7 herramientas de la seccion 3.

## 8. Uso

Ejemplos de peticiones a Peter:

| Peticion | Herramientas que usa |
|---|---|
| "Que catalogos hay?" | `listar_catalogos` |
| "Crea un catalogo para OpenEMR 7" | `crear_catalogo` (propone nombre y descripcion y pide confirmacion) |
| "/new_batch_10 para openemr-v7" | `consultar_catalogo` (para no duplicar y numerar) y despues genera |
| "Sube estos requisitos a openemr-v7" | `subir_requisitos` |
| "Como ha cambiado AI-SEC-BAC-003?" | `historial_requisito` |
| "El catalogo openemr-v7 esta terminado" | `cambiar_estado_catalogo` (terminado) |
| "Hay que anadir requisitos por la version 8, que incluye telemedicina" | `cambiar_estado_catalogo` (abierto, con ese motivo) |
| "Descarga el catalogo openemr-v7" | `obtener_enlace_descarga` |

Los enlaces de descarga se abren en el navegador y descargan un JSON con el catalogo y sus metadatos
(formato, estado, revision, fecha de exportacion y requisitos). Cada enlace solo funciona una vez.

## 9. Seguridad

**Que nunca se sube al repositorio** (excluido por `.gitignore`): `.env`,
`Workflows/*.local.json` y cualquier archivo con credenciales. Las claves de Supabase solo existen
dentro de la credencial cifrada de n8n.

**Medidas aplicadas**

- La clave de la base de datos no sale de n8n; ChatGPT y el servidor MCP no la conocen.
- n8n no esta expuesto a Internet; solo acepta peticiones del servidor MCP con `X-Peter-Key`.
- El servidor MCP rechaza peticiones con un dominio (`Host`) distinto del configurado.
- Toda la entrada se valida dos veces (servidor MCP y n8n) y el formato se impone una tercera vez en
  la base de datos.
- El nombre de catalogo se valida con una expresion regular y nunca se usa como nombre de tabla.
- Los enlaces de descarga estan firmados con HMAC, caducan y son de un solo uso.
- Limite global de llamadas por minuto.
- RLS activado: la clave publica de Supabase no tiene acceso.

**Limitaciones conocidas**

- El servidor MCP no tiene autenticacion de usuarios: cualquiera que conozca la URL completa
  (incluida `MCP_PATH`) puede usar las herramientas. Por eso `MCP_PATH` debe ser secreta y no
  compartirse. Para un uso multiusuario, se recomienda anadir OAuth 2.1, que es el otro modo de
  autenticacion que admiten los servidores MCP en ChatGPT.
- Los tokens de descarga ya usados se recuerdan en memoria: si se reinicia el servidor MCP, un enlace
  aun no caducado podria volver a usarse hasta su caducidad (10 minutos por defecto).
- Es una instalacion de un solo inquilino: todos los usuarios del complemento comparten los mismos
  catalogos.

## 10. Operacion y mantenimiento

| Tarea | Comando |
|---|---|
| Arrancar | `docker compose up -d` |
| Parar | `docker compose down` |
| Ver registros | `docker compose logs -f mcp` (o `n8n`, `ngrok`) |
| Actualizar tras cambiar codigo | `docker compose up -d --build` |
| Pruebas del servidor MCP | ver `mcp-server/README.md` |

- Los datos de n8n (credenciales y workflows) estan en el volumen Docker `n8n_data`.
- Haz copias de seguridad de Supabase periodicamente (`pg_dump` o las copias del propio Supabase).
- Para cambiar de proyecto de Supabase: actualiza `SUPABASE_URL`, vuelve a generar el workflow
  (paso 7.4) y reimportalo.

## 11. Solucion de problemas

| Sintoma | Causa probable | Solucion |
|---|---|---|
| La herramienta responde "Error del almacenamiento: ... 404 ... not registered" | El workflow no esta publicado o esta en modo prueba | Publica (activa) el workflow en n8n. |
| "... 403 ..." | La credencial Header Auth no se llama `X-Peter-Key` o el valor no coincide con `N8N_WEBHOOK_SECRET` | Corrige la credencial. |
| "... ENOTFOUND ..." en las ejecuciones de n8n | `SUPABASE_URL` mal escrita | Corrigela, regenera e importa el workflow. |
| n8n no deja activar el workflow por rutas duplicadas | Hay otro workflow activo con las mismas rutas | Desactiva el otro workflow. |
| "421 Misdirected Request" | `NGROK_DOMAIN` no coincide con el dominio usado | Revisa `.env` y reinicia con `docker compose up -d`. |
| ChatGPT no ve las herramientas nuevas | Lista de herramientas en cache | Elimina y vuelve a anadir el servidor MCP en el complemento. |
| El catalogo no admite subidas | Esta `terminado` o es `legado` | Reabrelo con motivo, o crea un catalogo nuevo si es legado. |

## 12. Migracion desde la version anterior

La version anterior usaba un GPT personalizado con acciones OpenAPI y una tabla de Supabase por
catalogo. Para migrar:

1. Ejecuta `supabase/001_peter_mcp.sql` (anade la columna `criterios_validacion` y activa RLS en las
   tablas antiguas).
2. Ejecuta `supabase/002_catalogos_dinamicos.sql`. Copia los catalogos `AI-SEC-CAT` y `requisitos`
   como `legado` (solo lectura) y muestra al final el numero de requisitos de cada uno, que debe
   coincidir con las tablas antiguas. Las tablas antiguas no se modifican.
3. Desactiva el workflow antiguo de n8n antes de publicar el nuevo, ya que comparten rutas.

## 13. Licencia

Distribuido bajo la licencia MIT. Consulta el archivo [LICENSE](LICENSE).
