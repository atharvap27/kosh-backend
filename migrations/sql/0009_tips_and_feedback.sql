-- What guests add for their captain, and how they liked it.

-- ---------- tips
-- A tip is no part of the bill: it has no GST and is not a sale. The amount of a payment is all the guest paid, with the tip.
alter table payments.payment_requests
  add tip bigint not null default 0,
  add check (tip >= 0 and tip < amount);
alter table payments.payments
  add tip bigint not null default 0,
  add check (tip >= 0 and tip + extra <= amount),
  -- What goes on a customer's account is not paid yet.
  add check (tip = 0 or method <> 'later');
-- The tip of a void bill that went back.
alter table payments.refunds add is_tip boolean not null default false;
-- What the guest chose on their phone when they asked for the bill.
alter table orders.orders add asked_tip bigint not null default 0 check (asked_tip >= 0);

-- Whom each tip belongs to. It comes with their next pay.
create table staff.tips (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  person_id uuid not null,
  payment_id uuid not null,
  -- Less than nothing when its bill was void.
  amount bigint not null check (amount <> 0),
  -- It comes with the pay for this month.
  day date not null,
  at timestamptz not null default now(),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id),
  foreign key (restaurant_id, payment_id) references payments.payments (restaurant_id, id)
);
create index on staff.tips (person_id, day);
create index on staff.tips (payment_id);
call core.wall_in('staff.tips', 'select, insert');
create trigger never_changes before update on staff.tips for each row execute function core.refuse_change();

alter table staff.payslips
  add tips bigint not null default 0 check (tips >= 0),
  -- From how many bills.
  add tip_bills integer not null default 0 check (tip_bills >= 0),
  drop constraint payslips_check,
  add constraint adds_up check (to_pay = base + overtime + tips - advance and to_pay >= 0);

-- ---------- feedback
-- One rating for each bill.
create table customers.feedback (
  order_id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  stars integer not null check (stars between 1 and 5),
  -- What went wrong. Only with fewer than 4 stars.
  reasons text[] not null default '{}' check (reasons <@ '{waited,cold,taste,service,dirty,price}'),
  words text not null default '' check (length(words) <= 500),
  business_day date not null,
  at timestamptz not null default now(),
  check (stars < 4 or reasons = '{}'),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, order_id) references orders.orders (restaurant_id, id)
);
create index on customers.feedback (outlet_id, business_day);
call core.wall_in('customers.feedback', 'select, insert, update');

-- What Gemini wrote about the last ratings of an outlet. The numbers in it are from our own code.
create table ai.advice (
  outlet_id uuid primary key,
  restaurant_id uuid not null,
  -- The facts that it is about. With other facts it no longer counts.
  facts_hash bytea not null,
  summary text not null,
  -- For each step of ours, in the same order: what to do, and why.
  steps jsonb not null,
  written_at timestamptz not null default now(),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id)
);
call core.wall_in('ai.advice', 'select, insert, update');

