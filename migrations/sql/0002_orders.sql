-- What a table wants. It changes all evening. The legal paper is in the schema billing.
create schema orders;
grant usage on schema orders to kosh_app;

create table orders.orders (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  channel text not null check (channel in ('counter', 'captain', 'table-qr', 'website')),
  kind text not null check (kind in ('dine-in', 'takeaway', 'pickup')),
  state text not null default 'open' check (state in ('open', 'closed', 'cancelled', 'joined')),
  -- The day it was started.
  business_day date not null,
  table_id uuid,
  moved_from_id uuid,
  -- The takeaway number, or the number of a website order.
  token text,
  -- After a split by dish: A, B and so on.
  part text check (part ~ '^[A-H]$'),
  guests integer not null default 0 check (guests between 0 and 500),
  captain_id uuid,
  customer_id uuid,
  -- For a bill in the name of a company.
  company_gstin text not null default '' check (company_gstin ~ '^([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z])?$'),
  company_name text not null default '',
  company_address text not null default '',
  ready_at timestamptz,
  discount_kind text check (discount_kind in ('percent', 'amount')),
  -- Paise, or hundredths of a percent.
  discount_value bigint check (discount_value > 0),
  discount_reason text,
  discount_by uuid,
  discount_approval_id uuid,
  points_used integer not null default 0 check (points_used >= 0),
  -- How the total is made. Saved when the order starts, so new settings never change an old one.
  rounding text not null check (rounding in ('nearest', 'down')),
  service_charge integer not null default 0 check (service_charge between 0 and 10000),
  service_gst integer not null default 0 check (service_gst between 0 and 10000),
  points_for_rupee integer not null default 4 check (points_for_rupee > 0),
  online_charge bigint not null default 0 check (online_charge >= 0),
  opened_at timestamptz not null default now(),
  opened_by uuid,
  device_id uuid,
  asked_at timestamptz,
  asked_by uuid,
  asked_pay_by text check (asked_pay_by in ('upi', 'cash', 'card')),
  held_at timestamptz,
  held_by uuid,
  hold_reason text,
  closed_at timestamptz,
  closed_by uuid,
  close_reason text,
  joined_into_id uuid,
  version integer not null default 1,
  unique (restaurant_id, id),
  check ((state = 'open') = (closed_at is null)),
  check ((discount_kind is null) = (discount_value is null)),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, table_id) references floor.tables (restaurant_id, id),
  foreign key (restaurant_id, moved_from_id) references floor.tables (restaurant_id, id),
  foreign key (restaurant_id, captain_id) references identity.people (restaurant_id, id),
  foreign key (restaurant_id, customer_id) references customers.customers (restaurant_id, id),
  foreign key (restaurant_id, joined_into_id) references orders.orders (restaurant_id, id)
);
create index on orders.orders (outlet_id) where state = 'open';
create index on orders.orders (restaurant_id, outlet_id, business_day);
create index on orders.orders (customer_id) where customer_id is not null;
call core.wall_in('orders.orders', 'select, insert, update');

create table orders.order_lines (
  id uuid primary key,
  restaurant_id uuid not null,
  order_id uuid not null,
  position integer not null,
  dish_id uuid not null,
  -- As they were when the dish was added.
  code integer not null,
  name text not null,
  name_hindi text not null default '',
  size text,
  note text not null default '',
  -- Thousandths, so that half a plate fits later.
  quantity integer not null check (quantity > 0),
  unit_price bigint not null check (unit_price >= 0),
  gst_rate integer not null check (gst_rate between 0 and 10000),
  hsn text not null default '',
  station text not null,
  kitchen text not null default 'not-sent' check (kitchen in ('not-sent', 'cooking', 'ready', 'served')),
  ready_at timestamptz,
  served_by uuid,
  foreign key (restaurant_id, order_id) references orders.orders (restaurant_id, id),
  foreign key (restaurant_id, dish_id) references menu.dishes (restaurant_id, id)
);
create index on orders.order_lines (order_id, position);
call core.wall_in('orders.order_lines');

create table orders.order_line_add_ons (
  restaurant_id uuid not null,
  line_id uuid not null references orders.order_lines on delete cascade,
  position integer not null,
  name text not null,
  name_hindi text not null default '',
  price bigint not null check (price >= 0),
  primary key (line_id, position)
);
call core.wall_in('orders.order_line_add_ons');

-- Which orders a till shows as tabs.
create table orders.open_tabs (
  restaurant_id uuid not null,
  device_id uuid not null,
  order_id uuid not null,
  shown_at timestamptz not null default clock_timestamp(),
  primary key (device_id, order_id),
  foreign key (restaurant_id, device_id) references identity.devices (restaurant_id, id),
  foreign key (restaurant_id, order_id) references orders.orders (restaurant_id, id)
);
call core.wall_in('orders.open_tabs');

alter table customers.points_entries add foreign key (restaurant_id, order_id) references orders.orders (restaurant_id, id);
alter table customers.due_entries add foreign key (restaurant_id, order_id) references orders.orders (restaurant_id, id);
