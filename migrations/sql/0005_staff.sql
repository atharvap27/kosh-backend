-- Which days people work, what they earn, and what they were paid. Who they are is in identity.people.
create schema staff;
grant usage on schema staff to kosh_app;

-- Empty means the day they were added to Kosh.
alter table identity.people add column joined_on date;

-- What someone earns now. It counts for every month that is not approved. Nobody has a row before the owner enters it.
create table staff.employments (
  person_id uuid primary key,
  restaurant_id uuid not null,
  monthly_pay bigint not null check (monthly_pay >= 0),
  -- For one hour.
  overtime_pay bigint not null check (overtime_pay >= 0),
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id)
);
call core.wall_in('staff.employments', 'select, insert, update');

-- One row for each day that somebody marked, or on which the person signed in with their PIN.
create table staff.attendance (
  restaurant_id uuid not null,
  person_id uuid not null,
  day date not null,
  outlet_id uuid not null,
  mark text not null check (mark in ('present', 'half', 'leave', 'absent', 'off')),
  -- The first sign-in of the day at a till or a phone.
  came_at timestamptz,
  -- Empty if only the sign-in says so.
  marked_by uuid,
  primary key (person_id, day),
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
create index on staff.attendance (outlet_id, day);
call core.wall_in('staff.attendance', 'select, insert, update');

create table staff.overtime (
  restaurant_id uuid not null,
  person_id uuid not null,
  month date not null check (extract(day from month) = 1),
  minutes integer not null check (minutes >= 0),
  primary key (person_id, month),
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id)
);
call core.wall_in('staff.overtime');

-- ---------- the roster
create table staff.roster_weeks (
  restaurant_id uuid not null,
  outlet_id uuid not null,
  monday date not null check (extract(isodow from monday) = 1),
  -- Empty again after a change.
  published_at timestamptz,
  published_by uuid,
  primary key (outlet_id, monday),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('staff.roster_weeks', 'select, insert, update');

create table staff.shifts_planned (
  restaurant_id uuid not null,
  person_id uuid not null,
  day date not null,
  outlet_id uuid not null,
  shift text not null check (shift in ('day', 'evening', 'off')),
  primary key (person_id, day),
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
create index on staff.shifts_planned (outlet_id, day);
call core.wall_in('staff.shifts_planned', 'select, insert, update');

-- ---------- pay
create table staff.advances (
  id uuid primary key,
  restaurant_id uuid not null,
  person_id uuid not null,
  -- "carried" is the part that was more than the pay of the month before.
  kind text not null check (kind in ('given', 'carried')),
  amount bigint not null check (amount > 0),
  -- It comes off the pay for this month.
  day date not null,
  given_by uuid,
  at timestamptz not null default now(),
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id)
);
create index on staff.advances (person_id, day);
call core.wall_in('staff.advances', 'select, insert');
create trigger never_changes before update or delete on staff.advances for each row execute function core.refuse_change();

-- An approved month. Its days are locked, and its payslips no longer change.
create table staff.pay_months (
  restaurant_id uuid not null,
  outlet_id uuid not null,
  month date not null check (extract(day from month) = 1),
  approved_at timestamptz not null default now(),
  approved_by uuid,
  primary key (outlet_id, month),
  unique (restaurant_id, outlet_id, month),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('staff.pay_months', 'select, insert');
create trigger never_changes before update or delete on staff.pay_months for each row execute function core.refuse_change();

create table staff.payslips (
  restaurant_id uuid not null,
  person_id uuid not null,
  month date not null,
  outlet_id uuid not null,
  title text not null,
  monthly_pay bigint not null,
  overtime_pay bigint not null,
  half_days integer not null check (half_days >= 0),
  overtime_minutes integer not null check (overtime_minutes >= 0),
  base bigint not null check (base >= 0),
  overtime bigint not null check (overtime >= 0),
  advance bigint not null check (advance >= 0),
  advance_on date,
  to_pay bigint not null,
  paid_at timestamptz,
  -- Nobody is paid twice for a month, also after they moved to another outlet.
  primary key (person_id, month),
  check (to_pay = base + overtime - advance and to_pay >= 0),
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id),
  foreign key (restaurant_id, outlet_id, month) references staff.pay_months (restaurant_id, outlet_id, month)
);
create index on staff.payslips (outlet_id, month);
call core.wall_in('staff.payslips', 'select, insert');
-- Only whether it was paid can change.
grant update (paid_at) on staff.payslips to kosh_app;

alter table messaging.messages drop constraint messages_kind_check;
alter table messaging.messages add constraint messages_kind_check
  check (kind in ('e-bill', 'z-report', 'personal', 'for-accountant', 'purchase-order', 'roster', 'payslip'));
