-- Photos that Kosh makes: of a dish, or for a poster. A photo of a dish is on the menu only after the owner said yes to it.
create table ai.pictures (
  id uuid primary key,
  restaurant_id uuid not null,
  -- Null for a poster.
  dish_id uuid,
  -- What the photo shows, in words for the picture model. Empty until Kosh thought about it.
  shows text not null default '' check (length(shows) <= 900),
  state text not null default 'waiting' check (state in ('waiting', 'ready', 'failed', 'used', 'refused')),
  -- The file belongs to the dish once the photo is used, and the poster's photo can go before this line does.
  file_id uuid,
  problem text,
  person_id uuid,
  asked_at timestamptz not null default now(),
  ended_at timestamptz,
  check ((state = 'waiting') = (ended_at is null)),
  check ((state = 'ready') <= (file_id is not null)),
  foreign key (restaurant_id, dish_id) references menu.dishes (restaurant_id, id)
);
create index on ai.pictures (restaurant_id, asked_at);
create unique index one_open_picture_for_each_dish on ai.pictures (dish_id) where state in ('waiting', 'ready');
call core.wall_in('ai.pictures', 'select, insert, update');
