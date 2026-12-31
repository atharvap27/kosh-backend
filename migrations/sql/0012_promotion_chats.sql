-- The owner and Kosh talk about a post until it is good. Each line is what the owner said and what Kosh answered.
create table promote.chat_turns (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  -- Made by the app. All lines of one talk have the same.
  chat_id uuid not null,
  person_id uuid not null,
  said text not null check (length(said) between 1 and 500),
  state text not null default 'waiting' check (state in ('waiting', 'answered', 'failed')),
  -- What Kosh says, the offers it suggests, and the post.
  answer jsonb,
  problem text,
  said_at timestamptz not null default now(),
  check ((state = 'answered') = (answer is not null)),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
create index on promote.chat_turns (chat_id, said_at);
create index on promote.chat_turns (restaurant_id, said_at);
call core.wall_in('promote.chat_turns', 'select, insert, update');
