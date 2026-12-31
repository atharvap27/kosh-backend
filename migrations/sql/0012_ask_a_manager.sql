-- A till asks, and any manager answers on their own phone or in the Back office.
create table identity.approval_requests (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  outlet_id uuid not null,
  device_id uuid not null,
  asked_by uuid not null,
  action text not null,
  subject_id uuid,
  amount bigint not null check (amount >= 0),
  -- What the manager agrees to, as a sentence.
  reason text not null check (length(reason) between 1 and 300),
  state text not null default 'waiting' check (state in ('waiting', 'agreed', 'refused', 'withdrawn')),
  decided_by uuid,
  approval_id uuid,
  asked_at timestamptz not null default now(),
  check ((state = 'agreed') = (approval_id is not null)),
  check ((state in ('agreed', 'refused')) = (decided_by is not null)),
  unique (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, asked_by) references identity.people (restaurant_id, id),
  foreign key (restaurant_id, decided_by) references identity.people (restaurant_id, id)
);
create index on identity.approval_requests (outlet_id, asked_at) where state = 'waiting';
call core.wall_in('identity.approval_requests', 'select, insert');
grant update (state, decided_by, approval_id) on identity.approval_requests to kosh_app;
