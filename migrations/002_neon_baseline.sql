-- Pomodoro Matías Henquín — Neon PostgreSQL baseline schema.
--
-- This is the canonical schema for Neon. Do NOT run 001_pomodoro_sessions.sql
-- on Neon: 001 is the legacy Supabase definition and depends on auth.users,
-- auth.uid() and RLS policies that do not exist outside Supabase.
--
-- The script is safe to run on an empty database and safe to run again:
--   * on a fresh database it creates the table, constraints and indexes;
--   * on an existing database it validates the shape of the table and raises
--     an exception instead of silently accepting an incompatible structure.
--
-- It is intentionally vendor-neutral: no extensions, no Supabase roles, no
-- RLS. Only the backend connects to Neon and every query filters by user_id.

begin;

do $$
declare
    missing_columns text;
    missing_expression text;
    generation_expression text;
begin
    if to_regclass('public.pomodoro_sessions') is null then
        create table public.pomodoro_sessions (
            id_estudio text primary key
                check (length(btrim(id_estudio)) between 1 and 80),
            user_id uuid not null,
            fecha date not null,
            materia text not null
                check (length(btrim(materia)) between 1 and 120),
            cantidad integer not null
                check (cantidad > 0 and cantidad <= 100),
            tiempo integer not null
                check (tiempo > 0 and tiempo <= 600),
            total_minutos integer generated always as (cantidad * tiempo) stored,
            created_at timestamptz not null default now(),
            updated_at timestamptz not null default now(),
            constraint pomodoro_sessions_total_limit
                check (cantidad * tiempo <= 60000)
        );
    else
        select string_agg(required.name, ', ' order by required.name)
          into missing_columns
          from (values
                ('id_estudio', 'text'),
                ('user_id', 'uuid'),
                ('fecha', 'date'),
                ('materia', 'text'),
                ('cantidad', 'integer'),
                ('tiempo', 'integer'),
                ('total_minutos', 'integer'),
                ('created_at', 'timestamp with time zone'),
                ('updated_at', 'timestamp with time zone')
               ) as required(name, data_type)
         where not exists (
                select 1
                  from information_schema.columns existing
                 where existing.table_schema = 'public'
                   and existing.table_name = 'pomodoro_sessions'
                   and existing.column_name = required.name
                   and existing.data_type = required.data_type
               );
        if missing_columns is not null then
            raise exception
                'public.pomodoro_sessions exists but is missing or has incompatible columns: %',
                missing_columns
                using hint = 'Use a fresh Neon database or migrate the existing table manually.';
        end if;

        select string_agg(required.name, ', ' order by required.name)
          into missing_columns
          from (values ('id_estudio'), ('user_id'), ('fecha'), ('materia'),
                       ('cantidad'), ('tiempo'), ('created_at'), ('updated_at')
               ) as required(name)
         where exists (
                select 1
                  from information_schema.columns existing
                 where existing.table_schema = 'public'
                   and existing.table_name = 'pomodoro_sessions'
                   and existing.column_name = required.name
                   and existing.is_nullable = 'YES'
               );
        if missing_columns is not null then
            raise exception
                'public.pomodoro_sessions has nullable columns that must be NOT NULL: %',
                missing_columns;
        end if;

        select pg_get_expr(def.adbin, def.adrelid)
          into generation_expression
          from pg_attrdef def
          join pg_attribute attribute
            on attribute.attrelid = def.adrelid
           and attribute.attnum = def.adnum
          join pg_class relation on relation.oid = def.adrelid
          join pg_namespace namespace on namespace.oid = relation.relnamespace
         where namespace.nspname = 'public'
           and relation.relname = 'pomodoro_sessions'
           and attribute.attname = 'total_minutos'
           and attribute.attgenerated = 's';

        if generation_expression is null
           or replace(replace(replace(generation_expression, ' ', ''), '(', ''), ')', '')
              <> 'cantidad*tiempo' then
            raise exception
                'public.pomodoro_sessions.total_minutos must be GENERATED ALWAYS AS (cantidad * tiempo) STORED (found: %)',
                coalesce(generation_expression, '<missing>');
        end if;
    end if;
end
$$;

create index if not exists pomodoro_sessions_user_fecha_idx
    on public.pomodoro_sessions (user_id, fecha desc);

create index if not exists pomodoro_sessions_user_materia_idx
    on public.pomodoro_sessions (user_id, materia);

comment on table public.pomodoro_sessions is
    'Personal Matias Henquin Pomodoro study sessions (Neon PostgreSQL, backend-only access).';

-- Post-migration assertions. If any of these fail the transaction is rolled
-- back and the database is left untouched.
do $$
begin
    if to_regclass('public.pomodoro_sessions') is null then
        raise exception 'public.pomodoro_sessions does not exist after the migration';
    end if;

    if (select count(*)
          from information_schema.columns
         where table_schema = 'public'
           and table_name = 'pomodoro_sessions') < 9 then
        raise exception 'public.pomodoro_sessions has fewer columns than expected';
    end if;

    if not exists (
        select 1
          from pg_index index
          join pg_class relation on relation.oid = index.indexrelid
          join pg_namespace namespace on namespace.oid = relation.relnamespace
         where namespace.nspname = 'public'
           and relation.relname = 'pomodoro_sessions_user_fecha_idx'
    ) then
        raise exception 'index pomodoro_sessions_user_fecha_idx was not created';
    end if;
end
$$;

commit;