-- ---------- what goes by itself after a while
-- The same as in 0008, with tips and feedback.
create or replace function core.forget(step integer, most integer) returns integer
language plpgsql security definer set search_path = '' as $$
declare
  -- $1 is 30 days ago, $2 is 12 months ago, $3 is 24 months ago.
  gone constant text[] := array[
    -- Technical records. The last number of each till stays, because the till goes on from there.
    'core.commands', 't.created_at < $1 and (t.number is null or t.number < (select max(c.number) from core.commands c where c.device_id = t.device_id))',
    'core.jobs', 't.created_at < $1 and t.state in (''done'', ''failed'')',
    'core.webhook_inbox', 't.received_at < $1',
    'identity.sessions', 't.created_at < $1',
    'identity.pairing_codes', 't.expires_at < $1',
    'floor.waiter_calls', 't.at < $1',
    'printing.print_jobs', 't.at < $1',
    -- Ask Kosh.
    'ai.actions', 'exists (select from ai.turns q where q.id = t.id and q.asked_at < $1)',
    'ai.turns', 't.asked_at < $1',
    'ai.conversations', 't.created_at < $1 and not exists (select from ai.turns q where q.conversation_id = t.id)',
    'ai.calls', 't.at < least($1, date_trunc(''month'', now()))',
    'promote.wordings', 't.asked_at < $1',
    -- Imported files.
    'menu.menu_import_pages', 'exists (select from menu.menu_imports i where i.id = t.import_id and i.created_at < $1)',
    'menu.menu_imports', 't.created_at < $1',
    'customers.contact_imports', 't.created_at < $1',
    'messaging.messages', 't.created_at < $2',
    -- The kitchen, orders of guests, and visits at tables.
    'kitchen.kot_lines', 'exists (select from kitchen.kots k where k.id = t.kot_id and k.business_day < $3)',
    'kitchen.kot_orders', 'exists (select from kitchen.kots k where k.id = t.kot_id and k.business_day < $3)',
    'kitchen.kots', 't.business_day < $3',
    'orders.order_requests', 't.created_at < $3 and t.state <> ''waiting'' and not exists (select from payments.payments p where p.order_request_id = t.id)'
      ' and not exists (select from payments.payment_requests p where p.order_request_id = t.id)',
    'floor.table_visits', 't.ends_at < $1 and not exists (select from orders.order_requests q where q.visit_id = t.id)',
    -- The dishes on a bill are part of it and stay as long.
    'orders.order_lines', 'exists (select from orders.orders o where o.id = t.order_id and o.business_day < $3 and o.state <> ''open'')'
      ' and not exists (select from billing.bills b where b.order_id = t.order_id)',
    'core.set_aside', 't.at < $3',
    'core.checks', 't.done_at < $3',
    'ai.ideas', 't.found_at < $3 and t.state <> ''waiting''',
    -- Stock. What was bought and what it cost stays, like bills.
    'stock.entries', 't.business_day < $3',
    'stock.purchase_orders', 't.created_at < $3 and t.photo_id is null and not exists (select from stock.supplier_entries e where e.order_id = t.id)',
    -- Attendance. Payslips stay.
    'staff.attendance', 't.day < $3',
    'staff.overtime', 't.month < $3',
    'staff.shifts_planned', 't.day < $3',
    'staff.roster_weeks', 't.monday < $3',
    'staff.tips', 't.day < $3',
    -- What guests said.
    'customers.feedback', 't.business_day < $3'
  ];
  -- Something that stays points to these rows, so only their content goes.
  emptied constant text[] := array[
    'orders.orders', 'customer_id = null, company_gstin = '''', company_name = '''', company_address = '''','
      ' discount_reason = null, hold_reason = null, close_reason = null',
      't.business_day < $3 and t.state <> ''open'' and not exists (select from billing.bills b where b.order_id = t.id) and (t.customer_id is not null or t.company_gstin || t.company_name || t.company_address <> '''''
      ' or num_nonnulls(t.discount_reason, t.hold_reason, t.close_reason) > 0)',
    'orders.order_lines', 'note = ''''',
      't.note <> '''' and exists (select from orders.orders o where o.id = t.order_id and o.business_day < $3 and o.state <> ''open'')',
    'orders.order_requests', 'customer_name = '''', mobile = '''', note = '''', lines = ''[]''',
      't.created_at < $3 and t.state <> ''waiting'' and (t.customer_name || t.mobile || t.note <> '''' or t.lines <> ''[]'')'
  ];
  steps constant integer := cardinality(gone) / 2;
  command text;
  place integer;
  done integer;
begin
  if step <= steps then
    command := format('delete from %s where ctid = any(array(select t.ctid from %1$s t where %s limit $4))', gone[2 * step - 1], gone[2 * step]);
  elsif step <= steps + cardinality(emptied) / 3 then
    place := 3 * (step - steps);
    command := format('update %s set %s where ctid = any(array(select t.ctid from %1$s t where %3$s limit $4))',
      emptied[place - 2], emptied[place - 1], emptied[place]);
  else
    return null;
  end if;
  execute command using now() - interval '30 days', now() - interval '12 months', (now() - interval '24 months')::date, most;
  get diagnostics done = row_count;
  return done;
end $$;
