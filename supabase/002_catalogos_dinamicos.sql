-- Peter MCP 002: catalogos dinamicos, estandar AI-SEC aplicado en la base de datos, ciclo de vida
-- de los catalogos (abierto / terminado / reabierto) e historial de cambios.
-- Ejecutar en Supabase > SQL Editor de una vez. Es idempotente (se puede repetir sin efectos).
-- Sirve tanto para una instalacion nueva como para migrar la version anterior. No modifica ni
-- borra las tablas antiguas ("AI-SEC-CAT", "requisitos", ...): quedan como copia de seguridad.
--
-- Marcha atras (solo si hiciera falta):
--   drop view if exists public.catalogos_resumen;
--   drop function if exists public.peter_cambiar_estado(text, text, text);
--   drop table if exists public.catalogos_eventos, public.requisitos_historial,
--                        public.requisitos_catalogo, public.catalogos;
--   drop function if exists public.peter_requisito_antes(), public.peter_requisito_historial();

begin;

-- 1. Registro de catalogos -------------------------------------------------------------------
-- formato 'ai-sec-v1': estandar actual (10 campos, IDs AI-SEC-TAG-NNN, 10 categorias OWASP).
-- formato 'legado'   : catalogos anteriores al estandar; terminados para siempre.
-- estado  'abierto'  : admite altas y cambios.   estado 'terminado': solo lectura.
-- revision: empieza en 1 y aumenta cada vez que un catalogo terminado se reabre.
create table if not exists public.catalogos (
  nombre        text primary key,
  descripcion   text not null default '',
  formato       text not null default 'ai-sec-v1',
  solo_lectura  boolean not null default false,
  creado_en     timestamptz not null default now(),
  constraint catalogos_nombre_valido check (nombre ~ '^[A-Za-z0-9][A-Za-z0-9_-]{2,62}$'),
  constraint catalogos_formato_valido check (formato in ('ai-sec-v1', 'legado'))
);
alter table public.catalogos add column if not exists estado        text    not null default 'abierto';
alter table public.catalogos add column if not exists revision      integer not null default 1;
alter table public.catalogos add column if not exists motivo_estado text;
alter table public.catalogos drop constraint if exists catalogos_estado_valido;
alter table public.catalogos add constraint catalogos_estado_valido
  check (estado in ('abierto', 'terminado') and revision >= 1);
-- Nombres unicos sin distinguir mayusculas.
create unique index if not exists catalogos_nombre_ci on public.catalogos (lower(nombre));

-- Registro de cada cierre y reapertura, con su motivo (trazabilidad del catalogo).
create table if not exists public.catalogos_eventos (
  id            bigint generated always as identity primary key,
  catalogo      text not null references public.catalogos (nombre) on delete restrict,
  accion        text not null check (accion in ('TERMINADO', 'REABIERTO')),
  revision      integer not null,
  motivo        text,
  registrado_en timestamptz not null default now()
);
create index if not exists catalogos_eventos_cat on public.catalogos_eventos (catalogo, registrado_en);

-- 2. Requisitos de todos los catalogos ---------------------------------------------------------
create table if not exists public.requisitos_catalogo (
  catalogo                 text not null references public.catalogos (nombre) on delete restrict,
  requerimiento_id         text not null,
  descripcion              text not null,
  referencia_normativa     text,
  prioridad                text,
  justificacion            text,
  metodo_validacion        text,
  dependencias_exclusiones text,
  categoria                text,
  ejemplo_practico         text,
  criterios_validacion     text,
  version                  integer not null default 1,
  fecha_creacion           timestamptz not null default now(),
  fecha_actualizacion      timestamptz not null default now(),
  primary key (catalogo, requerimiento_id)
);
-- Revision del catalogo en la que se creo o modifico por ultima vez el requisito.
alter table public.requisitos_catalogo add column if not exists revision_catalogo integer not null default 1;

