-- What Kosh no longer needs goes by itself. docs/security.md, section 9 says what is kept for how long.
-- One portion of one step. Returns how many rows it did, or null after the last step. The app has no other way to delete most of this.
create function core.forget(step integer, most integer) returns integer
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
    'staff.roster_weeks', 't.monday < $3'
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
revoke all on function core.forget from public;
grant execute on function core.forget to kosh_app;

-- The app may not delete these, and still nothing changes them.
drop trigger never_changes on ai.calls;
create trigger never_changes before update on ai.calls for each row execute function core.refuse_change();
drop trigger never_changes on stock.entries;
create trigger never_changes before update on stock.entries for each row execute function core.refuse_change();

-- For the clock: guests who did not come for 24 months and owe nothing.
create function customers.no_longer_come() returns table (id uuid, restaurant_id uuid)
language sql stable security definer set search_path = '' as $$
  select c.id, c.restaurant_id from customers.customers c
  where c.archived_at is null and coalesce(c.last_visit_at, c.created_at) < now() - interval '24 months'
    and not exists (select from orders.orders o where o.customer_id = c.id and o.state = 'open')
    and coalesce((select sum(d.amount) from customers.due_entries d where d.customer_id = c.id), 0) = 0
  order by c.id limit 200
$$;
revoke all on function customers.no_longer_come from public;
grant execute on function customers.no_longer_come to kosh_app;

-- Names inside these functions always mean the same thing, whatever a connection has set.
alter function core.restaurant() set search_path = '';
alter procedure core.wall_in(regclass, text, name) set search_path = '';
alter function core.refuse_change() set search_path = '';
alter function core.at() set search_path = '';
alter function billing.keep_bill() set search_path = '';
alter function billing.keep_within_bill() set search_path = '';
alter function payments.keep_payment() set search_path = '';
alter function payments.keep_within_payment() set search_path = '';
