-- Each outlet has its own pickup page, such as /guest/#/r/coconut-leaf-fort-kochi. It stays the same when the name changes,
-- because it is printed and shared.
alter table restaurants.outlets add column page text unique check (page ~ '^[a-z0-9]+(-[a-z0-9]+)*$');

-- Two restaurants may have the same name, and neither may see the other. So this looks for a free one for them.
create function restaurants.give_page(outlet uuid) returns void
language plpgsql security definer set search_path = '' as $$
declare
  wanted text;
  free text;
  number integer := 1;
begin
  perform pg_advisory_xact_lock(12, 1);
  select coalesce(nullif(trim(both '-' from left(regexp_replace(lower(r.name || ' ' || o.name), '[^a-z0-9]+', '-', 'g'), 50)), ''), 'restaurant')
  into wanted from restaurants.outlets o join restaurants.restaurants r on r.id = o.restaurant_id
  where o.id = outlet and o.page is null and o.name <> '' and (o.restaurant_id = core.restaurant() or session_user <> 'kosh_app');
  if wanted is null then
    return;
  end if;
  wanted := trim(both '-' from regexp_replace(wanted, '-+', '-', 'g'));
  free := wanted;
  while exists (select from restaurants.outlets where page = free) loop
    number := number + 1;
    free := wanted || '-' || number;
  end loop;
  update restaurants.outlets set page = free where id = outlet;
end $$;
revoke all on function restaurants.give_page from public;
grant execute on function restaurants.give_page to kosh_app;

do $$
declare
  old uuid;
begin
  for old in select id from restaurants.outlets order by created_at, id loop
    perform restaurants.give_page(old);
  end loop;
end $$;

create function restaurants.outlet_of_page(wanted text) returns uuid
language sql stable security definer set search_path = '' as $$
  select id from restaurants.outlets where page = wanted and archived_at is null
$$;
revoke all on function restaurants.outlet_of_page from public;
grant execute on function restaurants.outlet_of_page to kosh_app;