-- 3. Historial: una fila por cada version de cada requisito ------------------------------------
create table if not exists public.requisitos_historial (
  id               bigint generated always as identity primary key,
  catalogo         text not null,
  requerimiento_id text not null,
  version          integer not null,
  operacion        text not null check (operacion in ('INSERT', 'UPDATE', 'DELETE')),
  datos            jsonb not null,
  registrado_en    timestamptz not null default now()
);
create index if not exists requisitos_historial_req
  on public.requisitos_historial (catalogo, requerimiento_id, version);

-- 4. Validacion del estandar y control de versiones (antes de escribir) ------------------------
create or replace function public.peter_requisito_antes()
returns trigger
language plpgsql
set search_path = public
as $$
declare
  cat      record;
  etiqueta text;
begin
  select formato, solo_lectura, revision into cat
  from public.catalogos
  where nombre = coalesce(new.catalogo, old.catalogo);

  if not found then
    raise exception 'El catalogo % no existe', coalesce(new.catalogo, old.catalogo);
  end if;
  if cat.solo_lectura then
    if cat.formato = 'legado' then
      raise exception 'El catalogo % es legado y de solo lectura', coalesce(new.catalogo, old.catalogo);
    end if;
    raise exception 'El catalogo % esta terminado (solo lectura): reabralo indicando el motivo para modificarlo',
      coalesce(new.catalogo, old.catalogo);
  end if;

  if tg_op = 'DELETE' then
    return old;
  end if;

  if cat.formato = 'ai-sec-v1' then
    if new.requerimiento_id !~ '^AI-SEC-(BAC|CRY|INJ|ISD|SMC|VOC|IAF|SDI|SLM|SSR)-[0-9]{3}$' then
      raise exception '%: el identificador no sigue el patron AI-SEC-TAG-NNN', new.requerimiento_id;
    end if;
    etiqueta := case new.categoria
      when 'Broken Access Control' then 'BAC'
      when 'Cryptographic Failures' then 'CRY'
      when 'Injection' then 'INJ'
      when 'Insecure Design' then 'ISD'
      when 'Security Misconfiguration' then 'SMC'
      when 'Vulnerable and Outdated Components' then 'VOC'
      when 'Identification and Authentication Failures' then 'IAF'
      when 'Software and Data Integrity Failures' then 'SDI'
      when 'Security Logging and Monitoring Failures' then 'SLM'
      when 'Server-Side Request Forgery (SSRF)' then 'SSR'
    end;
    if etiqueta is null then
      raise exception '%: categoria no permitida: %', new.requerimiento_id, new.categoria;
    end if;
    if split_part(new.requerimiento_id, '-', 3) <> etiqueta then
      raise exception '%: la etiqueta no corresponde a la categoria %', new.requerimiento_id, new.categoria;
    end if;
    if new.prioridad is null or new.prioridad not in ('High', 'Medium', 'Low') then
      raise exception '%: prioridad no permitida: %', new.requerimiento_id, new.prioridad;
    end if;
    if coalesce(btrim(new.descripcion), '') = ''
       or coalesce(btrim(new.referencia_normativa), '') = ''
       or coalesce(btrim(new.metodo_validacion), '') = ''
       or coalesce(btrim(new.criterios_validacion), '') = '' then
      raise exception '%: faltan campos obligatorios del formato AI-SEC', new.requerimiento_id;
    end if;
  end if;

  if tg_op = 'UPDATE' then
    if new.catalogo <> old.catalogo or new.requerimiento_id <> old.requerimiento_id then
      raise exception 'No se puede cambiar el catalogo ni el identificador de un requisito';
    end if;
    new.fecha_creacion := old.fecha_creacion;
    if row(new.descripcion, new.referencia_normativa, new.prioridad, new.justificacion,
           new.metodo_validacion, new.dependencias_exclusiones, new.categoria,
           new.ejemplo_practico, new.criterios_validacion)
       is not distinct from
       row(old.descripcion, old.referencia_normativa, old.prioridad, old.justificacion,
           old.metodo_validacion, old.dependencias_exclusiones, old.categoria,
           old.ejemplo_practico, old.criterios_validacion) then
      -- Contenido identico: no es una version nueva.
      new.version := old.version;
      new.fecha_actualizacion := old.fecha_actualizacion;
      new.revision_catalogo := old.revision_catalogo;
    else
      new.version := old.version + 1;
      new.fecha_actualizacion := now();
      new.revision_catalogo := cat.revision;
    end if;
  else
    new.version := 1;
    new.fecha_actualizacion := new.fecha_creacion;
    new.revision_catalogo := cat.revision;
  end if;
  return new;
