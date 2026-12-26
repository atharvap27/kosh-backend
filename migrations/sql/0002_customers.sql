create schema customers;
grant usage on schema customers to kosh_app;

create table customers.customers (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  mobile text not null check (mobile ~ '^[6-9][0-9]{9}$'),
  name text not null default 'Guest' check (length(name) between 1 and 60),
  likes text not null default '',
  visits integer not null default 0 check (visits >= 0),
  last_visit_at timestamptz,
  created_at timestamptz not null default now(),
  archived_at timestamptz,
  version integer not null default 1,
  unique (restaurant_id, id)
);
create unique index one_customer_each on customers.customers (restaurant_id, mobile) where archived_at is null;
call core.wall_in('customers.customers', 'select, insert, update');

-- What the owner decided about points.
create table customers.loyalty_programs (
  restaurant_id uuid primary key references restaurants.restaurants,
  is_on boolean not null default false,
  -- Paise that a guest spends for one point.
  paise_for_point bigint not null default 10000 check (paise_for_point > 0),
  points_for_rupee integer not null default 4 check (points_for_rupee > 0),
  -- Points can be used from this many on.
  least_points integer not null default 0 check (least_points >= 0),
  version integer not null default 1
);
call core.wall_in('customers.loyalty_programs', 'select, insert, update');

-- Points and dues are lists of entries. A balance is their sum.
create table customers.points_entries (
  id uuid primary key,
  restaurant_id uuid not null,
  customer_id uuid not null,
  points integer not null check (points <> 0),
  kind text not null check (kind in ('earned', 'used', 'expired', 'correction')),
  order_id uuid,
  at timestamptz not null default now(),
  foreign key (restaurant_id, customer_id) references customers.customers (restaurant_id, id)
);
create index on customers.points_entries (customer_id);
create unique index points_once on customers.points_entries (order_id, kind) where order_id is not null;
call core.wall_in('customers.points_entries', 'select, insert');
create trigger never_changes before update or delete on customers.points_entries for each row execute function core.refuse_change();

create table customers.due_entries (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  customer_id uuid not null,
  order_id uuid not null,
  payment_id uuid not null,
  -- More when a bill goes on the account, less when it is paid.
  amount bigint not null check (amount <> 0),
  business_day date not null,
  at timestamptz not null default now(),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, customer_id) references customers.customers (restaurant_id, id)
);
create index on customers.due_entries (customer_id, at);
call core.wall_in('customers.due_entries', 'select, insert');
create trigger never_changes before update or delete on customers.due_entries for each row execute function core.refuse_change();
