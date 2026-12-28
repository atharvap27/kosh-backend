-- Everything that goes to Gemini and comes back, and the ideas that Kosh finds.
create schema ai;
grant usage on schema ai to kosh_app;

-- One line for each request to Gemini. No question, no answer and no data: only what it was for and what it cost.
create table ai.calls (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  task text not null,
  model text not null,
  state text not null check (state in ('done', 'busy', 'refused', 'wrong-answer')),
  tokens_in integer not null default 0,
  tokens_out integer not null default 0,
  -- Millionths of a dollar, at the price for paying customers.
  cost bigint not null default 0,
  took_ms integer not null,
  at timestamptz not null default now()
);
create index on ai.calls (restaurant_id, at);
create trigger never_changes before update or delete on ai.calls for each row execute function core.refuse_change();
call core.wall_in('ai.calls', 'select, insert');

-- ---------- Ask Kosh
create table ai.conversations (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  person_id uuid not null,
  created_at timestamptz not null default now(),
  unique (restaurant_id, id)
);
create index on ai.conversations (restaurant_id, person_id, created_at);
call core.wall_in('ai.conversations', 'select, insert');

create table ai.turns (
  id uuid primary key,
  restaurant_id uuid not null,
  conversation_id uuid not null,
  outlet_id uuid not null,
  question text not null check (length(question) between 1 and 500),
  state text not null default 'waiting' check (state in ('waiting', 'answered', 'failed')),
  -- Which of Kosh's own queries ran, so that the next question can follow on from this one.
  looked_up jsonb,
  answer jsonb,
  -- Why there is no answer, as a sentence for the screen.
  problem text,
  asked_at timestamptz not null default now(),
  check ((state = 'answered') = (answer is not null)),
  check ((state = 'failed') = (problem is not null)),
  unique (restaurant_id, id),
  foreign key (restaurant_id, conversation_id) references ai.conversations (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
create index on ai.turns (conversation_id, asked_at);
create index on ai.turns (restaurant_id, asked_at);
call core.wall_in('ai.turns', 'select, insert');
grant update (state, looked_up, answer, problem) on ai.turns to kosh_app;

-- What an answer prepared: new prices or a purchase order. Nothing happens before the owner approves.
create table ai.actions (
  -- The turn it belongs to.
  id uuid primary key,
  restaurant_id uuid not null,
  kind text not null check (kind in ('price', 'order')),
  change jsonb not null,
  state text not null default 'prepared' check (state in ('prepared', 'approved', 'cancelled')),
  -- How it was before, to put it back.
  before jsonb,
  -- What happened, as a sentence for the screen.
  outcome text,
  decided_by uuid,
  decided_at timestamptz,
  check ((state = 'prepared') = (outcome is null)),
  unique (restaurant_id, id),
  foreign key (restaurant_id, id) references ai.turns (restaurant_id, id)
);
call core.wall_in('ai.actions', 'select, insert, update');

-- ---------- ideas
create table ai.ideas (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  kind text not null check (kind in ('pair', 'buy-less', 'extra-captain', 'invite-back')),
  -- What it is about, such as a dish. The same idea is not found twice.
  subject text not null,
  -- What Kosh counted and calculated. Every number on the screen comes from here.
  facts jsonb not null,
  title text not null,
  reason text not null,
  why text not null,
  -- Paise a month.
  worth bigint not null check (worth > 0),
  state text not null default 'waiting' check (state in ('waiting', 'approved', 'dismissed', 'gone')),
  -- What the owner chose: when, until which day, and whether to do the extra part.
  plan jsonb,
  -- What the approval made, to take it back.
  made jsonb,
  because text,
  found_at timestamptz not null default now(),
  decided_on date,
  decided_by uuid,
  check ((state in ('approved', 'dismissed')) = (decided_on is not null)),
  check ((state = 'approved') = (plan is not null)),
  unique (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
create unique index on ai.ideas (outlet_id, kind, subject) where state in ('waiting', 'approved');
create index on ai.ideas (restaurant_id, state);
call core.wall_in('ai.ideas', 'select, insert, update');

-- When Kosh last looked for ideas at an outlet.
create table ai.looks (
  outlet_id uuid primary key,
  restaurant_id uuid not null,
  looked_on date not null,
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('ai.looks', 'select, insert, update');

-- For the clock: outlets that had a bill in the last week and that Kosh did not look at for a day.
create function ai.outlets_to_look_at() returns table (outlet_id uuid, restaurant_id uuid)
language sql stable security definer set search_path = '' as $$
  select o.id, o.restaurant_id from restaurants.outlets o left join ai.looks l on l.outlet_id = o.id
  where o.archived_at is null and coalesce(l.looked_on < (now() at time zone 'Asia/Kolkata')::date, true)
    and exists (select from billing.bills b where b.outlet_id = o.id and b.business_day > current_date - 8)
  order by o.id limit 5
$$;
revoke all on function ai.outlets_to_look_at from public;
grant execute on function ai.outlets_to_look_at to kosh_app;
