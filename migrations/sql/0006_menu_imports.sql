-- A menu that Kosh reads from photos, a PDF or a sheet. Nothing is on the real menu until someone has checked and saved it.
create table menu.menu_imports (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  person_id uuid,
  state text not null default 'open' check (state in ('open', 'saved', 'stopped')),
  -- Dishes that are on the menu already, while others still need a look.
  saved uuid[] not null default '{}',
  created_at timestamptz not null default now(),
  unique (restaurant_id, id)
);
create unique index on menu.menu_imports (restaurant_id) where state = 'open';
call core.wall_in('menu.menu_imports', 'select, insert, update');

create table menu.menu_import_pages (
  id uuid primary key,
  restaurant_id uuid not null,
  import_id uuid not null,
  position integer not null,
  name text not null check (length(name) between 1 and 200),
  content_type text not null check (content_type in ('image/jpeg', 'image/png', 'image/webp', 'application/pdf', 'text/csv')),
  -- The page itself, only until it is read.
  content bytea check (length(content) <= 5000000),
  state text not null default 'waiting' check (state in ('waiting', 'reading', 'done', 'blurry')),
  -- What was read, and why something needs a look.
  dishes jsonb not null default '[]',
  tries integer not null default 0,
  -- Why it could not be read, if the page is not to blame.
  problem text,
  unique (import_id, name),
  foreign key (restaurant_id, import_id) references menu.menu_imports (restaurant_id, id)
);
create index on menu.menu_import_pages (import_id, position);
call core.wall_in('menu.menu_import_pages', 'select, insert, update');