end;
$$;

-- 5. Registro en el historial (despues de escribir) --------------------------------------------
create or replace function public.peter_requisito_historial()
returns trigger
language plpgsql
set search_path = public
as $$
begin
  if tg_op = 'DELETE' then
    insert into public.requisitos_historial (catalogo, requerimiento_id, version, operacion, datos)
    values (old.catalogo, old.requerimiento_id, old.version, 'DELETE', to_jsonb(old));
    return old;
  end if;
  if tg_op = 'UPDATE' and new.version = old.version then
    return new;
  end if;
  insert into public.requisitos_historial (catalogo, requerimiento_id, version, operacion, datos)
  values (new.catalogo, new.requerimiento_id, new.version, tg_op, to_jsonb(new));
  return new;
end;
$$;

drop trigger if exists requisitos_catalogo_antes on public.requisitos_catalogo;
create trigger requisitos_catalogo_antes
  before insert or update or delete on public.requisitos_catalogo
  for each row execute function public.peter_requisito_antes();

drop trigger if exists requisitos_catalogo_historial on public.requisitos_catalogo;
create trigger requisitos_catalogo_historial
  after insert or update or delete on public.requisitos_catalogo
  for each row execute function public.peter_requisito_historial();

-- 6. Vista de resumen para listar catalogos con su numero de requisitos ------------------------
drop view if exists public.catalogos_resumen;
create view public.catalogos_resumen
with (security_invoker = true) as
select c.nombre, c.descripcion, c.formato, c.estado, c.solo_lectura, c.revision,
       c.motivo_estado, c.creado_en,
       count(r.requerimiento_id)::int as total_requisitos
from public.catalogos c
left join public.requisitos_catalogo r on r.catalogo = c.nombre
group by c.nombre;

-- 7. Terminar o reabrir un catalogo (unica via prevista para cambiar el estado) -----------------
-- Terminar: el catalogo pasa a solo lectura. El motivo es opcional.
-- Reabrir : exige un motivo de al menos 20 caracteres (que requisitos nuevos se necesitan y por
--           que, p. ej. una version nueva de la aplicacion) y aumenta la revision del catalogo.
-- Los catalogos 'legado' no se pueden reabrir.
create or replace function public.peter_cambiar_estado(p_catalogo text, p_estado text, p_motivo text default null)
returns jsonb
language plpgsql
set search_path = public
as $$
declare
  c      public.catalogos%rowtype;
  motivo text := nullif(btrim(coalesce(p_motivo, '')), '');
begin
  select * into c from public.catalogos where lower(nombre) = lower(p_catalogo) for update;
  if not found then
    raise exception 'El catalogo % no existe', p_catalogo;
  end if;
  if c.formato = 'legado' then
    raise exception 'El catalogo % es legado: es de solo lectura de forma permanente', c.nombre;
  end if;
  if p_estado is null or p_estado not in ('abierto', 'terminado') then
    raise exception 'Estado no valido: % (use abierto o terminado)', p_estado;
  end if;
  if p_estado = c.estado then
    raise exception 'El catalogo % ya esta %', c.nombre, c.estado;
  end if;
  if motivo is not null and length(motivo) > 1000 then
    raise exception 'El motivo no puede superar 1000 caracteres';
  end if;
  if p_estado = 'abierto' and coalesce(length(motivo), 0) < 20 then
    raise exception 'Para reabrir el catalogo % indique el motivo y el tipo de requisitos a generar (minimo 20 caracteres)', c.nombre;
  end if;

  update public.catalogos
     set estado        = p_estado,
         solo_lectura  = (p_estado = 'terminado'),
         revision      = revision + case when p_estado = 'abierto' then 1 else 0 end,
         motivo_estado = motivo
   where nombre = c.nombre
  returning * into c;

  insert into public.catalogos_eventos (catalogo, accion, revision, motivo)
  values (c.nombre, case when p_estado = 'abierto' then 'REABIERTO' else 'TERMINADO' end, c.revision, motivo);

  return (select to_jsonb(v) from public.catalogos_resumen v where v.nombre = c.nombre);
