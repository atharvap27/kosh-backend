-- Each restaurant gets the money of its guests itself, and Kosh knows where salaries go.

-- ---------- Razorpay
-- The restaurant's own account. The secret is encrypted, and never leaves the server.
create table payments.payment_accounts (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  key_id text not null check (key_id ~ '^rzp_(test|live)_\w+$'),
  -- Older accounts keep theirs, because refunds go through the account that the guest paid into. Null once the owner disconnects.
  sealed_secret bytea,
  connected_at timestamptz not null default now(),
  connected_by uuid not null,
  ended_at timestamptz,
  unique (restaurant_id, id),
  foreign key (restaurant_id, connected_by) references identity.people (restaurant_id, id),
  check (sealed_secret is not null or ended_at is not null)
);
create unique index on payments.payment_accounts (restaurant_id) where ended_at is null;
call core.wall_in('payments.payment_accounts', 'select, insert');
grant update (ended_at, sealed_secret) on payments.payment_accounts to kosh_app;

-- Null for the stand-in, for a restaurant without an account, and for the test keys of this server.
alter table payments.payment_requests add account_id uuid;
alter table payments.payment_requests add foreign key (restaurant_id, account_id) references payments.payment_accounts (restaurant_id, id);

-- ---------- Google
alter table restaurants.outlets add google_link text not null default '' check (google_link = '' or google_link like 'https://%');

-- ---------- setting up
alter table restaurants.setup_steps drop constraint setup_steps_step_check;
alter table restaurants.setup_steps add constraint setup_steps_step_check
  check (step in ('restaurant', 'menu', 'tables', 'devices', 'staff', 'payments'));
-- Whoever finished the last step before is done. Settings has the same fields.
insert into restaurants.setup_steps (restaurant_id, step, done_at)
  select restaurant_id, 'payments', done_at from restaurants.setup_steps where step = 'staff';

-- ---------- salaries
-- Where the pay of a person goes. The numbers are encrypted.
create table staff.salary_accounts (
  person_id uuid primary key,
  restaurant_id uuid not null,
  way text not null check (way in ('bank', 'upi', 'cash')),
  sealed bytea,
  saved_at timestamptz not null default now(),
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id),
  check ((way = 'cash') = (sealed is null))
);
call core.wall_in('staff.salary_accounts');

-- For the clock. The last pay of someone who left has gone out by then.
create function staff.forget_salary_accounts() returns void
language sql security definer set search_path = '' as $$
  delete from staff.salary_accounts a using identity.people p
  where p.id = a.person_id and p.archived_at < now() - interval '90 days'
$$;
revoke all on function staff.forget_salary_accounts from public;
grant execute on function staff.forget_salary_accounts to kosh_app;

-- What someone wrote down about a salary that they paid. Kosh does not move the money.
alter table staff.payslips
  add paid_on date,
  add paid_from date,
  add paid_to date,
  add paid_by text check (paid_by in ('bank', 'upi', 'cash')),
  add paid_reference text not null default '',
  add constraint is_all_of_a_payment check (num_nonnulls(paid_on, paid_from, paid_to, paid_by) in (0, 4)),
  add constraint has_payment_only_if_paid check (paid_at is not null or (paid_on is null and paid_reference = '')),
  add constraint is_for_days_of_its_month check (paid_from <= paid_to and paid_from >= month and paid_to < month + interval '1 month');
grant update (paid_on, paid_from, paid_to, paid_by, paid_reference) on staff.payslips to kosh_app;
