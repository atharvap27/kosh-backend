create schema identity;
grant usage on schema identity to kosh_app;

-- People who sign in with a mobile number. One person may have several restaurants.
create table identity.users (
  id uuid primary key,
  mobile text not null unique check (mobile ~ '^[6-9][0-9]{9}$'),
  name text not null,
  created_at timestamptz not null default now()
);

-- People who work in one restaurant.
create table identity.people (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  name text not null check (length(name) between 1 and 60),
  mobile text not null default '',
  -- What the person is called at work, such as "Tandoor chef". Rights come from the role.
  title text not null,
  pin_hash text,
  archived_at timestamptz,
  version integer not null default 1,
  created_at timestamptz not null default now(),
  unique (restaurant_id, id)
);
create unique index one_mobile_each on identity.people (restaurant_id, mobile) where archived_at is null and mobile <> '';
call core.wall_in('identity.people', 'select, insert, update');

create table identity.memberships (
  user_id uuid not null references identity.users,
  restaurant_id uuid not null references restaurants.restaurants,
  kind text not null check (kind in ('owner', 'manager')),
  -- Managers are also people with a PIN and a role.
  person_id uuid,
  created_at timestamptz not null default now(),
  ended_at timestamptz,
  primary key (user_id, restaurant_id),
  check ((kind = 'manager') = (person_id is not null)),
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id)
);
call core.wall_in('identity.memberships', 'select, insert, update');

alter table identity.users enable row level security;
alter table identity.users force row level security;
-- A restaurant sees only the people who belong to it. Anyone may register.
create policy own_members on identity.users for select to kosh_app
  using (exists (select from identity.memberships m where m.user_id = users.id and m.restaurant_id = (select core.restaurant())));
create policy may_register on identity.users for insert to kosh_app with check (true);
grant select, insert on identity.users to kosh_app;

-- ---------- rights
create table identity.rights (
  code text primary key,
  position integer not null unique,
  -- The right counts only up to a limit of the outlet, for those roles where it is limited.
  has_limit boolean not null default false
);
grant select on identity.rights to kosh_app;
insert into identity.rights (position, code, has_limit) values
  (1, 'bill.make', false), (2, 'bill.discount', true), (3, 'bill.void', false), (4, 'day.close', false),
  (5, 'dish.ready', false), (6, 'dish.out', false), (7, 'menu.edit', false), (8, 'sales.see', false),
  (9, 'pay.see', false), (10, 'stock.manage', false), (11, 'roster.manage', false), (12, 'customers.manage', false);

create table identity.roles (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  name text not null check (length(name) between 1 and 40),
  position integer not null,
  unique (restaurant_id, id),
  unique (restaurant_id, name)
);
call core.wall_in('identity.roles');

create table identity.role_rights (
  restaurant_id uuid not null,
  role_id uuid not null,
  right_code text not null references identity.rights,
  limited boolean not null default false,
  primary key (role_id, right_code),
  foreign key (restaurant_id, role_id) references identity.roles (restaurant_id, id) on delete cascade
);
call core.wall_in('identity.role_rights');

-- One person may be a manager at one outlet and a cashier at another.
create table identity.person_roles (
  restaurant_id uuid not null,
  person_id uuid not null,
  outlet_id uuid not null,
  role_id uuid not null,
  primary key (person_id, outlet_id),
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, role_id) references identity.roles (restaurant_id, id)
);
call core.wall_in('identity.person_roles');

-- ---------- signing in
-- A code on its way to a phone. It belongs to the browser that asked, not yet to a restaurant.
create table identity.sign_in_codes (
  id uuid primary key,
  mobile text not null,
  browser bytea not null,
  -- Null until the worker has made the code, which it does just before sending.
  code_hash bytea,
  -- Of a new owner: their name, restaurant and city.
  registration jsonb,
  state text not null default 'waiting' check (state in ('waiting', 'sent', 'failed')),
  wrong_tries integer not null default 0,
  asked_at timestamptz not null default now(),
  expires_at timestamptz not null default now() + interval '10 minutes',
  used_at timestamptz
);
create index on identity.sign_in_codes (browser, asked_at desc);
create index on identity.sign_in_codes (mobile, asked_at);
create index on identity.sign_in_codes (asked_at);
grant select, insert, update, delete on identity.sign_in_codes to kosh_app;

