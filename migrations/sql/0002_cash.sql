create schema cash;
grant usage on schema cash to kosh_app;

create table cash.business_days (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  day date not null,
  -- Null while only money came in and nobody has opened the day yet.
  opened_at timestamptz,
  -- Someone agreed that tables which are still eating move to the next day.
  open_orders_ok_at timestamptz,
  open_orders_approval_id uuid,
  closed_at timestamptz,
  unique (restaurant_id, id),
  unique (outlet_id, day),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, open_orders_approval_id) references identity.approvals (restaurant_id, id)
);
call core.wall_in('cash.business_days', 'select, insert, update');

-- Each till counts its own drawer.
create table cash.cash_counts (
  id uuid primary key,
  restaurant_id uuid not null,
  business_day_id uuid not null,
  device_id uuid not null,
  opening bigint not null check (opening >= 0),
  reason text not null default '',
  note text not null default '',
  -- Someone who may not close the day, but whom a manager let do it this time.
  allowed_person_id uuid,
  allowed_approval_id uuid,
  -- What should have been in the drawer, saved when the day was closed.
  expected bigint,
  counted bigint,
  unique (restaurant_id, id),
  unique (business_day_id, device_id),
  foreign key (restaurant_id, business_day_id) references cash.business_days (restaurant_id, id),
  foreign key (restaurant_id, device_id) references identity.devices (restaurant_id, id),
  foreign key (restaurant_id, allowed_approval_id) references identity.approvals (restaurant_id, id)
);
call core.wall_in('cash.cash_counts', 'select, insert, update');

create table cash.cash_count_notes (
  restaurant_id uuid not null,
  count_id uuid not null,
  -- In rupees. 1 is all coins together.
  value integer not null check (value > 0),
  pieces integer not null check (pieces between 0 and 100000),
  primary key (count_id, value),
  foreign key (restaurant_id, count_id) references cash.cash_counts (restaurant_id, id)
);
call core.wall_in('cash.cash_count_notes', 'select, insert, update');

-- Cash that left the drawer, such as for vegetables.
create table cash.cash_movements (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  business_day date not null,
  device_id uuid not null,
  kind text not null check (kind in ('paid-out')),
  amount bigint not null check (amount > 0),
  what_for text not null,
  note text not null default '',
  person_id uuid not null,
  at timestamptz not null default now(),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, device_id) references identity.devices (restaurant_id, id)
);
create index on cash.cash_movements (outlet_id, business_day);
call core.wall_in('cash.cash_movements', 'select, insert');
create trigger never_changes before update or delete on cash.cash_movements for each row execute function core.refuse_change();

-- The Z report, as it was when the day was closed.
create table cash.day_reports (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  day date not null,
  number integer not null check (number > 0),
  closed_at timestamptz not null default now(),
  closed_by uuid not null,
  approval_id uuid,
  sales bigint not null,
  report jsonb not null,
  unique (outlet_id, day),
  unique (outlet_id, number),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, approval_id) references identity.approvals (restaurant_id, id)
);
call core.wall_in('cash.day_reports', 'select, insert');
create trigger never_changes before update or delete on cash.day_reports for each row execute function core.refuse_change();
