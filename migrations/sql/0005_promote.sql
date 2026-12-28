-- Posts that the owner writes for guests: a poster, the words, and who gets them.
create schema promote;
grant usage on schema promote to kosh_app;

create table promote.posts (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  offer text not null check (length(offer) between 1 and 120),
  language text not null check (language in ('english', 'hindi', 'both')),
  caption text not null default '',
  caption_hindi text not null default '',
  -- Headline and lines in both languages, the design, and the codes of the dishes on it.
  poster jsonb not null,
  photo_id uuid,
  channels text[] not null default '{}' check (channels <@ '{instagram,facebook,google,whatsapp}'::text[]),
  -- A group of customers. Empty: everyone who agreed to offers.
  audience text,
  state text not null default 'draft' check (state in ('draft', 'scheduled', 'sending', 'done')),
  -- When it goes out, or goes on after the most messages of a day.
  goes_at timestamptz,
  went_at timestamptz,
  person_id uuid,
  created_at timestamptz not null default now(),
  check ((state in ('scheduled', 'sending')) = (goes_at is not null)),
  check ((state in ('sending', 'done')) = (went_at is not null)),
  unique (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, photo_id) references core.files (restaurant_id, id)
);
create index on promote.posts (outlet_id);
create index on promote.posts (goes_at) where goes_at is not null;
call core.wall_in('promote.posts');

-- For the clock.
create function promote.posts_to_send() returns table (id uuid, restaurant_id uuid)
language sql stable security definer set search_path = '' as $$
  select p.id, p.restaurant_id from promote.posts p where p.goes_at <= now() order by p.goes_at limit 50
$$;
revoke all on function promote.posts_to_send from public;
grant execute on function promote.posts_to_send to kosh_app;

alter table messaging.messages drop constraint messages_kind_check;
alter table messaging.messages add constraint messages_kind_check
  check (kind in ('e-bill', 'z-report', 'personal', 'for-accountant', 'purchase-order', 'roster', 'payslip', 'offer'));
create index on messaging.messages (subject_id) where kind = 'offer';

-- ---------- photos for posters. Everyone may see them, like photos of dishes.
alter table core.files drop constraint files_kind_check, add constraint files_kind_check check (kind in ('dish-photo', 'supplier-bill', 'poster-photo'));
create or replace function core.enter_by_file(wanted uuid) returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  owner uuid;
begin
  select restaurant_id into owner from core.files where id = wanted and kind <> 'supplier-bill';
  if found then
    perform set_config('kosh.restaurant', owner::text, true);
  end if;
  return owner;
end $$;

-- ---------- points that are too old
-- For the clock. What was used or taken back counts against the oldest points.
create function customers.points_to_expire() returns table (customer_id uuid, restaurant_id uuid)
language sql stable security definer set search_path = '' as $$
  select p.customer_id, p.restaurant_id from customers.points_entries p join customers.loyalty_programs l on l.restaurant_id = p.restaurant_id
  where l.is_on and l.expires_after_months is not null
  group by p.customer_id, p.restaurant_id
  having sum(p.points) filter (where p.points > 0 and p.at < now() - make_interval(months => l.expires_after_months))
    + coalesce(sum(p.points) filter (where p.points < 0), 0) > 0
  limit 500
$$;
revoke all on function customers.points_to_expire from public;
grant execute on function customers.points_to_expire to kosh_app;
