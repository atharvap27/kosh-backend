create schema kitchen;
grant usage on schema kitchen to kosh_app;

create table kitchen.stations (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  name text not null check (length(name) between 1 and 40),
  position integer not null,
  unique (restaurant_id, id),
  unique (restaurant_id, name)
);
call core.wall_in('kitchen.stations');

create schema menu;
grant usage on schema menu to kosh_app;

-- "5%", "18%", "40%" and "No GST". What is in them can change by date, and may be another tax than GST.
create table menu.tax_profiles (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  name text not null,
  position integer not null,
  unique (restaurant_id, id),
  unique (restaurant_id, name)
);
call core.wall_in('menu.tax_profiles', 'select, insert, update');

create table menu.tax_rates (
  id uuid primary key,
  restaurant_id uuid not null,
  tax_profile_id uuid not null,
  kind text not null check (kind in ('cgst', 'sgst', 'igst', 'vat', 'cess')),
  -- Hundredths of a percent: 250 is 2.5%.
  rate integer not null check (rate between 0 and 10000),
  starts_on date not null,
  ends_on date check (ends_on >= starts_on),
  foreign key (restaurant_id, tax_profile_id) references menu.tax_profiles (restaurant_id, id)
);
create unique index on menu.tax_rates (tax_profile_id, kind, starts_on);
call core.wall_in('menu.tax_rates', 'select, insert, update');

create table menu.categories (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  name text not null check (length(name) between 1 and 60),
  name_hindi text not null default '',
  position integer not null,
  shown boolean not null default true,
  tax_profile_id uuid not null,
  unique (restaurant_id, id),
  unique (restaurant_id, name),
  foreign key (restaurant_id, tax_profile_id) references menu.tax_profiles (restaurant_id, id)
);
call core.wall_in('menu.categories');

create table menu.dishes (
  id uuid primary key,
  restaurant_id uuid not null,
  code integer not null check (code between 1 and 99999),
  letters text not null default '' check (letters ~ '^[A-Z]{0,6}$'),
  name text not null check (length(name) between 1 and 80),
  name_hindi text not null default '',
  description text not null default '',
  description_hindi text not null default '',
  category_id uuid not null,
  station_id uuid not null,
  tax_profile_id uuid not null,
  food text not null check (food in ('veg', 'non-veg', 'egg')),
  sold_on text[] not null default '{dine-in,takeaway,table-qr,website}' check (sold_on <@ '{dine-in,takeaway,table-qr,website}'),
  -- Hours after midnight, or null for all day.
  sold_from integer check (sold_from between 0 and 23),
  sold_to integer check (sold_to between 1 and 30),
  is_popular boolean not null default false,
  archived_at timestamptz,
  version integer not null default 1,
  created_at timestamptz not null default now(),
  unique (restaurant_id, id),
  check ((sold_from is null) = (sold_to is null)),
  foreign key (restaurant_id, category_id) references menu.categories (restaurant_id, id),
  foreign key (restaurant_id, station_id) references kitchen.stations (restaurant_id, id),
  foreign key (restaurant_id, tax_profile_id) references menu.tax_profiles (restaurant_id, id)
);
create unique index one_code_each on menu.dishes (restaurant_id, code) where archived_at is null;
create unique index one_letter_code_each on menu.dishes (restaurant_id, letters) where archived_at is null and letters <> '';
call core.wall_in('menu.dishes', 'select, insert, update');

create table menu.dish_sizes (
  id uuid primary key,
  restaurant_id uuid not null,
  dish_id uuid not null,
  name text not null check (length(name) between 1 and 40),
  name_hindi text not null default '',
  position integer not null,
  unique (restaurant_id, id),
  foreign key (restaurant_id, dish_id) references menu.dishes (restaurant_id, id)
);
create index on menu.dish_sizes (dish_id);
call core.wall_in('menu.dish_sizes');

-- An empty outlet or channel means everywhere. The most exact row counts.
create table menu.dish_prices (
  id uuid primary key,
  restaurant_id uuid not null,
  dish_id uuid not null,
  size_id uuid,
  outlet_id uuid,
  channel text check (channel in ('dine-in', 'takeaway', 'table-qr', 'website')),
  price bigint not null check (price >= 0),
  unique nulls not distinct (dish_id, size_id, outlet_id, channel),
  foreign key (restaurant_id, dish_id) references menu.dishes (restaurant_id, id),
  foreign key (restaurant_id, size_id) references menu.dish_sizes (restaurant_id, id) on delete cascade,
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('menu.dish_prices');

-- Only where an outlet differs: it does not sell the dish, or has run out of it.
create table menu.dish_outlets (
  restaurant_id uuid not null,
  dish_id uuid not null,
  outlet_id uuid not null,
  is_sold boolean not null default true,
  out_since timestamptz,
  out_until timestamptz,
  primary key (dish_id, outlet_id),
  foreign key (restaurant_id, dish_id) references menu.dishes (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('menu.dish_outlets');

create table menu.add_on_groups (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  name text not null,
  position integer not null,
  -- How many a guest must and may choose.
  least integer not null default 0 check (least >= 0),
  most integer check (most >= least),
  unique (restaurant_id, id)
);
call core.wall_in('menu.add_on_groups');

create table menu.add_ons (
  id uuid primary key,
  restaurant_id uuid not null,
  group_id uuid not null,
  name text not null check (length(name) between 1 and 60),
  name_hindi text not null default '',
  price bigint not null check (price >= 0),
  position integer not null,
  unique (restaurant_id, id),
  foreign key (restaurant_id, group_id) references menu.add_on_groups (restaurant_id, id) on delete cascade
);
call core.wall_in('menu.add_ons');

create table menu.dish_add_on_groups (
  restaurant_id uuid not null,
  dish_id uuid not null,
  group_id uuid not null,
  primary key (dish_id, group_id),
  foreign key (restaurant_id, dish_id) references menu.dishes (restaurant_id, id),
  foreign key (restaurant_id, group_id) references menu.add_on_groups (restaurant_id, id) on delete cascade
);
call core.wall_in('menu.dish_add_on_groups');