end;
$$;

-- La funcion solo la puede ejecutar la clave secreta (service_role), no la clave publica.
revoke execute on function public.peter_cambiar_estado(text, text, text) from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    execute 'revoke execute on function public.peter_cambiar_estado(text, text, text) from anon, authenticated';
    execute 'grant execute on function public.peter_cambiar_estado(text, text, text) to service_role';
  end if;
end;
$$;

-- 8. RLS sin politicas: solo la clave secreta (la de n8n) puede leer y escribir ----------------
alter table public.catalogos            enable row level security;
alter table public.catalogos_eventos    enable row level security;
alter table public.requisitos_catalogo  enable row level security;
alter table public.requisitos_historial enable row level security;

-- 9. Migracion de los catalogos antiguos como 'legado' (solo si existen) -----------------------
-- Solo afecta a instalaciones que vienen de la version anterior (GPT con acciones), con las tablas
-- "AI-SEC-CAT" y "requisitos". En una instalacion nueva no hace nada.
-- Se registran abiertos para poder copiar las filas (el formato 'legado' no se valida) y se
-- terminan al final. Si ya estaban terminados (segunda ejecucion), no se copia nada.
-- Las restricciones de coherencia se retiran durante la migracion y se reponen al final.
alter table public.catalogos drop constraint if exists catalogos_legado_solo_lectura;
alter table public.catalogos drop constraint if exists catalogos_estado_coherente;

do $$
declare
  antigua record;
begin
  for antigua in
    select * from (values
      ('AI-SEC-CAT', 'Catalogo base del articulo, anterior al estandar AI-SEC v1. Congelado.'),
      ('requisitos', 'Catalogo SIREN previo, anterior al estandar AI-SEC v1. Congelado.')
    ) as v(tabla, descripcion)
  loop
    if to_regclass(format('public.%I', antigua.tabla)) is null then
      continue;
    end if;
    insert into public.catalogos (nombre, descripcion, formato, estado, solo_lectura)
    values (antigua.tabla, antigua.descripcion, 'legado', 'abierto', false)
    on conflict (nombre) do nothing;

    execute format($sql$
      insert into public.requisitos_catalogo
        (catalogo, requerimiento_id, descripcion, referencia_normativa, prioridad, justificacion,
         metodo_validacion, dependencias_exclusiones, categoria, ejemplo_practico, criterios_validacion,
         fecha_creacion)
      select %1$L, requerimiento_id, coalesce(descripcion, ''), referencia_normativa, prioridad,
             justificacion, metodo_validacion, dependencias_exclusiones, categoria, ejemplo_practico,
             criterios_validacion, coalesce(fecha_creacion, now())
      from public.%2$I
      where exists (select 1 from public.catalogos where nombre = %1$L and not solo_lectura)
      on conflict (catalogo, requerimiento_id) do nothing
    $sql$, antigua.tabla, antigua.tabla);
  end loop;
end;
$$;

update public.catalogos set estado = 'terminado', solo_lectura = true where formato = 'legado';

-- solo_lectura equivale siempre a estado 'terminado', y un catalogo 'legado' siempre esta terminado.
alter table public.catalogos add constraint catalogos_estado_coherente
  check (solo_lectura = (estado = 'terminado'));
alter table public.catalogos add constraint catalogos_legado_solo_lectura
  check (formato <> 'legado' or estado = 'terminado');

notify pgrst, 'reload schema';

commit;

-- 10. Comprobacion: catalogos registrados y numero de requisitos de cada uno. -------------------
-- Si venias de la version anterior, los totales deben coincidir con las tablas antiguas.
select nombre, formato, estado, solo_lectura, revision, total_requisitos
from public.catalogos_resumen
order by nombre;
