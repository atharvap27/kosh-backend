create schema printing;
grant usage on schema printing to kosh_app;

-- Everything that was printed. Until there is a printer, the till saves it as a PDF.
create table printing.print_jobs (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  kind text not null check (kind in ('bill', 'kot', 'z-report')),
  -- The bill, KOT or day report.
  subject_id uuid not null,
  printer text not null check (printer in ('counter', 'kitchen')),
  is_duplicate boolean not null default false,
  person_id uuid,
  device_id uuid,
  at timestamptz not null default now(),
  unique (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
create index on printing.print_jobs (subject_id);
call core.wall_in('printing.print_jobs', 'select, insert');

create schema messaging;
grant usage on schema messaging to kosh_app;

-- Messages to guests and the owner. Sign-in codes are not here.
create table messaging.messages (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  kind text not null check (kind in ('e-bill', 'z-report')),
  subject_id uuid not null,
  mobile text not null check (mobile ~ '^[6-9][0-9]{9}$'),
  text text not null,
  -- "only written down": there is no connection to WhatsApp, so nothing was sent.
  state text not null default 'waiting' check (state in ('waiting', 'sent', 'only written down', 'failed')),
  created_at timestamptz not null default now(),
  done_at timestamptz,
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('messaging.messages', 'select, insert, update');
