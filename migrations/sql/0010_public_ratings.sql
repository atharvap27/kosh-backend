-- Every rating is public, whatever the stars.

alter table customers.feedback
  -- Whether the guest read that everyone can see it. Nobody told the guests before, so those stay private.
  add is_public boolean not null default false,
  -- The name itself stays with the customer, and goes with them.
  add shows_name boolean not null default false,
  -- Why the words do not show. The stars always do.
  add hidden text check (hidden in ('insults', 'private')),
  add check (hidden is null or is_public);
create index on customers.feedback (outlet_id, at) where is_public;
