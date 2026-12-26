-- ---------- files, such as photos of dishes. The file itself is in a folder or in Supabase Storage.
create table core.files (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  kind text not null check (kind in ('dish-photo')),
  content_type text not null check (content_type in ('image/jpeg', 'image/png', 'image/webp')),
  size integer not null check (size between 1 and 5000000),
  person_id uuid,
  created_at timestamptz not null default now(),
  unique (restaurant_id, id)
);
call core.wall_in('core.files', 'select, insert, delete');
-- A guest's phone asks for a picture by its ID alone.
create function core.enter_by_file(wanted uuid) returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  owner uuid;
begin
  select restaurant_id into owner from core.files where id = wanted;
  if found then
    perform set_config('kosh.restaurant', owner::text, true);
  end if;
  return owner;
end $$;
revoke all on function core.enter_by_file from public;
grant execute on function core.enter_by_file to kosh_app;

alter table menu.dishes add photo_id uuid, add foreign key (restaurant_id, photo_id) references core.files (restaurant_id, id);
-- Reports still need a category that was deleted, for the dishes that were in it.
alter table menu.categories add archived_at timestamptz, drop constraint categories_restaurant_id_name_key;
create unique index one_category_name_each on menu.categories (restaurant_id, name) where archived_at is null;

-- What the owner decided about something that needed a look.
alter table core.checks add answer text;

-- ---------- customers
alter table customers.customers
  add note text not null default '' check (length(note) <= 300),
  add birth_day integer check (birth_day between 1 and 31),
  add birth_month integer check (birth_month between 1 and 12),
  add check ((birth_day is null) = (birth_month is null));
-- What someone likes comes from their bills now. What a person typed becomes the note.
update customers.customers set note = likes where likes <> '';
alter table customers.customers drop column likes;
-- Of someone who was removed, nothing stays that says who they were.
alter table customers.customers alter mobile drop not null, add check (mobile is not null or archived_at is not null);

-- Who agreed to get offers, when and how. Taking it back keeps the line.
create table customers.consents (
  id uuid primary key,
  restaurant_id uuid not null,
  customer_id uuid not null,
  purpose text not null default 'offers' check (purpose in ('offers')),
  source text not null check (source in ('office', 'import', 'demo')),
  person_id uuid,
  given_at timestamptz not null default now(),
  ended_at timestamptz,
  foreign key (restaurant_id, customer_id) references customers.customers (restaurant_id, id)
);
create unique index one_consent_each on customers.consents (customer_id, purpose) where ended_at is null;
call core.wall_in('customers.consents', 'select, insert, update');

-- Groups that the owner made. Who is in them is worked out each time.
create table customers.customer_groups (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  name text not null check (length(name) between 1 and 40),
  -- Such as {"kind": "visits", "value": 5}.
  rule jsonb not null,
  created_at timestamptz not null default now(),
  unique (restaurant_id, name)
);
call core.wall_in('customers.customer_groups', 'select, insert, delete');

-- A file with contacts that nobody has added yet. Afterwards it is deleted.
create table customers.contact_imports (
  restaurant_id uuid primary key references restaurants.restaurants,
  file_name text not null,
  columns jsonb not null,
  -- What each column is, such as "Mobile".
  goes_to jsonb not null,
  rows jsonb not null,
  created_at timestamptz not null default now()
);
call core.wall_in('customers.contact_imports');

alter table customers.loyalty_programs add expires_after_months integer default 12 check (expires_after_months > 0);

-- ---------- messages
alter table messaging.messages drop constraint messages_kind_check;
alter table messaging.messages add constraint messages_kind_check check (kind in ('e-bill', 'z-report', 'personal', 'for-accountant'));
-- Empty once the customer was removed.
alter table messaging.messages drop constraint messages_mobile_check, add check (mobile ~ '^([6-9][0-9]{9})?$');
create index on messaging.messages (restaurant_id, kind, created_at);

-- ---------- printers
create table printing.printers (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  name text not null check (length(name) between 1 and 30),
  connection text not null check (length(connection) <= 40),
  prints text not null check (prints in ('bills', 'kots')),
  -- Only the dishes of this station. Empty for everything.
  station_id uuid,
  created_at timestamptz not null default now(),
  archived_at timestamptz,
  unique (restaurant_id, id),
  check (station_id is null or prints = 'kots'),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, station_id) references kitchen.stations (restaurant_id, id)
);
create unique index one_printer_name_each on printing.printers (outlet_id, lower(name)) where archived_at is null;
call core.wall_in('printing.printers', 'select, insert, update');

-- ---------- settings
alter table restaurants.outlet_settings add accountant_mobile text not null default '' check (accountant_mobile ~ '^([6-9][0-9]{9})?$');
