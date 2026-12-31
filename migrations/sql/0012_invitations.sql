-- A message that Kosh wrote for one customer who stopped coming. The owner sends it.
create table customers.invitations (
  id uuid primary key,
  restaurant_id uuid not null,
  customer_id uuid not null,
  -- Why Kosh thinks of this customer now, for the owner.
  reason text not null check (length(reason) between 1 and 300),
  -- Off the next bill, or null for a message without a present.
  percent integer check (percent between 1 and 30),
  valid_until date not null,
  -- "{name}" stands for the first name.
  message text not null check (length(message) between 1 and 1000),
  state text not null default 'waiting' check (state in ('waiting', 'sent', 'refused')),
  written_at timestamptz not null default now(),
  decided_at timestamptz,
  decided_by uuid,
  check ((state = 'waiting') = (decided_at is null)),
  foreign key (restaurant_id, customer_id) references customers.customers (restaurant_id, id)
);
create unique index one_waiting_invitation on customers.invitations (customer_id) where state = 'waiting';
create index on customers.invitations (restaurant_id, decided_at);
call core.wall_in('customers.invitations', 'select, insert, update, delete');

-- Whether Kosh is writing right now, and why the last time did not work.
create table customers.invitation_runs (
  restaurant_id uuid primary key references restaurants.restaurants,
  started_at timestamptz not null default now(),
  ended_at timestamptz,
  problem text
);
call core.wall_in('customers.invitation_runs', 'select, insert, update');
