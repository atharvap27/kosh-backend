-- Offers that Kosh suggests. The owner makes a post of one, or says that it is not for this restaurant.
create table promote.offers (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  kind text not null check (kind in ('quiet-day', 'festival', 'dish')),
  -- What it is about, such as a weekday or a dish.
  subject text not null,
  offer text not null check (length(offer) between 1 and 120),
  title text not null,
  reason text not null,
  expected text not null,
  headline text not null,
  line text not null,
  headline_hindi text not null default '',
  line_hindi text not null default '',
  -- Codes of the dishes on the poster.
  dishes integer[] not null default '{}',
  state text not null default 'open' check (state in ('open', 'refused')),
  -- A festival is over after its day.
  until date,
  found_at timestamptz not null default now(),
  unique (outlet_id, kind, subject),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('promote.offers');

-- The words of a post that Gemini writes while the owner waits.
create table promote.wordings (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  offer text not null check (length(offer) between 1 and 120),
  state text not null default 'waiting' check (state in ('waiting', 'written', 'failed')),
  words jsonb,
  asked_at timestamptz not null default now(),
  check ((state = 'written') = (words is not null)),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('promote.wordings', 'select, insert, update');
