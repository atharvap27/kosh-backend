-- A guest's phone at one table. It starts when the QR code is scanned. The phone keeps the key.
create table floor.table_visits (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  table_id uuid not null,
  key_hash bytea not null unique,
  started_at timestamptz not null default now(),
  ends_at timestamptz not null,
  unique (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, table_id) references floor.tables (restaurant_id, id)
);
create index on floor.table_visits (ends_at);
call core.wall_in('floor.table_visits', 'select, insert, update');

create table floor.waiter_calls (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  table_id uuid not null,
  need text not null check (need in ('water', 'cutlery', 'clean', 'other')),
  at timestamptz not null default now(),
  ended_at timestamptz,
  -- Empty if the guest took it back, or asked for something else instead.
  ended_by uuid,
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, table_id) references floor.tables (restaurant_id, id),
  foreign key (restaurant_id, ended_by) references identity.people (restaurant_id, id)
);
create unique index one_call_each on floor.waiter_calls (table_id) where ended_at is null;
create index on floor.waiter_calls (outlet_id) where ended_at is null;
call core.wall_in('floor.waiter_calls', 'select, insert, update');

-- What a guest ordered on their own phone. It becomes part of a bill only when the counter accepts it.
create table orders.order_requests (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  source text not null check (source in ('table-qr', 'website')),
  -- "QR-12" at a table and "K-1040" on the website.
  serial integer not null check (serial > 0),
  -- A draft waits for its money. The counter does not see it yet.
  state text not null check (state in ('draft', 'waiting', 'accepted', 'refused', 'dropped')),
  table_id uuid,
  visit_id uuid,
  -- The phone that ordered on the website. Only it may follow the order.
  guest_key_hash bytea,
  customer_name text not null default '' check (length(customer_name) <= 60),
  mobile text not null default '' check (mobile ~ '^([6-9][0-9]{9})?$'),
  note text not null default '' check (length(note) <= 200),
  asked_for timestamptz,
  -- The dishes at the server's prices of that moment. They never change afterwards.
  lines jsonb not null check (jsonb_typeof(lines) = 'array'),
  rounding text not null check (rounding in ('nearest', 'down')),
  service_gst integer not null default 0 check (service_gst between 0 and 10000),
  points_for_rupee integer not null default 4 check (points_for_rupee > 0),
  online_charge bigint not null default 0 check (online_charge >= 0),
  total bigint not null check (total >= 0),
  prepaid boolean not null default false,
  created_at timestamptz not null default now(),
  placed_at timestamptz,
  -- Until when the counter should answer. A paid order goes back after that.
  answer_by timestamptz,
  answered_at timestamptz,
  -- Empty if Kosh answered by itself, because nobody did in time.
  answered_by uuid,
  order_id uuid,
  reason text not null default '' check (length(reason) <= 200),
  -- Codes of the dishes that ran out.
  dishes_out integer[] not null default '{}',
  -- The guest has read the refusal and went on.
  seen_at timestamptz,
  unique (restaurant_id, id),
  unique (outlet_id, source, serial),
  check ((source = 'table-qr') = (table_id is not null and visit_id is not null)),
  check ((source = 'website') = (guest_key_hash is not null and asked_for is not null)),
  check ((state in ('accepted', 'refused')) = (answered_at is not null)),
  check ((state = 'accepted') = (order_id is not null)),
  check (state in ('draft', 'dropped') or placed_at is not null),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, table_id) references floor.tables (restaurant_id, id),
  foreign key (restaurant_id, visit_id) references floor.table_visits (restaurant_id, id),
  foreign key (restaurant_id, order_id) references orders.orders (restaurant_id, id),
  foreign key (restaurant_id, answered_by) references identity.people (restaurant_id, id)
);
create index on orders.order_requests (outlet_id, placed_at) where state = 'waiting';
create index on orders.order_requests (visit_id) where visit_id is not null;
create index on orders.order_requests (guest_key_hash) where guest_key_hash is not null;
create index on orders.order_requests (order_id) where order_id is not null;
call core.wall_in('orders.order_requests', 'select, insert, update');

-- The counter takes no orders from phones for a while.
alter table restaurants.outlet_settings add online_paused_at timestamptz;
-- What paying online adds, in hundredths of a percent.
alter table restaurants.outlet_settings alter online_charge type integer;
alter table restaurants.outlet_settings add check (online_charge <= 10000);

-- Guests do not say which restaurant they mean. The code on the table, or the key on their phone, does.
create function floor.enter_by_code(table_code text) returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  found_table record;
begin
  select id, restaurant_id into found_table from floor.tables where code = table_code and archived_at is null;
  if found then
    perform set_config('kosh.restaurant', found_table.restaurant_id::text, true);
  end if;
  return found_table.id;
end $$;
create function floor.enter_by_visit(visit_key bytea) returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  visit record;
begin
  -- New codes, or a table that is gone, end the visit too.
  select v.id, v.restaurant_id into visit from floor.table_visits v join floor.tables t on t.id = v.table_id
  where v.key_hash = visit_key and v.ends_at > now() and t.archived_at is null;
  if found then
    perform set_config('kosh.restaurant', visit.restaurant_id::text, true);
  end if;
  return visit.id;
end $$;
-- The pickup website belongs to one outlet, which the server's settings name.
create function restaurants.enter_by_outlet(wanted uuid) returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  outlet record;
begin
  select id, restaurant_id into outlet from restaurants.outlets where id = wanted and archived_at is null;
  if found then
    perform set_config('kosh.restaurant', outlet.restaurant_id::text, true);
  end if;
  return outlet.id;
end $$;
-- For the clock: paid orders that nobody answered, and drafts that nobody paid.
create function orders.unanswered_requests() returns table (id uuid, restaurant_id uuid)
language sql stable security definer set search_path = '' as $$
  select r.id, r.restaurant_id from orders.order_requests r
  where (r.state = 'waiting' and r.prepaid and r.answer_by <= now())
    or (r.state = 'draft' and r.created_at <= now() - interval '30 minutes')
  order by r.created_at limit 50
$$;
revoke all on function floor.enter_by_code, floor.enter_by_visit, restaurants.enter_by_outlet, orders.unanswered_requests from public;
grant execute on function floor.enter_by_code, floor.enter_by_visit, restaurants.enter_by_outlet, orders.unanswered_requests to kosh_app;
