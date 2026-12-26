create schema payments;
grant usage on schema payments to kosh_app;

-- Asking a guest for money through a payment company.
create table payments.payment_requests (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  order_id uuid not null,
  mode text not null check (mode in ('upi', 'card')),
  amount bigint not null check (amount > 0),
  provider text not null check (provider in ('simulated', 'razorpay', 'none')),
  provider_order_id text unique,
  -- In the link of our payment page.
  key_hash bytea not null unique,
  state text not null default 'waiting' check (state in ('waiting', 'received', 'declined', 'expired')),
  person_id uuid,
  device_id uuid,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null,
  asked_provider_at timestamptz,
  unique (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, order_id) references orders.orders (restaurant_id, id)
);
create index on payments.payment_requests (order_id);
create index on payments.payment_requests (expires_at) where state in ('waiting', 'declined');
call core.wall_in('payments.payment_requests', 'select, insert, update');

-- All money that came in, and what went on a customer's account.
create table payments.payments (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  purpose text not null check (purpose in ('bill', 'dues')),
  order_id uuid,
  customer_id uuid,
  method text not null check (method in ('upi', 'cash', 'card', 'online', 'later')),
  -- "by-hand" is what a person said. The others were confirmed by the payment company.
  provider text not null default 'by-hand' check (provider in ('by-hand', 'simulated', 'razorpay')),
  provider_payment_id text unique,
  request_id uuid,
  amount bigint not null check (amount > 0),
  -- The part that was more than the bill still needed.
  extra bigint not null default 0 check (extra between 0 and amount),
  at timestamptz not null default now(),
  business_day date not null,
  -- "Guest 2", when a bill is shared.
  from_name text,
  reference text not null default '' check (reference ~ '^([0-9]{12})?$'),
  card_last4 text not null default '' check (card_last4 ~ '^([0-9]{4})?$'),
  approval_code text not null default '' check (length(approval_code) <= 12),
  person_id uuid,
  device_id uuid,
  -- The till whose drawer has the cash.
  drawer_id uuid,
  approval_id uuid,
  confirmed_at timestamptz,
  -- A screen has shown it as received.
  seen_at timestamptz,
  unique (restaurant_id, id),
  check ((purpose = 'bill') = (order_id is not null)),
  check (purpose = 'bill' or customer_id is not null),
  check ((method = 'cash') = (drawer_id is not null)),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, order_id) references orders.orders (restaurant_id, id),
  foreign key (restaurant_id, customer_id) references customers.customers (restaurant_id, id),
  foreign key (restaurant_id, request_id) references payments.payment_requests (restaurant_id, id),
  foreign key (restaurant_id, drawer_id) references identity.devices (restaurant_id, id),
  foreign key (restaurant_id, approval_id) references identity.approvals (restaurant_id, id)
);
create index on payments.payments (order_id);
create index on payments.payments (restaurant_id, outlet_id, business_day);
call core.wall_in('payments.payments', 'select, insert, update');

create function payments.keep_payment() returns trigger language plpgsql as $$
declare
  -- A payment marked by hand may later be confirmed by the payment company.
  moves text[] := '{provider,provider_payment_id,request_id,confirmed_at,seen_at}';
begin
  if to_jsonb(new) - moves <> to_jsonb(old) - moves then
    raise exception 'A payment never changes';
  end if;
  return new;
end $$;
create trigger keeps_its_amount before update on payments.payments for each row execute function payments.keep_payment();

alter table customers.due_entries add foreign key (restaurant_id, payment_id) references payments.payments (restaurant_id, id);

-- Payment companies and guests do not say which restaurant they mean. Each lookup needs a secret or their own ID.
create function payments.enter_by_provider(their_order text) returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  request record;
begin
  select id, restaurant_id into request from payments.payment_requests where provider_order_id = their_order;
  if found then
    perform set_config('kosh.restaurant', request.restaurant_id::text, true);
  end if;
  return request.id;
end $$;
create function payments.enter_by_key(link_key bytea) returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  request record;
begin
  select id, restaurant_id into request from payments.payment_requests where key_hash = link_key;
  if found then
    perform set_config('kosh.restaurant', request.restaurant_id::text, true);
  end if;
  return request.id;
end $$;
-- For the clock: requests that nobody answered.
create function payments.waiting_requests() returns table (id uuid, restaurant_id uuid)
language sql stable security definer set search_path = '' as $$
  select r.id, r.restaurant_id from payments.payment_requests r
  where r.state in ('waiting', 'declined') and (r.expires_at <= now() or coalesce(r.asked_provider_at, r.created_at) <= now() - interval '30 seconds')
  order by r.expires_at limit 50
$$;
revoke all on function payments.enter_by_provider, payments.enter_by_key, payments.waiting_requests from public;
grant execute on function payments.enter_by_provider, payments.enter_by_key, payments.waiting_requests to kosh_app;