create table identity.devices (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  app text not null check (app in ('Counter', 'Kitchen', 'Captain')),
  name text not null,
  type text not null,
  key_hash bytea not null unique,
  paired_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  removed_at timestamptz,
  unique (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
create index on identity.devices (outlet_id) where removed_at is null;
call core.wall_in('identity.devices', 'select, insert, update');

create table identity.pairing_codes (
  outlet_id uuid primary key,
  restaurant_id uuid not null,
  code text not null unique,
  app text not null check (app in ('Counter', 'Kitchen', 'Captain')),
  expires_at timestamptz not null,
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('identity.pairing_codes');

-- Someone signed in: an owner in the Back office, or a person with a PIN in one window of a paired device.
create table identity.sessions (
  id uuid primary key,
  restaurant_id uuid not null,
  key_hash bytea not null unique,
  user_id uuid references identity.users,
  person_id uuid,
  device_id uuid,
  -- In the Back office: the outlet they are looking at.
  outlet_id uuid not null,
  workplace text check (workplace in ('display', 'captain')),
  created_at timestamptz not null default now(),
  last_used_at timestamptz not null default now(),
  locked_at timestamptz,
  ended_at timestamptz,
  check ((user_id is not null) <> (person_id is not null and device_id is not null)),
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id),
  foreign key (restaurant_id, device_id) references identity.devices (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
create index on identity.sessions (device_id, created_at desc) where ended_at is null;
create index on identity.sessions (person_id) where ended_at is null;
create index on identity.sessions (user_id) where ended_at is null;
call core.wall_in('identity.sessions', 'select, insert, update');

create table identity.pin_tries (
  person_id uuid primary key,
  restaurant_id uuid not null,
  wrong integer not null default 0,
  locked_until timestamptz,
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id)
);
call core.wall_in('identity.pin_tries');

-- ---------- lookups before the restaurant is known. Each needs a secret or a number, and gives only what is needed.
create function identity.owner_of(owner_mobile text)
returns table (user_id uuid, restaurant_id uuid)
language sql stable security definer set search_path = '' as $$
  select u.id, m.restaurant_id from identity.users u
  left join identity.memberships m on m.user_id = u.id and m.ended_at is null
  where u.mobile = owner_mobile order by m.created_at limit 1
$$;

-- Enters the restaurant of a signed-in browser. Ends 7 days after the last use, and 30 days after signing in.
create function identity.enter_office(session_key bytea)
returns table (session_id uuid, restaurant_id uuid, user_id uuid, person_id uuid, outlet_id uuid, kind text)
language plpgsql security definer set search_path = '' as $$
#variable_conflict use_column
begin
  return query
    select s.id, s.restaurant_id, s.user_id, m.person_id, s.outlet_id, m.kind
    from identity.sessions s
    join identity.memberships m on m.user_id = s.user_id and m.restaurant_id = s.restaurant_id and m.ended_at is null
    where s.key_hash = session_key and s.ended_at is null
      and s.last_used_at > now() - interval '7 days' and s.created_at > now() - interval '30 days';
  if found then
    perform set_config('kosh.restaurant', (select s.restaurant_id::text from identity.sessions s where s.key_hash = session_key), true);
    update identity.sessions s set last_used_at = now() where s.key_hash = session_key and s.last_used_at < now() - interval '1 minute';
  end if;
end $$;

-- Enters the restaurant of a paired device, and says who is signed in there in this window.
create function identity.enter_device(device_key bytea, window_key bytea)
returns table (device_id uuid, restaurant_id uuid, outlet_id uuid, app text, name text, session_id uuid, person_id uuid)
language plpgsql security definer set search_path = '' as $$
#variable_conflict use_column
begin
  return query
    select d.id, d.restaurant_id, d.outlet_id, d.app, d.name, s.id, s.person_id
    from identity.devices d
    left join identity.sessions s on s.device_id = d.id and s.key_hash = window_key and s.ended_at is null and s.locked_at is null
    where d.key_hash = device_key and d.removed_at is null;
  if found then
    perform set_config('kosh.restaurant', (select d.restaurant_id::text from identity.devices d where d.key_hash = device_key), true);
    update identity.devices d set last_seen_at = now() where d.key_hash = device_key and d.last_seen_at < now() - interval '30 seconds';
  end if;
end $$;

create function identity.enter_pairing(pairing_code text)
returns table (restaurant_id uuid, outlet_id uuid, app text, expires_at timestamptz)
language plpgsql security definer set search_path = '' as $$
#variable_conflict use_column
begin
  return query select p.restaurant_id, p.outlet_id, p.app, p.expires_at from identity.pairing_codes p where p.code = pairing_code for update;
  if found then
    perform set_config('kosh.restaurant', (select p.restaurant_id::text from identity.pairing_codes p where p.code = pairing_code), true);
  end if;
end $$;

revoke all on function identity.owner_of, identity.enter_office, identity.enter_device, identity.enter_pairing from public;
grant execute on function identity.owner_of, identity.enter_office, identity.enter_device, identity.enter_pairing to kosh_app;
