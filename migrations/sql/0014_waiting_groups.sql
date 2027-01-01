-- Guests at the door who wait for a table.
create table floor.waiting_groups (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  -- Name, number and note are emptied after 30 days.
  name text not null check (length(name) <= 60),
  mobile text not null default '' check (mobile ~ '^([6-9][0-9]{9})?$'),
  note text not null default '' check (length(note) <= 140),
  guests integer not null check (guests between 1 and 500),
  came_at timestamptz not null default now(),
  added_by uuid,
  state text not null default 'waiting' check (state in ('waiting', 'seated', 'left')),
  ended_at timestamptz,
  ended_by uuid,
  -- The bill that they got at their table.
  order_id uuid,
  check ((state = 'waiting') = (ended_at is null)),
  check ((state = 'seated') = (order_id is not null)),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, added_by) references identity.people (restaurant_id, id),
  foreign key (restaurant_id, ended_by) references identity.people (restaurant_id, id),
  foreign key (restaurant_id, order_id) references orders.orders (restaurant_id, id)
);
create index on floor.waiting_groups (outlet_id, came_at);
create index on floor.waiting_groups (order_id) where order_id is not null;
call core.wall_in('floor.waiting_groups', 'select, insert, update');
