-- Each paired device counts its own changes, so the server can later see that one is missing (phase 7).
alter table core.commands add device_id uuid, add number bigint check (number > 0);
create index on core.commands (device_id, number) where number is not null;

alter table core.audit_log add approval_id uuid;

-- Things that already happened and that someone should look at, such as money for a bill that was already paid.
create table core.checks (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  outlet_id uuid not null,
  kind text not null check (kind in ('extra-payment', 'missing-bill', 'different-sum', 'not-allowed', 'paid-twice', 'changed-twice', 'late', 'wrong-clock', 'device-removed')),
  -- The payment, order or device that it is about.
  subject_id uuid not null,
  amount bigint,
  at timestamptz not null default now(),
  done_at timestamptz,
  done_by uuid,
  unique (kind, subject_id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
create index on core.checks (outlet_id, at) where done_at is null;
call core.wall_in('core.checks', 'select, insert, update');

-- What other companies' servers told us. Each message counts once.
create table core.webhook_inbox (
  provider text not null,
  event_id text not null check (length(event_id) <= 200),
  restaurant_id uuid not null references restaurants.restaurants,
  kind text not null,
  received_at timestamptz not null default now(),
  primary key (provider, event_id)
);
call core.wall_in('core.webhook_inbox', 'select, insert');

-- An approval by a manager or the owner. It counts once, for one action, for two minutes.
create table identity.approvals (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  action text not null check (length(action) <= 40),
  -- The order, payment or day it is about.
  subject_id uuid,
  -- The most that it allows, in paise.
  amount bigint not null default 0 check (amount >= 0),
  asked_by uuid not null,
  approver_id uuid not null,
  device_id uuid not null,
  decided_at timestamptz not null default now(),
  used_at timestamptz,
  unique (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, asked_by) references identity.people (restaurant_id, id),
  foreign key (restaurant_id, approver_id) references identity.people (restaurant_id, id),
  foreign key (restaurant_id, device_id) references identity.devices (restaurant_id, id)
);
call core.wall_in('identity.approvals', 'select, insert, update');

-- Ring and vibrate this person's phone when a dish is ready.
alter table identity.people add buzz boolean not null default true;

-- The code of packaged goods for GST (HSN). Empty for everything that is cooked here.
alter table menu.dishes add hsn text not null default '' check (hsn ~ '^([0-9]{4,8})?$');
