-- Kosh thinks about each outlet: any kind of idea, how to tell whether it worked, and what it learned from that.
alter table ai.ideas drop constraint ideas_kind_check, drop constraint ideas_worth_check, alter worth drop not null,
  add check (kind in ('pair', 'buy-less', 'extra-captain', 'invite-back', 'kitchen-note', 'new-dish', 'change-price', 'change-dish', 'post', 'to-do')),
  -- Null if nobody can know it before.
  add check (worth > 0),
  add area text not null default 'sales' check (area in ('menu', 'kitchen', 'service', 'prices', 'sales', 'stock', 'staff', 'guests')),
  -- Kosh puts the most important one first.
  add rank smallint not null default 0,
  -- The figure that shows whether it worked, such as {"measure": "complaints", "reason": "cold"}.
  add goal jsonb;

-- What Kosh knows about this restaurant from its own ideas and from the owner. It reads all of it before it suggests something.
create table ai.lessons (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  idea_id uuid unique,
  kind text not null check (kind in ('worked', 'no-change', 'did-not-work', 'dismissed', 'owner')),
  lesson text not null check (length(lesson) between 1 and 600),
  learned_at timestamptz not null default now(),
  -- The owner may say that it is not right.
  removed_at timestamptz,
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, idea_id) references ai.ideas (restaurant_id, id) on delete cascade
);
create index on ai.lessons (outlet_id, learned_at);
call core.wall_in('ai.lessons', 'select, insert, update');

-- What Kosh tells the owner on the dashboard, once a day.
create table ai.briefings (
  outlet_id uuid not null,
  restaurant_id uuid not null,
  day date not null,
  insights jsonb not null,
  written_at timestamptz not null default now(),
  primary key (outlet_id, day),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('ai.briefings', 'select, insert, update');

-- An owner can ask Kosh to look right now, and sees that it is looking.
alter table ai.looks add started_at timestamptz, add problem text;

-- What cooks should keep in mind. It stands on the kitchen screen.
create table kitchen.notes (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  note text not null check (length(note) between 1 and 200),
  -- Dishes that it is about, or none.
  dishes text[] not null default '{}',
  created_at timestamptz not null default now(),
  created_by uuid,
  ends_on date not null,
  ended_at timestamptz,
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
create index on kitchen.notes (outlet_id) where ended_at is null;
call core.wall_in('kitchen.notes', 'select, insert, update');
