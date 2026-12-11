-- Peter MCP 001: SOLO para instalaciones que vienen de la version anterior (GPT con acciones),
-- con las tablas "AI-SEC-CAT", "requisitos" y "requisitos_openemrv7_0". En una instalacion nueva
-- no hace falta: ejecutar directamente 002_catalogos_dinamicos.sql.
-- Ejecutar en Supabase > SQL Editor, bloque a bloque, ANTES de 002.

-- 1. Diagnostico: RLS activado por tabla (false = cualquiera con la clave anon puede leer y escribir).
select c.relname as tabla, c.relrowsecurity as rls_activado
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
where n.nspname = 'public'
  and c.relname in ('AI-SEC-CAT', 'requisitos', 'requisitos_openemrv7_0');

-- 2. Diagnostico: columnas de cada tabla (deben coincidir con las de "AI-SEC-CAT").
select table_name, column_name, data_type
from information_schema.columns
where table_schema = 'public'
  and table_name in ('AI-SEC-CAT', 'requisitos', 'requisitos_openemrv7_0')
order by table_name, ordinal_position;

-- 3. Nueva columna para validation_criteria (el formato de 10 campos del agente la necesita).
--    Las listas se guardan como texto JSON, p. ej. ["check 1","check 2"].
alter table public."AI-SEC-CAT"             add column if not exists criterios_validacion text;
alter table public."requisitos"             add column if not exists criterios_validacion text;
alter table public."requisitos_openemrv7_0" add column if not exists criterios_validacion text;

-- 4. Activar RLS sin politicas: bloquea las claves anon/publishable; la clave secreta
--    (service_role / sb_secret_...) que usa n8n no se ve afectada.
--    ANTES de ejecutarlo, comprobar que la credencial de n8n usa la clave secreta.
alter table public."AI-SEC-CAT"             enable row level security;
alter table public."requisitos"             enable row level security;
alter table public."requisitos_openemrv7_0" enable row level security;

-- 5. Recargar la cache de esquema de la API REST.
notify pgrst, 'reload schema';
