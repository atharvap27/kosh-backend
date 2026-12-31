-- The restaurant's own Instagram account, and the posts that Kosh put there.
create table promote.instagram_accounts (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  provider text not null check (provider in ('meta', 'simulated')),
  -- Instagram's number and name for the account.
  user_id text not null,
  username text not null,
  -- Encrypted. Null once the owner disconnects.
  sealed_token bytea,
  -- Instagram lets a key live for 60 days. Kosh renews it before that.
  token_ends_at timestamptz not null,
  renewed_at timestamptz not null default now(),
  connected_at timestamptz not null default now(),
  connected_by uuid not null,
  ended_at timestamptz,
  unique (restaurant_id, id),
  foreign key (restaurant_id, connected_by) references identity.people (restaurant_id, id),
  check (sealed_token is not null or ended_at is not null)
);
create unique index on promote.instagram_accounts (restaurant_id) where ended_at is null;
call core.wall_in('promote.instagram_accounts', 'select, insert, update');

-- The finished poster, as guests see it. Instagram takes it from our address.
alter table promote.posts add picture_id uuid, add foreign key (restaurant_id, picture_id) references core.files (restaurant_id, id);

create table promote.instagram_posts (
  post_id uuid primary key,
  restaurant_id uuid not null,
  -- Null: disconnected before its time came.
  account_id uuid,
  state text not null default 'waiting' check (state in ('waiting', 'posted', 'failed')),
  -- Instagram first takes the picture, and shows it only in a second step. With this number, a second try never posts twice.
  container text,
  tries smallint not null default 0,
  link text not null default '',
  problem text,
  asked_at timestamptz not null default now(),
  ended_at timestamptz,
  check ((state = 'waiting') = (ended_at is null)),
  foreign key (restaurant_id, post_id) references promote.posts (restaurant_id, id) on delete cascade,
  foreign key (restaurant_id, account_id) references promote.instagram_accounts (restaurant_id, id)
);
call core.wall_in('promote.instagram_posts', 'select, insert, update');

-- For the clock.
create function promote.instagram_to_renew() returns table (id uuid, restaurant_id uuid)
language sql stable security definer set search_path = '' as $$
  select a.id, a.restaurant_id from promote.instagram_accounts a
  where a.ended_at is null and a.provider = 'meta' and a.token_ends_at between now() and now() + interval '30 days' and a.renewed_at < now() - interval '1 day'
  limit 50
$$;
revoke all on function promote.instagram_to_renew from public;
grant execute on function promote.instagram_to_renew to kosh_app;
