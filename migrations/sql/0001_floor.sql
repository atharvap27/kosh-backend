create schema floor;
grant usage on schema floor to kosh_app;

create table floor.areas (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  -- Both are empty while the owner is still typing.
  name text not null default '' check (length(name) <= 40),
  letter text not null default '' check (letter ~ '^[A-Z]{0,2}$'),
  position integer not null,
  table_count integer not null check (table_count between 0 and 200),
  archived_at timestamptz,
  unique (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('floor.areas', 'select, insert, update');

create table floor.tables (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  area_id uuid not null,
  -- Such as "T7".
  name text not null,
  number integer not null,
  seats integer not null default 4 check (seats between 1 and 100),
  -- In the QR code on the table. Unique across all restaurants.
  code text unique,
  archived_at timestamptz,
  unique (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, area_id) references floor.areas (restaurant_id, id)
);
create unique index one_name_each on floor.tables (outlet_id, name) where archived_at is null;
call core.wall_in('floor.tables', 'select, insert, update');
