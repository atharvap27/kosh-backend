create table kitchen.kots (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  number integer not null check (number > 0),
  business_day date not null,
  kind text not null check (kind in ('dine-in', 'takeaway', 'pickup')),
  -- "T7", a takeaway number or the number of a website order.
  place text not null,
  -- "Pooja, 4 guests"
  asked_by text not null,
  serve text check (serve in ('with-mains', 'after-mains')),
  -- An earlier ticket for the same guests was still open.
  is_second boolean not null default false,
  sent_at timestamptz not null default now(),
  sent_by uuid,
  promised_at timestamptz,
  finished_at timestamptz,
  -- The last cancellation.
  changed_at timestamptz,
  changed_by uuid,
  change_reason text,
  unique (restaurant_id, id),
  unique (outlet_id, number),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
create index on kitchen.kots (outlet_id) where finished_at is null;
create index on kitchen.kots (outlet_id, business_day);
call core.wall_in('kitchen.kots', 'select, insert, update');

-- More than one order after a split by dish.
create table kitchen.kot_orders (
  restaurant_id uuid not null,
  kot_id uuid not null,
  order_id uuid not null,
  primary key (kot_id, order_id),
  foreign key (restaurant_id, kot_id) references kitchen.kots (restaurant_id, id),
  foreign key (restaurant_id, order_id) references orders.orders (restaurant_id, id)
);
create index on kitchen.kot_orders (order_id);
call core.wall_in('kitchen.kot_orders');

create table kitchen.kot_lines (
  id uuid primary key,
  restaurant_id uuid not null,
  kot_id uuid not null,
  position integer not null,
  dish_id uuid not null,
  code integer not null,
  name text not null,
  station text not null,
  quantity integer not null check (quantity > 0),
  details text not null default '',
  ready_at timestamptz,
  ready_by uuid,
  cancelled_at timestamptz,
  cancelled_by uuid,
  cancel_reason text,
  was_wasted boolean,
  approval_id uuid,
  -- The cook has seen that it was cancelled.
  seen_at timestamptz,
  foreign key (restaurant_id, kot_id) references kitchen.kots (restaurant_id, id),
  foreign key (restaurant_id, dish_id) references menu.dishes (restaurant_id, id),
  foreign key (restaurant_id, approval_id) references identity.approvals (restaurant_id, id)
);
create index on kitchen.kot_lines (kot_id);
call core.wall_in('kitchen.kot_lines', 'select, insert, update');
