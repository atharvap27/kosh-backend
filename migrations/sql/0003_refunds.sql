-- A guest pays for a pickup order before there is a bill. The bill is added once the counter accepts.
alter table payments.payment_requests alter order_id drop not null;
alter table payments.payment_requests add order_request_id uuid;
alter table payments.payment_requests add check (num_nonnulls(order_id, order_request_id) = 1);
alter table payments.payment_requests add foreign key (restaurant_id, order_request_id) references orders.order_requests (restaurant_id, id);
create index on payments.payment_requests (order_request_id) where order_request_id is not null;

alter table payments.payments add order_request_id uuid;
alter table payments.payments add foreign key (restaurant_id, order_request_id) references orders.order_requests (restaurant_id, id);
create index on payments.payments (order_request_id) where order_request_id is not null;
alter table payments.payments drop constraint payments_check1;
alter table payments.payments add constraint is_for_something
  check ((purpose = 'bill') = (num_nonnulls(order_id, order_request_id) > 0));

create or replace function payments.keep_payment() returns trigger language plpgsql as $$
declare
  -- A payment marked by hand may later be confirmed by the payment company.
  moves text[] := '{provider,provider_payment_id,request_id,confirmed_at}';
begin
  -- Money for a pickup order gets its bill once, when the counter accepts. Taking that back within seconds frees it again.
  if old.order_request_id is not null then
    moves := moves || '{order_id}'::text[];
  end if;
  if to_jsonb(new) - moves <> to_jsonb(old) - moves then
    raise exception 'A payment never changes';
  end if;
  return new;
end $$;

-- Money that goes back. Its ID is also the key that stops the payment company from paying twice.
create table payments.refunds (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  payment_id uuid not null,
  -- "RF-0001", counted for each outlet.
  serial integer not null check (serial > 0),
  amount bigint not null check (amount > 0),
  reason text not null check (length(reason) between 1 and 200),
  state text not null default 'waiting' check (state in ('waiting', 'accepted', 'done', 'failed')),
  provider_refund_id text unique,
  problem text not null default '',
  business_day date not null,
  -- Empty if Kosh did it by itself.
  person_id uuid,
  created_at timestamptz not null default now(),
  asked_provider_at timestamptz,
  done_at timestamptz,
  unique (restaurant_id, id),
  unique (outlet_id, serial),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, payment_id) references payments.payments (restaurant_id, id),
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id)
);
create index on payments.refunds (payment_id);
create index on payments.refunds (restaurant_id, outlet_id, business_day);
call core.wall_in('payments.refunds', 'select, insert, update');

-- However many people press at once, no more goes back than came in.
create function payments.keep_within_payment() returns trigger language plpgsql as $$
declare
  -- What of the payment has not gone back yet.
  paid bigint;
begin
  if tg_op = 'UPDATE' and (new.amount, new.payment_id) is distinct from (old.amount, old.payment_id) then
    raise exception 'The amount of a refund never changes';
  end if;
  if new.state = 'failed' then
    return new;
  end if;
  select amount into paid from payments.payments where id = new.payment_id for update;
  select paid - coalesce(sum(amount), 0) into paid from payments.refunds
  where payment_id = new.payment_id and state <> 'failed' and id <> new.id;
  if new.amount > paid then
    raise exception 'More would go back than came in';
  end if;
  return new;
end $$;
create trigger stays_within_payment before insert or update on payments.refunds for each row execute function payments.keep_within_payment();

-- For the clock: refunds that did not go out yet, or that the payment company still works on.
create function payments.open_refunds() returns table (id uuid, restaurant_id uuid)
language sql stable security definer set search_path = '' as $$
  select r.id, r.restaurant_id from payments.refunds r
  where r.state in ('waiting', 'accepted')
    and coalesce(r.asked_provider_at, r.created_at) <= now() - case r.state when 'waiting' then interval '1 minute' else interval '30 minutes' end
  order by r.created_at limit 50
$$;
revoke all on function payments.open_refunds from public;
grant execute on function payments.open_refunds to kosh_app;

-- Money that should have gone back, but did not.
alter table core.checks drop constraint checks_kind_check;
alter table core.checks add constraint checks_kind_check check (kind in ('extra-payment', 'missing-bill', 'different-sum', 'not-allowed', 'paid-twice', 'changed-twice', 'late', 'wrong-clock', 'device-removed', 'refund-failed'));
