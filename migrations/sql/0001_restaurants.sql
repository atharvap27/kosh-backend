create schema restaurants;
grant usage on schema restaurants to kosh_app;

create table restaurants.restaurants (
  id uuid primary key,
  name text not null check (length(name) between 1 and 80),
  city text not null default '',
  -- How the restaurant pays GST on food: 5% without input credit, 18% with it, or the composition scheme.
  gst_on_food text not null default '5' check (gst_on_food in ('5', '18', 'composition')),
  version integer not null default 1,
  created_at timestamptz not null default now()
);
call core.wall_in('restaurants.restaurants', 'select, insert, update', 'id');

-- Two outlets in one state may share a GSTIN.
create table restaurants.gst_registrations (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  gstin text not null check (gstin ~ '^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$'),
  legal_name text not null default '',
  created_at timestamptz not null default now(),
  unique (restaurant_id, id),
  unique (restaurant_id, gstin)
);
call core.wall_in('restaurants.gst_registrations');

create table restaurants.outlets (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  position integer not null,
  name text not null default '',
  phone text not null default '',
  address text not null default '',
  fssai text not null default '',
  gst_registration_id uuid,
  -- The owner said that there is no GSTIN, so bills go out without GST.
  without_gstin boolean not null default false,
  time_zone text not null default 'Asia/Kolkata',
  -- Null follows the opening hours.
  day_ends_at time,
  archived_at timestamptz,
  version integer not null default 1,
  created_at timestamptz not null default now(),
  unique (restaurant_id, id),
  foreign key (restaurant_id, gst_registration_id) references restaurants.gst_registrations (restaurant_id, id)
);
call core.wall_in('restaurants.outlets', 'select, insert, update');

create table restaurants.opening_hours (
  restaurant_id uuid not null,
  outlet_id uuid not null,
  position integer not null,
  days text not null check (days in ('Every day', 'Monday to Thursday', 'Friday to Sunday', 'Monday to Friday', 'Saturday and Sunday')),
  opens time not null,
  closes time not null,
  last_pickup time not null,
  primary key (outlet_id, position),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('restaurants.opening_hours');

-- What the counter follows.
create table restaurants.outlet_settings (
  outlet_id uuid primary key,
  restaurant_id uuid not null,
  ways_to_pay text[] not null default '{cash}' check (ways_to_pay <@ '{upi,cash,card,online,later}'),
  upi_id text not null default '',
  opening_cash bigint not null default 0 check (opening_cash >= 0),
  online_charge bigint not null default 0 check (online_charge >= 0),
  later_limit bigint not null default 0 check (later_limit >= 0),
  -- Percent. A larger discount needs someone with the right to give it.
  discount_limit integer not null default 10 check (discount_limit between 0 and 100),
  z_report_to text not null default '',
  version integer not null default 1,
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('restaurants.outlet_settings');

create table restaurants.bill_settings (
  outlet_id uuid primary key,
  restaurant_id uuid not null,
  prefix text not null default '',
  paper text not null default '80 mm',
  rounding text not null default 'Nearest rupee',
  hindi boolean not null default false,
  upi_qr boolean not null default true,
  customer boolean not null default true,
  service_charge boolean not null default false,
  kitchen_prices boolean not null default false,
  message text not null default 'Thank you. See you soon.',
  version integer not null default 1,
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('restaurants.bill_settings');

create table restaurants.setup_steps (
  restaurant_id uuid not null references restaurants.restaurants,
  step text not null check (step in ('restaurant', 'menu', 'tables', 'devices', 'staff')),
  done_at timestamptz not null default now(),
  primary key (restaurant_id, step)
);
call core.wall_in('restaurants.setup_steps');

-- What Kosh sells. The same for everyone.
create table restaurants.plans (
  code text primary key,
  name text not null,
  position integer not null,
  -- Paise a month for each outlet, before GST.
  price bigint not null check (price >= 0),
  -- How much of each thing is included, such as {"devices": 6}.
  contents jsonb not null
);
grant select on restaurants.plans to kosh_app;
insert into restaurants.plans values
  ('trial', 'Free trial', 0, 0, '{"messages": 100, "questions": 100, "posters": 5, "devices": 3}'),
  ('one', 'One outlet', 1, 299900, '{"messages": 1500, "questions": 250, "posters": 15, "devices": 6}'),
  ('two', 'Two outlets', 2, 249900, '{"messages": 3000, "questions": 500, "posters": 30, "devices": 10}'),
  ('many', 'Many outlets', 3, 219900, '{"messages": 6000, "questions": 1500, "posters": 90, "devices": 40}');

create table restaurants.subscriptions (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  plan text not null references restaurants.plans,
  starts_on date not null,
  ends_on date check (ends_on >= starts_on),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
create unique index on restaurants.subscriptions (outlet_id) where ends_on is null;
call core.wall_in('restaurants.subscriptions', 'select, insert, update');
