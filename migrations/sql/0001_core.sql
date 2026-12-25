-- What every module uses: the wall between restaurants, commands, jobs, and who did what.
create schema core;
grant usage on schema core to kosh_app;

-- The restaurant of this transaction, or null. Rows of others do not exist for the app.
create function core.restaurant() returns uuid language sql stable
  return nullif(current_setting('kosh.restaurant', true), '')::uuid;

-- Puts a table behind the wall. Every table with a restaurant_id needs this; a test checks it.
create procedure core.wall_in(target regclass, rights text default 'select, insert, update, delete', owner_column name default 'restaurant_id')
language plpgsql as $$
begin
  execute format('alter table %s enable row level security', target);
  execute format('alter table %s force row level security', target);
  execute format('create policy own_restaurant on %s to kosh_app using (%I = (select core.restaurant())) with check (%2$I = (select core.restaurant()))', target, owner_column);
  execute format('grant %s on %s to kosh_app', rights, target);
end $$;
revoke all on procedure core.wall_in from public;

-- Each change that an app sent, with the answer it got. Sent again, it gets the same answer.
create table core.commands (
  restaurant_id uuid not null,
  id uuid not null,
  request bytea not null,
  answer jsonb,
  created_at timestamptz not null default now(),
  primary key (restaurant_id, id)
);
create index on core.commands (created_at);

-- Work for later, saved together with the change that caused it.
create table core.jobs (
  id uuid primary key,
  restaurant_id uuid,
  name text not null,
  details jsonb not null default '{}',
  urgent boolean not null default false,
  state text not null default 'waiting' check (state in ('waiting', 'running', 'done', 'failed')),
  tries integer not null default 0,
  run_at timestamptz not null default now(),
  taken_until timestamptz,
  problem text,
  created_at timestamptz not null default now(),
  done_at timestamptz
);
create index on core.jobs (run_at) where state in ('waiting', 'running');
alter table core.jobs enable row level security;
alter table core.jobs force row level security;
-- A job without a restaurant, such as a sign-in code, is seen only where no restaurant was entered.
create policy own_restaurant on core.jobs to kosh_app
  using (restaurant_id is not distinct from (select core.restaurant()))
  with check (restaurant_id is not distinct from (select core.restaurant()));
grant select, insert, update on core.jobs to kosh_app;

-- The worker does not know the restaurant of a job before it has the job.
create function core.take_job(job uuid)
returns table (name text, restaurant_id uuid, details jsonb, tries integer)
language sql security definer set search_path = '' as $$
  update core.jobs set state = 'running', tries = jobs.tries + 1, taken_until = now() + interval '5 minutes'
  where id = job and run_at <= now() and (state = 'waiting' or (state = 'running' and taken_until < now()))
  returning jobs.name, jobs.restaurant_id, jobs.details, jobs.tries
$$;
create function core.due_jobs() returns table (id uuid, urgent boolean)
language sql stable security definer set search_path = '' as $$
  select jobs.id, jobs.urgent from core.jobs
  where run_at <= now() - interval '5 seconds' and (state = 'waiting' or (state = 'running' and taken_until < now()))
  order by jobs.urgent desc, run_at limit 100
$$;
revoke all on function core.take_job, core.due_jobs from public;
grant execute on function core.take_job, core.due_jobs to kosh_app;

-- Who did what. Lines are added and never change.
create table core.audit_log (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid,
  at timestamptz not null default now(),
  action text not null,
  user_id uuid,
  person_id uuid,
  approver_id uuid,
  device_id uuid,
  subject_id uuid,
  amount bigint,
  before jsonb,
  after jsonb
);
create index on core.audit_log (restaurant_id, at desc);
call core.wall_in('core.audit_log', 'select, insert');

create function core.refuse_change() returns trigger language plpgsql as $$
begin
  raise exception 'Lines in %.% never change', tg_table_schema, tg_table_name;
end $$;
create trigger never_changes before update or delete on core.audit_log
  for each row execute function core.refuse_change();

call core.wall_in('core.commands', 'select, insert, update');
