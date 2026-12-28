-- When something happened. It is now, or the time at the till if a change comes later.
create function core.at() returns timestamptz language sql stable
  return coalesce(nullif(current_setting('kosh.at', true), '')::timestamptz, now());

alter table billing.bill_numbers alter given_at set default core.at();
alter table billing.bills alter issued_at set default core.at();
alter table billing.credit_notes alter issued_at set default core.at();
alter table cash.cash_movements alter at set default core.at();
alter table core.audit_log alter at set default core.at();
alter table customers.points_entries alter at set default core.at();
alter table customers.due_entries alter at set default core.at();
alter table identity.approvals alter decided_at set default core.at();
alter table kitchen.kots alter sent_at set default core.at();
alter table payments.payments alter at set default core.at();
alter table printing.print_jobs alter at set default core.at();
alter table stock.entries alter at set default core.at();

-- What a till did and the server could not do as well. It is kept, and the rest goes on.
create table core.set_aside (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  outlet_id uuid not null,
  device_id uuid not null,
  number bigint not null check (number > 0),
  content jsonb not null,
  problem text not null,
  at timestamptz not null default now(),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
create index on core.set_aside (device_id, number);
call core.wall_in('core.set_aside', 'select, insert');

-- What the question is about, such as the number of a missing bill. Never a customer's name or number.
alter table core.checks add details jsonb not null default '{}';
alter table core.checks add answer_details jsonb;

-- The last sign of life of a device: what still waits on it, and how far its two counts are.
alter table identity.devices
  add reported_at timestamptz,
  add waiting integer not null default 0 check (waiting >= 0),
  add waiting_bills integer not null default 0 check (waiting_bills >= 0),
  add emptied_at timestamptz;

-- For checking a PIN on a device without a connection. Each device gets its own form of it.
alter table identity.people
  add pin_salt bytea,
  add pin_key bytea,
  add check ((pin_salt is null) = (pin_key is null));

-- The PIN was checked on the till, not here.
alter table identity.approvals add was_offline boolean not null default false;

-- Without a connection, a bill belongs to the till that worked on it last.
alter table orders.orders add till_id uuid;
update orders.orders o set till_id = o.device_id from identity.devices d where d.id = o.device_id and d.app = 'Counter';
alter table orders.orders add foreign key (restaurant_id, till_id) references identity.devices (restaurant_id, id);

-- Somebody told the kitchen, because the ticket could not reach it. Or it came late and nobody said anything.
alter table kitchen.kots
  add told_at timestamptz,
  add is_late boolean not null default false;

-- A bill that only exists on paper has a total, a date and a GST rate, but no dishes.
alter table billing.bill_lines alter dish_id drop not null, alter code drop not null;

-- A device that was removed may still send what waits on it. It cannot see anything.
create function identity.enter_removed_device(device_key bytea)
returns table (device_id uuid, restaurant_id uuid, outlet_id uuid, app text, name text, removed_at timestamptz)
language plpgsql security definer set search_path = '' as $$
#variable_conflict use_column
begin
  return query select d.id, d.restaurant_id, d.outlet_id, d.app, d.name, d.removed_at
    from identity.devices d where d.key_hash = device_key and d.removed_at is not null and d.emptied_at is null;
  if found then
    perform set_config('kosh.restaurant', (select d.restaurant_id::text from identity.devices d where d.key_hash = device_key), true);
  end if;
end $$;
revoke all on function identity.enter_removed_device from public;
grant execute on function identity.enter_removed_device to kosh_app;

-- For the clock: devices that went silent while work still waited on them.
create function identity.silent_devices() returns table (id uuid, restaurant_id uuid, outlet_id uuid)
language sql stable security definer set search_path = '' as $$
  select d.id, d.restaurant_id, d.outlet_id from identity.devices d
  where d.waiting > 0 and d.emptied_at is null and d.reported_at < now() - interval '1 day' and d.last_seen_at < now() - interval '1 day'
    and not exists (select from core.checks c where c.kind = 'device-removed' and c.subject_id = d.id)
$$;
revoke all on function identity.silent_devices from public;
grant execute on function identity.silent_devices to kosh_app;
